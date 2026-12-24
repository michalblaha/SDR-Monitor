"""Controller for data capture, detector reports, jobs, dashboard and retention."""

import logging
import os
import shutil
import threading
import time

from archive import Store
from common import ANALYSIS, DATA, DETECTION, INTERVAL, SOURCE, WINDOW, clear_temporary, heartbeat, setup
from radio import BANDS, Receiver
from scheduler import Scheduler, health
from webapp import serve


def check_dependencies(store, receiver, now):
    state = receiver.state()
    monitor_start = state["started"]
    if now - monitor_start < (10 if SOURCE == "demo" else 45):
        return
    detector = health(DETECTION, now)
    worker = health(ANALYSIS, now)
    delayed = store.queue_status()["failed_attempts"] >= 2
    silent = [
        f"{b.low}–{b.high} MHz"
        for k, b in BANDS.items()
        if now - state["last_by_band"].get(k, monitor_start) > max(45, 2 * b.period + 10)
    ]
    conditions = {
        "radio": (
            not state.get("ended") and now - max(state["last"], monitor_start) > 40,
            "Výpadek měření · zkontrolujte HackRF a USB adaptér"
            if SOURCE == "usb"
            else "Výpadek přehrávání",
            "critical",
        ),
        "detector": (detector.get("status") != "ok", "Výpadek statistické detekce", "critical"),
        "band": (
            SOURCE == "usb" and bool(silent) and now - state["last"] <= 40,
            "Chybí měření v pásmech " + ", ".join(silent),
            "high",
        ),
        "ai": (not worker.get("authenticated"), "AI není dostupná · analýzy čekají ve frontě", "notice"),
        "retry": (
            delayed,
            "Analýzy AI opakovaně selhaly. Zkontrolujte síť a dostupnost Codexu.",
            "high",
        ),
        "space": (shutil.disk_usage(DATA).free < 2 * 1024**3, "Málo místa pro záznamy", "high"),
    }
    for key, (active, message, severity) in conditions.items():
        field = "fault-" + key
        if store.get(field, False) != active:
            store.set(field, active)
            if active:
                store.event(now, field, severity, "system", message, notify=severity != "notice")
            else:
                label = {
                    "radio": "Příjem obnoven",
                    "detector": "Detektor je opět aktivní",
                    "ai": "AI je opět dostupná",
                    "retry": "AI dokončila odloženou analýzu",
                    "space": "Místo pro záznamy je opět dostupné",
                    "band": "Příjem ve sledovaných pásmech obnoven",
                }
                store.event(now, field, "normal", "system", label[key])


def main():
    stop = setup()
    for path in (DATA, DETECTION / "in", DETECTION / "out", ANALYSIS):
        path.mkdir(parents=True, exist_ok=True)
    clear_temporary(DATA, time.time() - 3600)
    store = Store()
    receiver = Receiver(stop, store.iq)
    scheduler = Scheduler(store, receiver)
    http = serve(os.getenv("SDR_LISTEN", "127.0.0.1:8680"), store, scheduler, receiver)
    receiver.start()
    threading.Thread(target=store.iq.verify_pending, args=(stop,), name="rtl_433", daemon=True).start()
    threading.Thread(target=store.iq.cleanup, args=(stop,), name="iq-expiry", daemon=True).start()
    threading.Thread(target=http.serve_forever, name="http", daemon=True).start()
    logging.info(
        "Příjem %s (%s), okno %d s, AI každých %d s", SOURCE, receiver.transport, WINDOW, INTERVAL
    )
    checks = 0
    maintenance_at = 0
    try:
        while not stop.is_set():
            now = int(time.time())
            with store.lock:
                store.ingest(scheduler.on_report)
                with store.db:
                    scheduler.close_intervals(now)
                    scheduler.handle_rescans(now)
                    scheduler.advance(now)
                    if now >= checks:
                        checks = now + 5
                        check_dependencies(store, receiver, now)
                        heartbeat(DATA, **receiver.state())
                    if now >= maintenance_at:
                        store.maintain(now)
                        maintenance_at = now + 60
            if not receiver.is_alive() and SOURCE != "replay":
                raise RuntimeError("Přijímací vlákno skončilo")
            stop.wait(0.5)
    finally:
        stop.set()
        http.shutdown()
        http.server_close()
        receiver.join(timeout=20)
        store.db.close()


if __name__ == "__main__":
    main()
