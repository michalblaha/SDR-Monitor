import json
import queue
from types import SimpleNamespace

import archive
import detector
import numpy as np
import pytest
import radio
import scheduler
from ai_contract import validate
from ai_worker import fixture
from common import read_json, write_json
from webapp import perform

T = 1798081200
T -= T % 3600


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


def test_closed_intervals_catchup_restart_and_gaps(app):
    sample(app)
    sample(app, T + 7200)
    app.close_intervals(T + 3599)
    assert app.store.rows("SELECT * FROM jobs") == []
    app.close_intervals(T + 10805)
    scheduler.Scheduler(app.store, app.receiver).close_intervals(T + 10810)
    hours = app.store.rows("SELECT * FROM jobs ORDER BY start")
    assert [row["start"] for row in hours] == [T, T + 7200]
    assert len(app.store.rows("SELECT * FROM events WHERE key='gap'")) == 1
    assert app.store.get("next") == T + 10800
    assert json.loads(hours[0]["input"])["measurements"][0]["sweeps"] == 12


def test_no_early_snapshot_while_detector_behind(app):
    f = scheduler.DETECTION / "in" / f"{T:012d}-ism868-1.npz"
    f.parent.mkdir(parents=True)
    f.touch()
    app.close_intervals(T + 3700)
    assert app.store.get("next") == T
    f.unlink()
    sample(app)
    app.close_intervals(T + 3701)
    assert app.store.get("next") == T + 3600


def test_one_at_a_time_timeout_stale_and_retry(app):
    sample(app)
    key = app.manual(None, T, T + 60, T + 70)
    app.advance(T + 70)
    assert not list(app.inbox.glob("*"))
    job = send(app, T + 71)
    app.advance(T + 74)
    assert app.db.execute("SELECT attempt FROM jobs").fetchone()[0] == 1
    app.advance(T + 71 + scheduler.TIMEOUT + 16)
    row = app.store.rows("SELECT * FROM jobs")[0]
    assert row["state"] == "queued" and row["error"]
    second = send(app, row["due"])
    assert job["token"] != second["token"]
    answer(app, job, row["due"] + 1)
    assert app.db.execute("SELECT state FROM jobs").fetchone()[0] == "running"
    answer(app, second, row["due"] + 2)
    assert app.db.execute("SELECT state FROM jobs WHERE id=?", (key,)).fetchone()[0] == "done"


def test_invalid_answer_and_auth_outage_retain_work(app):
    sample(app)
    key = app.manual("ism868", T, T + 60, T + 70)
    job = send(app, T + 70)
    answer(app, job, T + 71, {"notify": True})
    row = app.store.rows("SELECT * FROM jobs WHERE id=?", (key,))[0]
    assert row["state"] == "queued" and row["attempt"] == 1
    app.advance(T + 500)
    assert not list(app.inbox.glob("*"))
    assert not app.store.rows("SELECT * FROM events")


def test_escalation_drift_and_no_alert_storm(app):
    sample(app)
    app.on_report(event(T, severity="notice"), T + 60)
    app.on_report(event(T + 60, 868.37, "notice"), T + 120)
    app.on_report(event(T + 120, 868.34, "high"), T + 180)
    app.on_report(event(T + 180, 868.35, "high"), T + 240)
    assert len(app.store.rows("SELECT * FROM events")) == 2
    assert len(app.store.rows("SELECT * FROM jobs")) == 2
    assert app.store.get("next") == T


def test_one_repeat_review_and_duplicate_ai_alert(app):
    sample(app)
    app.on_report(event(), T + 60)
    job = send(app, T + 63)
    answer(app, job, T + 65)
    app.handle_rescans(T + 66)
    parent, freq = app.receiver.requests.get_nowait()
    assert freq == 868.35
    app.receiver.results.put((parent, {"peak_db": -33, "frequency_mhz": freq}))
    app.handle_rescans(T + 67)
    review = send(app, T + 68)
    assert review["input"]["kind"] == "review" and "rescan" in review["input"]
    answer(app, review, T + 69, fixture(job["input"]))
    app.handle_rescans(T + 70)
    assert app.receiver.requests.empty()
    assert len(app.store.rows("SELECT * FROM rescans")) == 1
    assert len(app.store.rows("SELECT * FROM events WHERE notify=1")) == 1


def test_cap_includes_reviews_but_not_regular(app):
    sample(app)
    for i in range(10):
        app.on_report(event(T + i * 60, 864 + 0.4 * i), T + i * 60 + 60)
    assert len(app.store.rows("SELECT * FROM jobs")) == 6
    app.close_intervals(T + 3620)
    assert len(app.store.rows("SELECT * FROM jobs")) == 7


def test_rescan_is_bound_to_physical_evidence(app):
    sample(app)
    app.on_report(event(), T + 60)
    job = send(app, T + 63)
    answer(app, job, T + 67, dict(fixture(job["input"]), rescan_mhz=100))
    assert not app.store.rows("SELECT * FROM rescans")
    for result in [
        {"rescan_mhz": float("inf")},
        {"notify": "true"},
        {"cmd": "arbitrary"},
        {"severity": "normal", "notify": True},
        {"rescan_mhz": True},
    ]:
        with pytest.raises(ValueError):
            validate(dict(fixture(job["input"]), **result))


def test_query_label_and_notification_routes(app):
    sample(app)
    store = app.store
    perform("/api/labels", {"mhz": 868.123, "name": "Senzor"}, store, app, T + 70)
    assert store.rows("SELECT * FROM labels") == [{"hz": 868123000, "name": "Senzor"}]
    perform("/api/labels", {"mhz": 868.123, "name": ""}, store, app, T + 70)
    assert not store.rows("SELECT * FROM labels")
    n = store.event(T, "radio", "critical", "system", "test", notify=True)
    perform("/api/ack", {"id": n}, store, app, T + 70)
    assert store.db.execute("SELECT seen FROM events").fetchone()[0] == 1
    with pytest.raises(ValueError):
        perform("/api/analyze", {"band": "unknown"}, store, app, T + 70)
    assert perform("/api/analyze", {"band": "ism868"}, store, app, T + 70)["id"].startswith("manual-")


def test_hour_and_retention(app):
    for i in range(3):
        sample(app, T + i * 60)
    store = app.store
    store.maintain(T + 3605)
    assert len(store.rows("SELECT * FROM hours")) == 1
    paths = store.history("ism868", T + 3605, 10)
    assert len(archive.traces(paths, 863, 870)) == 3
    assert len(archive.acquisition_traces([(t, store.raw / p.name) for t, p in paths], 863, 870)) == 3
    store.maintain(T + 2 * 86400)
    assert not list(store.raw.glob("*.parquet")) and list(store.minute.glob("*.parquet"))
    store.maintain(T + 31 * 86400)
    assert not list(store.minute.glob("*.parquet")) and list(store.hour.glob("*.parquet"))
    store.maintain(T + 366 * 86400)
    assert not list(store.hour.glob("*.parquet"))


def test_corrupt_file_does_not_block_detection_or_hourly_jobs(app):
    folder = scheduler.DETECTION / "in"
    folder.mkdir(parents=True)
    (folder / "invalid.npz").write_bytes(b"broken")
    (folder / f"{T:012d}-ism868-2.npz").write_bytes(b"broken")
    report = sample(app)
    assert report["sweeps"] == 12
    assert not report["valid"] and report["planned_acquisitions"] == 30
    assert not report["candidates"]
    assert len(list((scheduler.DETECTION / "rejected").glob("*.bad"))) == 2
    assert len(app.store.rows("SELECT * FROM events WHERE notify=1 AND key='corrupt'")) == 1
    app.close_intervals(T + 3605)
    assert app.store.get("next") == T + 3600


def test_detail_trace_includes_live_bursts_without_duplicates(app):
    import threading

    from webapp import plot

    receiver = radio.Receiver(threading.Event())
    axis = radio.BANDS["ism868"].axis()
    power = np.full((32, len(axis)), -74, dtype=np.float32)
    sample(app, T - 60)
    for i in range(30):
        receiver.frame("ism868", axis, power, T + i * 2, T + i * 2 + 1, 32)
    detector.drain(T + 61)
    app.store.ingest(app.on_report)
    report = app.store.reports(T, T + 60)[0]
    assert report["valid"] and report["coverage"] == 1
    for i in range(10):
        receiver.frame("ism868", axis, power, T + 60 + i * 2, T + 61 + i * 2, 32)
    result = plot(app.store, receiver, {"band": "ism868", "history": "detail"})
    times = [x[0] for x in result["history"]]
    assert times == sorted(set(times), reverse=True)
    assert times[0] == T + 79 and times[-1] == T - 58
    assert len(times) == 41 and result["live"]["time"] == T + 79


def test_only_unexpired_rescan_is_dispatched(app):
    sample(app)
    app.on_report(event(), T + 60)
    job = send(app, T + 63)
    answer(app, job, T + 65)
    app.handle_rescans(T + 3661)
    assert app.receiver.requests.empty()
    assert app.store.rows("SELECT state FROM rescans") == [{"state": "expired"}]


def test_atomic_job_publication_and_restart(app, monkeypatch):
    import sqlite3

    sample(app)
    app.manual(None, T, T + 60, T + 70)
    ready(app, T + 70)
    write = scheduler.write_json

    def verify(path, body):
        con = sqlite3.connect(app.store.path / "monitor.db")
        try:
            assert con.execute("SELECT state,token FROM jobs").fetchone() == ("running", body["token"])
        finally:
            con.close()
        write(path, body)

    monkeypatch.setattr(scheduler, "write_json", verify)
    app.advance(T + 70)
    pending = list(app.inbox.glob("*.json"))
    assert len(pending) == 1
    job = read_json(pending[0])
    resumed = scheduler.Scheduler(app.store, app.receiver)
    resumed.advance(T + 71)
    assert list(app.inbox.glob("*.json")) == pending
    answer(resumed, job, T + 72)
    assert resumed.store.rows("SELECT state,attempt FROM jobs") == [{"state": "done", "attempt": 1}]


def test_local_alerts_and_recovery_with_network_errors(app, monkeypatch):
    import scanner

    monkeypatch.setattr(scanner, "DATA", app.store.path)
    monkeypatch.setattr(scanner, "ANALYSIS", scheduler.ANALYSIS)
    monkeypatch.setattr(scanner, "DETECTION", scheduler.DETECTION)
    sample(app)
    app.manual(None, T, T + 60, T + 70)
    for now in (T + 70, T + 90):
        job = send(app, now)
        name = app.outbox / (job["token"] + ".json")
        write_json(name, {"token": job["token"], "error": "Network unavailable"})
        app.advance(now + 1)
    assert app.store.queue_status()["failed_attempts"] == 2
    assert app.store.queue_status()["retrying"] == 1

    def pulse(now):
        ready(app, now)
        write_json(scheduler.DETECTION / "health.json", dict(status="ok", time=now))
        app.receiver.state = lambda: {
            "last": now,
            "started": T,
            "last_by_band": dict.fromkeys(radio.BANDS, now),
        }
        scanner.check_dependencies(app.store, app.receiver, now)

    pulse(T + 95)
    pulse(T + 110)
    assert len(app.store.rows("SELECT * FROM events WHERE notify=1 AND key='fault-retry'")) == 1
    job = send(app, T + 122)
    answer(app, job, T + 123)
    pulse(T + 125)
    assert app.store.queue_status()["pending"] == 0 and not app.store.get("fault-retry")
    assert len(app.store.rows("SELECT * FROM events WHERE key='fault-retry'")) == 2


def test_strongest_signals_scoped_to_band_and_local_time(app):
    sample(app)
    app.store.event(
        T + 1, "known", "critical", "signal", "n", {"band": "ism868", "time": T + 1, "delta_db": 35}
    )
    for i in range(110):
        app.store.event(
            T + 10, "other", "high", "signal", "n", {"band": "vhf", "time": T + 10, "delta_db": 25}
        )
    selection = app.snapshot(T, T + 60, "ism868")
    assert len(selection["events"]) == selection["event_count"] == 1
    assert selection["events"][0]["time_local"].endswith("+01:00")
    all_signals = app.snapshot(T, T + 60)
    assert all_signals["event_count"] == 111
    assert len(all_signals["events"]) == 24 and all_signals["events"][0]["band"] == "ism868"


def test_repeated_local_hour_preserves_both_utc_intervals(app):
    from datetime import datetime

    autumn = int(datetime(2026, 10, 25, 2, 0, tzinfo=scheduler.LOCAL, fold=0).timestamp())
    app.store.set("next", autumn)
    for stamp in (autumn, autumn + 3600):
        sample(app, stamp)
    app.close_intervals(autumn + 7205)
    jobs = app.store.rows("SELECT * FROM jobs ORDER BY start")
    assert len(jobs) == 2
    assert jobs[1]["start"] - jobs[0]["start"] == 3600
    assert [json.loads(j["input"])["from_local"] for j in jobs] == [
        "2026-10-25T02:00:00+02:00",
        "2026-10-25T02:00:00+01:00",
    ]


def test_reject_bad_elapsed_and_offline_health_data(app):
    sample(app)
    app.manual("ism868", T, T + 60, T + 70)
    job = send(app, T + 70)
    answer_file = app.outbox / (job["token"] + ".json")
    write_json(
        answer_file,
        {"token": job["token"], "backend": "codex", "elapsed": "inf", "result": fixture(job["input"])},
    )
    app.advance(T + 71)
    assert app.store.queue_status()["retrying"] == 1
    (scheduler.ANALYSIS / "health.json").write_text("broken")
    assert scheduler.health(scheduler.ANALYSIS, T + 80)["status"] == "offline"


def test_alert_history_not_hidden_by_unrelated_events(app):
    from webapp import page

    for i in range(120):
        app.store.event(T + i, "key" + str(i), "high", "system", "Test", notify=i < 3)
    latest = page(app.store, "events")
    assert len(latest) == 100 and latest[-1]["id"] == 21
    older = page(app.store, "events", latest[-1]["id"])
    assert len(older) == 20 and older[0]["id"] == 20
    assert [a["id"] for a in page(app.store, "alerts")] == [3, 2, 1]
    perform("/api/ack", {"id": 2}, app.store, app, T + 150)
    assert [a["id"] for a in page(app.store, "alerts")] == [3]


def test_local_alerts_without_ai_and_clear_units(app):
    sample(app)
    alert = event()
    alert["candidates"][0].update(kind="noise", severity="critical", frequency_mhz=None, delta_db=9.0)
    app.on_report(alert, T + 60)
    app.on_report(dict(alert, start=T + 60, end=T + 120), T + 120)
    activity = event(T + 120)
    activity["candidates"][0].update(kind="activity", activity=0.6, normal_activity=0.05, delta_db=-0.2)
    app.on_report(activity, T + 180)
    app.advance(T + 181)
    messages = app.store.rows("SELECT message,notify FROM events ORDER BY id")
    assert len(messages) == 2 and messages[0]["notify"]
    assert "863–870 MHz" in messages[0]["message"]
    assert "5 % → 60 %" in messages[1]["message"]
    assert not list(app.inbox.glob("*.json")) and app.store.queue_status()["pending"] == 2


def test_network_binding_host_checks_and_same_origin(app, monkeypatch):
    import http.client
    import threading

    from webapp import allowed_host, serve

    monkeypatch.setenv("SDR_DASHBOARD_HOST", "TestMac.local")
    for value in (
        "localhost:8680",
        "0.0.0.0:8680",
        "127.0.0.1",
        "192.0.2.10:8680",
        "testmac.local:8680",
        "TestMac:8680",
    ):
        assert allowed_host(value)
    for value in (
        "",
        "example.com",
        "localhost:0",
        "localhost:999999",
        "127.0.0.1:abc",
        "127.0.0.1:8680:8680",
        "127.0.0.1.evil.example",
        "testmac.local.invalid",
    ):
        assert not allowed_host(value)
    server = serve("127.0.0.1:0", app.store, app, app.receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(method, path, host, origin=None):
        client = http.client.HTTPConnection(*server.server_address, timeout=4)
        headers = {"Host": host}
        if origin:
            headers.update({"Origin": origin, "Content-Type": "application/json", "X-SDR": "dashboard"})
        body = json.dumps({"mhz": 868.1, "name": "Značka"}) if method == "POST" else None
        try:
            client.request(method, path, body, headers)
            response = client.getresponse()
            result = response.read()
            assert response.headers["Content-Security-Policy"].startswith("default-src 'self'")
            return response.status, result
        finally:
            client.close()

    try:
        lan = "192.0.2.10:8680"
        assert request("HEAD", "/", lan) == (200, b"")
        assert request("GET", "/", "untrusted.example")[0] == 403
        assert request("POST", "/api/labels", lan, "http://other.example")[0] == 403
        assert not app.store.rows("SELECT * FROM labels")
        assert request("POST", "/api/labels", lan, "http://" + lan)[0] == 200
        assert app.store.rows("SELECT name FROM labels")[0]["name"] == "Značka"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
