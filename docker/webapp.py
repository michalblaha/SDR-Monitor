"""Dashboard with IPv4 access and a same-origin API."""

import json
import logging
import mimetypes
import os
import re
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
from pathlib import Path
from socketserver import TCPServer
from urllib.parse import parse_qs, urlsplit

import conversation
import numpy as np
from archive import acquisition_traces, thin, traces
from common import ANALYSIS, DETECTION, INTERVAL, SOURCE, WINDOW, ZONE, encode, slots
from radio import BANDS, HISTORY
from scheduler import health

STATIC = Path(__file__).parent / "web"
FILES = {
    "/": "index.html",
    "/app.js": "app.js",
    "/chat.js": "chat.js",
    "/style.css": "style.css",
    "/icon.svg": "icon.svg",
}


class DashboardServer(ThreadingHTTPServer):
    def server_bind(self):
        # Binding an IP address must work even when reverse DNS is unavailable.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def allowed_host(value):
    name, colon, port = value.lower().partition(":")
    if not name or (
        colon
        and not (port.isascii() and port.isdecimal() and len(port) <= 5 and 1 <= int(port) <= 65535)
    ):
        return False
    configured = os.getenv("SDR_DASHBOARD_HOST", "").lower()
    if name in {"localhost", configured, configured.partition(".")[0]}:
        return True
    try:
        IPv4Address(name)
    except ValueError:
        return False
    return True


def bands():
    return (
        {HISTORY.key: HISTORY}
        if SOURCE == "replay" and os.getenv("SDR_REPLAY_BAND", "history") == "history"
        else BANDS
    )


def parse_band(key):
    if key not in bands():
        raise ValueError("Neznámé pásmo")
    return bands()[key]


def page(store, kind, before=2**63 - 1):
    with store.lock:
        if kind in ("events", "alerts"):
            where = "id<?" if kind == "events" else "id<? AND notify=1 AND seen=0"
            events = store.rows(
                "SELECT * FROM events WHERE " + where + " ORDER BY id DESC LIMIT 100", (before,)
            )
            for item in events:
                item["details"] = json.loads(item["details"])
                if item["type"] == "signal":
                    item["iq"] = store.iq.info(item["id"])
            return events
        if kind in ("jobs", "threads"):
            # Replies stay inside the original card. The chat filter orders by last activity.
            recent = ""
            source, turn = "jobs j", "j"
            if kind == "threads":
                recent = """WITH activity AS (
                      SELECT json_extract(input,'$.analysis_id') AS root, rowid AS at
                        FROM jobs WHERE kind='chat'
                      UNION ALL SELECT id, rowid FROM jobs WHERE kind='question'
                    ), recent AS (SELECT root, max(at) AS last_turn FROM activity GROUP BY root)"""
                source = "recent JOIN jobs j ON recent.root=j.id JOIN jobs t ON recent.last_turn=t.rowid"
                turn = "t"
            jobs = store.rows(
                f"""{recent} SELECT {turn}.rowid AS seq, j.id,j.kind,j.start,j.end,
                      {turn}.created,{turn}.state,{turn}.finished,{turn}.attempt,
                      {turn}.result,{turn}.error,{turn}.backend,{turn}.elapsed,
                      CASE WHEN {turn}.kind IN ('question','chat')
                           THEN substr(json_extract({turn}.input,'$.question'),1,160) END AS question,
                      (SELECT COUNT(*) FROM jobs WHERE kind='chat'
                       AND json_extract(input,'$.analysis_id')=j.id) AS replies
                    FROM {source} WHERE j.kind!='chat' AND {turn}.rowid<? ORDER BY {turn}.rowid DESC LIMIT 40""",
                (before,),
            )
            for job in jobs:
                job["result"] = json.loads(job["result"]) if job["result"] else None
            return jobs
        raise ValueError("Neznámý typ historie")


def report(store, receiver, now):
    with store.lock:
        events = page(store, "events")
        analyses = page(store, "jobs")
        queue = store.queue_status()
        labels = store.rows("SELECT * FROM labels ORDER BY hz")
        last = store.db.execute("SELECT max(finished) FROM jobs").fetchone()[0]
        total = store.db.execute("SELECT count(*),min(start),max(start) FROM measurements").fetchone()
        summary = {}
        for key in bands():
            latest = store.db.execute(
                "SELECT summary FROM measurements WHERE band=? ORDER BY start DESC LIMIT 1", (key,)
            ).fetchone()
            if latest:
                summary[key] = json.loads(latest[0])
        unseen = store.db.execute("SELECT count(*) FROM events WHERE notify=1 AND seen=0").fetchone()[0]
        # Include older unacknowledged alarms even after a long browser absence.
        alerts = page(store, "alerts")
    return {
        "now": now,
        "timezone": ZONE,
        "source": SOURCE,
        "receiver": receiver.state(),
        "iq": store.iq.status(),
        "interval": INTERVAL,
        "window": WINDOW,
        "next": slots(now, INTERVAL) + INTERVAL,
        "detector": health(DETECTION, now),
        "ai": health(ANALYSIS, now),
        "last_ai": last,
        "free": shutil.disk_usage(store.path).free,
        "measurements": total[0],
        "since": total[1],
        "latest": total[2],
        "bands": [
            {"key": b.key, "low": b.low, "high": b.high, "period": b.period} for b in bands().values()
        ],
        "summary": summary,
        "pending": queue["pending"],
        "retrying": queue["retrying"],
        "oldest_pending": queue["oldest"],
        "events": events,
        "alerts": alerts,
        "unseen": unseen,
        "jobs": analyses,
        "labels": labels,
    }


def plot(store, receiver, params):
    b = parse_band(params.get("band", "ism868"))
    lo = float(params.get("lo", b.low))
    hi = float(params.get("hi", b.high))
    if not b.low <= lo < hi <= b.high or hi - lo < 0.01:
        raise ValueError("Neplatný výřez")
    now = int(time.time())
    history = params.get("history", "minute")
    with receiver.lock:
        data = receiver.last.get(b.key)
        recent = list(receiver.recent.get(b.key, ())) if history == "detail" else []
    live = None
    if data:
        stamp, axis, p = data
        left, right = np.searchsorted(axis, [lo * 1e6, hi * 1e6])
        if left < right:
            part = p[:, left:right]
            peak = part.max(axis=0)
            med = np.median(part, axis=0)
            live = {
                "time": stamp,
                "sweeps": len(part),
                "noise": round(float(np.percentile(med, 25)), 1),
                "max": round(float(peak.max()), 1),
                "mhz": round(float(axis[left + int(peak.argmax())]) / 1e6, 6),
                "median": np.rint(thin(med, 1200)).astype(int).tolist(),
                "peak": np.rint(thin(peak, 1200)).astype(int).tolist(),
            }
    result = {"live": live, "lo": lo, "hi": hi, "band": b.key}
    if history == "detail":
        rows = []
        for stamp, axis, peak in recent:
            left, right = np.searchsorted(axis, [lo * 1e6, hi * 1e6])
            if left < right:
                rows.append([stamp, thin(peak[left:right], 600).tolist()])
        if len(rows) < 60:
            # Include pre-restart acquisitions. A closed minute may also be in RAM.
            before = int(rows[-1][0]) + 1 if rows else now
            with store.lock:
                paths = [
                    (stamp, store.raw / path.name) for stamp, path in store.history(b.key, before, 60)
                ]
            rows.extend(
                acquisition_traces(
                    paths, lo, hi, count=60 - len(rows), before=rows[-1][0] if rows else None
                )
            )
        result["history"] = rows
        result["step"] = b.period
    if history in ("minute", "hour"):
        with store.lock:
            paths = store.history(b.key, now, 60, history)
        result["history"] = traces(paths, lo, hi, 600)
        result["step"] = WINDOW if history == "minute" else 3600
    return result


def perform(path, body, store, scheduler, now):
    if not isinstance(body, dict):
        raise ValueError("Neplatná žádost")
    if path == "/api/analyze":
        band = body.get("band")
        if band:
            parse_band(band)
        start, end = int(body.get("start", now - 3600)), int(body.get("end", now))
        return {
            "id": scheduler.manual(
                band,
                start,
                end,
                now,
                body.get("question", ""),
                body.get("iq_event_id"),
                body.get("raw_paths", []),
            )
        }
    if path == "/api/chat":
        return {
            "id": scheduler.followup(
                body["id"],
                body["previous_id"],
                body["question"],
                now,
                body.get("iq_event_id"),
                body.get("raw_paths", []),
            )
        }
    with store.lock, store.db:
        if path == "/api/ack":
            store.db.execute("UPDATE events SET seen=1 WHERE notify=1 AND id<=?", (int(body["id"]),))
        elif path == "/api/labels":
            f = float(body["mhz"])
            label = body["name"]
            if not isinstance(label, str) or not 1 <= f <= 6000 or len(label) > 60:
                raise ValueError("Neplatný název nebo frekvence")
            hz = round(f * 1e6)
            if label.strip():
                store.db.execute("INSERT OR REPLACE INTO labels VALUES(?,?)", (hz, label.strip()))
            else:
                store.db.execute("DELETE FROM labels WHERE hz=?", (hz,))
        else:
            raise ValueError("Neznámá operace")
    return {"ok": True}


def serve(endpoint, store, scheduler, receiver):
    host, port = endpoint.rsplit(":", 1)
    downloads = threading.BoundedSemaphore(3)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(8)

        def log_message(self, fmt, *args):
            logging.debug(fmt, *args)

        def reply(self, body, status=200, mime="application/json"):
            data = body if isinstance(body, bytes) else encode(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'",
            )
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def download(self, key, name):
            if not downloads.acquire(blocking=False):
                return self.reply({"error": "Probíhá příliš mnoho stahování."}, 429)
            try:
                try:
                    file = store.iq.open_file(key, name)
                except ValueError:
                    return self.reply({"error": "IQ není dostupné."}, 404)
                with file:
                    size = file.seek(0, 2)
                    file.seek(0)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Disposition", f'attachment; filename="event-{key}-{name}"')
                    self.send_header("Content-Length", str(size))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.end_headers()
                    if self.command != "HEAD":
                        while block := file.read(128 * 1024):
                            if not store.iq.info(key):
                                return
                            self.wfile.write(block)
            finally:
                downloads.release()

        def route(self, post=False):
            url = urlsplit(self.path)
            params = {k: v[0] for k, v in parse_qs(url.query, max_num_fields=12).items()}
            local = self.headers.get("Host", "").lower()
            if not allowed_host(local):
                return self.reply({"error": "Použijte IP adresu nebo název počítače"}, 403)
            now = int(time.time())
            if post:
                if (
                    self.headers.get("X-SDR") != "dashboard"
                    or self.headers.get("Origin", "http://" + local) != "http://" + local
                    or self.headers.get_content_type() != "application/json"
                ):
                    return self.reply({"error": "Neplatný původ žádosti"}, 403)
                length = int(self.headers.get("Content-Length", "0"))
                maximum = 8192 if url.path in ("/api/chat", "/api/analyze") else 2048
                if not 0 < length <= maximum:
                    raise ValueError("Neplatná velikost žádosti")
                return self.reply(
                    perform(url.path, json.loads(self.rfile.read(length)), store, scheduler, now)
                )
            raw = re.fullmatch(r"/iq/([1-9][0-9]{0,17})/(sweep\.cs8|capture\.cs8|meta\.json)", url.path)
            if raw:
                return self.download(int(raw[1]), raw[2])
            if url.path in FILES:
                name = FILES[url.path]
                return self.reply((STATIC / name).read_bytes(), mime=mimetypes.guess_type(name)[0])
            if url.path == "/api/status":
                return self.reply(report(store, receiver, now))
            if url.path == "/api/older":
                return self.reply(page(store, params["kind"], int(params.get("before", 2**63 - 1))))
            if url.path == "/api/chat":
                return self.reply(
                    conversation.thread(store, params["id"], int(params.get("before", 2**63 - 1)))
                )
            if url.path == "/api/plot":
                return self.reply(plot(store, receiver, params))
            if url.path == "/api/job":
                with store.lock:
                    rows = store.rows("SELECT * FROM jobs WHERE id=?", (params["id"],))
                if rows:
                    item = rows[0]
                    item.pop("token", None)
                    for key in ("input", "result"):
                        if item[key]:
                            item[key] = json.loads(item[key])
                    return self.reply(item)
            if url.path == "/health":
                state = receiver.state()
                ok = bool(state.get("ended") or (now - state["last"] < 45 and receiver.is_alive()))
                return self.reply(state, 200 if ok else 503)
            self.reply({"error": "Nenalezeno"}, 404)

        def handle_request(self, post=False):
            try:
                self.route(post)
            except (ValueError, TypeError, KeyError, OverflowError) as err:
                self.reply({"error": str(err)[:160]}, 400)
            except (ConnectionError, TimeoutError):
                return
            except Exception:
                logging.exception("HTTP požadavek selhal")
                self.reply({"error": "Chyba zpracování požadavku"}, 500)

        def do_GET(self):
            self.handle_request()

        def do_HEAD(self):
            self.handle_request()

        def do_POST(self):
            self.handle_request(True)

    return DashboardServer((host, int(port)), Handler)
