"""Ten-minute real-time CSV replay through isolated containers with the AI network disabled."""

import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

project = "sdr-replay-" + uuid.uuid4().hex[:8]
env = dict(
    os.environ,
    SDR_SOURCE="replay",
    SDR_WINDOW_SECONDS="60",
    SDR_AI_INTERVAL_SECONDS="120",
    SDR_PORT="18681",
    SDR_BIND="127.0.0.1",
    SDR_AI_BACKEND="codex",
    SDR_AI_TIMEOUT_SECONDS="8",
)


def compose(*args):
    done = subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            project,
            "-f",
            "docker-compose.yml",
            "-f",
            "tests/replay.yml",
            *args,
        ],
        timeout=90,
        env=env,
        capture_output=True,
        text=True,
    )
    if done.returncode:
        raise RuntimeError(done.stderr)
    return done.stdout


def state():
    with urllib.request.urlopen("http://127.0.0.1:18681/api/status", timeout=8) as response:
        data = json.load(response)
    assert data["source"] == "replay"
    return data


def run():
    with tempfile.TemporaryDirectory() as work:
        csv = Path(work) / "sweep.csv"
        shutil.copyfile("sweep-10min.csv", csv)
        env["SDR_TEST_CSV"] = str(csv)
        print(project, "read-only copy of", csv.stat().st_size, "bytes", flush=True)
        try:
            compose("create", "--no-build")
            worker = compose("ps", "--all", "--quiet", "ai").strip()
            inspect = json.loads(subprocess.check_output(["docker", "inspect", worker]))[0]
            assert inspect["HostConfig"]["NetworkMode"] == "none"
            assert all(
                m.get("Name", "").startswith(project + "_") and m["Destination"] == "/analysis"
                for m in inspect["Mounts"]
                if m["Type"] != "tmpfs"
            )
            print("Isolated AI, no network and no login volume", flush=True)
            compose("start")
            until = time.monotonic() + 740
            received = 0
            offline = False
            while time.monotonic() < until:
                time.sleep(3)
                current = state()
                if current["receiver"].get("error"):
                    raise RuntimeError(current["receiver"]["error"])
                if current["measurements"] != received:
                    received = current["measurements"]
                    print(
                        received,
                        "closed windows",
                        current["summary"]["history"]["sweeps"],
                        "sweeps in latest,",
                        current["pending"],
                        "pending jobs",
                        flush=True,
                    )
                if not offline and any(job["attempt"] > 1 for job in current["jobs"]):
                    print("Network timeout triggered a retry, capture continues", flush=True)
                    offline = True
                last = current["receiver"]["last_by_band"].get("history", 0)
                if (
                    current["receiver"].get("ended")
                    and current["detector"].get("pending") == 0
                    and current["latest"] == int(last) // 60 * 60
                ):
                    time.sleep(3)
                    break
            else:
                raise TimeoutError("Historical replay timed out")
            final = state()
            assert final["receiver"]["ended"] and offline
            assert final["retrying"] > 0
            assert not any(e["key"] == "fault-radio" for e in final["events"])
            assert sum(e["key"] == "fault-retry" and e["notify"] for e in final["events"]) == 1
            assert final["pending"] >= 4 and all(
                job["state"] != "done" and job["backend"] is None for job in final["jobs"]
            )
            check = """import sqlite3
db=sqlite3.connect('file:/data/monitor.db?mode=ro',uri=True)
print(db.execute("SELECT SUM(json_extract(summary,'$.sweeps')) FROM measurements").fetchone()[0])"""
            total = int(compose("exec", "-T", "scanner", "python", "-c", check))
            print(
                total,
                "complete sweeps processed while offline, unique hourly jobs",
                final["pending"],
                flush=True,
            )
            assert total == 4991
            assert len({job["start"] for job in final["jobs"]}) == final["pending"]
            assert "Traceback" not in compose("logs", "--tail", "100")
        except Exception:
            print(compose("logs", "--tail", "15"), flush=True)
            raise
        finally:
            compose("down", "--volumes")


if __name__ == "__main__":
    run()
