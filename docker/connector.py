"""Private, bidirectional container pipe. No network listener or Docker socket mount."""

import json
import socket
import struct
import sys
from pathlib import Path

from device import MAX_DATA, SOCKET, validate_request


def read_exact(reader, n):
    data = reader.read(n)
    if not data or len(data) != n:
        raise ConnectionError("USB adaptér odpojen")
    return data


class Adapter:
    def __init__(self):
        self.server = socket.socket(socket.AF_UNIX)
        Path(SOCKET).unlink(missing_ok=True)
        self.server.bind(SOCKET)
        self.server.listen(1)
        self.server.settimeout(2)
        self.link = None

    def close(self):
        if self.link:
            self.link.close()
            self.link = None

    def capture(self, req):
        validate_request(req)
        try:
            if self.link is None:
                try:
                    self.link, _ = self.server.accept()
                except TimeoutError:
                    raise ConnectionError("Čekám na USB adaptér na Macu") from None
                self.link.settimeout(18)
            self.link.sendall(json.dumps(req).encode() + b"\n")
            with self.link.makefile("rb") as reader:
                (size,) = struct.unpack("!i", read_exact(reader, 4))
                if not 0 < size <= MAX_DATA:
                    if -1024 <= size < 0:
                        raise ConnectionError(read_exact(reader, -size).decode("utf-8", "replace"))
                    raise ConnectionError("Chybná délka bloku")
                return read_exact(reader, size)
        except (ValueError, OSError):
            self.close()
            raise


def relay():
    """Forward commands to macOS and return just the requested samples."""
    with socket.socket(socket.AF_UNIX) as link:
        link.connect(SOCKET)
        with link.makefile("rb") as reader:
            while line := reader.readline(1025):
                if len(line) > 1024:
                    raise ValueError("Chybná velikost požadavku")
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
                prefix = read_exact(sys.stdin.buffer, 4)
                (size,) = struct.unpack("!i", prefix)
                if not -1024 <= size <= MAX_DATA:
                    raise ValueError("Chybná velikost odpovědi")
                link.sendall(prefix + read_exact(sys.stdin.buffer, abs(size)))


if __name__ == "__main__":
    try:
        relay()
    except (OSError, ValueError) as err:
        print(err, file=sys.stderr)
        sys.exit(1)
