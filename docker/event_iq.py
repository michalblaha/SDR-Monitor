"""Short RAM buffer plus a single-writer archive of expiring IQ files."""

import logging
import os
import queue
import shutil
import stat
import threading
import time
from collections import defaultdict, deque
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import rtl_decode
from common import WINDOW, ZONE, publish, read_json, slots, write_json
from device import IQ_BYTES, IQ_RATE
from radio import BANDS, LNA, MHZ, MIN_FREE, VGA, fft_db

LOCAL = ZoneInfo(ZONE)
LIFETIME = 48 * 3600
# Leave headroom for scheduling, cleanup and in-flight analysis.
MARGIN = 60
BUFFER_SECONDS = max(180, WINDOW + 90)
BUFFER_LIMIT = 96 * 1024**2
ARCHIVE_LIMIT = 8 * 1024**3


class IQArchive:
    def __init__(self, root, imports=None):
        self.root = root
        self.imports = imports
        root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.pending = deque()
        self.buffer_bytes = 0
        self.saved = {}
        self.used = 0
        self.restore()
        self.to_verify = queue.SimpleQueue()
        for key in self.saved:
            self.queue_verification(key)

    def restore(self):
        for folder in self.root.iterdir():
            if not folder.name.isdecimal() or folder.is_symlink() or not folder.is_dir():
                continue
            try:
                meta = read_json(folder / "meta.json")
                if not meta or meta["expires"] <= time.time():
                    shutil.rmtree(folder)
                    continue
                key = int(folder.name)
                if (
                    meta["id"] != key
                    or meta["expires"] > meta["start"] + LIFETIME
                    or meta["band"] not in BANDS
                    or not 0 < meta["bytes"] <= ARCHIVE_LIMIT
                ):
                    raise ValueError()
                for path in folder.glob(".part-*"):
                    path.unlink()
                if "capture" not in meta:
                    (folder / "capture.cs8").unlink(missing_ok=True)
                for name, length in [
                    ("sweep.cs8", meta["sweep_bytes"]),
                    ("capture.cs8", meta["bytes"] - meta["sweep_bytes"]),
                ]:
                    if length:
                        file = (folder / name).lstat()
                        if not stat.S_ISREG(file.st_mode) or file.st_size != length:
                            raise ValueError()
                self.saved[key] = meta
                self.used += meta["bytes"]
            except (ValueError, KeyError, TypeError, OSError):
                logging.warning("Neúplný archiv IQ %s", folder.name)
                shutil.rmtree(folder)
        self.reserve(0)

    def reserve(self, size, keep=None):
        while self.used + size > ARCHIVE_LIMIT:
            candidates = [k for k in self.saved if k != keep]
            if not candidates:
                raise OSError("Kapacita archivu IQ vyčerpána")
            self._discard_event(min(candidates, key=lambda k: self.saved[k]["expires"]))
        if size and shutil.disk_usage(self.root).free < MIN_FREE + size:
            raise OSError("Nedostatek místa pro IQ")

    def cleanup(self, stop):
        while not stop.wait(5):
            try:
                self.expire(time.time())
            except OSError:
                logging.exception("Nelze odstranit prošlé IQ")

    def status(self):
        with self.lock:
            self.expire(time.time())
            return dict(
                events=len(self.saved),
                bytes=self.used,
                buffer_bytes=self.buffer_bytes,
                limit_bytes=ARCHIVE_LIMIT,
                max_hours=LIFETIME // 3600,
            )

    def _discard_frame(self):
        _, _, _, iq, side = self.pending.popleft()
        self.buffer_bytes -= iq.nbytes + side.nbytes

    def _discard_event(self, key):
        folder = self.root / str(key)
        if folder.exists():
            shutil.rmtree(folder)
        self.used -= self.saved.pop(key)["bytes"]

    def expire(self, now):
        with self.lock:
            while self.pending and self.pending[0][1] <= now - BUFFER_SECONDS:
                self._discard_frame()
            for key in [k for k, meta in self.saved.items() if meta["expires"] <= now]:
                self._discard_event(key)

    def remember(self, band, begin, end, parts):
        iq, side = parts
        with self.lock:
            self.pending.append((band, begin, end, iq, side))
            self.buffer_bytes += iq.nbytes + side.nbytes
            while self.buffer_bytes > BUFFER_LIMIT:
                self._discard_frame()

    def save(self, event_id, report, event, now):
        """Freeze only the blocks from this detector window, even when automatic AI is rate limited."""
        band = BANDS.get(report["band"])
        if not band:
            return
        start = report["start"]
        target = event.get("frequency_mhz")
        low = event.get("low_mhz", target) if target else band.low
        high = event.get("high_mhz", target) if target else band.high
        axis = band.axis() / MHZ
        left, right = np.searchsorted(axis, [low, high + 0.000001])
        if left == right and target:
            left = int(np.argmin(abs(axis - target)))
            right = left + 1
        width = band.bins_in_block
        first, stop = int(left // width), int((right + width - 1) // width)
        with self.lock:
            self.expire(now)
            if event_id in self.saved or start + LIFETIME - MARGIN <= now:
                return
            frames = [
                (begin, end, samples[:, first:stop].copy(), side[:, first:stop].copy())
                for key, begin, end, samples, side in self.pending
                if key == band.key and slots(end, WINDOW) == start and samples.shape[1] >= stop
            ]
            if not frames or stop <= first:
                return
            expires = int(min(start, frames[0][0])) + LIFETIME - MARGIN
            size = sum(x.nbytes for _, _, x, _ in frames)
            if size > ARCHIVE_LIMIT or expires <= now:
                return
            self.reserve(size)
            meta = dict(
                id=event_id,
                band=band.key,
                start=start,
                end=report["end"],
                expires=expires,
                frequency_mhz=target,
                kind=event["kind"],
                bytes=size,
                sweeps=sum(len(x) for _, _, x, _ in frames),
                expected_sweeps=report["sweeps"],
                first_bin=first * width,
                left=int(left),
                right=int(right),
            )
            folder = self.root / str(event_id)
            sides = frames[0][3][0]
            meta.update(
                format="cs8",
                lna_db=LNA,
                vga_db=VGA,
                sweep_bytes=size,
                sweep_rate_hz=20 * MHZ,
                samples_per_block=4 * width,
                slice_start_hz=(band.low + first * 5) * MHZ,
                fft_quarters=sides.tolist(),
                block_centers_hz=[
                    int((band.low + (first + i) * 5 + 7.5 - 10 * int(side)) * MHZ)
                    for i, side in enumerate(sides)
                ],
                acquisitions=[[a, b, len(x)] for a, b, x, _ in frames],
            )
            try:
                with publish(folder / "sweep.cs8") as file:
                    for _, _, x, y in frames:
                        if not np.all(y == sides):
                            raise ValueError("Nesouhlasí poloha FFT")
                        file.write(x.tobytes())
                write_json(folder / "meta.json", meta)
            except Exception:
                shutil.rmtree(folder, ignore_errors=True)
                raise
            self.saved[event_id] = meta
            self.used += size

    def record(self, key, center, begin, end, samples):
        if len(samples) != IQ_BYTES:
            raise ValueError("Neúplný souvislý záznam IQ")
        with self.lock:
            if not self.info(key) or "capture" in self.saved[key]:
                return
            self.reserve(len(samples), keep=key)
            folder = self.root / str(key)
            meta = dict(self.saved[key])
            meta["capture"] = dict(
                center_hz=center,
                sample_rate_hz=IQ_RATE,
                request_utc=begin,
                received_utc=end,
                samples=len(samples) // 2,
            )
            meta["bytes"] += len(samples)
            with publish(folder / "capture.cs8") as file:
                file.write(samples)
            try:
                write_json(folder / "meta.json", meta)
            except OSError:
                (folder / "capture.cs8").unlink(missing_ok=True)
                raise
            self.saved[key] = meta
            self.used += len(samples)
            self.queue_verification(key)

    def queue_verification(self, key):
        meta = self.saved[key]
        if (
            meta["kind"] in ("rise", "activity")
            and meta["frequency_mhz"]
            and "capture" in meta
            and "rtl_433" not in meta
        ):
            self.to_verify.put(key)

    def verify_capture(self, key):
        with self.lock:
            meta = self.info(key)
            if not meta or "rtl_433" in meta:
                return
            file = self.open_file(key, "capture.cs8")
        with file:
            samples = np.frombuffer(file.read(IQ_BYTES), "i1").reshape(-1, 2)
        capture = meta["capture"]
        result = rtl_decode.verify(
            samples, capture["sample_rate_hz"], capture["center_hz"], round(meta["frequency_mhz"] * MHZ)
        )
        with self.lock:
            if self.info(key):
                updated = dict(self.saved[key], rtl_433=result)
                write_json(self.root / str(key) / "meta.json", updated)
                self.saved[key] = updated

    def verify_pending(self, stop):
        while not stop.is_set():
            try:
                key = self.to_verify.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self.verify_capture(key)
            except Exception:
                logging.exception("Nelze ověřit IQ události %s přes rtl_433", key)

    def info(self, key, now=None):
        with self.lock:
            m = self.saved.get(key)
            if not m or m["expires"] <= (time.time() if now is None else now):
                return None
            files = [f"/iq/{key}/sweep.cs8"]
            if "capture" in m:
                files.append(f"/iq/{key}/capture.cs8")
            return {
                k: v
                for k, v in m.items()
                if k not in ("acquisitions", "fft_quarters", "block_centers_hz")
            } | {"files": files}

    def options(self, start, end, bands):
        now = time.time()
        with self.lock:
            return [
                self.info(m["id"], now)
                for m in reversed(self.saved.values())
                if m["expires"] > now and m["band"] in bands and start <= m["start"] and m["end"] <= end
            ]

    def open_file(self, key, name):
        with self.lock:
            meta = self.info(key)
            if (
                not meta
                or name not in ("meta.json", "sweep.cs8", "capture.cs8")
                or (name == "capture.cs8" and "capture" not in meta)
            ):
                raise ValueError("IQ záznam už není dostupný.")
            folder = self.root / str(key)
            if folder.is_symlink():
                raise ValueError("Neplatná cesta IQ.")
            return open_regular(folder / name)

    def frames(self, key):
        with self.lock:
            with self.open_file(key, "sweep.cs8") as file:
                m = self.saved[key]
                raw = file.read(m["sweep_bytes"] + 1)
            sides = np.array(m["fft_quarters"], dtype="uint8")
            iq = np.frombuffer(raw, "i1").reshape(m["sweeps"], len(sides), m["samples_per_block"], 2)
            frames = []
            j = 0
            for begin, end, n in m["acquisitions"]:
                frames.append((begin, end, iq[j : j + n], np.broadcast_to(sides, (n, len(sides)))))
                j += n
            return frames

    def analyze(self, key):
        with self.lock:
            info = self.info(key)
            frames = self.frames(key)
        result = describe(info, frames)
        if "rtl_433" in info:
            result["rtl_433"] = info["rtl_433"]
        if not self.info(key):
            raise ValueError("Platnost IQ záznamu skončila.")
        return result


def open_regular(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as err:
        raise ValueError("Soubor IQ není dostupný.") from err
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        os.close(fd)
        raise ValueError("Neplatný soubor IQ.")
    return os.fdopen(fd, "rb")


def describe(meta, frames):
    """Recompute the original FFT bins. Never concatenate samples across retunes."""
    band = BANDS[meta["band"]]
    width = band.bins_in_block
    n = 4 * width
    offset = meta["first_bin"]
    left, right = meta["left"] - offset, meta["right"] - offset
    axis = band.axis()[offset : offset + frames[0][2].shape[1] * width]
    spectra = []
    times = []
    clipped = 0
    blocks = 0
    for _, end, samples, sides in frames:
        db = fft_db(samples)
        # Reproduce the two interleaved quarters used by decode_samples.
        begin = np.where(sides == 0, 5 * n // 8 + 1, n // 8 + 1)
        piece = np.take_along_axis(db, begin[..., None] + np.arange(width), axis=-1)
        spectra.append(np.maximum(-127, piece.reshape(len(samples), -1)[:, : len(axis)]))
        times.extend([end] * len(samples))
        clipped += int(np.count_nonzero((samples == -128) | (samples == 127)))
        blocks += samples.shape[0] * samples.shape[1]
    power = np.vstack(spectra)
    target = meta["frequency_mhz"]
    idx = int(np.argmin(abs(axis - target * MHZ))) if target else int(power.max(axis=0).argmax())
    series = power[:, idx]
    best = int(series.argmax())
    strongest = left + power[:, left:right].argmax(axis=1)
    # A local contrast statistic, distinct from the detector's historical occupancy.
    contrast = series - np.median(power, axis=1)
    distribution = defaultdict(int)
    for i in strongest:
        distribution[round(float(axis[i] / MHZ), 6)] += 1
    return {
        "event_id": meta["id"],
        "band": band.key,
        "kind": meta["kind"],
        "window_local": datetime.fromtimestamp(meta["start"], LOCAL).isoformat(),
        "requested_mhz": target,
        "measured_mhz": round(float(axis[idx] / MHZ), 6),
        "sample_rate_hz": 20 * MHZ,
        "samples_per_block": n,
        "block_us": round(n / 20, 3),
        "fft_step_hz": round(20 * MHZ / n, 3),
        "acquisitions": len(frames),
        "sweeps": len(series),
        "expected_sweeps": meta["expected_sweeps"],
        "peak_acquisition_end_local": datetime.fromtimestamp(times[best], LOCAL).isoformat(
            timespec="milliseconds"
        ),
        "peak_db": round(float(series[best]), 2),
        "median_db": round(float(np.median(series)), 2),
        "p10_db": round(float(np.percentile(series, 10)), 2),
        "p90_db": round(float(np.percentile(series, 90)), 2),
        "median_local_contrast_db": round(float(np.median(contrast)), 2),
        "sweeps_12db_above_local_median": int((contrast >= 12).sum()),
        "slice_from_mhz": round(float(axis[0] / MHZ), 6),
        "slice_to_mhz": round(float(axis[-1] / MHZ), 6),
        "dominant_bins_in_event_mhz_counts": sorted(distribution.items(), key=lambda x: -x[1])[:5],
        "rail_fraction_i_or_q": round(clipped / (blocks * n * 2), 7),
        "computed_utc": int(time.time()),
        "raw_expires_utc": meta["expires"],
    }
