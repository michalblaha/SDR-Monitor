"""One physical pass of all profiles inside the built scanner image."""

import threading
import time

import numpy as np
from radio import BANDS, Receiver

receiver = Receiver(threading.Event())
if receiver.adapter:
    receiver.adapter.server.settimeout(30)
for group in [("ism433", "ism868"), ("vhf",), ("wifi24",), ("wifi5",), ("wide",)]:
    started = time.monotonic()
    results = receiver.capture([BANDS[key] for key in group])
    for key in group:
        axis, power = results[key]
        b = BANDS[key]
        assert power.shape == (b.sweeps, len(axis))
        assert np.isfinite(power).all()
        assert b.low * 1e6 <= axis[0] < axis[-1] < b.high * 1e6
        print(
            key,
            power.shape,
            float(np.median(power)),
            float(power.max()),
            round(time.monotonic() - started, 2),
            flush=True,
        )
