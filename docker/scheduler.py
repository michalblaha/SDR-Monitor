"""The scanner owns the only scheduler. The AI service only consumes its jobs."""

import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import conversation
import raw_analysis
import spectrum_query
from ai_contract import validate, validate_plan
from archive import aggregate
from common import (
    ANALYSIS,
    DETECTION,
    INTERVAL,
    LEVELS,
    SOURCE,
    TIMEOUT,
    WINDOW,
    ZONE,
    encode,
    read_json,
    write_json,
)
from radio import BANDS

EXTRA = int(os.getenv("SDR_EXTRA_ANALYSES_PER_HOUR", "6"))
NAMES = {
    "noise": "Zvýšený šum",
    "rise": "Zesílení signálu",
    "activity": "Nárůst aktivity",
    "missing": "Vymizení signálu",
}
LOCAL = ZoneInfo(ZONE)


def health(folder, now):
    try:
        status = read_json(folder / "health.json", {})
        stamp = status.get("time") if isinstance(status, dict) else None
    except ValueError:
        stamp = None
    if type(stamp) is not int or not -5 <= now - stamp <= 30:
        return {"status": "offline", "time": stamp}
    return status


class Scheduler:
    def __init__(self, store, receiver):
        self.store = store
        self.db = store.db
        self.receiver = receiver
        self.preparing = threading.Lock()
        with self.db:
            if self.store.get("started") is None:
                first = self.db.execute("SELECT min(start) FROM measurements").fetchone()[0]
                self.store.set("started", first or int(time.time()))
        self.inbox = ANALYSIS / "in"
        self.outbox = ANALYSIS / "out"
        for folder in (self.inbox, self.outbox):
            folder.mkdir(parents=True, exist_ok=True)
        with self.db:
            # At most one physical repeat, even if the scanner died during it.
            self.db.execute("UPDATE rescans SET state='interrupted' WHERE state='running'")

    def snapshot(self, start, end, band=None, events=None):
        def overview(a, b):
            reports = self.store.reports(a, b, band)
            groups = [
                aggregate([r for r in reports if r["profile"] == key])
                for key in sorted({r["profile"] for r in reports})
            ]
            for group in groups:
                group["peak_window_local"] = datetime.fromtimestamp(
                    group["peak_window_utc"], LOCAL
                ).isoformat()
            return groups

        current = overview(start, end)
        duration = end - start
        expected = {}
        if SOURCE == "usb":
            # Include even totally absent bands. A partial first hour is normal.
            span = max(0, end - max(self.store.get("started"), start))
            expected = {k: round(span / b.period, 1) for k, b in BANDS.items() if not band or k == band}
        previous = overview(start - duration, start)
        day = datetime.fromtimestamp(start, LOCAL)
        same_time = {}
        for offset in (1, 2, 7):
            a = int((day - timedelta(days=offset)).timestamp())
            if values := overview(a, a + duration):
                same_time[str(offset)] = values
        if events is None:
            clause = "type='signal' AND time>=? AND time<?"
            args = [start, end]
            if band:
                clause += " AND json_extract(details,'$.band')=?"
                args.append(band)
            count = self.db.execute("SELECT COUNT(*) FROM events WHERE " + clause, args).fetchone()[0]
            rows = self.db.execute(
                "SELECT id,details FROM events WHERE "
                + clause
                + """
                ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 ELSE 2 END,
                         time DESC, ABS(json_extract(details,'$.delta_db')) DESC LIMIT 24""",
                args,
            )
            events = [dict(json.loads(row["details"]), event_id=row["id"]) for row in rows]
        else:
            count = len(events)
        signals = [
            dict(v, time_local=datetime.fromtimestamp(v["time"], LOCAL).isoformat())
            if "time" in v
            else v
            for v in events[:24]
        ]
        for signal in signals:
            if key := signal.get("event_id"):
                info = self.store.iq.info(key)
                if info and "rtl_433" in info:
                    signal["rtl_433"] = info["rtl_433"]
        recent = self.db.execute(
            """SELECT result FROM jobs WHERE state='done' AND end<=?
               AND kind NOT IN ('question','chat') ORDER BY end DESC LIMIT 3""",
            (start,),
        )
        # Only observations leave the scanner. No user-provided device labels or raw samples.
        return {
            "source": SOURCE,
            "monitor_started_utc": self.store.get("started"),
            "from_utc": start,
            "to_utc_exclusive": end,
            "from_local": day.isoformat(),
            "to_local_exclusive": datetime.fromtimestamp(end, LOCAL).isoformat(),
            "timezone": ZONE,
            "window_seconds": WINDOW,
            "measurements": current,
            "previous_period": previous,
            "previous_days": same_time,
            "event_count": count,
            "events": signals,
            "prior_findings": [] if band else [json.loads(r[0])["summary"][:400] for r in recent],
            "approx_planned_acquisitions_in_period": expected,
            "expected_cadence_seconds": {k: b.period for k, b in BANDS.items() if not band or k == band},
        }

    def enqueue(self, key, kind, start, end, snapshot, now, parent=None):
        snapshot["kind"] = kind
        cursor = self.db.execute(
            """INSERT OR IGNORE INTO jobs
            (id,kind,created,start,end,state,input,due,parent) VALUES(?,?,?,?,?,'queued',?,?,?)""",
            (key, kind, now, start, end, encode(snapshot), now + (2 if kind == "event" else 0), parent),
        )
        return bool(cursor.rowcount)

    def manual(self, band, start, end, now, question="", iq_event_id=None, raw_paths=""):
        if band not in [None, *BANDS, "history"] or not 0 <= start < end <= now or end - start > 86400:
            raise ValueError("Vyberte platné pásmo a období v minulosti do 24 hodin.")
        return self._interactive(
            now,
            conversation.question_text(question, required=iq_event_id is not None or bool(raw_paths)),
            raw_paths=raw_paths,
            band=band,
            start=start,
            end=end,
            iq_event_id=iq_event_id,
        )

    def followup(self, key, previous_id, question, now, iq_event_id=None, raw_paths=""):
        if not isinstance(key, str) or not isinstance(previous_id, str):
            raise ValueError("Chybí analýza nebo poslední odpověď.")
        return self._interactive(
            now,
            conversation.question_text(question, required=True),
            raw_paths=raw_paths,
            root_id=key,
            previous_id=previous_id,
            iq_event_id=iq_event_id,
        )

    def _interactive(
        self,
        now,
        question,
        *,
        band=None,
        start=None,
        end=None,
        root_id=None,
        previous_id=None,
        iq_event_id=None,
        raw_paths="",
    ):
        # Only one request may prepare archive evidence. The receiver, normal scheduler
        # and HTTP readers keep running while the requesting thread reads the files.
        if not self.preparing.acquire(blocking=False):
            raise ValueError("Načítám podklady k předchozímu dotazu. Zkuste to za chvíli.")
        try:
            if iq_event_id is not None and (type(iq_event_id) is not int or iq_event_id <= 0):
                raise ValueError("Neplatná událost IQ.")
            attachments = raw_analysis.paths(question, raw_paths)
            requested = spectrum_query.targets(question)
            kind = "question" if question else "manual"
            with self.store.lock:
                if root_id is not None:
                    root = conversation.analysis(self.db, root_id)
                    duplicate = conversation.check_previous(
                        self.db, root, previous_id, question, iq_event_id, attachments
                    )
                    if duplicate:
                        return duplicate
                    kind = "chat"
                    start, end = root["start"], root["end"]
                    base = json.loads(root["input"])
                    data = {"analysis_id": root_id, "previous_id": previous_id}
                self._check_limit(now)
                if root_id is None:
                    base = data = self.snapshot(start, end, band)
                    if not base["measurements"] and not attachments:
                        raise ValueError("Zatím chybí uzavřené měření pro dané období.")
                if iq_event_id is not None:
                    detail = self.store.iq.info(iq_event_id)
                    if not detail:
                        raise ValueError("IQ záznam už není dostupný. Vyberte jinou událost.")
                    if not (
                        start <= detail["start"]
                        and detail["end"] <= end
                        and detail["band"] in {m["band"] for m in base["measurements"]}
                    ):
                        raise ValueError("IQ záznam nepatří do této analýzy.")
                known = (
                    conversation.saved_evidence(self.db, root_id, base) if requested and root_id else {}
                )
                missing = [pair for pair in requested if pair not in known]
                groups = spectrum_query.plan(self.store, base, missing)
            if question:
                data["question"] = question
            selected = attachments.copy()
            if iq_event_id is not None:
                data["iq_summary"] = self.store.iq.analyze(iq_event_id)
                selected = list(dict.fromkeys([*detail["files"], *selected]))
            if selected:
                if len(selected) > 4:
                    raise ValueError("Vyberte celkem nejvýše čtyři soubory RAW.")
                data["raw_paths"] = attachments
                data["raw_sources"] = [raw_analysis.source(self.store.iq, path) for path in selected]
            if requested:
                known.update(zip(missing, spectrum_query.evidence(missing, groups), strict=True))
                data["frequency_data"] = [known[pair] for pair in requested]
            key = kind + "-" + uuid.uuid4().hex[:16]
            with self.store.lock, self.db:
                self.enqueue(key, kind, start, end, data, now)
            return key
        finally:
            self.preparing.release()

    def _check_limit(self, now):
        if (
            self.db.execute(
                "SELECT count(*) FROM jobs WHERE kind IN ('manual','question','chat') AND created>?",
                (now - 60,),
            ).fetchone()[0]
            >= 3
        ):
            raise ValueError("Nejvýše tři ruční požadavky za minutu.")
        if (
            self.db.execute(
                """SELECT COUNT(*) FROM jobs WHERE state IN ('queued','running')
               AND kind IN ('manual','question','chat')"""
            ).fetchone()[0]
            >= 6
        ):
            raise ValueError("Ve frontě už čeká šest ručních požadavků. Vyčkejte na dokončení.")

    def close_intervals(self, now):
        # Wait for the detector to publish all closed windows before taking a snapshot.
        start = self.store.get("next")
        if start + INTERVAL + 2 > now:
            return
        pending = [
            int(p.name.split("-")[0])
            for folder, pattern in (("in", "*.npz"), ("out", "*.json"))
            for p in (DETECTION / folder).glob(pattern)
            if p.name.split("-")[0].isdigit()
        ]
        for _ in range(24):
            end = start + INTERVAL
            if end + 2 > now or (pending and min(pending) < end):
                break
            snapshot = self.snapshot(start, end)
            if snapshot["measurements"]:
                self.enqueue(f"hour-{start}", "hourly", start, end, snapshot, now)
            else:
                self.store.event(
                    end,
                    "gap",
                    "high",
                    "system",
                    "Celý interval bez dat",
                    {"start": start, "end": end},
                    True,
                    3600,
                )
            start = end
            self.store.set("next", start)

    def room(self, now):
        used = self.db.execute(
            "SELECT count(*) FROM jobs WHERE kind IN ('event','review') AND created>?", (now - 3600,)
        ).fetchone()[0]
        return used < EXTRA

    def on_report(self, report, now=None):
        now = int(time.time()) if now is None else now
        start, end = report["start"], report["end"]
        band = report["band"]
        fresh = []
        # Stable frequency tracks absorb small shifts in the peak bin. A band
        # can contain multiple separate carriers. Keep their alert state apart.
        profile = report["profile"]
        track_key = "signals-" + profile
        grace = max(3 * WINDOW, 2 * BANDS.get(band, BANDS["vhf"]).period)
        tracks = [t for t in self.store.get(track_key, []) if start - t["time"] <= max(grace, 3600)]
        for candidate in report["candidates"]:
            c = dict(candidate, time=end - 1, band=band)
            freq, kind = c["frequency_mhz"], c["kind"]
            margin = max(0.01, report["resolution_hz"] * 2 / 1e6)
            low = c.get("low_mhz", freq or 0)
            high = c.get("high_mhz", freq or 0)
            family = "positive" if kind in {"rise", "activity"} else kind
            old = next(
                (
                    t
                    for t in reversed(tracks)
                    if t["family"] == family and t["low"] <= high + margin and t["high"] >= low - margin
                ),
                None,
            )
            if old:
                escalated = LEVELS.index(c["severity"]) > LEVELS.index(old["severity"])
                continuous = start - old["time"] <= grace
                old.update(time=start, low=low, high=high)
                if not escalated and (continuous or start - old["alert"] < 3600):
                    continue
                old.update(severity=c["severity"], alert=start)
            else:
                old = dict(
                    id=uuid.uuid4().hex[:16],
                    time=start,
                    alert=start,
                    low=low,
                    high=high,
                    family=family,
                    severity=c["severity"],
                )
                tracks.append(old)
            identity = band + "-" + old["id"]
            limits = BANDS.get(band)
            where = (
                f"{freq:.4f} MHz" if freq else (f"{limits.low}–{limits.high} MHz" if limits else band)
            )
            change = (
                f"{100 * c['normal_activity']:.0f} % → {100 * c['activity']:.0f} %"
                if kind == "activity"
                else f"{c['delta_db']:+.1f} dB"
            )
            message = f"{NAMES[kind]} · {where} ({change})"
            instant = kind == "noise" or c["delta_db"] >= 35
            c["track"] = identity
            event_id = self.store.event(end - 1, identity, c["severity"], "signal", message, c, instant)
            if event_id:
                try:
                    self.store.iq.save(event_id, report, c, now)
                    if self.store.iq.info(event_id) and hasattr(self.receiver, "request_burst"):
                        queued = self.receiver.request_burst(event_id, freq)
                        if queued and family == "positive":
                            c["event_id"] = event_id
                except (OSError, ValueError):
                    logging.exception("Uložení IQ selhalo pro událost %s", event_id)
                fresh.append(c)
        self.store.set(track_key, tracks)
        if not fresh:
            return
        key = f"event-{start}"
        previous = self.db.execute("SELECT input,state FROM jobs WHERE id=?", (key,)).fetchone()
        if previous and previous["state"] == "queued":
            combined = (json.loads(previous["input"])["events"] + fresh)[:24]
            data = self.snapshot(start, end, events=combined)
            data["kind"] = "event"
            self.db.execute("UPDATE jobs SET input=? WHERE id=?", (encode(data), key))
        elif not previous and self.room(now):
            self.enqueue(key, "event", start, end, self.snapshot(start, end, events=fresh), now)

    def retry(self, job, now, reason):
        wait = min(3600, 15 * (2 ** min(8, job["attempt"] - 1)))
        self.db.execute(
            "UPDATE jobs SET state='queued',token=NULL,error=?,due=? WHERE id=?",
            (reason[:200], now + wait, job["id"]),
        )
        logging.warning("AI %s · další pokus za %ds (%s)", job["id"], wait, reason[:120])

    def accept(self, job, output, now):
        if not isinstance(output, dict) or output.get("token") != job["token"]:
            raise ValueError("Neznámá odpověď")
        if output.get("error"):
            self.retry(job, now, str(output["error"]))
            return
        if output.get("backend") not in (("codex", "fixture") if SOURCE == "demo" else ("codex",)):
            raise ValueError("Neplatný původ analýzy")
        elapsed = output["elapsed"]
        if type(elapsed) not in (int, float) or not 0 <= elapsed <= TIMEOUT + 15:
            raise ValueError("Chybná doba analýzy")
        interactive = job["kind"] in ("question", "chat")
        if "raw_plan" in output:
            data = json.loads(job["input"])
            if not interactive or not data.get("raw_sources") or "raw_result" in data:
                raise ValueError("Nevyžádaný výpočet RAW")
            plan = validate_plan(output["raw_plan"])
            data["raw_result"] = raw_analysis.calculate(self.store.iq, data["raw_sources"], plan)
            self.db.execute(
                """UPDATE jobs SET input=?,state='queued',token=NULL,due=?,error=NULL,
                attempt=attempt-1 WHERE id=?""",
                (encode(data), now, job["id"]),
            )
            return
        result = validate(output["result"])
        if interactive:
            result = dict(result, notify=False, rescan_mhz=None)
        self.db.execute(
            """UPDATE jobs SET state='done',finished=?,result=?,backend=?,elapsed=?,error=NULL
                         WHERE id=?""",
            (now, encode(result), output["backend"], float(elapsed), job["id"]),
        )
        if interactive:
            return
        request = json.loads(job["input"])
        events = request.get("events", [])
        if result["notify"]:
            fresh = False
            for event in events or [{"track": "global"}]:
                name = "alert-" + event.get("track", "global")
                last = self.store.get(name, {})
                escalate = LEVELS.index(result["severity"]) > LEVELS.index(
                    last.get("severity", "normal")
                )
                local = event.get("kind") == "noise" or event.get("delta_db", 0) >= 35
                if not local and (not last or now - last["time"] >= 3600 or escalate):
                    self.store.set(name, {"time": now, "severity": result["severity"]})
                    fresh = True
            if fresh:
                self.store.event(
                    now,
                    "ai-" + job["id"],
                    result["severity"],
                    "ai",
                    result["summary"][:300],
                    {"job": job["id"]},
                    True,
                )
        freq = result["rescan_mhz"]
        if (
            freq is not None
            and job["kind"] == "event"
            and SOURCE != "replay"
            and 0 <= now - job["end"] < 3600
            and self.room(now)
        ):
            # Use only an actual detected frequency. Model output never becomes a shell command.
            for event in events:
                measured = event.get("frequency_mhz")
                band = BANDS.get(event.get("band"))
                if (
                    band
                    and measured
                    and abs(measured - freq) <= 0.00001
                    and band.low <= measured < band.high
                ):
                    self.db.execute(
                        "INSERT OR IGNORE INTO rescans VALUES(?,?,'queued',?,NULL)",
                        (job["id"], measured, now),
                    )
                    break

    def handle_rescans(self, now):
        while not self.receiver.results.empty():
            key, detail = self.receiver.results.get()
            parent = self.db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
            self.db.execute(
                "UPDATE rescans SET state=?, result=? WHERE job=?",
                ("error" if "error" in detail else "done", encode(detail), key),
            )
            if "error" not in detail and self.room(now):
                data = json.loads(parent["input"])
                data["rescan"] = detail
                self.enqueue("review-" + key, "review", parent["start"], parent["end"], data, now, key)
        if not self.receiver.requests.full():
            # A request queued before downtime must not retune the receiver
            # for a stale event after the machine wakes up.
            self.db.execute(
                """UPDATE rescans SET state='expired' WHERE state='queued'
                               AND EXISTS(SELECT 1 FROM jobs WHERE jobs.id=rescans.job AND jobs.end<=?)""",
                (now - 3600,),
            )
            pending = self.db.execute(
                "SELECT * FROM rescans WHERE state='queued' ORDER BY created LIMIT 1"
            ).fetchone()
            if pending:
                self.db.execute("UPDATE rescans SET state='running' WHERE job=?", (pending["job"],))
                self.db.commit()
                self.receiver.requests.put_nowait((pending["job"], pending["frequency"]))

    def advance(self, now):
        job = self.db.execute("SELECT * FROM jobs WHERE state='running' LIMIT 1").fetchone()
        for result in self.outbox.glob("*.json"):
            if not job or result.stem != job["token"]:
                result.unlink(missing_ok=True)
        if job:
            token = job["token"]
            reply = self.outbox / (token + ".json")
            pending = self.inbox / (token + ".json")
            if reply.exists():
                try:
                    self.accept(job, read_json(reply, limit=64000), now)
                except (KeyError, TypeError, ValueError, OverflowError) as err:
                    self.retry(job, now, "Chybná odpověď: " + type(err).__name__)
            elif now - job["launched"] >= TIMEOUT + 15:
                self.retry(job, now, "Vypršel limit odpovědi")
            else:
                return
            # A crash cannot discard the accepted result or the retry state.
            self.db.commit()
            pending.unlink(missing_ok=True)
            return
        for stale in self.inbox.glob("*.json"):
            stale.unlink(missing_ok=True)
        worker = health(ANALYSIS, now)
        if not worker.get("authenticated") or worker["status"] != "ready":
            return
        job = self.db.execute(
            """SELECT rowid AS seq,* FROM jobs WHERE state='queued' AND due<=?
            ORDER BY CASE kind WHEN 'event' THEN 0 WHEN 'review' THEN 1 WHEN 'hourly' THEN 2 ELSE 3 END,
            created, rowid LIMIT 1""",
            (now,),
        ).fetchone()
        if not job:
            return
        if job["kind"] == "event":
            # Other detector reports may have arrived after the trigger.
            data = self.snapshot(job["start"], job["end"], events=json.loads(job["input"])["events"])
            # Allow the queued follow-up capture to finish without holding up other jobs.
            if now - job["created"] < 30 and any(
                "event_id" in event and "rtl_433" not in event for event in data["events"]
            ):
                self.db.execute("UPDATE jobs SET due=? WHERE id=?", (now + 1, job["id"]))
                return
            data["kind"] = "event"
            self.db.execute("UPDATE jobs SET input=? WHERE id=?", (encode(data), job["id"]))
        else:
            data = conversation.model_input(self.db, job)
        token = uuid.uuid4().hex
        self.db.execute(
            "UPDATE jobs SET state='running',token=?,attempt=attempt+1,launched=? WHERE id=?",
            (token, now, job["id"]),
        )
        # Persist the token before making it visible to the second process.
        # A crash before publication is recovered by the normal timeout.
        self.db.commit()
        write_json(self.inbox / (token + ".json"), {"token": token, "input": data})
        logging.info("Scanner zadal AI úlohu %s", job["id"])
