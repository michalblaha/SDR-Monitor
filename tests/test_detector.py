import detector
import numpy as np
import pyarrow.parquet as pq
import pytest
import radio
from common import read_json
from detector import detect
from device import validate_request
from radio import BANDS, command, decode_samples, parse_binary, sweep_request

T = 1_798_070_400
AXIS = np.arange(60) * 10000 + 868000000


def levels(n=12):
    return np.full((n, len(AXIS)), -85, dtype=np.float32)


def observe(state, tick, power=None, expected=None, daytime=None, period=2):
    if power is None:
        power = levels()
    report, _ = detect(
        T + 60 * tick,
        AXIS,
        power,
        state,
        daytime if daytime is not None else {},
        expected or len(power),
        period,
        60,
    )
    return report


def learn(power=None):
    state = {}
    for i in range(6):
        assert not observe(state, i, power)["candidates"]
    return state


def test_repeated_rise_and_profile_not_poisoned():
    state = learn()
    p = levels()
    p[:, 10:13] += 23
    for i in range(6, 24):
        r = observe(state, i, p)
        assert len(r["candidates"]) == 1
        e = r["candidates"][0]
        assert e["kind"] == "rise" and e["width_khz"] == 30
        assert e["delta_db"] == 23 and e["severity"] == "high"
    assert not observe(state, 24)["candidates"]


def test_short_burst_and_incomplete_sweeps():
    state = learn()
    p = levels()
    p[:2, 4] += 29
    assert not observe(state, 6, p)["candidates"]
    p[:4, 4] += 23
    assert observe(state, 7, p)["candidates"][0]["kind"] == "activity"
    p = levels() + 18
    r = observe(state, 8, p, expected=64)
    assert not r["valid"] and not r["candidates"]


def test_sparse_scan_needs_confirmation():
    state = learn()
    p = levels(5)
    p[:, 18] += 23
    assert not observe(state, 6, p)["candidates"]
    assert observe(state, 7, p)["candidates"][0]["kind"] == "rise"
    assert not observe(state, 10, p)["candidates"]


def test_sustained_noise_and_gap():
    state = learn()
    for i in (6, 7, 8, 10, 11, 12, 13):
        assert not observe(state, i, levels() + 10)["candidates"]
    noise = observe(state, 14, levels() + 10)["candidates"]
    assert len(noise) == 1 and noise[0]["kind"] == "noise" and noise[0]["seconds"] == 300
    assert not observe(state, 15)["candidates"]


def test_disappearing_carrier():
    p = levels()
    p[:, 27] += 25
    state = learn(p)
    assert not observe(state, 6)["candidates"]
    assert not observe(state, 7)["candidates"]
    assert observe(state, 8)["candidates"][0]["kind"] == "missing"


def test_profile_uses_previous_local_days():
    profile, daytime = {}, {}
    for day in range(9):
        r = observe(profile, day * 1440, daytime=daytime)
    assert r["same_hour_days"] >= 2 and not r["training"]
    assert len(daytime["days"]) == 7


def test_binary_non_contiguous_blocks_and_bad_payload():
    bands = [BANDS["ism433"], BANDS["ism868"]]
    width = bands[0].bins_in_block
    record = np.dtype([("len", "<u4"), ("lo", "<u8"), ("hi", "<u8"), ("db", "<f4", (width,))])
    data = np.zeros(8, record)
    data["len"] = 16 + width * 4
    data["lo"] = np.array([430, 440, 435, 445, 863, 873, 868, 878]) * 1_000_000
    data["hi"] = data["lo"] + 5_000_000
    data["db"] = np.arange(-88, -80)[:, None]
    result = parse_binary(data.tobytes(), bands)
    a, p = result["ism433"]
    assert 440.49e6 < a[-1] < 440.5e6 and p[0, -1] == -87
    assert sweep_request(bands)["ranges"][0] == [430, 441]
    validate_request(sweep_request(bands))
    a, p = result["ism868"]
    assert p[0, 0] == -84 and p[0, -1] == -82 and a[-1] < 870e6
    with pytest.raises(ValueError):
        parse_binary(data.tobytes()[:-1], bands)
    with pytest.raises(ValueError):
        parse_binary(b"", bands)


def test_rx_command_bounds_and_iq():
    bands = [BANDS["ism868"]]
    req = sweep_request(bands)
    assert validate_request(req) > 0
    for v in [
        dict(sweeps=-1),
        dict(ranges=[[1, 6600]]),
        dict(tx=True),
        dict(samples=99999),
        dict(lna=19),
        dict(vga=65),
        dict(ranges=[[1, 6000]], sweeps=128),
    ]:
        with pytest.raises(ValueError):
            validate_request(dict(req, **v))
    args = command(bands)
    assert (
        args[0] == "hackrf_sweep"
        and args[args.index("-p") + 1] == "0"
        and args[args.index("-a") + 1] == "0"
    )
    n = req["samples"]
    blocks = np.zeros(2, dtype=[("magic", "<u2"), ("hz", "<u8"), ("iq", "i1", (n, 2))])
    blocks["hz"] = [863_000_000, 868_000_000]
    blocks["magic"] = 0x7F7F
    k = 5 * n // 8 + 1 + 80
    phase = np.arange(n) * 2 * np.pi * k / n
    blocks["iq"][:, :, 0] = np.rint(64 * np.cos(phase))
    blocks["iq"][:, :, 1] = np.rint(64 * np.sin(phase))
    axis, power = decode_samples(blocks.tobytes(), bands)["ism868"]
    assert np.argmax(power[0]) == 80
    assert power.max() == pytest.approx(-12.04, abs=0.08)
    assert len(axis) == len(power[0])


def test_files_and_idempotent_profile(monkeypatch, tmp_path):
    for name in ("in", "out", "profiles"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(radio, "DETECTION", tmp_path)
    for var, folder in (("INBOX", "in"), ("OUTBOX", "out"), ("PROFILES", "profiles")):
        monkeypatch.setattr(detector, var, tmp_path / folder)
    radio.emit("ism868", AXIS, levels(), T, T + 2, 12)
    assert detector.drain(T + 10)[0] == 0
    assert detector.drain(T + 61)[0] == 1
    marker = next((tmp_path / "out").glob("*.json"))
    assert read_json(marker)["sweeps"] == 12
    minute = pq.read_table(marker.with_suffix(".parquet"))
    assert len(minute) == 60 and minute["median_db10"][0].as_py() == -850
    radio.emit("ism868", AXIS, levels(), T, T + 2, 12)
    detector.drain(T + 61)
    assert len(list((tmp_path / "out").glob("*.json"))) == 1
    profile = list((tmp_path / "profiles").glob("*.npz"))
    saved = detector.profiles(next(x for x in profile if "-hour" not in x.name))
    assert int(saved["count"]) == 1


def test_wide_survey_needs_both_sweeps_and_two_surveys():
    state = learn(levels(2))
    p = levels(2)
    p[0, 12] += 35
    assert not observe(state, 6, p, period=300)["candidates"]
    p[1, 12] += 35
    assert not observe(state, 11, p, period=300)["candidates"]
    assert observe(state, 16, p, period=300)["candidates"][0]["hits"] == 2
    assert not observe(state, 27, p, period=300)["candidates"]
