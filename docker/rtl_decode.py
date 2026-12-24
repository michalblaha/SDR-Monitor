"""Offline rtl_433 verification of one channel in a continuous cs8 recording."""

import json
import subprocess
from collections import Counter

import numpy as np

MAX_SAMPLES = 2_000_000


def channel(samples, rate, offset):
    """Mix to baseband, low-pass before decimation, convert signed IQ to cu8."""
    step = max(1, rate // 250_000)
    # Fold the mixer into a windowed-sinc FIR. Only evaluate retained outputs.
    taps = 8 * step + 1
    t = np.arange(taps)
    lowpass = np.sinc(0.8 * (t - taps // 2) / step) * np.hamming(taps)
    omega = -2j * np.pi * offset / rate
    kernel = (lowpass / lowpass.sum() * np.exp(omega * t)).astype("complex64")
    count = min(MAX_SAMPLES, max(0, 1 + (len(samples) - taps) // step))
    out = np.empty((count, 2), dtype="uint8")
    batch = max(1, 262144 // step)
    for i in range(0, count, batch):
        j = min(i + batch, count)
        pairs = samples[i * step : (j - 1) * step + taps]
        wave = pairs[:, 0] + np.complex64(1j) * pairs[:, 1]
        windows = np.lib.stride_tricks.sliding_window_view(wave, taps)[::step]
        baseband = np.einsum("ij,j->i", windows, kernel)
        baseband *= np.exp(omega * step * np.arange(i, j))
        out[i:j] = np.clip(np.rint(baseband.view("f4").reshape(-1, 2)) + 128, 0, 255)
    return out.tobytes(), round(rate / step)


def verify(samples, rate, center, target):
    # rtl_433 represents frequency in uint32 Hz. File mode needs no tuner.
    if rate < 50_000 or abs(target - center) * 2 >= rate:
        return {"status": "unsupported"}
    raw, output_rate = channel(samples, rate, target - center)
    summary = dict(center_hz=target, sample_rate_hz=output_rate, samples=len(raw) // 2)
    if not raw:
        return dict(summary, status="too_short")
    cmd = ["rtl_433", "-c", "/dev/null", "-s", str(output_rate)]
    if 0 < target <= 4294967295:
        cmd.extend(["-f", str(target)])
    cmd.extend(["-F", "json", "-r", "cu8:-"])
    try:
        run = subprocess.run(
            cmd, input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, check=True
        )
    except subprocess.TimeoutExpired:
        return dict(summary, status="timeout")
    except (OSError, subprocess.CalledProcessError):
        return dict(summary, status="error")
    # Keep only protocol names and counts. Never publish device IDs or payloads.
    models = Counter()
    for line in run.stdout.splitlines():
        try:
            item = json.loads(line)
        except (ValueError, RecursionError):
            continue
        model = item.get("model") if isinstance(item, dict) else None
        if isinstance(model, str) and 0 < len(model) <= 80 and model.isprintable():
            models[model] += 1
    return dict(
        summary,
        status="decoded" if models else "no_match",
        messages=models.total(),
        models=dict(models.most_common(5)),
    )
