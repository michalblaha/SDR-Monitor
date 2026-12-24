"""Report real acquisition cadence and volume usage from inside the scanner."""

import json
import os
import sqlite3
import time
from pathlib import Path
from statistics import median

import pyarrow.parquet as pq

db = sqlite3.connect("file:/data/monitor.db?mode=ro", uri=True)
now = int(time.time())
end = int(os.getenv("SDR_STATS_UNTIL", now))
start = int(os.getenv("SDR_STATS_SINCE", end - 3600))
query = "SELECT id,summary FROM measurements WHERE start>=? AND start<? ORDER BY start"
rows = [(key, json.loads(summary)) for key, summary in db.execute(query, (start, end))]
for band in sorted({s["band"] for _, s in rows}):
    samples = [(key, s) for key, s in rows if s["band"] == band]
    pulses = []
    for key, _ in samples:
        path = Path("/data/detail") / (key + ".parquet")
        if path.exists():
            pulses.extend(pq.read_table(path, columns=["end_utc"])["end_utc"].to_pylist())
    gaps = [b - a for a, b in zip(pulses, pulses[1:])]
    print(
        band,
        "windows",
        len(samples),
        "valid",
        sum(s["valid"] for _, s in samples),
        "bursts",
        len(pulses),
        "sweeps",
        sum(s["sweeps"] for _, s in samples),
        "median/max gap (s)",
        (round(median(gaps), 2), round(max(gaps), 2)) if gaps else None,
    )
for folder in ("detail", "minutes", "hours"):
    sizes = [p.stat().st_size for p in (Path("/data") / folder).glob("*.parquet")]
    print(folder, len(sizes), "files", round(sum(sizes) / 2**20, 2), "MiB")
print("DB", round(Path("/data/monitor.db").stat().st_size / 2**20, 2), "MiB")
for kind, count in db.execute("SELECT kind,COUNT(*) FROM jobs WHERE state='done' GROUP BY kind"):
    print(kind, count)
db.close()
