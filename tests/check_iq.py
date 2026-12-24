"""Isolated browser check using synthetic USB samples and a fixture answer. Run with pytest."""

import threading
import time
from pathlib import Path

import event_iq
import radio
import rtl_decode
import scheduler
import webapp
from playwright.sync_api import expect, sync_playwright
from simulation import answer, event, sample, send
from test_event_iq import burst


def test_iq_in_browser(app, monkeypatch):
    stamp = int(time.time()) // 60 * 60 - 60
    monkeypatch.setattr(scheduler, "EXTRA", 0)
    monkeypatch.setattr(webapp, "DETECTION", scheduler.DETECTION)
    monkeypatch.setattr(webapp, "ANALYSIS", scheduler.ANALYSIS)
    app.receiver = radio.Receiver(threading.Event())
    sample(app, stamp)
    parts, f, power = burst()
    app.store.iq.remember("ism868", stamp + 1, stamp + 2, parts)
    report = event(stamp, f)
    report["sweeps"] = 3
    report["candidates"][0].update(peak_db=power, activity=1)
    app.on_report(report, stamp + 60)
    app.db.commit()
    server = webapp.serve("127.0.0.1:0", app.store, app, app.receiver)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=str(chrome) if chrome.exists() else None, headless=True
            )
            page = browser.new_page(viewport={"width": 390, "height": 844})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{server.server_port}/#events")
            with page.expect_download() as downloaded:
                page.locator('#events-list a[href="/iq/1/sweep.cs8"]').click()
            assert (
                downloaded.value.path().read_bytes() == (app.store.iq.root / "1/sweep.cs8").read_bytes()
            )
            assert (
                page.request.get(f"http://127.0.0.1:{server.server_port}/iq/1/meta.json").json()[
                    "sweeps"
                ]
                == 3
            )
            monkeypatch.setattr(event_iq, "IQ_BYTES", 32768)
            archive = app.store.iq
            archive.record(1, round(f * 1e6) + 1000000, stamp + 60, stamp + 62, bytes(32768))
            expect(page.locator('#events-list a[href="/iq/1/capture.cs8"]')).to_be_visible(timeout=10000)
            decoded = dict(status="decoded", models={"Nexus-TH": 2}, messages=2)
            monkeypatch.setattr(rtl_decode, "verify", lambda *args: decoded)
            archive.verify_capture(archive.to_verify.get_nowait())
            expect(page.locator("#events-list")).to_contain_text("Nexus-TH × 2", timeout=10000)
            page.get_by_role("button", name="Analyzovat IQ").click()
            expect(page.locator("#iq-coverage")).to_contain_text("3 z 3")
            assert not app.store.rows("SELECT * FROM jobs")
            page.click("#iq-submit")
            expect(page.locator("#chat-original")).to_contain_text("Rozbor IQ")
            with app.store.lock:
                now = int(time.time())
                job = send(app, now)
                assert job["input"]["iq_summary"]["sweeps"] == 3
                answer(app, job, now)
            expect(page.locator("#chat-original .answer-message .text")).to_be_visible(timeout=10000)
            page.locator("#chat-original .measured summary").first.click()
            expect(page.locator("#chat-original .measured")).to_contain_text("percentil")
            page.select_option("#chat-iq", "1")
            page.locator("#chat-form .raw-entry summary").click()
            page.fill("#chat-raw", "/iq/1/sweep.cs8")
            page.fill("#followup", "Porovnej výkon mezi průchody.")
            page.click("#chat-send")
            expect(page.locator("#chat-replies")).to_contain_text("Rozbor IQ")
            with app.store.lock:
                job = send(app, int(time.time()))
                assert job["input"]["iq_summary"]["event_id"] == 1
                assert job["input"]["raw_sources"][0]["path"] == "/iq/1/sweep.cs8"
                assert not job["input"].get("iq_summary_from_history")
                answer(app, job, int(time.time()))
                app.store.iq.expire(stamp + 48 * 3600)
            page.reload()
            assert (
                page.request.get(f"http://127.0.0.1:{server.server_port}/iq/1/sweep.cs8").status == 404
            )
            expect(page.locator("#chat-replies")).to_contain_text("Rozbor IQ")
            expect(page.locator("#chat-iq-label")).to_be_hidden()
            assert page.locator("#chat").evaluate("(e)=>e.scrollWidth<=e.clientWidth")
            page.click("#chat .cancel")
            page.wait_for_url("**/#events")
            expect(page.locator("#events-list .chat-link")).to_have_count(0)
            assert not errors, errors
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)
