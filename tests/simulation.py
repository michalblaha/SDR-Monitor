"""Reusable detector samples and simulated scanner/AI exchanges."""

import detector
import numpy as np
import radio
from ai_worker import fixture
from common import read_json, write_json

T = 1798081200
T -= T % 3600


def sample(app, stamp=T):
    axis = radio.BANDS["ism868"].axis()
    power = np.full((12, len(axis)), -85, dtype=np.float32)
    radio.emit("ism868", axis, power, stamp, stamp + 2, 12)
    detector.drain(stamp + 61)
    app.store.ingest(app.on_report)
    return app.store.reports(stamp, stamp + 60)[0]


def ready(app, now):
    write_json(app.inbox.parent / "health.json", dict(status="ready", authenticated=True, time=now))


def send(app, now):
    ready(app, now)
    app.advance(now)
    files = list(app.inbox.glob("*.json"))
    assert len(files) == 1
    return read_json(files[0])


def event(stamp=T, freq=868.35, severity="high"):
    return {
        "start": stamp,
        "end": stamp + 60,
        "band": "ism868",
        "profile": "example",
        "resolution_hz": 10000,
        "candidates": [
            {
                "frequency_mhz": freq,
                "kind": "rise",
                "severity": severity,
                "delta_db": 23,
                "low_mhz": freq - 0.015,
                "high_mhz": freq + 0.015,
            }
        ],
    }


def answer(app, job, now, result=None):
    out = {
        "result": result or fixture(job["input"]),
        "token": job["token"],
        "elapsed": 1.0,
        "backend": "codex",
    }
    write_json(app.outbox / (job["token"] + ".json"), out)
    app.advance(now)
