"""Disk retention, receive-only bursts and constrained model-selected analysis."""

import json
import threading
from types import SimpleNamespace

import detector
import device
import event_iq
import numpy as np
import pytest
import radio
import raw_analysis
import scheduler
from ai_contract import DEFAULT_PLAN, validate_plan
from common import write_json
from simulation import T, answer, send
from test_event_iq import record
from webapp import perform


@pytest.fixture
def stored(app, monkeypatch):
    state = [T + 65]
    monkeypatch.setattr(event_iq, "time", SimpleNamespace(time=lambda: state[0]))
    monkeypatch.setattr(scheduler, "EXTRA", 0)
    item = record(app)
    assert item["id"] == 1
    return state


def tone(n):
    phase = np.arange(8) * 2 * np.pi / 8
    block = np.rint(np.stack([64 * np.cos(phase), 64 * np.sin(phase)], axis=1)).astype("i1")
    return block.tobytes() * (n // 16)


def test_rx_disk_restart_and_removal(app, stored, monkeypatch):
    cache = app.store.iq
    monkeypatch.setenv("SDR_TRANSPORT", "direct")
    monkeypatch.setattr(radio, "DATA", app.store.path)
    rx = radio.Receiver(threading.Event(), cache)
    freq = cache.info(1)["frequency_mhz"]
    center = round(freq * 1e6) + 1_000_000

    def capture(req):
        assert device.validate_request(req) is None
        assert req["center_hz"] == center
        return tone(device.IQ_BYTES)

    monkeypatch.setattr(device, "receive", capture)
    for bad in (0, -1, 6_000_000_001, True, 1.5):
        with pytest.raises(ValueError):
            device.validate_request(dict(center_hz=bad, lna=16, vga=20))
    rx.request_burst(1, freq)
    rx.capture_burst()
    cache = event_iq.IQArchive(cache.root)
    info = cache.info(1)
    assert info["files"] == ["/iq/1/sweep.cs8", "/iq/1/capture.cs8"]
    assert info["bytes"] == info["sweep_bytes"] + device.IQ_BYTES
    assert cache.analyze(1)["measured_mhz"] == freq
    with cache.open_file(1, "meta.json") as f:
        assert json.load(f)["capture"]["center_hz"] == center
    data = raw_analysis.source(cache, info["files"][1])
    result = raw_analysis.compute(cache, data, DEFAULT_PLAN)
    assert result["peaks_hz_dbfs"][0][0] == center + 1_000_000
    assert result["peaks_hz_dbfs"][0][1] == pytest.approx(-6, abs=0.1)
    stored[0] = info["expires"]
    with pytest.raises(ValueError):
        cache.open_file(1, "capture.cs8")
    restarted = event_iq.IQArchive(cache.root)
    assert not restarted.saved and not list(cache.root.iterdir())


def test_model_choice_and_new_attachment(app, stored):
    imports = app.store.iq.imports
    imports.mkdir()
    (imports / "file.cs8").write_bytes(tone(32768))
    write_json(imports / "file.cs8.json", dict(sample_rate_hz=8000000, center_hz=439000000))
    req = dict(question="Porovnej /iq/1/sweep.cs8 s druhým souborem.", raw_paths=["/imports/file.cs8"])
    key = perform("/api/analyze", req, app.store, app, T + 70)["id"]
    job = send(app, T + 71)
    assert len(job["input"]["raw_sources"]) == 2 and "raw_result" not in job["input"]
    plan = dict(DEFAULT_PLAN, fft=1024, segments=4, center_hz=440000000, span_hz=500000)
    write_json(
        app.outbox / (job["token"] + ".json"),
        dict(token=job["token"], raw_plan=plan, backend="codex", elapsed=1),
    )
    app.advance(T + 72)
    final = send(app, T + 73)
    result = final["input"]["raw_result"]
    assert result["plan"] == plan
    assert result["files"][0]["peaks_hz_dbfs"][0][0] == 440000000
    assert len(result["files"][0]["trend"]) == 4
    assert result["files"][1]["sweeps"] == 3
    answer(app, final, T + 74)
    body = dict(id=key, previous_id=key, question="Znovu", raw_paths="/iq/1/sweep.cs8")
    follow = perform("/api/chat", body, app.store, app, T + 75)
    assert follow == perform("/api/chat", body, app.store, app, T + 76)
    with pytest.raises(ValueError):
        perform("/api/chat", dict(body, raw_paths="/imports/file.cs8"), app.store, app, T + 76)
    next_job = send(app, T + 77)["input"]
    assert "raw_result" not in next_job and len(next_job["raw_sources"]) == 1
    stored[0] += 48 * 3600
    assert raw_analysis.calculate(app.store.iq, next_job["raw_sources"], plan)["files"][0]["error"]


def test_import_bounds_and_paths(app, stored, tmp_path):
    archive = app.store.iq
    for v in (
        "/etc/passwd",
        "/iq/1/../meta.json",
        "/iq/1/meta.json",
        "/imports/a/b.cs8",
        "/imports/../a.iq",
        "/iq/0/sweep.cs8",
        "/imports/%2f.raw",
        "/imports/a.cs8\x00",
    ):
        with pytest.raises(ValueError):
            raw_analysis.paths("test", [v])
    assert raw_analysis.paths("Rozbor /iq/1/sweep.cs8.", ["/iq/1/sweep.cs8"]) == ["/iq/1/sweep.cs8"]
    with pytest.raises(ValueError):
        validate_plan(dict(DEFAULT_PLAN, fft=1000000000))
    with pytest.raises(ValueError):
        validate_plan(dict(DEFAULT_PLAN, path="/imports/a.cs8"))
    archive.imports.mkdir()
    file = archive.imports / "alias.cs8"
    source = tmp_path / "external"
    source.write_bytes(tone(512))
    file.symlink_to(source)
    with pytest.raises(ValueError):
        raw_analysis.source(archive, "/imports/alias.cs8")
    file.unlink()
    file.write_bytes(tone(512))
    with pytest.raises(ValueError):
        raw_analysis.source(archive, "/imports/alias.cs8")
    write_json(archive.imports / "alias.cs8.json", {"sample_rate_hz": 1, "center_hz": -1})
    with pytest.raises(ValueError):
        raw_analysis.source(archive, "/imports/alias.cs8")
    with pytest.raises(ValueError):
        archive.open_file(1, "../2/sweep.cs8")
    with pytest.raises(ValueError):
        archive.record(1, 439000000, T, T + 1, b"short")
    assert archive.info(1)["files"] == ["/iq/1/sweep.cs8"]


def test_disk_failure_does_not_block_detection(app, monkeypatch):
    monkeypatch.setattr(event_iq, "MIN_FREE", 1 << 60)
    assert record(app)["iq"] is None
    assert send(app, T + 67)["input"]["kind"] == "event"


def test_extended_band_with_old_minutes(app):
    axis = radio.BANDS["ism433"].axis()
    for when, grid in ((T, axis[axis < 440e6]), (T + 60, axis)):
        level = np.full((32, len(grid)), -85, dtype=np.float32)
        level[:, -1] = -40
        radio.emit("ism433", grid, level, when, when + 1, 32)
        detector.drain(when + 61)
        app.store.ingest(app.on_report)
    app.manual("ism433", T, T + 120, T + 121, "Rozbor 439,704–440,500 MHz")
    data = send(app, T + 122)["input"]["frequency_data"][0]
    assert data["bins"] == 80 and data["current"]["windows"] == 1
    assert 440.49 < data["current"]["peak_mhz"] < 440.5
