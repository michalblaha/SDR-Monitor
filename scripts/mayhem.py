"""Switch only a verified PortaPack Mayhem CLI to HackRF USB mode."""

import os
import select
import termios
import time
import tty
from pathlib import Path


def switch(port="/dev/cu.usbmodemTransceiver1"):
    if not Path(port).exists():
        return False
    fd = os.open(port, os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY)
    old = None
    try:
        old = termios.tcgetattr(fd)
        tty.setraw(fd)
        time.sleep(0.35)
        termios.tcflush(fd, termios.TCIFLUSH)
        os.write(fd, b"info\r")
        end = time.monotonic() + 3
        reply = bytearray()
        while time.monotonic() < end and len(reply) < 8192:
            if select.select([fd], [], [], 0.1)[0]:
                part = os.read(fd, 1024)
                if not part:
                    break
                reply += part
                if b"Mayhem Version:" in reply and reply.endswith(b"ch> "):
                    break
        if not all(word in reply for word in (b"PortaPack", b"Mayhem Version:", b"HackRF One")):
            raise RuntimeError("Port neodpovídá PortaPack Mayhem s HackRF One")
        print("Mayhem ověřen, přepínám do režimu HackRF.", flush=True)
        os.write(fd, b"hackrf\r")
        time.sleep(0.5)
        return True
    except termios.error as exc:
        raise OSError("Sériové rozhraní PortaPacku není dostupné") from exc
    finally:
        try:
            if old is not None:
                termios.tcsetattr(fd, termios.TCSANOW, old)
        except termios.error:
            pass  # The serial interface disappears after a successful switch.
        os.close(fd)


if __name__ == "__main__":
    switch()
