"""Single-writer storage for measurements, notifications and analysis attempts."""

import contextlib
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
from common import DATA, DETECTION, INTERVAL, SOURCE, WINDOW, encode, publish, read_json, slots
from detector import parquet, quarantine
from event_iq import IQArchive

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=FULL;
PRAGMA busy_timeout=5000;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS measurements(
  id TEXT PRIMARY KEY, start INTEGER NOT NULL, band TEXT NOT NULL, profile TEXT NOT NULL,
  summary TEXT NOT NULL, UNIQUE(start,band)
);
CREATE INDEX IF NOT EXISTS range_scan ON measurements(band,start);
CREATE INDEX IF NOT EXISTS measurement_times ON measurements(start);
CREATE TABLE IF NOT EXISTS hours(
  start INTEGER, profile TEXT, band TEXT, summary TEXT, path TEXT, PRIMARY KEY(start,profile)
);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, time INTEGER, key TEXT, severity TEXT, type TEXT,
  message TEXT, details TEXT, notify INTEGER, seen INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS event_keys ON events(key,time);
CREATE INDEX IF NOT EXISTS event_times ON events(time);
CREATE INDEX IF NOT EXISTS unread_events ON events(notify,seen,id);
CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY, kind TEXT, created INTEGER, start INTEGER, end INTEGER,
  state TEXT, input TEXT, token TEXT UNIQUE, attempt INTEGER DEFAULT 0, due INTEGER,
  launched INTEGER, finished INTEGER, result TEXT, error TEXT, backend TEXT,
  elapsed REAL, parent TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS job_state ON jobs(state,due);
CREATE INDEX IF NOT EXISTS job_times ON jobs(created);
CREATE INDEX IF NOT EXISTS completed_jobs ON jobs(state,end);
CREATE INDEX IF NOT EXISTS chat_by_analysis ON jobs(json_extract(input,'$.analysis_id'))
  WHERE kind='chat';
CREATE UNIQUE INDEX IF NOT EXISTS chat_by_previous ON jobs(json_extract(input,'$.previous_id'))
  WHERE kind='chat';
CREATE TABLE IF NOT EXISTS rescans(
  job TEXT PRIMARY KEY, frequency REAL, state TEXT, created INTEGER, result TEXT
);
CREATE TABLE IF NOT EXISTS labels(
  hz INTEGER PRIMARY KEY, name TEXT NOT NULL
);
"""


class Store:
    def __init__(self, path=DATA):
        self.path = Path(path)
        self.iq = IQArchive(
            Path(os.getenv("SDR_IQ_DIR", self.path / "iq")),
            Path(os.getenv("SDR_IQ_IMPORT", self.path / "imports")),
        )
        self.minute = self.path / "minutes"
        self.raw = self.path / "detail"
        self.hour = self.path / "hours"
        for folder in (self.minute, self.raw, self.hour):
            folder.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.path / "monitor.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        with self.db:
            source = self.get("source", SOURCE)
            if source != SOURCE:
                raise RuntimeError("Použijte samostatný datový svazek pro zvolený zdroj.")
            self.set("source", SOURCE)
            if self.get("next") is None:
                self.set("next", slots(time.time(), INTERVAL))

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, encode(value)))

    def rows(self, sql, args=()):
        return [dict(row) for row in self.db.execute(sql, args)]

    def queue_status(self):
        row = self.db.execute("""
            SELECT COUNT(*) AS pending, COUNT(error) AS retrying, MIN(created) AS oldest,
                   COALESCE(MAX(CASE WHEN state='queued' AND error IS NOT NULL THEN attempt
                                     ELSE MAX(0,attempt-1) END),0) AS failed_attempts
            FROM jobs WHERE state IN ('queued','running')""").fetchone()
        return dict(row)

    def event(self, when, key, level, kind, message, details=None, notify=False, cooldown=0):
        if cooldown:
            previous = self.db.execute(
                "SELECT severity FROM events WHERE key=? AND time>=? ORDER BY time DESC LIMIT 1",
                (key, when - cooldown),
            ).fetchone()
            if previous:
                from common import LEVELS

                if LEVELS.index(level) <= LEVELS.index(previous[0]):
                    return None
        return self.db.execute(
            "INSERT INTO events(time,key,severity,type,message,details,notify) VALUES(?,?,?,?,?,?,?)",
            (when, key, level, kind, message, encode(details or {}), int(notify)),
        ).lastrowid

    def ingest(self, on_report):
        """File publication precedes SQLite commit, acknowledgement follows it."""
        for error in sorted((DETECTION / "rejected").glob("*.json"))[:20]:
            with self.db:
                self.event(
                    int(time.time()),
                    "corrupt",
                    "high",
                    "system",
                    "Poškozený záznam byl vynechán. Pokrytí může být neúplné.",
                    {"file": error.stem},
                    notify=True,
                    cooldown=3600,
                )
            error.unlink(missing_ok=True)
        folder = DETECTION / "out"
        for marker in sorted(folder.glob("*.json"))[:20]:
            key = marker.stem
            try:
                info = read_json(marker)
                if key != f"{info['start']:012d}-{info['band']}" or info["source"] != SOURCE:
                    raise ValueError("Chybná identita měření")
            except (TypeError, KeyError, ValueError):
                quarantine(marker)
                continue
            exists = self.db.execute("SELECT 1 FROM measurements WHERE id=?", (key,)).fetchone()
            raw = folder / f"{key}.raw.parquet"
            minute = folder / f"{key}.parquet"
            if not exists:
                if not raw.is_file() or not minute.is_file():
                    quarantine(marker)
                    continue
                for source, dest in ((raw, self.raw), (minute, self.minute)):
                    with source.open("rb") as src, publish(dest / f"{key}.parquet") as target:
                        shutil.copyfileobj(src, target)
                with self.db:
                    self.db.execute(
                        "INSERT INTO measurements VALUES(?,?,?,?,?)",
                        (key, info["start"], info["band"], info["profile"], encode(info)),
                    )
                    past = slots(info["start"], 3600)
                    if past < self.get("rollup", past):
                        self.set("rollup", past)
                    on_report(info)
            marker.unlink(missing_ok=True)
            minute.unlink(missing_ok=True)
            raw.unlink(missing_ok=True)

    def reports(self, start, end, band=None):
        sql = "SELECT summary FROM measurements WHERE start>=? AND start<?"
        args = [start, end]
        if band:
            sql += " AND band=?"
            args.append(band)
        return [json.loads(row[0]) for row in self.db.execute(sql + " ORDER BY start", args)]

    def rollup(self, start):
        """Approximate center by the median of minute medians. Preserve true peak."""
        groups = self.rows(
            "SELECT id,profile,band,summary FROM measurements WHERE start>=? AND start<? ORDER BY start",
            (start, start + 3600),
        )
        for signature in {r["profile"] for r in groups}:
            part = [r for r in groups if r["profile"] == signature]
            frames = [pq.read_table(self.minute / (row["id"] + ".parquet")) for row in part]
            samples = [json.loads(row["summary"])["sweeps"] for row in part]

            def series(col):
                return np.stack([t[col].to_numpy() for t in frames])

            columns = {
                "frequency_hz": frames[0]["frequency_hz"],
                "median_db10": np.rint(np.median(series("median_db10"), axis=0)).astype("i2"),
                "peak_db10": series("peak_db10").max(axis=0),
                "occupancy_permil": np.rint(
                    np.average(series("occupancy_permil"), axis=0, weights=samples)
                ).astype("i2"),
            }
            summary = aggregate([json.loads(r["summary"]) for r in part])
            summary.update(start=start, profile=signature)
            file = f"{start:012d}-{signature}.parquet"
            parquet(self.hour / file, columns, summary)
            self.db.execute(
                "INSERT OR REPLACE INTO hours VALUES (?,?,?,?,?)",
                (start, signature, part[0]["band"], encode(summary), file),
            )

    def maintain(self, now):
        boundary = slots(now, 3600)
        # Process backlogs in chunks to keep the scanner responsive.
        cursor = self.get("rollup")
        if cursor is None:
            begin = self.db.execute("SELECT min(start) FROM measurements").fetchone()[0]
            cursor = slots(begin if begin is not None else now, 3600)
        for start in range(cursor, min(boundary, cursor + 24 * 3600), 3600):
            self.rollup(start)
            self.set("rollup", start + 3600)
        if now - self.get("pruned", 0) < 3600:
            return
        self.set("pruned", now)
        for folder, limit in ((self.raw, 86400), (self.minute, 30 * 86400), (self.hour, 365 * 86400)):
            cutoff = now - limit
            for file in folder.glob("*.parquet"):
                if int(file.name.split("-", 1)[0]) < cutoff:
                    file.unlink(missing_ok=True)
        self.db.execute("DELETE FROM measurements WHERE start<?", (now - 30 * 86400,))
        self.db.execute("DELETE FROM hours WHERE start<?", (now - 365 * 86400,))
        logging.info("Retence zkontrolována, volno %.1f GiB", shutil.disk_usage(self.path).free / 2**30)

    def history(self, band, stamp, count, resolution="minute"):
        if resolution == "hour":
            values = self.db.execute(
                "SELECT start,path FROM hours WHERE band=? AND start<? ORDER BY start DESC LIMIT ?",
                (band, stamp, count),
            )
            return [(row[0], self.hour / row[1]) for row in values]
        values = self.db.execute(
            "SELECT start,id FROM measurements WHERE band=? AND start<? ORDER BY start DESC LIMIT ?",
            (band, stamp, count),
        )
        return [(row[0], self.minute / (row[1] + ".parquet")) for row in values]


def aggregate(rows):
    if not rows:
        return None
    peak = max(rows, key=lambda x: x["peak_db"])
    return {
        "band": peak["band"],
        "sweeps": sum(x["sweeps"] for x in rows),
        "windows": len(rows),
        "valid_windows": sum(x["valid"] for x in rows),
        "first_window_utc": min(x["start"] for x in rows),
        "last_window_utc": max(x["start"] for x in rows),
        "window_seconds_total": len(rows) * WINDOW,
        "first_sample_utc": int(min(x["first"] for x in rows)),
        "last_sample_utc": int(max(x["last"] for x in rows)),
        "profile": peak["profile"],
        "acquisitions": sum(x["acquisitions"] for x in rows),
        "resolution_hz": peak["resolution_hz"],
        "sweeps_requested_in_recorded_windows": sum(x["expected"] for x in rows),
        "acquisition_s": round(sum(x["acquisition_s"] for x in rows), 2),
        "noise_db": round(float(np.median([x["noise_db"] for x in rows])), 1),
        "peak_db": peak["peak_db"],
        "peak_mhz": peak["peak_mhz"],
        "peak_window_utc": peak["start"],
        "occupied": round(
            float(np.average([x["occupied"] for x in rows], weights=[x["sweeps"] for x in rows])), 5
        ),
        "training": any(x["training"] for x in rows),
        "same_hour_days": max(x["same_hour_days"] for x in rows),
    }


def traces(paths, lo, hi, pixels=700, trace="peak_db10"):
    """Max-hold per screen column; never smooth a narrow peak out of a plot."""
    result = []
    for stamp, path in paths:
        with contextlib.suppress(FileNotFoundError):
            tab = pq.read_table(path, columns=["frequency_hz", trace])
            f = tab["frequency_hz"].to_numpy()
            if hi * 1e6 > f[-1] + (f[1] - f[0]):
                continue  # Do not stretch an older, narrower band over new frequencies.
            y = tab[trace].to_numpy()
            x = np.searchsorted(f, [lo * 1e6, hi * 1e6])
            if x[1] > x[0]:
                line = thin(y[x[0] : x[1]], pixels)
                result.append([stamp, np.rint(line / 10).astype(int).tolist()])
    return result


def thin(values, pixels):
    if len(values) <= pixels:
        return values
    return np.maximum.reduceat(values, np.arange(pixels) * len(values) // pixels)


def acquisition_traces(paths, lo, hi, pixels=600, count=60, before=None):
    """Most recent bursts in the selected span. Each row has its own timestamp."""
    result = []
    for _, path in paths:
        try:
            tab = pq.read_table(path)
        except FileNotFoundError:
            continue
        meta = json.loads(tab.schema.metadata[b"sdr"])
        origin, step, bins = meta["first_center_hz"], meta["step_hz"], meta["bins"]
        if hi * 1e6 > origin + step * bins:
            continue
        start = max(0, int(np.ceil((lo * 1e6 - origin) / step)))
        end = min(bins, int(np.ceil((hi * 1e6 - origin) / step)))
        if start >= end:
            continue
        for row in reversed(range(len(tab))):
            stamp = tab["end_utc"][row].as_py()
            if before is not None and stamp >= before:
                continue
            buf = tab["power_db_int8"][row].as_buffer()
            m = np.frombuffer(buf, dtype="i1").reshape(-1, bins)[:, start:end]
            line = thin(m.max(axis=0), pixels)
            result.append([stamp, line.tolist()])
            if len(result) == count:
                return result
    return result
