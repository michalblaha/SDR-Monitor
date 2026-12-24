"""On-disk service contracts. All durable publications use same-directory rename."""

import contextlib
import json
import logging
import os
import signal
import tempfile
import threading
import time
from pathlib import Path

DATA = Path(os.getenv("SDR_DATA", "/data"))
DETECTION = Path(os.getenv("SDR_DETECTION", "/detection"))
ANALYSIS = Path(os.getenv("SDR_ANALYSIS", "/analysis"))
ZONE = os.getenv("SDR_TIMEZONE", "Europe/Prague")
WINDOW = int(os.getenv("SDR_WINDOW_SECONDS", "60"))
INTERVAL = int(os.getenv("SDR_AI_INTERVAL_SECONDS", "3600"))
SOURCE = os.getenv("SDR_SOURCE", "usb")
TIMEOUT = int(os.getenv("SDR_AI_TIMEOUT_SECONDS", "300"))
LEVELS = ("normal", "notice", "high", "critical")
if not (1 <= WINDOW <= 300 and INTERVAL >= WINDOW and INTERVAL % WINDOW == 0):
    raise ValueError("Interval AI musí být násobkem délky měření")
if SOURCE not in {"usb", "demo", "replay"}:
    raise ValueError("Neznámý zdroj měření")


def setup():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.umask(0o007)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    return stop


@contextlib.contextmanager
def publish(path):
    """Write all bytes before exposing a file to a different process."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".part-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(fd, 0o660)
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def write_json(path, value):
    with publish(path) as f:
        f.write(encode(value).encode())


def read_json(path, default=None, limit=2_000_000):
    try:
        if path.is_symlink() or path.stat().st_size > limit:
            raise ValueError("Neplatný soubor fronty")
        return json.loads(path.read_bytes(), parse_constant=reject_constant)
    except FileNotFoundError:
        return default


def reject_constant(value):
    raise ValueError(f"Nepovolená číselná hodnota {value}")


def heartbeat(folder, **values):
    write_json(folder / "health.json", {"time": int(time.time()), **values})


def slots(t, seconds):
    return int(t) // seconds * seconds


def clear_temporary(folder, cutoff):
    for f in folder.glob("**/.part-*"):
        with contextlib.suppress(FileNotFoundError):
            if f.stat().st_mtime < cutoff:
                f.unlink()
