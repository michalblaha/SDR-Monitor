"""Bounded local tools for explicit RAW attachments. No model-supplied paths or code."""

import json
import os
import re
from contextlib import closing

import numpy as np
import rtl_decode
from event_iq import describe, open_regular
from radio import MHZ

ARCHIVE = re.compile(r"/iq/([1-9][0-9]{0,17})/(sweep|capture)\.cs8")
IMPORT = re.compile(r"/imports/([A-Za-z0-9][A-Za-z0-9_.-]{0,96}\.(?:cs8|iq|raw))")
INLINE = re.compile(r"""(?<![\w/])/(?:iq|imports)/[^\s,;!?"'`<>\[\]()]+""")
LIMIT = 64 * 1024**2


def paths(question, supplied):
    if isinstance(supplied, str):
        supplied = [v.strip() for v in supplied.splitlines() if v.strip()]
    if not isinstance(supplied, list) or not all(isinstance(v, str) for v in supplied):
        raise ValueError("Neplatný seznam cest RAW.")
    found = list(dict.fromkeys([*supplied, *(v.rstrip(".:") for v in INLINE.findall(question))]))
    if len(found) > 4:
        raise ValueError("Vyberte nejvýše čtyři soubory RAW.")
    if any(not (ARCHIVE.fullmatch(v) or IMPORT.fullmatch(v)) for v in found):
        raise ValueError(
            "Použijte cestu /iq/číslo/sweep.cs8, /iq/číslo/capture.cs8 nebo /imports/název.cs8."
        )
    return found


def source(archive, path):
    match = ARCHIVE.fullmatch(path)
    if match:
        key, kind = int(match[1]), match[2]
        meta = archive.info(key)
        if not meta or path not in meta["files"]:
            raise ValueError("Záznam RAW není dostupný nebo vypršel.")
        data = dict(
            path=path,
            kind=kind,
            event_id=key,
            expires=meta["expires"],
            event_start=meta["start"],
            target_mhz=meta["frequency_mhz"],
        )
        if kind == "capture":
            data.update(meta["capture"])
        else:
            data.update(
                sweeps=meta["sweeps"],
                samples_per_block=meta["samples_per_block"],
                sample_rate_hz=meta["sweep_rate_hz"],
            )
        return data
    match = IMPORT.fullmatch(path)
    if not match or archive.imports is None:
        raise ValueError("Nepovolená cesta RAW.")
    file = archive.imports / match[1]
    with open_regular(file) as raw:
        st = os.fstat(raw.fileno())
        if not 512 <= st.st_size <= LIMIT or st.st_size % 2:
            raise ValueError("RAW musí mít sudý počet bajtů od 512 B do 64 MiB.")
    try:
        with open_regular(file.with_name(file.name + ".json")) as sidecar:
            blob = sidecar.read(4097)
            if len(blob) > 4096:
                raise ValueError()
            metadata = json.loads(blob)
        rate, center = metadata["sample_rate_hz"], metadata["center_hz"]
        if (
            type(rate) is not int
            or type(center) is not int
            or not 1 <= rate <= 100 * MHZ
            or not 0 <= center <= 100_000 * MHZ
            or metadata.get("format", "cs8") != "cs8"
        ):
            raise ValueError()
    except (ValueError, TypeError, KeyError, RecursionError) as err:
        raise ValueError(
            "K RAW chybí platný soubor .json se sample_rate_hz a center_hz (formát cs8)."
        ) from err
    return dict(
        path=path,
        kind="import",
        sample_rate_hz=rate,
        center_hz=center,
        samples=st.st_size // 2,
        modified_ns=st.st_mtime_ns,
    )


def continuous(data, samples, plan):
    rate, center = data["sample_rate_hz"], data["center_hz"]
    n = min(plan["fft"], 1 << (len(samples).bit_length() - 1))
    count = len(samples) // n
    blocks = samples[: count * n].reshape(count, n, 2)
    window = np.hanning(n).astype("f4")
    axis = center + np.fft.fftshift(np.fft.fftfreq(n, 1 / rate))
    target = plan["center_hz"] or round((data.get("target_mhz") or center / MHZ) * MHZ)
    span = plan["span_hz"] or rate
    if not plan["span_hz"]:
        target = center
    a, b = np.searchsorted(axis, [target - span / 2, target + span / 2], side="left")
    if a >= b:
        raise ValueError("Vybraný výřez neleží v záznamu.")
    summed = np.zeros(b - a)
    maxima = []
    frequencies = []
    clipped = 0
    for i in range(0, count, max(1, 262144 // n)):
        pair = blocks[i : i + max(1, 262144 // n)]
        clipped += int(np.count_nonzero((pair == -128) | (pair == 127)))
        wave = (pair[..., 0] + 1j * pair[..., 1]).astype("complex64")
        wave -= wave.mean(axis=1, keepdims=True)
        fft = np.fft.fftshift(np.fft.fft(wave * window, axis=1), axes=1)[:, a:b]
        power = np.abs(fft / (128 * window.sum())) ** 2
        summed += power.sum(axis=0, dtype="f8")
        maxima.extend(power.max(axis=1))
        frequencies.extend(axis[a:b][power.argmax(axis=1)])
    mean = summed / count

    def db(value):
        return round(float(10 * np.log10(max(1e-16, value))), 2)

    profile = axis[a:b]
    order = np.argsort(mean)[::-1]
    peaks = []
    for j in order:
        if len(peaks) >= 5 or mean[j] <= 0:
            break
        if all(abs(int(j) - k) > 3 for k in peaks):
            peaks.append(int(j))
    span90 = None
    if summed.sum() > 0:
        lo, hi = np.searchsorted(np.cumsum(summed), summed.sum() * np.array([0.05, 0.95]))
        span90 = round(float(profile[hi] - profile[lo] + rate / n))
    return dict(
        fft=n,
        fft_count=count,
        step_hz=round(rate / n, 3),
        range_hz=[round(float(profile[0])), round(float(profile[-1]))],
        peaks_hz_dbfs=[[round(float(profile[j])), db(mean[j])] for j in peaks],
        median_spectrum_dbfs=db(np.median(mean)),
        power_span90_hz=span90,
        peak_dbfs_p10_p50_p90=[db(v) for v in np.percentile(maxima, [10, 50, 90])],
        clipping_fraction=round(clipped / (2 * count * n), 8),
        trend=[
            dict(peak_hz=round(float(np.median(f))), median_max_dbfs=db(np.median(m)))
            for f, m in zip(
                np.array_split(frequencies, min(count, plan["segments"])),
                np.array_split(maxima, min(count, plan["segments"])),
                strict=True,
            )
        ],
    )


def compute(archive, data, plan):
    path = data["path"]
    if source(archive, path) != data:
        raise ValueError("Záznam se mezitím změnil.")
    key = data.get("event_id")
    if data["kind"] == "sweep":
        frames = archive.frames(key)
        meta = archive.info(key)
        if not meta:
            raise ValueError("Platnost záznamu skončila.")
        result = describe(meta, frames)
        # Preserve acquisition boundaries when calculating a trend over disjoint sweeps.
        trend = []
        for indices in np.array_split(np.arange(len(frames)), min(len(frames), plan["segments"])):
            part = describe(meta, [frames[i] for i in indices])
            trend.append({k: part[k] for k in ("peak_db", "median_db", "sweeps", "measured_mhz")})
        result["trend"] = trend
    else:
        if key:
            file = archive.open_file(key, "capture.cs8")
        else:
            file = open_regular(archive.imports / IMPORT.fullmatch(path)[1])
        with closing(file):
            size = 2 * data["samples"]
            if not 512 <= size <= LIMIT:
                raise ValueError("Neplatný rozsah vzorků.")
            raw = file.read(size + 1)
            if len(raw) != size:
                raise ValueError("Změna délky záznamu.")
        samples = np.frombuffer(raw, "i1").reshape(-1, 2)
        result = continuous(data, samples, plan)
        if key:
            info = archive.info(key)
            if info and "rtl_433" in info:
                result["rtl_433"] = info["rtl_433"]
        elif result["peaks_hz_dbfs"]:
            # An import has no historical baseline. Use contrast in the requested slice.
            peak, power = result["peaks_hz_dbfs"][0]
            if power >= result["median_spectrum_dbfs"] + 15:
                result["rtl_433"] = rtl_decode.verify(
                    samples, data["sample_rate_hz"], data["center_hz"], peak
                )
    if source(archive, path) != data:
        raise ValueError("Záznam se mezitím změnil.")
    return result


def calculate(archive, sources, plan):
    results = []
    for item in sources:
        try:
            result = compute(archive, item, plan)
        except (ValueError, OSError, KeyError, IndexError):
            result = {"error": "Záznam vypršel, změnil se nebo neobsahuje zvolený výřez."}
        results.append({"path": item["path"], **result})
    return {"plan": plan, "files": results}
