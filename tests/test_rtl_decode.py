"""Offline-only checks for rtl_433 and the event/attachment paths."""

import shutil
import subprocess
from types import SimpleNamespace

import event_iq
import numpy as np
import pytest
import raw_analysis
import rtl_decode
from ai_contract import DEFAULT_PLAN
from common import write_json
from simulation import T, ready, send
from test_event_iq import record
from test_raw import tone


def nexus_samples():
    # Synthetic Nexus-TH pulse gaps, 8 MS/s, carrier 1 MHz below capture center.
    bits = f"{0x4280CBF37:036b}"
    pulse = np.frombuffer(tone(8000), "i1").reshape(-1, 2).copy()
    pulse[:, 1] *= -1
    gap = bytes(16000)
    frame = b"".join(pulse.tobytes() + gap * (1 + int(bit)) for bit in bits) + pulse.tobytes() + gap * 4
    return np.frombuffer(gap * 40 + frame * 6 + gap * 50, "i1").reshape(-1, 2)


@pytest.mark.skipif(not shutil.which("rtl_433"), reason="requires rtl_433")
def test_real_shifted_protocol():
    result = rtl_decode.verify(nexus_samples(), 8000000, 434920000, 433920000)
    assert result["models"].get("Nexus-TH", 0) >= 1
    assert result["status"] == "decoded" and result["sample_rate_hz"] == 250000
    assert "temperature" not in str(result) and "humidity" not in str(result)


def test_event_waits_for_local_verification_and_reuses_result(app, monkeypatch):
    monkeypatch.setattr(event_iq, "time", SimpleNamespace(time=lambda: T + 65))
    app.receiver.request_burst = lambda key, freq: True
    item = record(app)
    archive = app.store.iq
    assert archive.to_verify.empty()
    ready(app, T + 65)
    app.advance(T + 65)
    assert not list(app.inbox.glob("*.json"))
    center = round(item["iq"]["frequency_mhz"] * 1e6) + 1000000
    monkeypatch.setattr(event_iq, "IQ_BYTES", 32768)
    archive.record(1, center, T + 65, T + 67, tone(32768))

    def run(cmd, **kwargs):
        assert cmd[-2:] == ["-r", "cu8:-"]
        assert cmd[cmd.index("-f") + 1] == str(center - 1000000)
        assert kwargs["timeout"] == 5
        return SimpleNamespace(stdout=b'{"model":"Sensor","id":123}\ninvalid\n{"model":"Sensor"}')

    monkeypatch.setattr(subprocess, "run", run)
    archive.verify_capture(archive.to_verify.get_nowait())
    result = send(app, T + 68)["input"]["events"][0]["rtl_433"]
    assert result["models"] == {"Sensor": 2} and "id" not in result
    assert app.snapshot(T, T + 60)["events"][0]["rtl_433"] == result
    restored = event_iq.IQArchive(archive.root)
    assert restored.to_verify.empty()
    data = raw_analysis.source(restored, "/iq/1/capture.cs8")
    assert raw_analysis.compute(restored, data, DEFAULT_PLAN)["rtl_433"] == result
    assert restored.analyze(1)["rtl_433"] == result


@pytest.mark.parametrize("kind", ["noise", "missing", "rise", "activity"])
def test_only_positive_events(app, kind):
    archive = app.store.iq
    archive.saved[1] = dict(kind=kind, frequency_mhz=433.92, capture={})
    archive.queue_verification(1)
    assert archive.to_verify.empty() == (kind in ("noise", "missing"))


def test_import_contrast_and_decoder_timeout(app, monkeypatch):
    archive = app.store.iq
    archive.imports.mkdir()
    path = archive.imports / "signal.cs8"
    write_json(path.with_suffix(".cs8.json"), dict(sample_rate_hz=8000000, center_hz=433000000))

    def compute(raw):
        path.write_bytes(raw)
        data = raw_analysis.source(archive, "/imports/signal.cs8")
        return raw_analysis.compute(archive, data, DEFAULT_PLAN)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("rtl_433", 5)

    monkeypatch.setattr(subprocess, "run", timeout)
    noise = np.random.default_rng(42).integers(-10, 11, 65536, dtype="i1")
    assert "rtl_433" not in compute(noise.tobytes())
    result = compute(tone(65536))
    assert result["peaks_hz_dbfs"][0][0] == result["rtl_433"]["center_hz"] == 434000000
    assert result["rtl_433"]["status"] == "timeout"
