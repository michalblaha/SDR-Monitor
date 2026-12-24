"""Read bounded, numerical evidence for frequencies explicitly named in a question."""

import json
import re
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pyarrow.parquet as pq
from common import ZONE
from radio import BANDS, HISTORY, MHZ

LOCAL = ZoneInfo(ZONE)
UNITS = {"hz": 1, "khz": 1000, "mhz": MHZ, "ghz": 1000 * MHZ}
NUMBER = r"(\d{1,10}(?:[.,]\d{1,9})?)"
UNIT = r"(GHz|MHz|kHz|Hz)"
PREFIX = r"(?<![\w.,])(?<!\d:)"
FREQUENCY = re.compile(rf"{PREFIX}(?:{NUMBER}\s*{UNIT}?\s*(?:-|–|—|až|do)\s*)?{NUMBER}\s*{UNIT}\b", re.I)
SHARED_UNIT = re.compile(rf"{PREFIX}{NUMBER}\s*(?:,\s+|\s+(?:a|i|s|proti|vs\.?)\s+)$", re.I)


def targets(question):
    """One unit may apply to both ends of a range. A point selects the nearest FFT bin."""

    def hz(value, unit):
        return round(float(value.replace(",", ".")) * UNITS[unit.lower()])

    question = re.sub(r"(?<=\d)[ \xa0\u202f](?=\d{3}(?!\d))", "", question)
    entries = []
    for match in FREQUENCY.finditer(question):
        first, unit1, last, unit2 = match.groups()
        high = hz(last, unit2)
        low = hz(first, unit1 or unit2) if first else high
        if not first:
            # Also handle "433,92 a 868,3 MHz" without treating a clock like 12:30 as MHz.
            previous = []
            pos = match.start()
            while part := SHARED_UNIT.search(question, 0, pos):
                value = hz(part[1], unit2)
                previous.append((value, value))
                pos = part.start()
            entries.extend(reversed(previous))
        entries.append(tuple(sorted((low, high))))
    result = list(dict.fromkeys(entries))
    if len(result) > 3:
        raise ValueError("V jednom dotazu uveďte nejvýše tři frekvence nebo rozsahy.")
    return result


def plan(store, snapshot, requested):
    """Resolve paths under the store lock, then drop the lock before any Parquet I/O."""
    groups = {}
    start, end = snapshot["from_utc"], snapshot["to_utc_exclusive"]
    for low, high in requested:
        # A single frequency is often covered by three bands with very different FFT steps.
        # A wider replacement profile can have the same FFT step as the old one.
        for m in sorted(
            snapshot["measurements"],
            key=lambda r: (r["resolution_hz"], -r.get("last_window_utc", 0)),
        ):
            band = BANDS.get(m["band"], HISTORY)
            signature = m["profile"].rsplit("-", 2)
            if len(signature) == 3 and signature[1].isdigit() and signature[2].isdigit():
                origin, bins = map(int, signature[1:])
                if high > origin + bins * m["resolution_hz"]:
                    continue
            if band.low * MHZ <= low < band.high * MHZ and high <= band.high * MHZ:
                break
        else:
            continue
        profile = m["profile"]
        if profile not in groups:
            group = groups[profile] = {"targets": [], "periods": []}
            for key, a, b in (("current", start, end), ("previous", 2 * start - end, start)):
                report = (
                    m
                    if key == "current"
                    else next((r for r in snapshot["previous_period"] if r["profile"] == profile), None)
                )
                if not report:
                    continue
                rows = store.rows(
                    """SELECT id, start FROM measurements WHERE profile=? AND start>=? AND start<?
                       ORDER BY start""",
                    (
                        profile,
                        report.get("first_window_utc", a),
                        min(b, report.get("last_window_utc", report["last_sample_utc"]) + 1),
                    ),
                )
                # Never incorporate newly closed windows into an old analysis.
                if len(rows) == report["windows"]:
                    paths = [store.minute / (row["id"] + ".parquet") for row in rows]
                    group["periods"].append((key, a, b, report, paths))
        groups[profile]["targets"].append((low, high))
    return groups


def selection(axis, step, low, high):
    # The FFT step need not divide the nominal band width exactly (e.g. 863–870).
    if low < axis[0] - step - 1 or high > axis[-1] + step + 1:
        return None
    left, right = np.searchsorted(axis, [low, high + 1])
    if left == right or low == high:
        left = int(np.argmin(np.abs(axis - (low + high) / 2)))
        right = left + 1
    return slice(left, right)


def summarize(rows, a, b):
    # Rows are ordered by time. All selected bins have equal sweep counts per window.
    def part(series):
        peak = max(series, key=lambda x: x["peak_db"])
        sweeps = sum(x["sweeps"] for x in series)
        return {
            "windows": len(series),
            "sweeps": sweeps,
            "peak_window_local": datetime.fromtimestamp(peak["start"], LOCAL).isoformat(),
            "peak_mhz": peak["peak_mhz"],
            "peak_db": peak["peak_db"],
            "occupied": round(sum(x["occupied"] * x["sweeps"] for x in series) / sweeps, 6),
        }

    result = part(rows)
    result["valid_windows"] = sum(x["valid"] for x in rows)
    for field in ("median_db", "baseline_db"):
        result[field] = round(float(np.median([x[field] for x in rows])), 1)
    if len(rows) > 1:
        groups = defaultdict(list)
        for r in rows:
            groups[(r["start"] - a) * 6 // (b - a)].append(r)
        result["trend"] = [
            dict(
                part(block),
                first_window_local=datetime.fromtimestamp(block[0]["start"], LOCAL).isoformat(),
                last_window_local=datetime.fromtimestamp(block[-1]["start"], LOCAL).isoformat(),
            )
            for block in groups.values()
        ]
    return result


def evidence(requested, groups):
    findings = {
        pair: {"from_mhz": pair[0] / MHZ, "to_mhz": pair[1] / MHZ, "current": None, "previous": None}
        for pair in requested
    }
    for profile, group in groups.items():
        for key, a, b, report, paths in group["periods"]:
            samples = defaultdict(list)
            for path in paths:
                try:
                    with pq.ParquetFile(path) as file:
                        table = file.read(use_threads=False)
                    meta = json.loads(table.schema.metadata[b"sdr"])
                    if meta["profile"] != profile or not a <= meta["start"] < b:
                        continue
                    axis = table["frequency_hz"].to_numpy()
                    for pair in group["targets"]:
                        span = selection(axis, report["resolution_hz"], *pair)
                        if span is None:
                            continue
                        peak = table["peak_db10"].to_numpy()[span]
                        best = int(peak.argmax())
                        samples[pair].append(
                            {
                                "start": meta["start"],
                                "sweeps": meta["sweeps"],
                                "valid": meta["valid"],
                                "peak_db": int(peak[best]) / 10,
                                "peak_mhz": int(axis[span][best]) / MHZ,
                                "median_db": float(np.median(table["median_db10"].to_numpy()[span]))
                                / 10,
                                "baseline_db": float(np.median(table["baseline_db10"].to_numpy()[span]))
                                / 10,
                                "occupied": float(table["occupancy_permil"].to_numpy()[span].mean())
                                / 1000,
                            }
                        )
                        findings[pair].update(
                            band=report["band"], resolution_hz=report["resolution_hz"], bins=len(peak)
                        )
                except (OSError, ValueError, KeyError, TypeError, IndexError):
                    # Retention can run concurrently. Do not infer silence from a missing minute.
                    continue
            for pair, rows in samples.items():
                findings[pair][key] = dict(summarize(rows, a, b), archived_windows=report["windows"])
    return list(findings.values())
