"""Verify an hourly boundary through the public local API without initiating a job."""

import argparse
import json
import time
import urllib.parse
import urllib.request
from datetime import datetime


def inspect_hour(start, timeout, url):
    def get(path):
        with urllib.request.urlopen(url + path, timeout=5) as response:
            return json.load(response)

    key = f"hour-{start}"
    until = time.monotonic() + timeout
    previous = None
    while True:
        state = get("/api/status")
        assert state["source"] == "usb"
        matches = [job for job in state["jobs"] if job["id"] == key]
        assert len(matches) <= 1
        status = matches[0]["state"] if matches else "waiting"
        if status != previous:
            print(datetime.now().astimezone().isoformat(timespec="seconds"), key, status, flush=True)
            previous = status
        if status == "done":
            row = get("/api/job?" + urllib.parse.urlencode({"id": key}))
            assert row["kind"] == "hourly" and row["backend"] == "codex"
            assert row["start"] == start and row["end"] == start + 3600
            assert row["created"] >= row["end"] and state["next"] > row["end"]
            assert row["result"]["evidence"] and row["input"]["measurements"]
            assert "token" not in row
            print("Created after boundary (seconds)", row["created"] - row["end"])
            print("Duration", row["elapsed"], "attempts", row["attempt"])
            for item in row["input"]["measurements"]:
                print(
                    item["band"],
                    "windows",
                    item["windows"],
                    "valid",
                    item["valid_windows"],
                    "acquisitions",
                    item["acquisitions"],
                    "sweeps",
                    item["sweeps"],
                )
            print(row["result"]["severity"], row["result"]["summary"])
            return
        if time.monotonic() >= until:
            raise TimeoutError("Hourly result not available within the allotted time")
        time.sleep(2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=int, default=int(time.time()) // 3600 * 3600 - 3600)
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--url", default="http://127.0.0.1:8680")
    args = parser.parse_args()
    inspect_hour(args.start, args.timeout, args.url)
