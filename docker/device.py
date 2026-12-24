"""Bounded libhackrf RX-only adapter, used locally on Linux or over Docker stdio.

The adapter receives sweeps or fixed-length IQ bursts. It accepts no commands, paths,
or raw USB requests. The container selects tuning ranges and computes the FFT.
"""

import ctypes as c
import ctypes.util
import sys
import threading
from pathlib import Path

BLOCK = 16_384
MAX_DATA = 48 * 1024**2
SOCKET = "/tmp/hackrf-rx.sock"
IQ_RATE = 8_000_000
IQ_SECONDS = 2
IQ_BYTES = 2 * IQ_RATE * IQ_SECONDS


class Transfer(c.Structure):
    _fields_ = [
        ("device", c.c_void_p),
        ("buffer", c.c_void_p),
        ("length", c.c_int),
        ("valid", c.c_int),
        ("rx_ctx", c.c_void_p),
        ("tx_ctx", c.c_void_p),
    ]


CALLBACK = c.CFUNCTYPE(c.c_int, c.POINTER(Transfer))


def check(rc, operation):
    if rc:
        raise OSError(f"HackRF {operation} ({rc})")


def validate_request(req):
    if isinstance(req, dict) and set(req) == {"center_hz", "lna", "vga"}:
        if (
            all(type(v) is int for v in req.values())
            and 1_000_000 <= req["center_hz"] <= 6_000_000_000
            and req["lna"] in range(0, 41, 8)
            and req["vga"] in range(0, 63, 2)
        ):
            return None
        raise ValueError("Chybná žádost o souvislý záznam")
    if not isinstance(req, dict) or set(req) != {"ranges", "sweeps", "samples", "lna", "vga"}:
        raise ValueError("Chybná žádost o příjem")
    ranges = req["ranges"]
    if not isinstance(ranges, list) or not 1 <= len(ranges) <= 2:
        raise ValueError("Neplatný počet pásem")
    for pair in ranges:
        if not isinstance(pair, list) or len(pair) != 2 or not all(type(v) is int for v in pair):
            raise ValueError("Chybná definice pásma")
        if not 1 <= pair[0] < pair[1] <= 6000:
            raise ValueError("Frekvence mimo rozsah")
    if not all(type(req[k]) is int for k in ("sweeps", "samples", "lna", "vga")):
        raise ValueError("Očekáváno celé číslo")
    if not (
        1 <= req["sweeps"] <= 128
        and 4 <= req["samples"] <= 8180
        and req["lna"] in range(0, 41, 8)
        and req["vga"] in range(0, 63, 2)
    ):
        raise ValueError("Nepovolené nastavení příjmu")
    nblocks = 2 * sum((b - a + 19) // 20 for a, b in ranges)
    # Allow for an incomplete first sweep and a partial final USB transfer.
    blocks = nblocks * (req["sweeps"] + 1) + 16
    if blocks * BLOCK > MAX_DATA:
        raise ValueError("Příliš velký přenos")
    return blocks


def load_library():
    paths = (
        ["/opt/homebrew/opt/hackrf/lib/libhackrf.dylib", "/usr/local/opt/hackrf/lib/libhackrf.dylib"]
        if sys.platform == "darwin"
        else []
    )
    name = next((p for p in paths if Path(p).exists()), None) or ctypes.util.find_library("hackrf")
    if not name:
        raise OSError("Chybí libhackrf")
    lib = c.CDLL(name)
    dev = c.c_void_p
    for func, args in {
        "init": [],
        "exit": [],
        "open": [c.POINTER(dev)],
        "close": [dev],
        "set_sample_rate_manual": [dev, c.c_uint32, c.c_uint32],
        "set_baseband_filter_bandwidth": [dev, c.c_uint32],
        "set_lna_gain": [dev, c.c_uint32],
        "set_vga_gain": [dev, c.c_uint32],
        "set_amp_enable": [dev, c.c_uint8],
        "set_antenna_enable": [dev, c.c_uint8],
        "init_sweep": [dev, c.POINTER(c.c_uint16), c.c_int, c.c_uint32, c.c_uint32, c.c_uint32, c.c_int],
        "start_rx_sweep": [dev, CALLBACK, c.c_void_p],
        "set_freq": [dev, c.c_uint64],
        "start_rx": [dev, CALLBACK, c.c_void_p],
        "stop_rx": [dev],
    }.items():
        getattr(lib, "hackrf_" + func).argtypes = args
    return lib


def receive(req):
    blocks = validate_request(req)
    lib = load_library()
    dev = c.c_void_p()
    done = threading.Event()
    pieces = []
    continuous = blocks is None
    remaining = IQ_BYTES if continuous else blocks * BLOCK

    @CALLBACK
    def accept(ptr):
        nonlocal remaining
        transfer = ptr.contents
        size = min(remaining, transfer.valid)
        if not 0 < size <= transfer.length or size % (2 if continuous else BLOCK):
            done.set()
            return 1
        pieces.append(c.string_at(transfer.buffer, size))
        remaining -= size
        if not remaining:
            done.set()
            return 1
        return 0

    check(lib.hackrf_init(), "init")
    try:
        check(lib.hackrf_open(c.byref(dev)), "open")
        try:
            check(
                lib.hackrf_set_sample_rate_manual(dev, IQ_RATE if continuous else 20_000_000, 1),
                "sample_rate",
            )
            check(
                lib.hackrf_set_baseband_filter_bandwidth(dev, 7_000_000 if continuous else 15_000_000),
                "filter",
            )
            check(lib.hackrf_set_lna_gain(dev, req["lna"]), "LNA")
            check(lib.hackrf_set_vga_gain(dev, req["vga"]), "VGA")
            check(lib.hackrf_set_amp_enable(dev, 0), "amp off")
            check(lib.hackrf_set_antenna_enable(dev, 0), "bias off")
            if continuous:
                check(lib.hackrf_set_freq(dev, req["center_hz"]), "tune")
                check(lib.hackrf_start_rx(dev, accept, None), "start_rx")
            else:
                edges = [v for a, b in req["ranges"] for v in (a, a + 20 * ((b - a + 19) // 20))]
                limits = (c.c_uint16 * len(edges))(*edges)
                check(
                    lib.hackrf_init_sweep(dev, limits, len(edges) // 2, BLOCK, 20_000_000, 7_500_000, 1),
                    "sweep",
                )
                check(lib.hackrf_start_rx_sweep(dev, accept, None), "start_rx")
            try:
                if not done.wait(timeout=12) or remaining:
                    raise TimeoutError("Nedokončený přenos z HackRF")
            finally:
                check(lib.hackrf_stop_rx(dev), "stop_rx")
        finally:
            lib.hackrf_close(dev)
    finally:
        lib.hackrf_exit()
    if continuous:
        return b"".join(pieces)
    # Discard unused samples before transport. No demodulation, storage or FFT here.
    size = 2 * req["samples"]
    return b"".join(
        chunk[i : i + 10] + chunk[i + BLOCK - size : i + BLOCK]
        for chunk in pieces
        for i in range(0, len(chunk), BLOCK)
    )
