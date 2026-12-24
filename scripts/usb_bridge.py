"""macOS USB adapter. No scheduler, network listener or shell commands from the guest."""

import contextlib
import fcntl
import json
import logging
import os
import shutil
import signal
import struct
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from mayhem import switch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docker"))
from device import receive  # noqa: E402

RUN = ROOT / ".run"
log = logging.getLogger("hackrf")


def forward(container=None):
    cmd = [
        "docker",
        "compose",
        "-f",
        "docker-compose.yml",
        "exec",
        "-T",
        "scanner",
        "python",
        "-u",
        "-m",
        "connector",
    ]
    if container:
        cmd = ["docker", "exec", "-i", container, "python", "-u", "-m", "connector"]
    with subprocess.Popen(
        cmd, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        try:
            while line := proc.stdout.readline(1025):
                if len(line) > 1024:
                    raise ValueError("Příliš dlouhý požadavek")
                try:
                    if shutil.disk_usage(ROOT).free < 2 * 1024**3:
                        raise OSError("Na fyzickém disku Macu zbývá méně než 2 GiB")
                    if Path("/dev/cu.usbmodemTransceiver1").exists() and switch():
                        time.sleep(2)
                    data = receive(json.loads(line))
                    size = len(data)
                except (ValueError, RuntimeError, OSError, TypeError) as err:
                    log.warning("Nelze načíst měření: %s", err)
                    data = str(err).encode()[:1024] or b"HackRF error"
                    size = -len(data)
                proc.stdin.write(struct.pack("!i", size))
                proc.stdin.write(data)
                proc.stdin.flush()
                if size < 0:
                    return
        finally:
            with contextlib.suppress(BrokenPipeError):
                proc.stdin.close()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()


def main():
    RUN.mkdir(mode=0o700, exist_ok=True)
    logger = RotatingFileHandler(RUN / "usb.log", maxBytes=1_000_000, backupCount=2)
    logger.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log.addHandler(logger)
    log.setLevel(logging.INFO)
    with (RUN / "usb.pid").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_NB | fcntl.LOCK_EX)
        except BlockingIOError:
            return
        lock.seek(0)
        lock.truncate()
        lock.write(str(os.getpid()))
        lock.flush()
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        log.info("USB adaptér spuštěn")
        try:
            while True:
                try:
                    forward()
                except (OSError, ValueError, subprocess.SubprocessError) as err:
                    log.warning("Přenos: %s", err)
                time.sleep(3)
        finally:
            lock.truncate(0)
            log.info("USB adaptér ukončen")


if __name__ == "__main__":
    main()
