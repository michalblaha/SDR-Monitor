"""Questions use the same persistent single-consumer queue as routine analyses."""

import json
import threading

import archive
import conversation
import detector
import numpy as np
import pytest
import radio
import scheduler
import spectrum_query
from ai_worker import fixture
from common import write_json
from simulation import T, answer, event, sample, send
from webapp import page, perform


def ask(app, text="Co se změnilo na 868,3 MHz?", now=T + 70):
    return perform(
        "/api/analyze",
        {"band": "ism868", "question": text, "start": T, "end": T + 60},
        app.store,
        app,
        now,
    )["id"]


def follow(app, root, previous, question="A kdy?", now=T + 80):
    return perform(
        "/api/chat", {"id": root, "previous_id": previous, "question": question}, app.store, app, now
    )["id"]


def test_manual_and_chat_are_grounded_immutable_and_separate(app):
    sample(app)
    root = ask(app)
    initial = send(app, T + 71)
    data = initial["input"]
    assert data["kind"] == "question" and "868,3 MHz" in data["question"]
    assert data["frequency_data"][0]["current"]["peak_db"] == -85
    with pytest.raises(ValueError, match="počkejte"):
        follow(app, root, root)
    # Even a model response requesting an alarm must not affect operations.
    result = dict(
        fixture(data), summary="Soukromý příklad", severity="critical", notify=True, rescan_mhz=868.3
    )
    answer(app, initial, T + 74, result)
    original = conversation.thread(app.store, root)["original"]
    assert not original["result"]["notify"] and original["result"]["rescan_mhz"] is None
    sample(app, T + 60)
    reply = follow(app, root, root)
    assert follow(app, root, root) == reply
    with pytest.raises(ValueError, match="změnil"):
        follow(app, root, root, "Jiný dotaz")
    with pytest.raises(ValueError, match="počkejte"):
        follow(app, root, reply)
    with pytest.raises(ValueError, match="nalezena"):
        follow(app, reply, reply)
    job = send(app, T + 81)
    turn = job["input"]
    assert turn["kind"] == "chat" and turn["question"] == "A kdy?"
    for key in ("frequency_data", "measurements", "from_local", "to_utc_exclusive"):
        assert turn[key] == data[key]
    assert turn["conversation"]["original_result"] == original["result"]
    assert turn["conversation"]["original_question"] == data["question"]
    assert turn["conversation"]["recent"] == []
    answer(app, job, T + 84, result)
    nxt = follow(app, root, reply, "Porovnej s 868.5 MHz.", T + 85)
    job = send(app, T + 86)
    assert job["input"]["frequency_data"][0]["from_mhz"] == 868.5
    assert job["input"]["conversation"]["recent"] == [
        {"question": "A kdy?", "answer": original["result"]}
    ]
    answer(app, job, T + 87)
    assert app.snapshot(T + 120, T + 180)["prior_findings"] == []
    assert not app.store.rows("SELECT * FROM events") and not app.store.rows("SELECT * FROM rescans")
    timeline = page(app.store, "jobs")
    assert len(timeline) == 1 and timeline[0]["replies"] == 2
    assert page(app.store, "threads")[0]["id"] == root
    history = conversation.thread(app.store, root)
    assert [r["id"] for r in history["replies"]] == [reply, nxt]
    assert all("token" not in msg and "input" not in msg for msg in history["replies"])
    assert (
        "Soukromý příklad" not in app.store.rows("SELECT input FROM jobs WHERE id=?", (nxt,))[0]["input"]
    )
    with pytest.raises(ValueError, match="tři"):
        follow(app, root, nxt, now=T + 90)


def test_frequency_selection_formats():
    assert spectrum_query.targets("433,92 a 868,3 MHz v 13:15") == [
        (433920000, 433920000),
        (868300000, 868300000),
    ]
    assert spectrum_query.targets("Ve 12:30 a 2 412 MHz") == [(2412000000, 2412000000)]
    assert spectrum_query.targets("1 000 MHz") == [(1000000000, 1000000000)]
    band = radio.BANDS["ism868"]
    a = band.axis()
    assert len(a[spectrum_query.selection(a, a[1] - a[0], 863e6, 870e6)]) == len(a)
    assert spectrum_query.targets("868,3 MHz, 868.3MHz, 433920 kHz a 2,415 GHz") == [
        (868300000, 868300000),
        (433920000, 433920000),
        (2415000000, 2415000000),
    ]
    assert spectrum_query.targets("Od 868,1 do 868,2 MHz a 433.925–433.990 MHz") == [
        (868100000, 868200000),
        (433925000, 433990000),
    ]
    assert spectrum_query.targets("od 14:15 do 15:10 o 3 dB") == []
    assert spectrum_query.targets("od 2.44 GHz do 2\u00a0450 MHz") == [(2440000000, 2450000000)]
    with pytest.raises(ValueError, match="nejvýše tři"):
        spectrum_query.targets("100MHz, 101MHz, 102MHz, 103MHz")


def test_frequency_stats_come_from_nearest_bin_with_real_weights(app):
    axis = radio.BANDS["ism868"].axis()
    target = int(abs(axis - 868.3e6).argmin())
    for offset, level, count in [(-120, -78, 9), (0, -42, 10), (60, -85, 30)]:
        stamp = T + offset
        p = np.full((count, len(axis)), -85, dtype=np.float32)
        p[:, target] = level
        p[:, target + 4] = -23
        radio.emit("ism868", axis, p, stamp, stamp + 1, count)
        detector.drain(stamp + 61)
        app.store.ingest(app.on_report)
    root = app.manual(None, T, T + 120, T + 121, "Porovnej 868,3 MHz a 868,2–868,4 MHz s 500 MHz.")
    point, span, missing = conversation.thread(app.store, root)["original"]["frequency_data"]
    assert point["bins"] == 1 and point["resolution_hz"] == pytest.approx(9980.04)
    assert point["current"]["peak_mhz"] == round(axis[target] / 1e6, 6)
    assert point["current"]["occupied"] == 0.25
    assert point["current"]["windows"] == 2 and point["current"]["sweeps"] == 40
    assert point["current"]["peak_db"] == -42 and point["previous"]["peak_db"] == -78
    assert point["current"]["peak_window_local"].endswith("+01:00")
    assert len(point["current"]["trend"]) == 2 and span["bins"] > 1
    assert span["current"]["peak_db"] == -23
    assert missing["current"] is missing["previous"] is None


@pytest.mark.parametrize("text", [None, True, 2, [], {}, "a\x00b", "\ud800", "č" * 1201])
def test_bad_questions_never_reach_the_worker(app, text):
    with pytest.raises(ValueError):
        ask(app, text)
    assert app.store.queue_status()["pending"] == 0


def test_no_question_still_produces_manual_and_followups_survive_restart(app):
    sample(app)
    root = ask(app, " \n")
    job = send(app, T + 70)
    assert job["input"]["kind"] == "manual" and "question" not in job["input"]
    answer(app, job, T + 71)
    assert page(app.store, "threads") == []
    with pytest.raises(ValueError, match="Napište"):
        follow(app, root, root, "    ")
    with pytest.raises(ValueError, match="nalezena"):
        follow(app, "not-a-job", "not-a-job")
    follow(app, root, root, "Jaký byl šum?")
    job = send(app, T + 81)
    write_json(
        app.outbox / (job["token"] + ".json"), {"token": job["token"], "error": "Network unavailable"}
    )
    app.advance(T + 82)
    app.db.commit()
    reopened = archive.Store(app.store.path)
    try:
        ctrl = scheduler.Scheduler(reopened, app.receiver)
        assert conversation.thread(reopened, root)["replies"][0]["error"]
        retry = send(ctrl, T + 100)
        assert retry["input"] == job["input"] and retry["token"] != job["token"]
        answer(ctrl, retry, T + 101)
        assert conversation.thread(reopened, root)["replies"][0]["state"] == "done"
        assert len(page(reopened, "jobs")) == len(page(reopened, "threads")) == 1
    finally:
        reopened.db.close()


def test_automatic_reports_can_be_discussed_without_mixing_conversations(app):
    sample(app)
    app.on_report(event(), T + 60)
    job = send(app, T + 65)
    answer(app, job, T + 66, dict(fixture(job["input"]), notify=False, rescan_mhz=None))
    first = f"event-{T}"
    follow(app, first, first, "Pouze první vlákno")
    app.close_intervals(T + 3603)
    # The scanner still prioritizes its hourly and anomaly reports over arbitrary user prompts.
    job = send(app, T + 3604)
    assert job["input"]["kind"] == "hourly" and "question" not in job["input"]
    answer(app, job, T + 3605)
    job = send(app, T + 3606)
    assert job["input"]["conversation"]["original_kind"] == "event"
    answer(app, job, T + 3607)
    second = f"hour-{T}"
    follow(app, second, second, "Pouze druhé vlákno", T + 3610)
    job = send(app, T + 3611)
    assert job["input"]["conversation"]["original_kind"] == "hourly"
    assert "první vlákno" not in json.dumps(job, ensure_ascii=False)
    assert [x["id"] for x in page(app.store, "threads")] == [second, first]


def test_bounded_context_and_paginated_threads(app):
    sample(app)
    root = ask(app)
    answer(app, send(app, T + 71), T + 72)
    latest = root
    count = conversation.PAGE_TURNS + 2
    for i in range(count):
        now = T + 130 + i * 61
        latest = follow(app, root, latest, "Další dotaz " + str(i), now)
        job = send(app, now + 1)
        answer(app, job, now + 2)
    context = job["input"]["conversation"]
    assert context["earlier_replies_omitted"]
    assert len(context["recent"]) == conversation.CONTEXT_TURNS
    assert context["recent"][-1]["question"] == "Další dotaz " + str(count - 2)
    recent = conversation.thread(app.store, root)
    assert recent["has_older"] and recent["replies"][-1]["id"] == latest
    older = conversation.thread(app.store, root, recent["replies"][0]["seq"])
    assert not older["has_older"] and len(older["replies"]) == 2
    assert len(page(app.store, "jobs")) == 1


def test_expired_evidence_and_unblocked_receiver(app, monkeypatch):
    sample(app)
    root = ask(app, "Která změna je nejvyšší?")
    answer(app, send(app, T + 71), T + 72)
    for path in app.store.minute.glob("*.parquet"):
        path.unlink()
    real = spectrum_query.evidence
    available = threading.Event()

    def probe(*args):
        def read():
            with app.store.lock:
                available.set()

        worker = threading.Thread(target=read)
        worker.start()
        assert available.wait(1)
        worker.join(timeout=1)
        return real(*args)

    monkeypatch.setattr(spectrum_query, "evidence", probe)
    follow(app, root, root, "A co 868,3 MHz?")
    data = send(app, T + 81)["input"]
    assert data["frequency_data"][0]["current"] is None
    assert data["measurements"][0]["sweeps"] == 12


def test_repeated_frequency_keeps_original_numbers_after_pruning(app):
    sample(app)
    root = ask(app)
    job = send(app, T + 71)
    answer(app, job, T + 72)
    app.db.execute("DELETE FROM measurements")
    follow(app, root, root, "Srovnej 868,30 MHz a 869 MHz")
    reply = send(app, T + 81)["input"]
    point, expired = reply["frequency_data"]
    assert point == job["input"]["frequency_data"][0]
    assert expired["current"] is None
    assert page(app.store, "threads")[0]["question"] == reply["question"]
    assert page(app.store, "jobs")[0]["question"] == job["input"]["question"]
