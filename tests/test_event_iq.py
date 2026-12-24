"""Known IQ bursts exercise the live USB format without opening the real receiver."""

import json
import math
from types import SimpleNamespace

import conversation
import event_iq
import numpy as np
import pytest
import radio
import scheduler
from simulation import T, answer, event, sample, send
from webapp import page, perform


def burst(key="ism868", edge=1, bin_index=42, amplitude=64):
    band = radio.BANDS[key]
    n = 4 * band.bins_in_block
    starts = [
        (band.low + step + phase) * radio.MHZ
        for step in range(0, math.ceil(band.high - band.low), 20)
        for phase in (0, 5)
    ]
    blocks = np.zeros(len(starts) * 3, dtype=[("magic", "<u2"), ("start", "<u8"), ("iq", "i1", (n, 2))])
    blocks["magic"] = 0x7F7F
    blocks["start"] = starts * 3
    k = (5 * n // 8 if edge % 4 < 2 else n // 8) + 1 + bin_index
    phase = np.arange(n) * 2 * np.pi * k / n
    row = edge // 4 * 2 + edge % 2
    blocks["iq"][row :: len(starts), :, 0] = np.rint(amplitude * np.cos(phase))
    blocks["iq"][row :: len(starts), :, 1] = np.rint(amplitude * np.sin(phase))
    captured = {}
    axis, values = radio.decode_samples(blocks.tobytes(), [band], captured)[key]
    i = edge * band.bins_in_block + bin_index
    assert np.argmax(values[0]) == i
    return captured[key], round(float(axis[i] / radio.MHZ), 6), float(values[0, i])


@pytest.fixture
def clock(monkeypatch):
    state = [T + 65]
    monkeypatch.setattr(event_iq, "time", SimpleNamespace(time=lambda: state[0]))
    return state


@pytest.mark.parametrize(
    "key,edge", [("ism868", 0), ("ism868", 1), ("vhf", 2), ("vhf", 3), ("ism433", 2)]
)
def test_exact_interleaved_block_and_window(key, edge, clock, tmp_path):
    cache = event_iq.IQArchive(tmp_path)
    parts, f, power = burst(key, edge)
    other, _, _ = burst(key, edge, amplitude=12)
    cache.remember(key, T - 5, T - 4, other)
    cache.remember(key, T + 1, T + 2, parts)
    cache.remember(key, T + 62, T + 63, other)
    report = dict(start=T, end=T + 60, band=key, sweeps=3)
    cache.save(1, report, dict(kind="rise", frequency_mhz=f), T + 65)
    parts[0].fill(0)
    cache.expire(T + 600)
    assert not cache.pending
    data = cache.analyze(1)
    assert data["peak_db"] == pytest.approx(power, abs=0.01)
    assert data["peak_db"] == pytest.approx(-12.04, abs=0.08)
    assert data["measured_mhz"] == f
    assert data["sweeps"] == data["sweeps_12db_above_local_median"] == 3
    assert data["block_us"] == pytest.approx(parts[0].shape[-2] / 20)
    clock[0] = cache.info(1)["expires"]
    assert clock[0] <= T + 48 * 3600
    assert cache.info(1) is None and not cache.options(T, T + 60, [key])
    with pytest.raises(ValueError):
        cache.analyze(1)
    cache.expire(clock[0])
    assert not cache.saved and cache.used == 0


def record(app):
    sample(app)
    parts, f, _ = burst()
    app.store.iq.remember("ism868", T + 1, T + 2, parts)
    report = event(T, f)
    report["sweeps"] = 3
    app.on_report(report, T + 62)
    return page(app.store, "events")[0]


def test_capture_even_with_ai_limit_and_chat_only_on_request(app, clock, monkeypatch):
    monkeypatch.setattr(scheduler, "EXTRA", 0)
    item = record(app)
    assert app.store.iq.status()["events"] == 1
    assert item["iq"]["sweeps"] == 3 and item["id"] == item["iq"]["id"]
    assert not app.store.rows("SELECT * FROM jobs")
    body = {
        "band": "ism868",
        "start": T,
        "end": T + 60,
        "question": "Rozbor IQ",
        "iq_event_id": item["id"],
    }
    root = perform("/api/analyze", body, app.store, app, T + 70)["id"]
    job = send(app, T + 71)
    summary = job["input"]["iq_summary"]
    assert summary["event_id"] == item["id"] and summary["sweeps"] == 3
    assert len(json.dumps(summary)) < 2000
    answer(app, job, T + 72)
    assert conversation.thread(app.store, root)["iq_events"] == [item["iq"]]
    clock[0] = T + 48 * 3600
    app.store.iq.expire(clock[0])
    assert not conversation.thread(app.store, root)["iq_events"]
    with pytest.raises(ValueError, match="není dostupný"):
        app.followup(root, root, "Znovu", clock[0], item["id"])
    app.followup(root, root, "Co znamená tento výsledek?", clock[0])
    follow = send(app, clock[0] + 1)["input"]
    assert follow["iq_summary_from_history"] and follow["iq_summary"] == summary
    assert not app.store.rows("SELECT * FROM rescans")


def test_chat_scope_and_explicit_selection(app, clock):
    item = record(app)
    job = send(app, T + 65)
    assert "iq_summary" not in job["input"]
    answer(app, job, T + 66)
    root = f"event-{T}"
    with pytest.raises(ValueError, match="nepatří"):
        app.manual(None, T, T + 50, T + 70, "Rozbor", item["id"])
    with pytest.raises(ValueError):
        app.followup(root, root, "IQ", T + 70, True)
    req = {"id": root, "previous_id": root, "question": "IQ?", "iq_event_id": item["id"]}
    assert perform("/api/chat", req, app.store, app, T + 70) == perform(
        "/api/chat", req, app.store, app, T + 71
    )
    with pytest.raises(ValueError):
        app.followup(root, root, "IQ?", T + 71)
    packet = send(app, T + 71)["input"]
    assert packet["iq_summary"]["event_id"] == item["id"]
    assert "iq_summary_from_history" not in packet


def test_bounds_noise_and_unavailable_data(clock, monkeypatch, tmp_path):
    cache = event_iq.IQArchive(tmp_path)
    parts, f, power = burst()
    report = dict(start=T, end=T + 60, band="ism868", sweeps=3)
    noise = dict(kind="noise", frequency_mhz=None)
    cache.save(1, report, noise, T + 63)
    assert not cache.saved
    cache.remember("ism868", T + 1, T + 2, parts)
    cache.save(1, report, noise, T + 63)
    assert cache.analyze(1)["measured_mhz"] == f
    monkeypatch.setattr(event_iq, "ARCHIVE_LIMIT", cache.used)
    cache.save(2, report, noise, T + 63)
    assert list(cache.saved) == [2]
    monkeypatch.setattr(event_iq, "BUFFER_LIMIT", 0)
    cache.remember("ism868", T + 3, T + 4, parts)
    assert cache.buffer_bytes == 0 and not cache.pending


def test_detector_pins_only_the_triggering_minute(app, clock, monkeypatch):
    import detector

    monkeypatch.setattr(scheduler, "EXTRA", 0)
    axis = radio.BANDS["ism868"].axis()
    stamp = T
    for i in range(7):
        stamp = T + 60 * i
        level = np.full((960, len(axis)), -85, dtype=np.float32)
        if i == 6:
            parts, f, peak = burst()
            # Use the known tone for exactly one full detector window.
            iq, side = parts
            frames = np.tile(iq, (320, 1, 1, 1))
            quarters = np.tile(side, (320, 1))
            n = frames.shape[2]
            power = radio.fft_db(frames)
            level = np.maximum(
                -127,
                power[:, :, 5 * n // 8 + 1 : 5 * n // 8 + 1 + n // 4].reshape(960, -1)[:, : len(axis)],
            )
            app.store.iq.remember("ism868", stamp + 1, stamp + 2, (frames, quarters))
        radio.emit("ism868", axis, level, stamp + 1, stamp + 2, 960)
        detector.drain(stamp + 61)
        clock[0] = stamp + 62
        app.store.ingest(lambda report: app.on_report(report, clock[0]))
        if i < 6:
            assert not page(app.store, "events")
    events = page(app.store, "events")
    measured = next(e for e in events if e["details"]["frequency_mhz"] == f)
    assert measured["iq"]["start"] == stamp
    assert measured["iq"]["sweeps"] == measured["iq"]["expected_sweeps"] == 960
    detail = app.store.iq.analyze(measured["id"])
    assert detail["peak_db"] == pytest.approx(peak, abs=0.01)
    assert abs(measured["details"]["peak_db"] - detail["peak_db"]) <= 0.06
    assert not app.store.rows("SELECT * FROM jobs")
