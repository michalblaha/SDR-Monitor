"""Bounded read-only observation of the current production hour. No job is enqueued here."""

import argparse
import json
import time
import urllib.request
from datetime import datetime

from check_hour import inspect_hour

url = "http://127.0.0.1:8680"


def get(path):
    with urllib.request.urlopen(url + "/api/" + path, timeout=8) as response:
        return json.load(response)


def run(resume=False):
    initial = get("status")
    assert initial["source"] == "usb" and initial["interval"] == 3600
    start = initial["next"] - 3600
    if initial["since"] > start:
        raise ValueError("This hour is incomplete. Use check_hour.py after the next boundary.")
    start_rx = initial["receiver"]["started"]
    if start_rx >= start and not resume:
        raise ValueError(
            "Scanner restarted during the current hour. Verify the restart and use --resume."
        )
    if resume:
        print(
            "Resuming after a planned change. Current scanner started",
            datetime.fromtimestamp(start_rx).isoformat(),
        )
    print("Observing", datetime.fromtimestamp(start).astimezone().isoformat(), "to the next hour")
    check_at = 0
    samples = 0
    max_age = 0
    problems = []
    while time.time() < start + 3600:
        now = int(time.time())
        try:
            state = get("status")
            age = max(0, time.time() - state["receiver"]["last"])
            max_age = max(max_age, age)
            samples += 1
            if (
                state["receiver"]["started"] != start_rx
                or age > 45
                or state["detector"]["status"] != "ok"
                or state["source"] != "usb"
            ):
                problems.append((now, "receiver or detector"))
            if now >= check_at:
                check_at = now + 300
                print(
                    datetime.fromtimestamp(now).isoformat(),
                    "windows",
                    state["measurements"],
                    "AI",
                    state["ai"]["status"],
                    "queue",
                    state["pending"],
                    "last sweep",
                    round(age, 2),
                    flush=True,
                )
        except (ValueError, OSError) as exc:
            problems.append((now, type(exc).__name__))
        time.sleep(max(0.1, min(15, start + 3600 - time.time())))
    inspect_hour(start, 400, url)
    job = get("job?id=hour-" + str(start))
    measured = job["input"]["measurements"]
    assert {m["band"] for m in measured} == {b["key"] for b in initial["bands"]}
    for m in measured:
        period = next(b["period"] for b in initial["bands"] if b["key"] == m["band"])
        coverage = m["acquisitions"] * period / 3600
        print(m["band"], "actual vs nominal batches", f"{coverage:.1%}")
        if coverage < 0.9:
            problems.append((start, m["band"] + " below 90% of planned batches"))
    print("Health checks", samples, "max observed data age (s)", round(max_age, 2), "problems", problems)
    assert not problems


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume after a confirmed restart, retaining full-hour coverage checks.",
    )
    run(parser.parse_args().resume)
