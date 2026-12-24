import queue
from types import SimpleNamespace

import archive
import detector
import pytest
import radio
import scheduler
from simulation import T


@pytest.fixture
def app(monkeypatch, tmp_path):
    detection = tmp_path / "detection"
    analysis = tmp_path / "analysis"
    monkeypatch.setattr(scheduler, "DETECTION", detection)
    monkeypatch.setattr(scheduler, "ANALYSIS", analysis)
    monkeypatch.setattr(archive, "DETECTION", detection)
    monkeypatch.setattr(radio, "DETECTION", detection)
    for var, folder in (("INBOX", "in"), ("OUTBOX", "out"), ("PROFILES", "profiles")):
        monkeypatch.setattr(detector, var, detection / folder)
    store = archive.Store(tmp_path / "data")
    rx = SimpleNamespace(requests=queue.Queue(1), results=queue.Queue())
    ctrl = scheduler.Scheduler(store, rx)
    with store.db:
        store.set("next", T)
        store.set("started", T)
    yield ctrl
    store.db.close()
