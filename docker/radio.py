"""HackRF receive-only sweep acquisition and reproducible offline sources."""

import csv
import logging
import math
import os
import queue
import shutil
import struct
import subprocess
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from common import DATA, DETECTION, SOURCE, WINDOW, ZONE, publish, slots

MHZ = 1_000_000


@dataclass(frozen=True)
class Band:
    key: str
    low: int
    high: float
    resolution: int
    sweeps: int
    period: int

    @property
    def bins_in_block(self):
        # hackrf_sweep increases the FFT size to the next odd multiple of four.
        n = 20 * MHZ // self.resolution
        return (n + (4 - n) % 8) // 4

    def axis(self, block_bins=None):
        step = 5 * MHZ / (block_bins or self.bins_in_block)
        n = int(np.floor((self.high - self.low) * MHZ / step + 0.5))
        return self.low * MHZ + (np.arange(n) + 0.5) * step


BANDS = {
    b.key: b
    for b in (
        Band("ism433", 430, 440.5, 10000, 32, 2),
        Band("ism868", 863, 870, 10000, 32, 2),
        Band("vhf", 30, 1000, 50000, 5, 60),
        Band("wifi24", 2400, 2500, 100000, 10, 60),
        Band("wifi5", 5000, 6000, 100000, 5, 60),
        Band("wide", 1, 6000, 500000, 2, 300),
    )
}
HISTORY = Band("history", 25, 1000, 50000, 10, 60)
LNA, VGA = 16, 20
MIN_FREE = int(os.getenv("SDR_MIN_FREE_MB", "1024")) * 1024**2
MAX_QUEUE = int(os.getenv("SDR_MAX_RAW_FILES", "2400"))


def command(bands):
    if not bands or len({(b.resolution, b.sweeps) for b in bands}) != 1:
        raise ValueError("Neslučitelné parametry pásem")
    args = ["hackrf_sweep", "-B", "-a", "0", "-p", "0", "-l", str(LNA), "-g", str(VGA)]
    for band in bands:
        if not (1 <= band.low < band.high <= 6000):
            raise ValueError("Rozsah mimo HackRF")
        args += ["-f", f"{band.low}:{math.ceil(band.high)}"]
    return args + ["-w", str(bands[0].resolution), "-N", str(bands[0].sweeps)]


def parse_binary(raw, bands, selected=None):
    """Align the interleaved 5 MHz blocks by sweep, discarding incomplete frames."""
    if len(raw) < 24:
        raise ValueError("Prázdný přenos HackRF")
    size = struct.unpack_from("<I", raw)[0]
    width = (size - 16) // 4
    if width != bands[0].bins_in_block or size != 16 + width * 4 or len(raw) % (size + 4):
        raise ValueError("Poškozená délka FFT bloku")
    dtype = np.dtype([("len", "<u4"), ("lo", "<u8"), ("hi", "<u8"), ("p", "<f4", (width,))])
    data = np.frombuffer(raw, dtype)
    if np.any(data["len"] != size) or np.any(data["hi"] - data["lo"] != 5 * MHZ):
        raise ValueError("Nekonzistentní okraje FFT bloku")
    starts = np.flatnonzero(data["lo"] == bands[0].low * MHZ)
    if not len(starts):
        raise ValueError("Chybí začátek průchodu")
    frames = np.cumsum(data["lo"] == bands[0].low * MHZ) - 1
    result = {}
    for band in bands:
        axis = band.axis(width)
        edges = np.arange(band.low, band.high, 5) * MHZ
        rows = np.full((len(starts), len(edges)), -1, dtype=np.int32)
        offset = data["lo"].astype(np.int64) - band.low * MHZ
        ix = np.flatnonzero(
            (offset >= 0)
            & (offset < (band.high - band.low) * MHZ)
            & (offset % (5 * MHZ) == 0)
            & (frames >= 0)
        )
        rows[frames[ix], offset[ix] // (5 * MHZ)] = ix
        complete = rows[(rows >= 0).all(axis=1)]
        if not len(complete):
            raise ValueError(f"{band.key} neobsahuje úplný průchod")
        if selected is not None:
            selected[band.key] = complete[: band.sweeps]
        values = data["p"][complete].reshape(len(complete), -1)[:, : len(axis)]
        values = np.maximum(values, -127.0)
        if not np.isfinite(values).all() or np.max(values) > 40:
            raise ValueError("Neplatná spektrální data")
        result[band.key] = (axis, values)
    return result


def sweep_request(bands):
    return {
        # USB accepts whole MHz. parse_binary trims the result to the configured axis.
        "ranges": [[b.low, math.ceil(b.high)] for b in bands],
        "sweeps": bands[0].sweeps,
        "samples": 4 * bands[0].bins_in_block,
        "lna": LNA,
        "vga": VGA,
    }


def fft_db(samples):
    """Same transform for live sweeps and explicitly requested IQ analysis."""
    n = samples.shape[-2]
    iq = samples.astype(np.float32)
    wave = (iq[..., 0] + 1j * iq[..., 1]) * (np.hanning(n).astype(np.float32) / 128)
    return 20 * np.log10(np.maximum(np.abs(np.fft.fft(wave, axis=-1, norm="forward")), 1e-7))


def decode_samples(raw, bands, captures=None):
    """Same Hann window, scaling and interleaving as hackrf_sweep, in the container."""
    width = bands[0].bins_in_block
    n = 4 * width
    block = np.dtype([("magic", "<u2"), ("start", "<u8"), ("iq", "i1", (n, 2))])
    if not raw or len(raw) % block.itemsize:
        raise ValueError("Chybná velikost USB bloku")
    data = np.frombuffer(raw, block)
    data = data[data["magic"] == 0x7F7F]
    db = fft_db(data["iq"])
    dtype = np.dtype([("len", "<u4"), ("lo", "<u8"), ("hi", "<u8"), ("p", "<f4", (width,))])
    parts = np.empty(len(data) * 2, dtype)
    for k, shift in enumerate((5 * n // 8 + 1, n // 8 + 1)):
        piece = parts[k::2]
        piece["len"] = 16 + width * 4
        piece["lo"] = data["start"] + k * 10 * MHZ
        piece["hi"] = piece["lo"] + 5 * MHZ
        piece["p"] = db[:, shift : shift + width]
    selected = {} if captures is not None else None
    result = parse_binary(parts.tobytes(), bands, selected)
    if captures is not None:
        # Map each retained 5 MHz slice to its exact USB block and FFT quarter.
        for key, rows in selected.items():
            captures[key] = (data["iq"][rows // 2], (rows % 2).astype("uint8"))
    return {key: (axis, values[: bands[0].sweeps]) for key, (axis, values) in result.items()}


def hardware(bands):
    run = subprocess.run(
        command(bands), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=18, check=False
    )
    if run.returncode or not run.stdout:
        detail = run.stderr[-450:].decode("utf-8", "replace").strip()
        raise RuntimeError(f"HackRF nepřijímá data ({run.returncode}). {detail}")
    return parse_binary(run.stdout, bands)


def csv_frames(path, band):
    """Reconstruct complete historical sweeps using original times, not row order."""
    blocks = {}
    expected = list(range(band.low * MHZ, round(band.high * MHZ), 5 * MHZ))
    when = axis = None
    with Path(path).open(newline="") as src:
        for cols in csv.reader(src, skipinitialspace=True):
            if len(cols) < 7:
                continue
            lo, hi = int(cols[2]), int(cols[3])
            if lo == expected[0]:
                if all(k in blocks for k in expected):
                    yield when, axis, np.concatenate([blocks[k] for k in expected])[: len(axis)]
                blocks = {}
                when = (
                    datetime.fromisoformat(cols[0] + " " + cols[1])
                    .replace(tzinfo=ZoneInfo(ZONE))
                    .timestamp()
                )
                axis = band.axis(len(cols) - 6)
            if when and lo in expected and hi - lo == 5 * MHZ:
                blocks[lo] = np.maximum(-127, np.asarray(cols[6:], dtype=np.float32))
        if all(k in blocks for k in expected):
            yield when, axis, np.concatenate([blocks[k] for k in expected])[: len(axis)]


def demo(bands, now):
    """An explicitly labelled offline signal generator. Never used on USB failure."""
    rng = np.random.default_rng(int(now * 1000))
    result = {}
    for b in bands:
        axis = b.axis()
        n = min(12, b.sweeps)
        values = rng.normal(-87, 3.4, (n, len(axis))).astype(np.float32)
        values[:, ::137] += 18
        if b.key == "ism868" and (int(now) // WINDOW) % 12 in (8, 9):
            values[:, np.abs(axis - 868.35e6) < 18000] += 31
        result[b.key] = (axis, values)
    return result


def rescan_band(freq):
    if not isinstance(freq, (int, float)) or not 1 <= freq < 6000:
        raise ValueError("Frekvence mimo přijatelný rozsah")
    low = max(1, min(5998, int(freq) - 1))
    return Band("detail", low, low + 2, 5000, 64, 0)


def emit(key, axis, power, start, end, expected, gain=None):
    if not np.isfinite(power).all() or not len(power) or not len(axis):
        raise ValueError("Neplatné měření")
    bucket = slots(end, WINDOW)
    path = DETECTION / "in" / f"{bucket:012d}-{key}-{int(end * 1e6)}.npz"
    with publish(path) as f:
        np.savez(
            f,
            start=start,
            end=end,
            axis=axis,
            power=power,
            expected=expected,
            gain=gain or f"lna{LNA}-vga{VGA}",
            source=SOURCE,
        )


class Receiver(threading.Thread):
    def __init__(self, stop, iq=None):
        super().__init__(name="receiver", daemon=True)
        self.iq = iq
        self.stop_event = stop
        self.last = {}
        self.recent = defaultdict(lambda: deque(maxlen=60))
        self.transport = os.getenv("SDR_TRANSPORT", "direct")
        self.adapter = None
        if SOURCE == "usb" and self.transport == "mac":
            from connector import Adapter

            self.adapter = Adapter()
        self.status = {
            "last": 0,
            "started": time.time(),
            "error": None,
            "source": SOURCE,
            "transport": self.transport if SOURCE == "usb" else SOURCE,
        }
        self.requests = queue.Queue(maxsize=1)
        self.bursts = queue.Queue(maxsize=4)
        self.results = queue.Queue()
        self.lock = threading.Lock()

    def update(self, **kw):
        with self.lock:
            self.status.update(kw)

    def state(self):
        with self.lock:
            return dict(self.status, last_by_band={k: item[0] for k, item in self.last.items()})

    def frame(self, key, axis, power, start, end, expected, gain=None):
        emit(key, axis, power, start, end, expected, gain)
        with self.lock:
            self.last[key] = (end, axis, power)
            self.recent[key].appendleft((end, axis, np.rint(power.max(axis=0)).astype("i1")))
            self.status.update(last=time.time(), error=None)

    def check_storage(self):
        if min(shutil.disk_usage(d).free for d in (DATA, DETECTION)) < MIN_FREE:
            raise OSError("Nedostatek volného místa pro měření")
        if sum(1 for _ in (DETECTION / "in").glob("*.npz")) >= MAX_QUEUE:
            raise OSError("Fronta měření je plná. Čekám na detektor.")

    def replay(self):
        spec = os.getenv("SDR_REPLAY_BAND", "history")
        band = HISTORY if spec == "history" else BANDS[spec]
        frames = csv_frames(os.environ["SDR_REPLAY"], band)
        anchor = begin = end = None
        batch = []
        for stamp, axis, frame in frames:
            if self.stop_event.is_set():
                return
            if anchor is None:
                anchor = time.time() - stamp
            if batch and slots(stamp + anchor, WINDOW) != slots(end, WINDOW):
                self.check_storage()
                self.frame(band.key, axis, np.stack(batch), begin, end, len(batch), "historie")
                batch = []
            if not batch:
                begin = stamp + anchor
            end = stamp + anchor
            batch.append(frame)
            if self.stop_event.wait(max(0, end - time.time())):
                return
            # A replay publishes a whole minute at once. Health tracks each
            # incoming sweep, including the first minute before publication.
            with self.lock:
                self.status["last"] = time.time()
                self.last[band.key] = (end, axis, frame[None, :])
        if batch:
            self.frame(band.key, axis, np.stack(batch), begin, end, len(batch), "historie")
        self.update(ended=True)

    def capture(self, bands, captures=None):
        if SOURCE == "usb":
            from device import receive

            if self.transport == "sweep":
                return hardware(bands)
            request = sweep_request(bands)
            if self.transport == "mac":
                raw = self.adapter.capture(request)
            elif self.transport == "direct":
                raw = receive(request)
            else:
                raise RuntimeError("Neznámý přenos USB")
            return decode_samples(raw, bands, captures)
        if SOURCE == "demo":
            return demo(bands, time.time())
        raise RuntimeError("Historický záznam nelze přeladit")

    def rescan(self, job, freq):
        try:
            band = rescan_band(freq)
            axis, values = self.capture([band])["detail"]
            peak = int(np.argmax(np.max(values, axis=0)))
            target = int(np.argmin(np.abs(axis - freq * MHZ)))
            self.results.put(
                (
                    job,
                    {
                        "requested_mhz": freq,
                        "frequency_mhz": round(float(axis[target]) / MHZ, 6),
                        "peak_db": round(float(values[:, target].max()), 1),
                        "median_db": round(float(np.median(values[:, target])), 1),
                        "step_hz": round(float(axis[1] - axis[0]), 2),
                        "nearby_max_mhz": round(float(axis[peak]) / MHZ, 6),
                        "nearby_max_db": round(float(np.max(values)), 1),
                        "sweeps": len(values),
                        "time": int(time.time()),
                    },
                )
            )
        except Exception as exc:
            self.results.put((job, {"error": str(exc)[:300]}))

    def request_burst(self, key, freq):
        if SOURCE == "usb" and self.transport in ("mac", "direct") and freq and self.iq:
            try:
                self.bursts.put_nowait((key, freq, time.monotonic()))
                return True
            except queue.Full:
                logging.warning("Plná fronta záznamů IQ, událost %s má jen průchody", key)

    def capture_burst(self):
        from device import receive

        key, freq, queued = self.bursts.get_nowait()
        if time.monotonic() - queued > 20 or not self.iq.info(key):
            return
        # Keep the target away from the zero-frequency spur.
        center = round(freq * MHZ) + (MHZ if freq < 5999 else -MHZ)
        request = dict(center_hz=center, lna=LNA, vga=VGA)
        try:
            self.check_storage()
            begin = time.time()
            raw = self.adapter.capture(request) if self.adapter else receive(request)
            self.iq.record(key, center, begin, time.time(), raw)
            logging.info("Souvislý záznam IQ · událost %s · %d B", key, len(raw))
        except Exception:
            logging.exception("Nelze uložit souvislý záznam IQ %s", key)

    def run(self):
        if SOURCE == "replay":
            try:
                self.replay()
            except Exception as exc:
                self.update(error=str(exc))
                logging.exception("Nelze načíst záznam")
            return
        groups = [("ism433", "ism868"), ("vhf",), ("wifi24",), ("wifi5",), ("wide",)]
        due = {g: 0.0 for g in groups}
        burst_allowed = True
        while not self.stop_event.is_set():
            if burst_allowed and not self.bursts.empty():
                self.capture_burst()
                burst_allowed = False
                continue
            if not self.requests.empty():
                self.rescan(*self.requests.get())
                continue
            keys = min(due, key=due.get)
            if self.stop_event.wait(max(0, min(0.5, due[keys] - time.monotonic()))):
                return
            if time.monotonic() < due[keys]:
                continue
            bands = [BANDS[k] for k in keys]
            delay = bands[0].period if SOURCE == "usb" else min(bands[0].period, max(1, WINDOW // 2))
            due[keys] = time.monotonic() + delay
            try:
                self.check_storage()
                begin = time.time()
                captures = {} if self.iq is not None else None
                frames = self.capture(bands, captures)
                burst_allowed = True
                end = time.time()
                for b in bands:
                    axis, values = frames[b.key]
                    if captures and b.key in captures:
                        self.iq.remember(b.key, begin, end, captures.pop(b.key))
                    self.frame(
                        b.key, axis, values, begin, end, b.sweeps if SOURCE == "usb" else len(values)
                    )
            except Exception as exc:
                logging.error("Měření %s: %s", keys, exc)
                self.update(error=str(exc)[:500])
                due[keys] = time.monotonic() + min(delay, 10)
                self.stop_event.wait(3)
