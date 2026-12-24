"""Reconcile the project sweep CSV with its independent spectrum summary."""

import csv
from itertools import groupby
from pathlib import Path

import numpy as np
from common import slots
from detector import detect
from radio import HISTORY, csv_frames


def check():
    history = csv_frames(Path("sweep-10min.csv"), HISTORY)
    with open("sweep-summary.csv") as f:
        summary = list(csv.DictReader(f))
    peak = np.array([float(row["Peak_dB"]) for row in summary])
    maximum = np.full_like(peak, -np.inf)
    state, daytime = {}, {}
    samples, windows, signals = 0, 0, 0
    for stamp, part in groupby(history, key=lambda x: slots(x[0], 60)):
        batch = list(part)
        axis = batch[0][1]
        power = np.stack([r[2] for r in batch])
        maximum = np.maximum(maximum, power.max(axis=0))
        result, _ = detect(stamp, axis, power, state, daytime, len(batch), 60)
        samples += len(power)
        signals += len(result["candidates"])
        windows += 1
        print(stamp, len(batch), result["noise_db"], len(result["candidates"]), flush=True)
    matched = np.isclose(maximum, peak, atol=0.01, rtol=0.0)
    match = float(matched.mean())
    for i in np.flatnonzero(~matched)[:10]:
        r = summary[i]
        print(
            f"CSV {r['Frequency_MHz']} MHz, {r['Samples']} samples, peak at {r['Peak_time_CET']}, "
            f"summary {peak[i]:.2f}, complete sweeps {maximum[i]:.2f}"
        )
    assert all(int(summary[i]["Samples"]) > samples for i in np.flatnonzero(~matched))
    print(
        f"{samples} complete sweeps, {windows} windows, {len(peak)} bins, peak match {match:.4%}, {signals} candidates"
    )
    assert samples == 4991 and windows == 11 and match > 0.9999


if __name__ == "__main__":
    check()
