"""Short pre-trigger buffer and scanner-only, expiring IQ captures. No samples on disk."""

import threading
import time
from collections import defaultdict, deque
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
from common import WINDOW, ZONE, slots
from radio import BANDS, MHZ, fft_db

LOCAL = ZoneInfo(ZONE)
LIFETIME = 48 * 3600
# Leave headroom for scheduling, cleanup and in-flight analysis.
MARGIN = 60
BUFFER_SECONDS = max(180, WINDOW + 90)
BUFFER_LIMIT = 96 * 1024**2
ARCHIVE_LIMIT = 1024**3


class IQArchive:
    def __init__(self):
        self.lock = threading.RLock()
        self.pending = deque()
        self.buffer_bytes = 0
        self.saved = {}
        self.used = 0

    def cleanup(self, stop):
        while not stop.wait(5):
            self.expire(time.time())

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
        info, _ = self.saved.pop(key)
        self.used -= info["bytes"]

    def expire(self, now):
        with self.lock:
            while self.pending and self.pending[0][1] <= now - BUFFER_SECONDS:
                self._discard_frame()
            for key in [k for k, (meta, _) in self.saved.items() if meta["expires"] <= now]:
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
            size = sum(x.nbytes + y.nbytes for _, _, x, y in frames)
            if size > ARCHIVE_LIMIT or expires <= now:
                return
            while self.used + size > ARCHIVE_LIMIT:
                self._discard_event(min(self.saved, key=lambda k: self.saved[k][0]["expires"]))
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
            self.saved[event_id] = (meta, frames)
            self.used += size

    def info(self, key, now=None):
        with self.lock:
            pair = self.saved.get(key)
            if not pair or pair[0]["expires"] <= (time.time() if now is None else now):
                return None
            return dict(pair[0])

    def options(self, start, end, bands):
        now = time.time()
        with self.lock:
            return [
                dict(m)
                for m, _ in reversed(self.saved.values())
                if m["expires"] > now and m["band"] in bands and start <= m["start"] and m["end"] <= end
            ]

    def analyze(self, key):
        with self.lock:
            info = self.info(key)
            if not info:
                raise ValueError("IQ záznam už není dostupný.")
            frames = self.saved[key][1]
        result = describe(info, frames)
        if not self.info(key):
            raise ValueError("Platnost IQ záznamu skončila.")
        return result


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
