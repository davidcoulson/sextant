"""Calibration corrections written into Bermuda as rssi offsets
(tuning calibration_target = "bermuda"), and the reset path back."""

import asyncio

import math

import pytest

import sextant
from sextant import bermuda_source
from sextant import calibration as cal_mod
from sextant import storage as st
from conftest import make_hass


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _layout(target="bermuda", corrections=None):
    recs = [{"entity_id": "kitchen_rrn00_aaaa01", "cords": {"x": 0, "y": 0}},
            {"entity_id": "office_rrn00_aaaa02", "cords": {"x": 500, "y": 0}},
            {"entity_id": "unlinked_rrn00_ffff00", "cords": {"x": 0, "y": 500}}]
    for r in recs:
        if corrections and r["entity_id"] in corrections:
            r["correction"] = corrections[r["entity_id"]]
    return {"floor": [{"name": "F", "scale": 100.0, "receivers": recs, "zones": [], "subzones": []}],
            "tuning": {"calibration_target": target}}


class _FakeBermuda:
    """Stands in for bermuda_source's offset/scanner helpers."""

    def __init__(self, offsets=None, attenuation=3.0, supported=True):
        self.offsets = dict(offsets or {})
        self.attenuation = attenuation
        self.supported = supported
        self.writes = []

    def install(self, monkeypatch):
        monkeypatch.setattr(bermuda_source, "async_get_rssi_offsets",
                            lambda hass: {"offsets": dict(self.offsets), "attenuation": self.attenuation, "ref_power": -55.0} if self.supported else None)
        monkeypatch.setattr(bermuda_source, "async_get_scanner_addresses_by_slug",
                            lambda hass: {"kitchen_rrn00_aaaa01": "aa:aa:aa:aa:aa:01", "office_rrn00_aaaa02": "aa:aa:aa:aa:aa:02"} if self.supported else None)

        def _set(hass, updates):
            self.writes.append(dict(updates))
            self.offsets.update({k.lower(): v for k, v in updates.items()})
            return dict(self.offsets)
        monkeypatch.setattr(bermuda_source, "async_set_rssi_offsets", _set)
        return self


def _result(corrections):
    return {"floor": "F", "receivers": corrections, "pairs_used": 9,
            "error_factor_before": 1.4, "error_factor_after": 1.1}


def _apply(hass, result):
    """Write a solve's result to floor F, as api.apply_corrections does: how many were updated."""
    async def write():
        async with st.LAYOUT_LOCK:
            layout = st.get_layout_for_edit(hass)
            return (await cal_mod._write_floor_corrections(hass, layout, layout["floor"][0], result, auto=False))[0]
    return run(write())


def test_target_bermuda_writes_offsets_and_clears_multipliers(monkeypatch, tmp_path):
    hass = make_hass(tmp_path)
    run(st.save_layout(hass, _layout(corrections={"kitchen_rrn00_aaaa01": 0.9})))
    fake = _FakeBermuda(offsets={"aa:aa:aa:aa:aa:01": 1.0}).install(monkeypatch)
    result = _result({"kitchen_rrn00_aaaa01": 0.5, "office_rrn00_aaaa02": 2.0,
                                   "unlinked_rrn00_ffff00": 0.7})

    updated = _apply(hass, result)

    # c=0.5 -> -30*log10(0.5) = +9.03 dB added to the existing 1.0; c=2.0 -> -9.03 from 0.
    assert updated == 2
    assert fake.writes == [{"aa:aa:aa:aa:aa:01": round(1.0 - 30 * math.log10(0.5), 1),
                            "aa:aa:aa:aa:aa:02": round(-30 * math.log10(2.0), 1)}]
    saved = st.get_layout(hass)
    floor = saved["floor"][0]
    # No multiplier survives in the layout (it would apply twice), the
    # unlinked receiver is simply skipped, and Bermuda's prior values are kept.
    assert all("correction" not in r for r in floor["receivers"])
    assert floor["calibration"]["target"] == "bermuda"
    assert saved["bermuda_offset_base"] == {"aa:aa:aa:aa:aa:01": 1.0, "aa:aa:aa:aa:aa:02": 0.0}


def test_target_bermuda_leaves_a_proxy_out_of_calibration_alone(monkeypatch, tmp_path):
    """A proxy with calibrate: false gets no Bermuda offset, and keeps the
    multiplier the user gave it - clearing multipliers is only right for the
    proxies whose correction just moved into Bermuda."""
    hass = make_hass(tmp_path)
    lay = _layout(corrections={"kitchen_rrn00_aaaa01": 1.3, "office_rrn00_aaaa02": 0.9})
    lay["floor"][0]["receivers"][0]["calibrate"] = False
    run(st.save_layout(hass, lay))
    fake = _FakeBermuda().install(monkeypatch)
    result = _result({"kitchen_rrn00_aaaa01": 0.5, "office_rrn00_aaaa02": 2.0})

    updated = _apply(hass, result)

    assert updated == 1
    assert fake.writes == [{"aa:aa:aa:aa:aa:02": round(-30 * math.log10(2.0), 1)}]
    recs = {r["entity_id"]: r for r in st.get_layout(hass)["floor"][0]["receivers"]}
    assert recs["kitchen_rrn00_aaaa01"]["correction"] == 1.3, "the user's own multiplier survives"
    assert "correction" not in recs["office_rrn00_aaaa02"], "its correction moved into Bermuda"


def test_target_bermuda_accumulates_and_ignores_tiny_residuals(monkeypatch, tmp_path):
    hass = make_hass(tmp_path)
    run(st.save_layout(hass, _layout()))
    fake = _FakeBermuda(offsets={"aa:aa:aa:aa:aa:01": 9.0}).install(monkeypatch)
    # The next solve sees samples that already carry +9 dB, so it fits a
    # residual: 0.8 adds 2.9 dB on top; a 1.01 residual (0.13 dB) is noise.
    result = _result({"kitchen_rrn00_aaaa01": 0.8, "office_rrn00_aaaa02": 1.01})
    _apply(hass, result)
    assert fake.writes == [{"aa:aa:aa:aa:aa:01": round(9.0 - 30 * math.log10(0.8), 1)}]
    # The base only records a scanner the first time Sextant touches it.
    assert st.get_layout(hass)["bermuda_offset_base"] == {"aa:aa:aa:aa:aa:01": 9.0}


def test_target_bermuda_refuses_without_the_api(monkeypatch, tmp_path):
    import pytest

    hass = make_hass(tmp_path)
    run(st.save_layout(hass, _layout()))
    _FakeBermuda(supported=False).install(monkeypatch)
    result = _result({"kitchen_rrn00_aaaa01": 0.5})
    with pytest.raises(ValueError, match="rssi_offsets API"):
        _apply(hass, result)
    # Nothing was written and the layout is untouched.
    assert "calibration" not in st.get_layout(hass)["floor"][0]


def test_target_sextant_is_unchanged_and_the_default(monkeypatch, tmp_path):
    hass = make_hass(tmp_path)
    layout = _layout(target="sextant"); layout.pop("tuning")
    run(st.save_layout(hass, layout))
    fake = _FakeBermuda().install(monkeypatch)
    result = _result({"kitchen_rrn00_aaaa01": 0.5, "office_rrn00_aaaa02": 2.0})
    assert _apply(hass, result) == 2
    floor = st.get_layout(hass)["floor"][0]
    assert floor["receivers"][0]["correction"] == 0.5 and floor["receivers"][1]["correction"] == 2.0
    assert floor["calibration"]["target"] == "sextant"
    assert fake.writes == []


def test_reset_restores_bermudas_prior_offsets(monkeypatch, tmp_path):
    hass = make_hass(tmp_path)
    run(st.save_layout(hass, _layout()))
    fake = _FakeBermuda(offsets={"aa:aa:aa:aa:aa:01": 1.0}).install(monkeypatch)
    result = _result({"kitchen_rrn00_aaaa01": 0.5, "office_rrn00_aaaa02": 2.0})
    _apply(hass, result)

    removed = run(cal_mod.reset_corrections(hass, "F"))

    assert removed == 2
    assert fake.writes[-1] == {"aa:aa:aa:aa:aa:01": 1.0, "aa:aa:aa:aa:aa:02": 0.0}
    saved = st.get_layout(hass)
    assert "bermuda_offset_base" not in saved
    assert "calibration" not in saved["floor"][0]


def test_calibration_target_tuning_is_validated():
    assert sextant._tuning({"tuning": {"calibration_target": "bermuda"}}, "calibration_target") == "bermuda"
    assert sextant._tuning({"tuning": {"calibration_target": "mars"}}, "calibration_target") == "sextant"
    assert cal_mod._calibration_target({"tuning": {"calibration_target": "bermuda"}}) == "bermuda"
    assert cal_mod._calibration_target({}) == "sextant"
    assert cal_mod._calibration_target("junk") == "sextant"


def test_calibration_target_reads_pre_rename_bps_value():
    from sextant.calibration import _calibration_target
    assert _calibration_target({"tuning": {"calibration_target": "bps"}}) == "sextant"
    assert _calibration_target({"tuning": {"calibration_target": "bermuda"}}) == "bermuda"
    assert _calibration_target({}) == "sextant"


def test_a_reset_bermuda_cannot_do_keeps_the_offsets_to_go_back_to(monkeypatch, tmp_path, caplog):
    """Bermuda still names its scanners but no longer takes offsets (another build): the offsets Sextant wrote stay
    in it, so what was there before must stay in the layout, or no later reset could put it back."""
    hass = make_hass(tmp_path)
    run(st.save_layout(hass, _layout(target="sextant", corrections={"unlinked_rrn00_ffff00": 1.2})))
    lay = st.get_layout_for_edit(hass)
    lay["tuning"]["calibration_target"] = "bermuda"
    run(st.save_layout(hass, lay))
    fake = _FakeBermuda(offsets={"aa:aa:aa:aa:aa:01": 1.0}).install(monkeypatch)
    _apply(hass, _result({"kitchen_rrn00_aaaa01": 0.5, "office_rrn00_aaaa02": 2.0}))
    base = {"aa:aa:aa:aa:aa:01": 1.0, "aa:aa:aa:aa:aa:02": 0.0}
    assert st.get_layout(hass)["bermuda_offset_base"] == base
    written = dict(fake.offsets)

    with monkeypatch.context() as other_build:
        other_build.setattr(bermuda_source, "async_set_rssi_offsets", lambda hass, updates: None)
        assert run(cal_mod.reset_corrections(hass, "F")) == 0, "nothing was restored, and it does not say so"
    assert fake.offsets == written and st.get_layout(hass)["bermuda_offset_base"] == base
    assert "calibration" in st.get_layout(hass)["floor"][0], "the floor still says its offsets are in Bermuda"
    assert "could not" in caplog.text

    assert run(cal_mod.reset_corrections(hass, "F")) == 2   # the build that takes offsets is back
    assert fake.offsets == base and "bermuda_offset_base" not in st.get_layout(hass)
    assert "calibration" not in st.get_layout(hass)["floor"][0]


def test_an_apply_bermuda_did_not_take_is_refused_and_not_announced(monkeypatch, tmp_path):
    """Support went between the check and the write (the save in between waits)."""
    hass = make_hass(tmp_path)
    run(st.save_layout(hass, _layout()))
    _FakeBermuda().install(monkeypatch)
    monkeypatch.setattr(bermuda_source, "async_set_rssi_offsets", lambda hass, updates: None)
    with pytest.raises(ValueError, match="no offset reached Bermuda") as refused:
        _apply(hass, _result({"kitchen_rrn00_aaaa01": 0.5}))
    # What it says is so: the layout was saved before the write, as it must be, and that is not undone.
    assert "layout is saved" in str(refused.value) and "Nothing was written" not in str(refused.value)
    assert st.get_layout(hass)["bermuda_offset_base"] == {"aa:aa:aa:aa:aa:01": 0.0}
