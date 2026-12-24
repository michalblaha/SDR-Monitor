"""Tests for the RX-only USB adapter, without taking the running radio."""

import io
import json
import os
import pty
import select
import socket
import struct
import threading
import time
from pathlib import Path

import connector
import mayhem
import pytest
import radio


@pytest.mark.parametrize("valid", [False, True])
def test_mayhem_verification(valid):
    master, slave = pty.openpty()
    port = os.ttyname(slave)
    received = []
    done = threading.Event()

    def serial_device():
        while not done.is_set():
            if select.select([master], [], [], 0.1)[0]:
                data = os.read(master, 256)
                received.append(data)
                if data == b"info\r":
                    model = b"PortaPack HackRF One" if valid else b"unknown"
                    os.write(master, model + b"\r\nMayhem Version: 3.0\r\nch> ")

    simulator = threading.Thread(target=serial_device, daemon=True)
    simulator.start()
    try:
        if valid:
            assert mayhem.switch(port)
        else:
            with pytest.raises(RuntimeError):
                mayhem.switch(port)
    finally:
        done.set()
        simulator.join(timeout=2)
        os.close(master)
        os.close(slave)
    assert received == ([b"info\r", b"hackrf\r"] if valid else [b"info\r"])


def test_missing_or_changed_serial_port(tmp_path):
    port = tmp_path / "not-a-port"
    assert not mayhem.switch(port)
    port.touch()
    with pytest.raises(OSError):
        mayhem.switch(port)


def test_adapter_framing_disconnect_and_recovery(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    path = "rx"
    monkeypatch.setattr(connector, "SOCKET", path)
    adapter = connector.Adapter()
    adapter.server.settimeout(0.05)
    req = radio.sweep_request([radio.BANDS["ism868"]])
    try:
        with pytest.raises(ConnectionError):
            adapter.capture(req)
        with socket.socket(socket.AF_UNIX) as link:
            link.connect(path)
            link.sendall(struct.pack("!i", -6) + b"unplug")
            with pytest.raises(ConnectionError, match="unplug"):
                adapter.capture(req)
            assert json.loads(link.recv(2048)) == req
        assert adapter.link is None
        for wrong in [0, -8192, connector.MAX_DATA + 1]:
            with socket.socket(socket.AF_UNIX) as link:
                link.connect(path)
                link.sendall(struct.pack("!i", wrong))
                with pytest.raises(ConnectionError):
                    adapter.capture(req)
                assert adapter.link is None
        with socket.socket(socket.AF_UNIX) as link:
            link.connect(path)
            link.sendall(struct.pack("!i", 6) + b"passed")
            assert adapter.capture(req) == b"passed"
            assert json.loads(link.recv(2048)) == req
    finally:
        adapter.close()
        adapter.server.close()
        Path(path).unlink(missing_ok=True)
    with pytest.raises(ConnectionError):
        connector.read_exact(io.BytesIO(b"abc"), 7)


def test_missing_burst_storage_guard(monkeypatch, tmp_path):
    monkeypatch.setattr(radio, "DATA", tmp_path)
    monkeypatch.setattr(radio, "DETECTION", tmp_path)
    monkeypatch.setenv("SDR_TRANSPORT", "direct")
    rx = radio.Receiver(threading.Event())
    monkeypatch.setattr(radio, "MIN_FREE", 1 << 60)
    with pytest.raises(OSError, match="místa"):
        rx.check_storage()
    monkeypatch.setattr(radio, "MIN_FREE", 0)
    monkeypatch.setattr(radio, "MAX_QUEUE", 1)
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / "pending.npz").touch()
    with pytest.raises(OSError, match="plná"):
        rx.check_storage()


def test_replay_activity_before_first_closed_window(monkeypatch, tmp_path):
    monkeypatch.setattr(radio, "SOURCE", "replay")
    monkeypatch.setenv("SDR_REPLAY", str(tmp_path / "placeholder"))
    rx = radio.Receiver(threading.Event())

    def replay(*args):
        axis = radio.HISTORY.axis()
        yield 100, axis, axis * 0
        assert time.time() - rx.state()["last"] < 1
        assert not rx.state().get("ended")
        rx.stop_event.set()
        yield 101, axis, axis * 0

    monkeypatch.setattr(radio, "csv_frames", replay)
    rx.replay()
    assert rx.state()["transport"] == "replay"
