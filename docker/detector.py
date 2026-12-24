"""Minute statistics and noise-resistant detection, with no network or radio access."""

import logging
import time
import zipfile
from datetime import datetime
from itertools import groupby
from zoneinfo import ZoneInfo

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from common import (
    DETECTION,
    SOURCE,
    WINDOW,
    ZONE,
    clear_temporary,
    encode,
    heartbeat,
    publish,
    setup,
    write_json,
)
from radio import BANDS, HISTORY, MHZ

INBOX, OUTBOX = DETECTION / "in", DETECTION / "out"
PROFILES = DETECTION / "profiles"
LOCAL = ZoneInfo(ZONE)


def profiles(path):
    if not path.exists():
        return {}
    with np.load(path, allow_pickle=False) as saved:
        return {key: saved[key] for key in saved.files}


def save_profile(path, values):
    with publish(path) as f:
        np.savez(f, **values)


def parquet(path, columns, meta):
    schema = {b"sdr": encode(meta).encode()}
    with publish(path) as f:
        pq.write_table(
            pa.table(columns).replace_schema_metadata(schema),
            f,
            compression="zstd",
            use_dictionary=False,
        )


def regions(mask, score, gap=2):
    indexes = np.flatnonzero(mask)
    if not len(indexes):
        return
    for part in np.split(indexes, np.flatnonzero(np.diff(indexes) > gap) + 1):
        peak = int(part[np.argmax(score[part])])
        yield peak, int(part[0]), int(part[-1])


def detect(stamp, axis, p, profile, daytime, expected, period, window=WINDOW):
    """Update profile once per closed interval. Never insert an empty interval."""
    med = np.median(p, axis=0)
    peak = p.max(axis=0)
    floor = float(np.percentile(med, 25))
    last = int(profile.get("last", 0))
    first = int(profile.get("first", stamp))
    count = int(profile.get("count", 0))
    history = profile.get("history", np.empty((0, len(axis)), dtype=np.float16))
    past_occ = profile.get("occupancy", np.empty_like(history, dtype=np.uint8))
    # Compare against previous days at the same local hour once available.
    day = datetime.fromtimestamp(stamp, LOCAL).date().toordinal()
    previous = daytime.get("days", np.empty(0, dtype=np.int32)) < day
    same_hour = int(previous.sum())
    if same_hour >= 2:
        reference = daytime["levels"][previous].astype(np.float32)
    else:
        reference = history.astype(np.float32)
    typical = np.median(reference, axis=0) if len(reference) else med
    noise_ref = float(np.percentile(typical, 25))
    mad = np.median(np.abs(reference - typical), axis=0) if len(reference) else np.zeros_like(med)
    occupied = np.mean(p > noise_ref + 12, axis=0)
    usual_occ = np.median(past_occ, axis=0) / 100 if len(past_occ) else occupied
    diff = med - typical
    valid = len(p) >= 0.8 * expected and len(p) >= 2
    ready = len(history) >= 5 and valid
    # Repeated +15 dB changes must also exceed the local dispersion and noise.
    high = np.maximum(15.0, 6 * 1.4826 * mad)
    hits = (p >= np.maximum(typical + high, noise_ref + 15)).sum(axis=0)
    # The full 1–6000 MHz survey contains just two sweeps. Both must agree,
    # and a second survey must independently confirm the change.
    repeated = hits >= min(3, len(p))
    rise = repeated & (diff >= high) & (occupied >= 0.4)
    activity = repeated & (occupied >= 0.18) & (occupied >= 5 * np.maximum(usual_occ, 0.02))
    vanished = (usual_occ >= 0.9) & (occupied < 0.05) & (diff <= -15)
    consecutive = 0 < stamp - last <= max(window, period) + 1
    noise_change = floor - noise_ref
    elevated = bool(ready and noise_change >= 8)
    noise_since = (
        int(profile["noise_since"])
        if (elevated and consecutive and int(profile.get("noise_since", -1)) >= 0)
        else stamp
        if elevated
        else -1
    )
    events = []
    step = float(axis[1] - axis[0])
    # Few sweeps in a single burst can sample a transient almost exclusively.
    # Require confirmation in another interval before reporting sparse scans.
    nearby = rise | activity
    if len(p) < 12:
        for i in range(1, 4):
            nearby[i:] |= (rise | activity)[:-i]
            nearby[:-i] |= (rise | activity)[i:]
        confirmed = profile.get("seen_recently", False) if consecutive else False
    else:
        confirmed = True
    profile["seen_recently"] = nearby & ready & (not elevated)
    gap = 2 if step < 30000 else max(2, min(20, round(750000 / step)))
    if elevated and stamp + window - noise_since >= 300 and period <= 60:
        events.append(
            {
                "kind": "noise",
                "severity": "critical",
                "delta_db": round(noise_change, 1),
                "seconds": stamp + window - noise_since,
                "frequency_mhz": None,
            }
        )
    misses = np.where(
        vanished & ready,
        np.minimum(255, profile["misses"].astype(np.int16) + 1)
        if consecutive and "misses" in profile
        else 1,
        0,
    )
    if ready and not elevated:
        for kind, selection, score in (
            ("rise", rise, diff),
            ("activity", activity & ~rise, occupied),
            ("missing", misses >= 3, -diff),
        ):
            if kind != "missing":
                selection = selection & confirmed
            for idx, lo, hi in regions(selection, score, gap):
                events.append(
                    {
                        "kind": kind,
                        "severity": "high"
                        if abs(float(diff[idx])) >= 20 or kind == "missing"
                        else "notice",
                        "frequency_mhz": round(float(axis[idx]) / MHZ, 6),
                        "width_khz": round((hi - lo + 1) * step / 1000, 2),
                        "low_mhz": round(float(axis[lo] - step / 2) / MHZ, 6),
                        "high_mhz": round(float(axis[hi] + step / 2) / MHZ, 6),
                        "delta_db": round(float(diff[idx]), 1),
                        "peak_db": round(float(peak[idx]), 1),
                        "activity": round(float(occupied[idx]), 3),
                        "normal_activity": round(float(usual_occ[idx]), 3),
                        "hits": int(hits[idx]),
                        "sweeps": len(p),
                    }
                )
    events.sort(key=lambda x: abs(x["delta_db"]), reverse=True)
    # Do not let a sustained anomalous signal teach the system that it is normal.
    mask = (rise | activity | vanished) if ready else np.zeros_like(med, dtype=bool)
    clean = np.where(mask, typical, med)
    clean_occ = np.where(mask, usual_occ, occupied)
    profile.update(
        first=first, last=stamp, count=count + 1, noise_since=noise_since, misses=misses.astype(np.uint8)
    )
    if valid and not elevated:
        profile["history"] = np.vstack([history[-14:], clean.astype(np.float16)])
        profile["occupancy"] = np.vstack([past_occ[-14:], np.rint(clean_occ * 100).astype(np.uint8)])
        if not len(previous) or previous[-1]:
            daytime["levels"] = np.vstack(
                [daytime.get("levels", history[:0])[-6:], clean.astype(np.float16)]
            )
            daytime["days"] = np.append(daytime.get("days", np.empty(0, dtype=np.int32))[-6:], day)
            daytime["n"] = 1
        else:
            n = int(daytime["n"])
            old = daytime["levels"][-1].astype(np.float32)
            daytime["levels"][-1] = old + (clean - old) / (n + 1)
            daytime["n"] = n + 1
    top = int(peak.argmax())
    result = {
        "sweeps": len(p),
        "expected": int(expected),
        "noise_db": round(floor, 1),
        "noise_delta_db": round(noise_change, 1),
        "peak_db": round(float(peak[top]), 1),
        "peak_mhz": round(float(axis[top]) / MHZ, 6),
        "occupied": round(float(occupied.mean()), 5),
        "training": stamp - first < 7 * 86400,
        "learned": len(history),
        "same_hour_days": same_hour,
        "valid": bool(valid),
        "resolution_hz": round(step, 3),
        "candidates": events[:12],
    }
    # Fixed point keeps Parquet compact. The units are part of the column names.
    columns = {
        "frequency_hz": np.rint(axis).astype(np.int64),
        "median_db10": np.rint(med * 10).astype(np.int16),
        "peak_db10": np.rint(peak * 10).astype(np.int16),
        "baseline_db10": np.rint(typical * 10).astype(np.int16),
        "occupancy_permil": np.rint(occupied * 1000).astype(np.int16),
    }
    return result, columns


def quarantine(path):
    """Keep corrupt input for inspection, without holding up later windows."""
    target = path.parent.parent / "rejected"
    target.mkdir(exist_ok=True)
    logging.warning("Poškozené měření %s odděleno od fronty", path.name)
    path.replace(target / (path.name + ".bad"))
    write_json(target / (path.name + ".json"), {"rejected": path.name})
    for old in sorted(target.glob("*.bad"))[:-30]:
        old.unlink(missing_ok=True)


def load_batch(item, bucket):
    with np.load(item, allow_pickle=False) as f:
        axis, gain, source = f["axis"], str(f["gain"]), str(f["source"])
        power, expected = f["power"], int(f["expected"])
        start, end = float(f["start"]), float(f["end"])
    if not (
        source == SOURCE
        and gain.replace("-", "").isalnum()
        and axis.ndim == 1
        and len(axis) >= 2
        and np.isfinite(axis).all()
        and (np.diff(axis) > 0).all()
        and power.ndim == 2
        and power.shape[1] == len(axis)
        and len(power) > 0
        and expected > 0
        and np.isfinite(power).all()
        and 0 < start <= end
        and bucket <= end < bucket + WINDOW
    ):
        raise ValueError("Chybná data měření")
    return axis, gain, source, power, expected, start, end


def process(bucket, key, paths):
    parts, starts, ends, counts = [], [], [], []
    expected = 0
    valid_paths = []
    for item in paths:
        try:
            freq, settings, origin, samples, planned, start, end = load_batch(item, bucket)
            if not parts:
                axis, gain, source = freq, settings, origin
            elif not np.array_equal(freq, axis) or settings != gain or origin != source:
                raise ValueError("V jednom intervalu se změnilo nastavení přijímače")
        except (ValueError, KeyError, TypeError, EOFError, OverflowError, zipfile.BadZipFile):
            quarantine(item)
            continue
        valid_paths.append(item)
        parts.append(samples)
        starts.append(start)
        ends.append(end)
        counts.append(len(samples))
        expected += planned
    if not parts:
        return
    paths = valid_paths
    record = f"{bucket:012d}-{key}"
    signature = f"{key}-{source}-{gain}-{int(axis[0])}-{len(axis)}"
    ref = PROFILES / (signature + ".npz")
    hour = datetime.fromtimestamp(bucket, LOCAL).hour
    hour_path = PROFILES / f"{signature}-hour{hour}.npz"
    state = profiles(ref)
    if int(state.get("last", -1)) >= bucket:
        # A crash after the profile commit but before the ready marker.
        if int(state["last"]) == bucket and (OUTBOX / f"{record}.parquet").exists():
            import json

            write_json(OUTBOX / f"{record}.json", json.loads(str(state["report"])))
        for p in paths:
            p.unlink(missing_ok=True)
        return
    daytime = profiles(hour_path)
    power = np.concatenate(parts)
    band = BANDS.get(key, HISTORY)
    # Count missing bursts as missing coverage, never as low-power samples.
    planned = max(1, WINDOW // band.period) if source == "usb" else len(paths)
    if source == "usb":
        expected = max(expected, planned * band.sweeps)
    report, columns = detect(bucket, axis, power, state, daytime, expected, band.period)
    report.update(
        start=bucket,
        end=bucket + WINDOW,
        band=key,
        profile=signature,
        first=min(starts),
        last=max(ends),
        acquisitions=len(paths),
        planned_acquisitions=planned,
        coverage=round(min(1, len(power) / expected), 4),
        acquisition_s=round(sum(y - x for x, y in zip(starts, ends)), 3),
        source=source,
        gain=gain,
    )
    parquet(OUTBOX / f"{record}.parquet", columns, report)
    raw = {
        "start_utc": starts,
        "end_utc": ends,
        "sweeps": counts,
        "power_db_int8": [np.clip(np.rint(v), -127, 40).astype("i1").tobytes() for v in parts],
    }
    parquet(
        OUTBOX / f"{record}.raw.parquet",
        raw,
        {
            "first_center_hz": float(axis[0]),
            "step_hz": float(axis[1] - axis[0]),
            "bins": len(axis),
            "profile": signature,
            "layout": "row-major int8 dB",
        },
    )
    state["report"] = encode(report)
    save_profile(ref, state)
    if daytime:
        save_profile(hour_path, daytime)
    write_json(OUTBOX / f"{record}.json", report)
    for p in paths:
        p.unlink(missing_ok=True)


def drain(now):
    files = []
    for path in sorted(INBOX.glob("*.npz")):
        fields = path.stem.split("-")
        if (
            len(fields) != 3
            or not fields[0].isdigit()
            or not fields[2].isdigit()
            or fields[1] not in (*BANDS, HISTORY.key)
        ):
            quarantine(path)
            continue
        files.append(path)
    count = 0
    for (bucket, key), group in groupby(files, key=lambda p: p.stem.split("-")[:2]):
        bucket = int(bucket)
        if bucket + WINDOW + 1 > now:
            break
        process(bucket, key, list(group))
        count += 1
        if count >= 12:
            break
    return count, len(files)


def main():
    stop = setup()
    for path in (INBOX, OUTBOX, PROFILES):
        path.mkdir(parents=True, exist_ok=True)
    clear_temporary(DETECTION, time.time() - 3600)
    logging.info("Detektor připraven, interval %d s", WINDOW)
    while not stop.is_set():
        try:
            count, backlog = drain(time.time())
            heartbeat(DETECTION, status="ok", pending=backlog)
            stop.wait(0.1 if count else 1)
        except Exception as exc:
            logging.exception("Chyba detektoru")
            heartbeat(DETECTION, status="error", error=str(exc)[:280])
            stop.wait(5)


if __name__ == "__main__":
    main()
