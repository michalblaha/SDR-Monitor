"""An isolated, accelerated integration test. No radio, login or API usage."""

import json
import os
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

project = "sdr-e2e-" + uuid.uuid4().hex[:8]
env = dict(
    os.environ,
    SDR_SOURCE="demo",
    SDR_WINDOW_SECONDS="3",
    SDR_AI_INTERVAL_SECONDS="30",
    SDR_PORT="18680",
    SDR_BIND="127.0.0.1",
    SDR_AI_BACKEND="fixture",
    SDR_AI_TIMEOUT_SECONDS="8",
)
base = "http://127.0.0.1:18680/api/"


def compose(*args):
    return subprocess.run(
        ["docker", "compose", "-p", project, "-f", "docker-compose.yml", *args],
        timeout=90,
        check=True,
        capture_output=True,
        env=env,
        text=True,
    ).stdout


def call(path, body=None, origin=None):
    if body is None:
        request = base + path
    else:
        headers = {"X-SDR": "dashboard", "Content-Type": "application/json"}
        if origin:
            headers["Origin"] = origin
        request = urllib.request.Request(base + path, json.dumps(body).encode(), headers)
    with urllib.request.urlopen(request, timeout=4) as response:
        return json.load(response)


def wait(condition, timeout=70):
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        try:
            state = call("status")
            assert state["source"] == "demo"
            if condition(state):
                return state
        except (OSError, ValueError):
            pass
        time.sleep(1)
    raise AssertionError(f"Timed out: {condition}. Inspect compose logs.")


def notifications():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        browser = pw.chromium.launch(
            executable_path=str(chrome) if chrome.exists() else None, headless=True
        )
        page = browser.new_page()
        # Exercise the browser notification handler without sending a test event to the user's desktop.
        page.add_init_script("""window.notices=[];window.Notification=class {
              static permission='granted'; constructor(title,options){notices.push([title,options])} };
              localStorage.sdrNotify='true'""")
        page.goto(base.split("api/")[0])
        page.wait_for_selector("#badge")
        assert len(page.evaluate("window.notices")) == 1
        page.reload()
        page.wait_for_selector("#badge")
        assert not page.evaluate("window.notices")
        page.click("nav a[href='#events']")
        page.click("#only-alerts")
        page.wait_for_selector("#events-list article.unseen")
        assert page.locator("#events-list article:not(.unseen)").count() == 0
        page.locator("#events-list button.link").first.click()
        page.wait_for_selector("#detail[open]")
        assert "DEMO" in page.inner_text("#detail-card")
        page.click("#detail .chat-link")
        page.wait_for_selector("#chat-original .answer-message")
        assert "DEMO" in page.inner_text("#chat-original")
        page.click("#chat .cancel")
        page.wait_for_url("**/#events")
        page.click("#ack")
        page.wait_for_selector("#badge", state="hidden")
        browser.close()


def run():
    print("Isolated project", project, flush=True)
    try:
        compose("up", "--no-build", "-d")
        wait(lambda s: s["measurements"] >= 6 and s["receiver"]["last"])
        print("Capture and six bands OK", flush=True)
        try:
            call("analyze", {}, origin="https://invalid.example")
        except urllib.error.HTTPError as error:
            assert error.code == 403
        else:
            raise AssertionError("Cross-origin write accepted")
        s = wait(
            lambda s: (
                any(j["kind"] == "hourly" and j["state"] == "done" for j in s["jobs"])
                and any(j["kind"] == "review" and j["state"] == "done" for j in s["jobs"])
                and s["unseen"] > 0
            ),
            timeout=95,
        )
        assert all(j["backend"] == "fixture" for j in s["jobs"] if j["state"] == "done")
        print("Scanner triggers periodic + event + review jobs OK", flush=True)
        notifications()
        print("Browser notification, duplicate suppression and acknowledgement OK", flush=True)
        compose("stop", "ai")
        first = call("status")
        job = call("analyze", {"band": "ism868"})["id"]
        report = next(x for x in first["jobs"] if x["kind"] == "hourly" and x["state"] == "done")
        root = report["id"]
        question = {"id": root, "previous_id": root, "question": "Jaká je síla signálu na 868,35 MHz?"}
        reply = call("chat", question)["id"]
        assert call("chat", question)["id"] == reply
        queued = call("chat?id=" + root)
        assert (
            queued["replies"][0]["state"] == "queued"
            and queued["original"]["result"] == report["result"]
        )
        assert queued["replies"][0]["frequency_data"][0]["current"]["windows"] > 0
        offline = wait(lambda s: s["ai"]["status"] == "offline" and s["pending"] > 0)
        assert offline["measurements"] > first["measurements"]
        compose("restart", "scanner")
        wait(
            lambda s: (
                s["ai"]["status"] == "offline" and s["receiver"]["last"] > offline["receiver"]["last"]
            )
        )
        compose("start", "ai")
        wait(
            lambda s: (
                any(j["id"] == job and j["state"] == "done" for j in s["jobs"]) and s["pending"] == 0
            )
        )
        print("AI outage, continued capture, scanner restart, queue replay OK", flush=True)
        restored = call("chat?id=" + root)
        assert restored["original"] == queued["original"] and len(restored["replies"]) == 1
        turn = restored["replies"][0]
        assert turn["state"] == "done" and turn["question"] == question["question"]
        assert turn["id"] == reply and turn["backend"] == "fixture"
        assert turn["frequency_data"] == queued["replies"][0]["frequency_data"]
        assert "s kontextem" in turn["result"]["summary"]
        assert call("older?kind=threads")[0]["id"] == root
        print("Hourly chat, deduplication and recovery with original measurements OK", flush=True)
        compose("stop", "detector")
        stopped = wait(
            lambda s: (
                s["detector"]["status"] == "offline"
                and any(x["type"] == "system" and x["severity"] == "critical" for x in s["events"])
            )
        )
        assert stopped["now"] - stopped["receiver"]["last"] < 5
        compose("start", "detector")
        final = wait(
            lambda s: (
                s["measurements"] > stopped["measurements"] + 30 and s["detector"]["status"] == "ok"
            )
        )
        assert len({j["start"] for j in final["jobs"] if j["kind"] == "hourly"}) == sum(
            j["kind"] == "hourly" for j in final["jobs"]
        )
        print("Detector outage, immediate local alarm, backlog recovery OK", flush=True)
        print("No duplicated hourly jobs ·", final["measurements"], "closed windows", flush=True)
        assert "Traceback" not in compose("logs", "--tail", "100")
    except Exception:
        print(compose("logs", "--tail", "25"), flush=True)
        raise
    finally:
        # Unique synthetic project only. Production volumes are never addressed here.
        compose("down", "--volumes")


if __name__ == "__main__":
    run()
