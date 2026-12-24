"""Reconcile a recent USB hour with detector files and its actual AI snapshot. Run in scanner."""

import json
import os
import sqlite3
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

db = sqlite3.connect("file:/data/monitor.db?mode=ro", uri=True)
assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
start = int(os.environ.get("SDR_HOUR") or db.execute("SELECT MAX(start) FROM hours").fetchone()[0])
jobs = db.execute(
    "SELECT input FROM jobs WHERE kind='hourly' AND start=? AND state='done'", (start,)
).fetchall()
assert len(jobs) == 1
overview = json.loads(jobs[0][0])
assert overview["source"] == "usb" and overview["to_utc_exclusive"] == start + 3600
profiles = {m["profile"]: m for m in overview["measurements"]}
archived = list(db.execute("SELECT profile,path,summary FROM hours WHERE start=?", (start,)))
assert set(profiles) == {row[0] for row in archived}
sizes = dict(detail=0, minutes=0, hours=0)
windows = 0
sweeps = 0
for profile, path, report in archived:
    target = Path("/data/hours") / path
    group = pq.read_table(target)
    sizes["hours"] += target.stat().st_size
    summary = json.loads(report)
    spectra = []
    minute_count = 0
    sweep_count = 0
    for key, text in db.execute(
        "SELECT id,summary FROM measurements WHERE profile=? AND start>=? AND start<? ORDER BY start",
        (profile, start, start + 3600),
    ):
        meta = json.loads(text)
        filename = key + ".parquet"
        for folder in ("detail", "minutes"):
            sizes[folder] += (Path("/data") / folder / filename).stat().st_size
        minute = pq.read_table(Path("/data/minutes") / filename)
        raw = pq.read_table(Path("/data/detail") / filename)
        assert meta == json.loads(minute.schema.metadata[b"sdr"])
        fmt = json.loads(raw.schema.metadata[b"sdr"])
        assert fmt["profile"] == profile and fmt["bins"] == len(minute)
        assert len(raw) == meta["acquisitions"]
        assert np.all(np.diff(raw["end_utc"].to_numpy()) > 0)
        np.testing.assert_array_equal(
            group["frequency_hz"].to_numpy(), minute["frequency_hz"].to_numpy()
        )
        traces = np.frombuffer(b"".join(raw["power_db_int8"].to_pylist()), dtype="i1").reshape(
            -1, len(minute)
        )
        assert len(traces) == meta["sweeps"] == sum(raw["sweeps"].to_pylist())
        peak = minute["peak_db10"].to_numpy()
        # Raw data are rounded to whole dB, stored statistics use tenths.
        assert np.max(np.abs(traces.max(axis=0).astype("i2") * 10 - peak)) <= 5
        assert np.max(np.abs(np.median(traces, axis=0) * 10 - minute["median_db10"].to_numpy())) <= 5.1
        spectra.append(peak)
        sweep_count += len(traces)
        minute_count += 1
    np.testing.assert_array_equal(group["peak_db10"].to_numpy(), np.max(spectra, axis=0))
    assert minute_count == summary["windows"] == profiles[profile]["windows"]
    assert sweep_count == summary["sweeps"] == profiles[profile]["sweeps"]
    assert summary["peak_db"] == profiles[profile]["peak_db"]
    print(summary["band"], minute_count, "windows,", sweep_count, "sweeps, peak OK")
    windows += minute_count
    sweeps += sweep_count
print("SQLite + Parquet + hourly job OK", start, windows, "windows", sweeps, "band sweeps")
print("MiB in the selected hour", {k: round(v / 2**20, 3) for k, v in sizes.items()})
db.close()
