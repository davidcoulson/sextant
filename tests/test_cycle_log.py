"""The recording files (sextant/cycle_log.py): the encoding, the scrubber, the writer and the reader."""
import functools
import gzip
import importlib.util
import json
import math
import random
import re
import stat
import sys
import threading
import tracemalloc
import types
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pytest

import sextant  # noqa: F401 - its import registers the readers
from sextant import bermuda_source, const, cycle_log, world

import test_bermuda_source as fake_bermuda

# Made up: 16 bytes counting up, so no real device can have it.
_DEVICE_ID = "".join(f"{n:02X}" for n in range(0xA0, 0xB0))
_OTHER_ID = "".join(f"{n:02x}" for n in range(0xC0, 0xD0))
_PAIRS = [_DEVICE_ID[i:i + 2] for i in range(0, 32, 2)]
_START = 1_000_000.0
_SUFFIX = "zst" if cycle_log.zstd else "gz"   # of the format this Python writes
needs_zstd = pytest.mark.skipif(cycle_log.zstd is None, reason="format 2 needs Python 3.14")


@pytest.fixture
def format_1(monkeypatch):
    """What a Python without zstd writes."""
    monkeypatch.setattr(cycle_log, "zstd", None)


@pytest.fixture(autouse=True)
def made_up_readers(monkeypatch):
    """The headers here hold no list of readers, and some of the readers are made up."""
    monkeypatch.setattr(cycle_log, "_READERS_BEFORE", cycle_log._READERS_BEFORE | {"big", "never", "room", "sum"})


def recording(tmp_path, *, secrets=(), until=_START + 86400, max_mb=100, on_close=None, header=None):
    return cycle_log.Recording(
        str(tmp_path / "rec"), {"format": 1, "started": _START, **(header or {})}, cycle_log.Scrubber(secrets),
        until=until, max_mb=max_mb, on_close=on_close,
    )


def reader(tmp_path):
    return cycle_log.Reader(str(tmp_path / "rec"))


def unpacked(path) -> str:
    """One file of a recording. A zstd frame may still be open: what was flushed is there."""
    data = path.read_bytes()
    if path.suffix == ".gz":
        return gzip.decompress(data).decode()
    if path.suffix != ".zst":
        return data.decode()
    out = b""
    while data:
        frame = cycle_log.zstd.ZstdDecompressor()
        out += frame.decompress(data)
        data = frame.unused_data
    return out.decode()


def all_text(tmp_path):
    """Every file of the recording, unpacked."""
    files = sorted(p for p in (tmp_path / "rec").rglob("*") if p.is_file())
    return "\n".join(map(unpacked, files))


def lines(tmp_path):
    return [json.loads(line) for p in sorted((tmp_path / "rec").glob("*.jsonl.*")) for line in unpacked(p).splitlines()]


def assert_absent(tmp_path, *ids):
    bare = re.sub(r"[^0-9a-z]", "", all_text(tmp_path).lower())
    for device_id in ids:
        assert re.sub(r"[^0-9a-z]", "", device_id.lower()) not in bare


def round_trip(value):
    return cycle_log.decode(json.loads(json.dumps(cycle_log.encode(value))))


# --- the encoding ------------------------------------------------------------ #


def test_the_encoding_round_trips():
    v = {("socks", "kitchen"): {"distance": 1.25, "age": float("inf")}, "set": {3, 1}, "t": (1, 2)}
    assert round_trip(v) == v


@pytest.mark.parametrize("value", [
    {0: "a", 1: {"b": None}}, {1: "int", "1": "text"}, {None: 1, True: 2}, {}, (), set(), [(), [set()]],
    {"__t": [1]}, {"__s": [1]}, {"__d": []}, {"same": True}, {("a", 1): {(2, 3)}},
])
def test_awkward_values_come_back_with_their_own_types(value):
    back = round_trip(value)
    assert back == value and type(back) is type(value)
    if isinstance(value, dict):
        assert [type(k) for k in back] == [type(k) for k in value]


def test_a_live_object_is_refused():
    with pytest.raises(TypeError, match="object"):
        cycle_log.encode({"x": object()})


def test_every_bermuda_answer_round_trips(monkeypatch):
    mac = "aa:bb:cc:dd:ee:ff"
    snap = fake_bermuda._snapshot()
    snap["devices"][mac]["scanners"]["11:22:33:44:55:66"].update(
        ref_power=-55.0, attenuation=3.0, rssi_offset=2, hist_rssi=(-70, -72), hist_stamp=(999.0, 998.0))
    api = fake_bermuda._install_featureful_api(
        monkeypatch, snap,
        tracked={mac: {"name": "Phone", "slug": "phone", "unique_id": mac, "last_seen_age": 1.0}},
        scanners={"11:22:33:44:55:66": {"slug": "probe", "name": "Probe", "last_seen_age": None}})
    api.SNAPSHOT_FEATURES = frozenset(api.SNAPSHOT_FEATURES | {"rssi_history", "rssi_history_columns", "scanner_ranging", "device_management"})
    api.async_get_scanner_ranging = lambda _hass, **_kw: {"stamp": 1.0, "scanners": {}}
    api.async_get_findmy_accessories = lambda _hass: [{"address": mac, "name": "Keys", "current_source": None}]

    async def dump(*_a, **_kw):
        return {mac: {"last_seen": 5.0, "_is_scanner": True, "name": "Probe"}}

    names = [name for name in world.READERS if name.startswith("bermuda.")]
    assert len(names) >= 11
    calls = {"bermuda.hold": (False,), "bermuda.async_get_readings": (True,), "bermuda.async_get_readings_by_address": (True,)}
    empty = []
    for name in names:
        hass = types.SimpleNamespace(data={}, services=types.SimpleNamespace(async_call=dump))
        value = world.READERS[name](hass, *calls.get(name, ()))
        if hasattr(value, "__await__"):
            value = fake_bermuda.run(value)
        assert round_trip(value) == value, name
        if not value:
            empty.append(name)
    assert empty == ["bermuda.hold"], "every other reader gave a real answer to try"


# --- the scrubber ------------------------------------------------------------ #


def test_no_form_of_a_device_id_reaches_the_disk(tmp_path):
    rec = recording(tmp_path, secrets=[_DEVICE_ID], header={"note": _DEVICE_ID})
    rec.read(1, "store.layout", (), {"thing_ids": {"socks": _DEVICE_ID}})
    rec.read(1, "bermuda.unique_ids", (), {_DEVICE_ID.lower(): "socks", (1, _DEVICE_ID): 2})
    rec.read(1, "state", ("sensor.x",), {"s": "on", "a": {"id": ":".join(_PAIRS), "b": "-".join(_PAIRS).lower()}})
    rec.push(2, "exit_door", (f"{_DEVICE_ID}_tracker",), _START, 0.0)
    rec.read(2, "tags.levels_now", (), {f"bermuda_{'_'.join(_PAIRS).lower()}": 80, "x" + "_".join(_DEVICE_ID) + "y": 1})
    rec.layout(2, {"thing_colors": {f"bermuda_{_DEVICE_ID}": "red"}})
    rec.published({"t": _START, "e": f"sensor.{_DEVICE_ID.lower()}_room", "s": "Kitchen", "a": {}})
    rec.flush()
    assert_absent(tmp_path, _DEVICE_ID)
    assert len(lines(tmp_path)) == 7
    assert len(set(re.findall(r"h_[0-9a-f]{16}", all_text(tmp_path)))) == 1, "one device, one stand-in name everywhere"


def test_a_slug_keeps_what_stands_around_the_id():
    slug = f"bermuda_{'_'.join(_PAIRS).lower()}_tracker"
    assert re.fullmatch(r'"bermuda_h_[0-9a-f]{16}_tracker"', cycle_log.Scrubber([_DEVICE_ID]).scrub(json.dumps(slug)))


def test_an_id_written_with_separators_is_found_without_them_and_in_a_slug():
    scrubber = cycle_log.Scrubber([":".join(_PAIRS), "Ab+cd/ef.gh=="])
    out = scrubber.scrub(json.dumps([_DEVICE_ID.lower(), "bermuda_ab_cd_ef_gh", "ab+cd/ef.gh=="]))
    names = re.findall(r"h_[0-9a-f]{16}", out)
    assert len(names) == 3 and names[1] == names[2] != names[0]


@pytest.mark.parametrize("prefix", ["findmy_", "tile_"])
def test_bermudas_own_prefix_does_not_hide_the_id_inside(prefix):
    """Bermuda's address is findmy_<id>, but an accessory without a name is named by the bare id."""
    out = cycle_log.Scrubber([prefix + _DEVICE_ID.lower()]).scrub(json.dumps([prefix + _DEVICE_ID, "-".join(_PAIRS)]))
    assert _DEVICE_ID.lower() not in re.sub("[-_]", "", out.lower())
    assert len(set(re.findall(r"h_[0-9a-f]{16}", out))) == 1


def test_short_ids_are_left_alone_and_a_longer_id_goes_first():
    scrubber = cycle_log.Scrubber(["kitchen", None, "a:b:c:d:e", _DEVICE_ID, _DEVICE_ID + "_1_2"])
    assert scrubber.scrub('["kitchen","abcde"]') == '["kitchen","abcde"]'
    assert re.fullmatch(r'"h_[0-9a-f]{16}"', scrubber.scrub(json.dumps(_DEVICE_ID + "_1_2")))


def test_an_id_of_digits_inside_a_bare_number_is_replaced_and_the_line_stays_json():
    out = json.loads(cycle_log.Scrubber(["123456789012"]).scrub('{"n":123456789012,"f":0.12345678901234,"s":"ok","t":1.5}'))
    assert "123456789012" not in str(out) and list(out) == ["n", "f", "s", "t"] and out["s"] == "ok" and out["t"] == 1.5


def test_a_match_that_starts_inside_an_escape_does_not_break_the_line():
    value = {"s": "line\nabcdefgh", "id": "nabcdefgh"}
    out = json.loads(cycle_log.Scrubber(["nabcdefgh"]).scrub(json.dumps(value)))
    assert out["s"] == value["s"] and re.fullmatch(r"h_[0-9a-f]{16}", out["id"])


def test_two_recordings_use_different_stand_ins():
    a, b = (cycle_log.Scrubber([_DEVICE_ID]).scrub(json.dumps(_DEVICE_ID)) for _ in range(2))
    assert a != b


def test_an_id_learned_after_a_line_was_queued_is_still_replaced(tmp_path):
    scrubber = cycle_log.Scrubber([])
    rec = cycle_log.Recording(str(tmp_path / "rec"), {"started": _START}, scrubber, until=_START + 9, max_mb=1)
    rec.read(1, "state", ("sensor.x",), {"s": _DEVICE_ID})
    scrubber.add([_DEVICE_ID])
    rec.flush()
    assert len(lines(tmp_path)) == 1
    assert_absent(tmp_path, _DEVICE_ID)


_MAC = "aa:bb:cc:dd:ee:ff"


@pytest.mark.parametrize("name, value", [
    ("store.layout", {"thing_ids": {"socks": _DEVICE_ID, "fry": _OTHER_ID}}),
    ("bermuda.async_get_tracked_devices", {
        _DEVICE_ID.lower(): {"name": "Phone", "slug": "phone", "unique_id": None},
        _MAC: {"name": "Watch", "slug": "watch", "unique_id": _OTHER_ID}}),
    ("bermuda.async_get_findmy_accessories", [
        {"address": f"findmy_{_DEVICE_ID.lower()}", "name": "Keys", "current_source": _OTHER_ID},
        {"address": _MAC, "name": "Bag", "current_source": None}]),
])
def test_ids_are_learned_from_the_answers_themselves(tmp_path, name, value):
    rec = recording(tmp_path)
    rec.read(1, "state", ("sensor.x",), {"s": f"{_DEVICE_ID} {_OTHER_ID} {_MAC}"})   # queued before anything is known
    rec.read(1, name, (), value)
    rec.flush()
    assert_absent(tmp_path, _DEVICE_ID, _OTHER_ID)
    assert _MAC in all_text(tmp_path), "a plain MAC address is no secret by its shape alone"


def test_a_unique_id_shaped_like_a_mac_is_learned_too(tmp_path):
    rec = recording(tmp_path)
    rec.read(1, "bermuda.async_get_tracked_devices", (), {_MAC: {"slug": "tag", "unique_id": _MAC}})
    rec.flush()
    assert_absent(tmp_path, _MAC)


_BEACON = f"{_OTHER_ID}_101_20202"   # an iBeacon as Bermuda writes it: UUID, major and minor
_DASHED = f"{_OTHER_ID[:8]}-{_OTHER_ID[8:12]}-{_OTHER_ID[12:16]}-{_OTHER_ID[16:20]}-{_OTHER_ID[20:]}".upper()


@pytest.mark.parametrize("form", [_BEACON, _BEACON.upper(), f"{_DASHED}_101_20202", f"{_DASHED} 101 20202"])
@pytest.mark.parametrize("name, value", [
    ("bermuda.async_get_tracked_devices", lambda form: {_MAC: {"name": "Tag", "slug": form, "unique_id": _MAC}}),
    ("bermuda.async_get_tracked_devices", lambda form: {_MAC: {"name": form, "slug": "tag", "unique_id": _MAC}}),
    ("bermuda.async_get_findmy_accessories", lambda form: [{"address": _MAC, "name": form, "current_source": None}]),
    ("store.layout", lambda form: {"thing_ids": {form: _MAC}}),
    ("store.layout", lambda form: {"thing_names": {"tag": form}}),
    ("store.layout", lambda form: {"thing_classes": {form: "pet"}, "floor": [{"zones": []}]}),
])
def test_a_beacon_id_that_a_thing_is_named_after_is_learned_though_its_id_is_another(tmp_path, name, value, form):
    """A tag whose iBeacon numbers were changed keeps the slug and the name it got from the old ones."""
    rec = recording(tmp_path)
    rec.read(1, "state", (f"sensor.{_BEACON}_sextant_room",), {"s": "Kitchen"})   # queued before anything is known
    rec.read(1, name, (), value(form))
    rec.read(1, "state", (f"device_tracker.{_BEACON}_bermuda_tracker",), {"s": "home", "a": {"uuid": _DASHED}})
    rec.flush()
    assert_absent(tmp_path, _OTHER_ID)
    reads = [line["a"]["__t"][0] for line in lines(tmp_path) if line["n"] == "state"]
    stand_in = re.fullmatch(r"sensor\.(h_[0-9a-f]{16})_sextant_room", reads[0])[1]
    assert reads[1] == f"device_tracker.{stand_in}_bermuda_tracker", "whole, and the same everywhere"


@pytest.mark.parametrize("name, value", [
    ("bermuda.async_get_tracked_devices", {_MAC: {"name": f"Private BLE Device {_OTHER_ID}", "slug": f"tag_{_OTHER_ID}", "unique_id": _MAC}}),
    ("store.layout", {"thing_names": {f"tag_{_OTHER_ID}": "Tag"}}),
])
def test_a_bare_key_or_uuid_in_a_name_is_learned(tmp_path, name, value):
    rec = recording(tmp_path)
    rec.read(1, name, (), value)
    rec.flush()
    assert_absent(tmp_path, _OTHER_ID)


def test_home_assistants_own_id_of_a_radar_is_not_taken_for_a_things(tmp_path):
    rec = recording(tmp_path)
    rec.layout(1, {"floor": [{"radars": [{"device_id": _OTHER_ID}]}]})
    rec.flush()
    assert _OTHER_ID in all_text(tmp_path)


def test_ids_are_learned_from_a_layout_line(tmp_path):
    rec = recording(tmp_path)
    rec.layout(1, {"thing_ids": {"socks": _DEVICE_ID}, "floor": []})
    rec.flush()
    assert_absent(tmp_path, _DEVICE_ID)


def test_no_answer_teaches_nothing_and_stops_nothing(tmp_path):
    rec = recording(tmp_path)
    for name, value in [("store.layout", None), ("store.layout", []), ("store.layout", {"thing_ids": None}),
                        ("bermuda.async_get_tracked_devices", None), ("bermuda.async_get_findmy_accessories", None)]:
        rec.read(1, name, (), value)
    rec.layout(1, [])
    assert rec.closed is None


def test_after_a_new_id_an_unchanged_answer_is_written_whole_again(tmp_path):
    """Its earlier line went out under the real name: "same" would point at a key the reader cannot find."""
    scrubber = cycle_log.Scrubber([])
    rec = cycle_log.Recording(str(tmp_path / "rec"), {"started": _START}, scrubber, until=_START + 9, max_mb=1)
    rec.tick(1, "cycle", _START, 0.0)
    rec.read(1, "state", (f"sensor.{_DEVICE_ID}",), {"s": "on"})
    rec.flush()
    scrubber.add([_DEVICE_ID])
    rec.tick(2, "cycle", _START, 0.0)
    rec.read(2, "state", (f"sensor.{_DEVICE_ID}",), {"s": "on"})
    rec.flush()
    assert [line["v"] for line in lines(tmp_path) if line["k"] == "read"] == [{"s": "on"}] * 2


@pytest.mark.parametrize("how", ["from an answer", "from the caller"])
def test_an_id_learned_while_a_repeat_is_queued_leaves_the_recording_readable(tmp_path, how):
    scrubber = cycle_log.Scrubber([])
    rec = cycle_log.Recording(str(tmp_path / "rec"), {"started": _START}, scrubber, until=_START + 9, max_mb=1)
    entity = f"sensor.tag_{_DEVICE_ID.lower()}_x"
    rec.tick(1, "cycle", _START, 0.0)
    rec.read(1, "state", (entity,), {"s": "on"})
    rec.flush()   # nobody knows the id yet: this one goes out under its real name
    rec.tick(2, "cycle", _START + 1, 1.0)
    rec.read(2, "state", (entity,), {"s": "on"})
    if how == "from an answer":
        rec.read(2, "bermuda.async_get_tracked_devices", (), {_DEVICE_ID.lower(): {"slug": "x", "unique_id": None}})
    else:
        scrubber.add([_DEVICE_ID])
    rec.flush()
    stand_in = json.loads(scrubber.scrub(json.dumps(entity)))
    r = reader(tmp_path)
    assert [r.answer(line["i"], "state", (stand_in,), None) for line in r.ticks()] == [None, {"s": "on"}]


# --- the recording ----------------------------------------------------------- #


def test_a_repeat_answer_is_written_as_same(tmp_path, format_1):
    rec = recording(tmp_path)
    value = {"s": "on"}
    rec.read(1, "state", ("sensor.x",), value)
    rec.read(2, "state", ("sensor.x",), value)
    rec.read(2, "state", ("sensor.y",), value)
    value["s"] = "off"   # the engine may change what it was given
    rec.read(3, "state", ("sensor.x",), value)
    rec.flush()
    assert [line["v"] for line in lines(tmp_path)] == [{"s": "on"}, {"same": True}, {"s": "on"}, {"s": "off"}]


def test_it_stops_at_its_time_limit(tmp_path):
    reasons = []
    rec = recording(tmp_path, until=_START + 10, on_close=reasons.append)
    rec.tick(1, "cycle", _START + 9, 0.0)
    rec.flush()
    rec.push(2, "exit_door", (), _START + 10, 1.0)
    rec.tick(3, "cycle", _START + 11, 2.0)
    rec.read(3, "state", ("x",), object())   # not even looked at
    rec.layout(3, {})
    rec.published({"t": _START + 11})
    rec.flush()
    assert rec.closed == "time" and reasons == ["time"]
    assert [line["i"] for line in lines(tmp_path)] == [1]


def test_it_stops_at_its_size_limit(tmp_path):
    reasons = []
    rec = recording(tmp_path, max_mb=0, on_close=reasons.append)
    rec.tick(1, "cycle", _START, 0.0)
    rec.flush()
    before = all_text(tmp_path)
    rec.tick(2, "cycle", _START + 1, 1.0)
    rec.flush()
    assert rec.closed == "size" and reasons == ["size"] and all_text(tmp_path) == before


def test_an_error_stops_it_without_reaching_the_caller(tmp_path, caplog):
    reasons = []
    rec = recording(tmp_path, on_close=reasons.append)
    rec.read(1, "state", ("sensor.x",), object())
    rec.read(1, "state", ("sensor.x",), object())
    assert rec.closed == "error" and reasons == ["error"] and len(caplog.records) == 1


def test_a_write_that_fails_stops_it(tmp_path, monkeypatch):
    rec = recording(tmp_path)
    rec.tick(1, "cycle", _START, 0.0)
    monkeypatch.setattr(cycle_log.os, "open", lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk full")))
    rec.flush()
    assert rec.closed == "error"


def test_the_lines_before_the_time_limit_are_written_by_the_next_flush(tmp_path):
    reasons = []
    rec = recording(tmp_path, until=_START + 10, on_close=reasons.append)
    rec.tick(1, "cycle", _START + 9, 0.0)
    rec.read(1, "state", ("sensor.x",), {"s": "on"})
    rec.tick(2, "cycle", _START + 10, 1.0)
    assert rec.closed == "time" and lines(tmp_path) == []
    rec.read(1, "state", ("sensor.y",), {"s": "late"})
    rec.flush()
    rec.flush()
    assert [(line["k"], line["i"]) for line in lines(tmp_path)] == [("tick", 1), ("read", 1)] and reasons == ["time"]


def test_closing_it_by_hand_keeps_the_queue_for_the_next_flush_and_takes_nothing_more(tmp_path):
    reasons = []
    rec = recording(tmp_path, secrets=[_DEVICE_ID], on_close=reasons.append)
    rec.push(1, "exit_door", (_DEVICE_ID,), _START, 0.0)
    rec.close()
    assert rec.closed == "stopped"
    rec.tick(2, "cycle", _START, 0.0)
    rec.push(3, "exit_door", (), _START, 0.0)
    rec.read(3, "state", ("x",), 1)
    rec.layout(3, {})
    rec.published({"t": _START})
    rec.flush()
    rec.flush()
    assert [line["i"] for line in lines(tmp_path)] == [1] and len(list((tmp_path / "rec").glob("*.jsonl.*"))) == 1
    assert_absent(tmp_path, _DEVICE_ID)
    assert reasons == [], "whoever closed it knows"


def test_nothing_queued_is_written_after_an_error(tmp_path):
    rec = recording(tmp_path)
    rec.tick(1, "cycle", _START, 0.0)
    rec.read(1, "tags.levels_now", (), object())
    rec.close()
    rec.flush()
    assert rec.closed == "error" and lines(tmp_path) == []


class _Thing:
    def __str__(self):
        return f"thing {_DEVICE_ID}"


_WHEN = datetime(2026, 12, 24, tzinfo=timezone.utc)
_ATTRIBUTES = {"last": _WHEN, "deep": [{"x": _Thing()}, (1, _WHEN)], "set": {1, 2}, "by": {1: "a"}, "n": 1.5,
               "key": bytes.fromhex(_DEVICE_ID)}
_AS_TEXT = {"last": str(_WHEN), "deep": [{"x": "thing ID"}, (1, str(_WHEN))], "set": {1, 2}, "by": {1: "a"}, "n": 1.5, "key": "ID"}


@pytest.mark.parametrize("name", ["state", "last_state", "states"])
def test_state_attributes_that_are_not_plain_are_written_as_text(tmp_path, name):
    rec = recording(tmp_path, secrets=[_DEVICE_ID])
    st = {"s": "on", "a": _ATTRIBUTES, "lc": 1.0, "lu": 2.0}
    rec.read(1, name, ("sensor.x",), [{"e": "sensor.x", **st}] if name == "states" else st)
    rec.flush()
    assert rec.closed is None
    assert_absent(tmp_path, _DEVICE_ID)
    v = cycle_log.decode(json.loads(re.sub(r"h_[0-9a-f]{16}", "ID", json.dumps(lines(tmp_path)[0]["v"]))))
    want = {**st, "a": _AS_TEXT}
    assert v == ([{"e": "sensor.x", **want}] if name == "states" else want)


@pytest.mark.parametrize("name, value", [
    ("tags.levels_now", {"a": _WHEN}), ("states", [{"e": "x", "s": _WHEN, "a": {}}]), ("state", {"s": _WHEN, "a": {}}),
])
def test_a_date_anywhere_else_still_stops_it(tmp_path, name, value):
    rec = recording(tmp_path)
    rec.read(1, name, (), value)
    assert rec.closed == "error"


def test_files_are_private(tmp_path):
    rec = recording(tmp_path / "root")
    rec.tick(1, "cycle", _START, 0.0)
    rec.flush()
    folder = tmp_path / "root" / "rec"
    assert [stat.S_IMODE(p.stat().st_mode) for p in (folder.parent, folder)] == [0o700, 0o700]
    assert {p.name: stat.S_IMODE(p.stat().st_mode) for p in folder.iterdir()} == {"header.json": 0o600, f"0000.jsonl.{_SUFFIX}": 0o600}


def test_it_never_writes_into_an_older_recording(tmp_path):
    recording(tmp_path)
    with pytest.raises(FileExistsError):
        recording(tmp_path)


def test_an_hour_has_its_own_segment_and_the_clock_going_back_does_not_reorder(tmp_path):
    rec = recording(tmp_path)
    for i, t in enumerate([0, 3599, 3600, 3500, 7300], 1):
        rec.tick(i, "cycle", _START + t, 0.0)
        rec.flush()
    assert sorted(p.name for p in (tmp_path / "rec").glob("*.jsonl.*")) == [f"{n:04d}.jsonl.{_SUFFIX}" for n in range(3)]
    assert [line["i"] for line in reader(tmp_path).ticks()] == [1, 2, 3, 4, 5]


def test_flushing_from_two_threads_loses_and_reorders_nothing(tmp_path):
    rec = recording(tmp_path)
    done = threading.Event()

    def flusher():
        while not done.is_set():
            rec.flush()

    threads = [threading.Thread(target=flusher) for _ in range(2)]
    for thread in threads:
        thread.start()
    for i in range(5000):
        rec.tick(i, "cycle", _START, 0.0)
    done.set()
    for thread in threads:
        thread.join()
    rec.flush()
    assert rec.closed is None and [line["i"] for line in lines(tmp_path)] == list(range(5000))


def test_a_second_flush_waits_for_a_slow_first_one(tmp_path):
    slow, held = threading.Event(), threading.Event()

    class Slow(cycle_log.Scrubber):
        def scrub(self, line):
            if '"i":1,' in line:
                held.set()
                slow.wait(5)
            return line

    rec = cycle_log.Recording(str(tmp_path / "rec"), {"started": _START}, Slow(), until=_START + 9, max_mb=1)
    rec.tick(1, "cycle", _START, 0.0)
    first = threading.Thread(target=rec.flush)
    first.start()
    assert held.wait(5)
    rec.tick(2, "cycle", _START, 0.0)   # the loop is not held up by the flush
    second = threading.Thread(target=rec.flush)
    second.start()
    second.join(0.1)
    slow.set()
    first.join()
    second.join()
    assert [line["i"] for line in lines(tmp_path)] == [1, 2]


# --- the reader -------------------------------------------------------------- #


def test_the_reader_gives_the_first_answer_of_the_tick_then_the_last_known_then_counts_a_miss(tmp_path):
    rec = recording(tmp_path)
    x, y = ("sensor.x",), ("sensor.y",)
    rec.tick(1, "cycle", _START, 0.0)
    rec.read(1, "state", x, {"n": 1})
    rec.read(1, "state", x, {"n": 2})
    rec.flush()
    rec.push(2, "exit_door", ("lock.front", "on"), _START + 1, 1.0)
    rec.tick(3, "cycle", _START + 3700, 2.0)
    rec.read(3, "state", x, {"n": 2})   # "same", across a segment
    rec.read(3, "state", x, {"n": 3})
    rec.read(3, "state", y, None)
    rec.flush()
    r = reader(tmp_path)
    assert r.header["started"] == _START
    seen = []
    for line in r.ticks():
        i = line["i"]
        seen.append((line["k"], line["n"], line.get("a"), line["t"], line["m"]))
        if i == 1:
            assert r.answer(1, "state", x, None) == {"n": 1}
        elif i == 2:
            assert r.answer(2, "state", x, None) == {"n": 1}   # a tick's second answer is not kept
            assert r.answer(2, "state", y, "default") == "default"   # only answered later
        else:
            assert r.answer(3, "state", x, None) == {"n": 2}
            r.answer(3, "state", x, None)["n"] = 99   # the engine may change what it is given
            assert r.answer(3, "state", x, None) == {"n": 2}
            assert r.answer(3, "state", y, "default") is None
    assert seen == [("tick", "cycle", None, _START, 0.0), ("push", "exit_door", ("lock.front", "on"), _START + 1, 1.0),
                    ("tick", "cycle", None, _START + 3700, 2.0)]
    assert dict(r.misses) == {("state", y): 1}


def test_a_ticks_reads_in_the_next_file_are_found(tmp_path):
    rec = recording(tmp_path)
    x = ("sensor.x",)
    rec.tick(1, "cycle", _START, 0.0)
    rec.read(1, "state", x, "old")
    rec.tick(2, "cycle", _START + 3599, 1.0)   # still at work when the hour ends
    rec.flush()
    rec.push(3, "exit_door", (), _START + 3601, 2.0)
    rec.read(3, "state", x, "new")
    rec.read(2, "state", x, "new")
    rec.tick(4, "cycle", _START + 3602, 3.0)
    rec.flush()
    files = sorted((tmp_path / "rec").glob("*.jsonl.*"))
    assert [[line["i"] for line in map(json.loads, unpacked(p).splitlines()) if line["k"] == "read"] for p in files] == [[1], [3, 2]]
    r = reader(tmp_path)
    assert [r.answer(line["i"], "state", x, None) for line in r.ticks()] == ["old", "new", "new", "new"] and not r.misses


def test_a_read_only_an_earlier_tick_still_at_work_answers_is_borrowed(tmp_path):
    """In the house tick 2 began while tick 1 was at work, and did not ask for x. Replayed after the whole of tick 1 the
    engine may ask: it gets what tick 1 read after tick 2 began, counted as borrowed and not as a miss."""
    rec = recording(tmp_path)
    x, y = ("sensor.x",), ("sensor.y",)
    rec.tick(1, "cycle", _START, 0.0)
    rec.tick(2, "radar", _START + 1, 1.0)
    rec.read(1, "state", x, "on")
    rec.read(None, "state", y, "outside every tick")
    rec.tick(3, "radar", _START + 2, 2.0)
    rec.read(3, "state", y, "from a tick that began later")
    rec.read(1, "state", ("sensor.z",), "on")   # so that tick 3's line has been read when the first two ask for y
    rec.close()
    rec.flush()
    r = reader(tmp_path)
    assert [(r.answer(line["i"], "state", x, None), r.answer(line["i"], "state", y, None)) for line in r.ticks()] == [
        ("on", None), ("on", None), ("on", "from a tick that began later")]
    assert dict(r.borrowed) == {("state", x): 1}   # tick 2's; tick 1 has its own, and tick 3 the one before it
    assert dict(r.misses) == {("state", y): 2}


@pytest.mark.parametrize("read, answers, misses, borrowed", [("B", None, 1, 0), ("A", "A", 0, 1)])
def test_a_tick_whose_late_line_says_what_it_read_does_not_borrow_something_else(tmp_path, read, answers, misses, borrowed):
    rec = recording(tmp_path)
    x = ("sensor.x",)
    rec.tick(1, "cycle", _START, 0.0)
    rec.tick(2, "radar", _START, 0.0)
    rec.read(1, "state", x, "A")
    for i in range(3, 73):   # by the last of them the recorder has forgotten tick 2
        rec.tick(i, "cycle", _START, 0.0)
        rec.read(i, "state", x, "C")
    rec.read(2, "state", x, read)
    rec.close()
    rec.flush()
    r = reader(tmp_path)
    asked = {line["i"]: r.answer(line["i"], "state", x, None) for line in r.ticks() if line["i"] == 2}
    assert '"late":2' in all_text(tmp_path)
    assert (asked, r.misses.total(), r.borrowed.total()) == ({2: answers}, misses, borrowed)


def test_a_late_line_in_a_later_file_counts_the_miss(tmp_path):
    rec = recording(tmp_path)
    x = ("x",)
    for i in range(1, 73):   # by the last of them the recorder has forgotten tick 2
        rec.tick(i, "cycle", _START, 0.0)
        if i != 2:   # it asked, and was known to have what tick 1 had: no line
            rec.read(i, "room", x, "A")
    rec.flush()
    rec.tick(73, "cycle", _START + 3600, 0.0)
    rec.flush()
    rec.tick(74, "cycle", _START + 7200, 0.0)
    rec.read(2, "room", x, "B")
    rec.tick(75, "cycle", _START + 7201, 0.0)
    rec.flush()
    files = sorted((tmp_path / "rec").glob("*.jsonl.*"))
    assert len(files) == 3 and '"late":2' in unpacked(files[2]) and "late" not in unpacked(files[0]) + unpacked(files[1])
    r = reader(tmp_path)
    assert [r.answer(line["i"], "room", x, None) for line in r.ticks()] == ["A"] * 74 + ["B"]
    assert dict(r.misses) == {("room", x): 1}   # tick 2 had A or B, and the recording cannot tell


def test_the_reader_never_holds_a_whole_file(tmp_path):
    rec = recording(tmp_path)
    for i in range(1, 201):
        rec.tick(i, "cycle", _START + i, 0.0)
        rec.read(i, "big", (), cycle_log.Ready({"readings": f"{i:06d}" * 40_000}))   # 240 KB, and no two alike
        rec.layout(i, {"floor": [i]})
        rec.published({"t": _START + i, "e": "sensor.socks", "s": "Kitchen"})
        rec.flush()
    rec.close()
    rec.flush()
    size = len(all_text(tmp_path))
    r = reader(tmp_path)
    tracemalloc.start()
    try:
        assert [len(r.answer(line["i"], "big", (), None)["readings"]) for line in r.ticks()] == [240_000] * 200
        assert r.layout_at(200) == {"floor": [200]} and sum(1 for _line in r.published()) == 200
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(list((tmp_path / "rec").glob("*.jsonl.*"))) == 1 and size > 48_000_000 > 10 * peak


class ReaderBefore:
    """The reader as it was while it loaded each file whole. Where no tick reads on into the next file it was right,
    and there the one that streams must answer as it did."""

    def __init__(self, folder):
        self._folder = folder
        self.misses = Counter()
        self._inside, self._late, self._before, self._layouts = {}, {}, {}, None

    def _segments(self):
        return sorted(p.name for p in self._folder.glob("*.jsonl.*"))

    def _lines(self, name):
        with (gzip if name.endswith(".gz") else cycle_log.zstd).open(self._folder / name, "rt", encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def ticks(self):
        self._before = {}
        written = {}
        for name in self._segments():
            self._inside, self._late = {}, {}
            yield from self._ticks_of(name, written)

    def _ticks_of(self, name, written):
        lines = self._lines(name)
        for line in lines:
            if line["k"] == "read":
                key = line["key"] = cycle_log._dumps([line["n"], line["a"]])
                if line["v"] == {"same": True}:
                    if key not in written:
                        line["k"] = "lost"
                        self._miss(line["n"], cycle_log.decode(line["a"]))
                        continue
                    line["v"] = written[key]
                written[key] = line["v"]
                if "late" in line:
                    self._late.setdefault((line["late"], key), []).append(line["v"])
                else:
                    self._inside.setdefault((line["i"], key), line["v"])
        for line in lines:
            if line["k"] == "read":
                self._before[line["key"]] = line["v"]
            elif line["k"] == "tick":
                yield line
            elif line["k"] == "push":
                yield {**line, "a": cycle_log.decode(line["a"])}

    def _miss(self, name, args):
        try:
            self.misses[name, args] += 1
        except TypeError:
            self.misses[name, repr(args)] += 1

    def answer(self, i, name, args, default):
        key = cycle_log._dumps([name, cycle_log.encode(args)])
        if (i, key) in self._inside:
            return cycle_log.decode(self._inside[i, key])
        if key in self._before:
            if any(cycle_log._dumps(v) != cycle_log._dumps(self._before[key]) for v in self._late.get((i, key), ())):
                self._miss(name, args)
            return cycle_log.decode(self._before[key])
        self._miss(name, args)
        return default

    def layout_at(self, i):
        if self._layouts is None:
            self._layouts = [(line["i"], line["v"]) for name in self._segments() for line in self._lines(name) if line["k"] == "layout"]
        return next((cycle_log.decode(v) for at, v in reversed(self._layouts) if at <= i), None)

    def published(self):
        for name in self._segments():
            yield from ({k: cycle_log.decode(v) for k, v in line.items()} for line in self._lines(name) if line["k"] == "pub")


_ASKED = [("state", ("sensor.0",)), ("state", ("sensor.1",)), ("state", ("sensor.2",)), ("room", ("x", 1)), ("big", ())]


def random_recording(folder, seed) -> int:
    """Three hours of ticks and pushes and what they read, none of it in a later file than its tick. Gives the last number."""
    rng = random.Random(seed)
    rec = recording(folder)
    i = 0
    for hour in range(3):
        first, t = i + 1, _START + 3600 * hour
        for _ in range(rng.randrange(40, 140)):   # the recorder forgets what a tick has read once 64 newer ones have read
            i, t = i + 1, t + 1
            if rng.random() < 0.7:
                rec.tick(i, "cycle", t, float(i))
            else:
                rec.push(i, "exit_door", (f"lock.{rng.randrange(3)}", "on"), t, float(i))
            for _ in range(rng.randrange(5)):
                name, args = rng.choice(_ASKED)
                value = rng.choice([None, "on", 1.5, ["a", ("b", 2)], {"s": "off", "a": {"n": rng.randrange(3)}}])
                if name == "big":
                    value = cycle_log.Ready({"phone|a": {"distance": rng.randrange(3)}, "tag|b": None})
                # Read by the tick itself, by one it interrupted, by any of this hour (many long forgotten), or by nobody.
                rec.read(rng.choice([i, i, max(first, i - rng.randrange(4)), rng.randrange(first, i + 1), None]), name, args, value)
            if rng.random() < 0.1:
                rec.layout(i, {"floor": [i]})
                rec.published({"t": t, "e": "sensor.socks", "s": rng.choice(["Kitchen", "Office"])})
            if rng.random() < 0.3:
                rec.flush()
        rec.flush()
    rec.close()
    rec.flush()
    return i


@pytest.mark.parametrize("fallback", [True, False])
def test_the_streaming_reader_answers_like_the_old_one(tmp_path, monkeypatch, fallback):
    if fallback:
        monkeypatch.setattr(cycle_log, "zstd", None)
    asked = _ASKED + [("state", ("sensor.never",)), ("never", ())]
    late = 0
    for seed in range(12):
        last = random_recording(tmp_path / str(seed), seed)
        late += sum("late" in line for line in lines(tmp_path / str(seed)))
        seen = []
        for r in (ReaderBefore(tmp_path / str(seed) / "rec"), reader(tmp_path / str(seed))):
            answers = [(line, [r.answer(line["i"], name, args, "default") for name, args in asked]) for line in r.ticks()]
            seen.append((answers, r.misses, [r.layout_at(i) for i in range(last + 2)], list(r.published())))
        (old, old_misses, *old_rest), (new, new_misses, *new_rest) = seen
        # They differ only where the new one borrows the answer of a tick still at work, which the old one counted as a miss.
        differ = [was for (_line, a), (_line, b) in zip(old, new, strict=True) for was, now in zip(a, b) if was != now]
        assert differ == ["default"] * sum(r.borrowed.values()) and old_misses == new_misses + r.borrowed
        assert [line for line, _a in old] == [line for line, _a in new] and old_rest == new_rest
        assert len(old) == last and len(old_misses) > 2
    assert late > 20   # lines of ticks that read on after the recorder had forgotten them


@pytest.mark.parametrize("fallback", [True, False])
def test_every_tick_gets_its_live_answer_wherever_the_file_change_falls(tmp_path, monkeypatch, fallback):
    """Ticks under way together, written in parts by flushes that stop anywhere, in hours that end anywhere. The reader
    that forgot a tick's answers at each file change (ReaderBefore) gave some of these an older answer, or none."""
    if fallback:
        monkeypatch.setattr(cycle_log, "zstd", None)
    keys, files, wrong_before = [("x",), ("y",)], 0, 0
    for seed in range(150):
        rng, folder = random.Random(seed), tmp_path / str(seed)
        rec, live, i, t = recording(folder), {}, 0, _START
        for _ in range(rng.randrange(10, 60)):
            do = rng.random()
            if do < 0.3:
                i, t = i + 1, t + rng.choice([1, 1, 1, 3600])
                rec.tick(i, "cycle", t, float(i))
            elif do < 0.85 and i:
                asker, key, value = max(1, i - rng.choice([0, 0, 0, 1, 2])), rng.choice(keys), rng.choice(["A", "A", "B", None])
                live.setdefault((asker, key), value)   # a tick stands on the first answer it had
                rec.read(asker, "state", key, value)
            else:
                rec.flush(rng.choice([None, rec.queued - 1]))
        rec.close()
        rec.flush()
        files += len(list((folder / "rec").glob("*.jsonl.*")))
        r, before = reader(folder), ReaderBefore(folder / "rec")
        asked = [{(line["i"], key): r.answer(line["i"], "state", key, "default") for line in r.ticks() for key in keys
                  if (line["i"], key) in live} for r in (r, before)]   # what each tick asked in the house, and no more
        assert asked[0] == live and not r.misses, seed
        wrong_before += sum(asked[1][at] != live[at] for at in live)
    assert files > 300 and wrong_before > 10, (files, wrong_before)


def write_segment(tmp_path, number, *rows):
    (tmp_path / "rec").mkdir(exist_ok=True)
    (tmp_path / "rec" / "header.json").write_text("{}")
    (tmp_path / "rec" / f"{number:04d}.jsonl.gz").write_bytes(gzip.compress("".join(json.dumps(row) + "\n" for row in rows).encode()))


def test_a_same_line_without_its_answer_is_a_miss_and_the_rest_is_read(tmp_path):
    def tick(i):
        return {"k": "tick", "i": i, "n": "cycle", "t": _START, "m": 0.0}

    def read(i, args, v):
        return {"k": "read", "i": i, "n": "state", "a": cycle_log.encode(args), "v": v}

    write_segment(tmp_path, 0, tick(1), read(1, ("x",), {"same": True}), read(1, (["a", "list"],), {"same": True}),
                  tick(2), read(2, ("x",), "on"), read(2, ("x",), {"same": True}))
    r = reader(tmp_path)
    ticks = r.ticks()
    next(ticks)
    assert r.misses["state", ("x",)] == 1 and sum(r.misses.values()) == 2
    assert r.answer(1, "state", ("x",), "default") == "default"
    next(ticks)
    assert r.answer(2, "state", ("x",), None) == "on"


def test_the_reader_gives_the_layout_of_a_tick_and_what_was_published(tmp_path):
    rec = recording(tmp_path)
    rec.tick(1, "cycle", _START, 0.0)
    rec.layout(2, {"floor": [1]})
    rec.layout(5, {"floor": [2]})
    rec.published({"t": _START, "e": "sensor.socks", "s": "Kitchen", "a": {"xy": (1, 2)}})
    rec.published({"t": _START, "ev": "sextant_moved", "d": {"to": "Office"}})
    rec.flush()
    r = reader(tmp_path)
    assert [r.layout_at(i) for i in (5, 1, 2, 4, 9)] == [{"floor": [2]}, None, {"floor": [1]}, {"floor": [1]}, {"floor": [2]}]
    assert list(r.published()) == [{"k": "pub", "t": _START, "e": "sensor.socks", "s": "Kitchen", "a": {"xy": (1, 2)}},
                                   {"k": "pub", "t": _START, "ev": "sextant_moved", "d": {"to": "Office"}}]


def test_a_segment_cut_short_gives_what_came_before_the_cut(tmp_path, format_1):
    rec = recording(tmp_path)
    rec.tick(1, "cycle", _START, 0.0)
    rec.flush()
    path = tmp_path / "rec" / "0000.jsonl.gz"
    path.write_bytes(path.read_bytes() + gzip.compress(b'{"k":"tick","i":2}\n')[:-12])
    r = reader(tmp_path)
    assert [line["i"] for line in r.ticks()] == [1]
    assert r.damaged == {"0000.jsonl.gz": 1} and r.missing == []
    path.write_bytes(b"")
    r = reader(tmp_path)
    assert list(r.ticks()) == [] and r.damaged == {"0000.jsonl.gz": 0}, "gzip takes an empty file for a whole one"


def test_the_reader_keeps_which_hours_are_lost(tmp_path):
    rec = recording(tmp_path)
    for i, hour in enumerate((0, 1, 2, 3, 6), 1):   # nothing was written in two of them: no tick is gone
        rec.tick(i, "cycle", _START + 3600 * hour, 0.0)
        rec.flush()   # never closed, as after a crash
    r = reader(tmp_path)
    assert len(list(r.ticks())) == 5 and r.damaged == {} and r.missing == []
    for hour in (0, 2, 3):
        (tmp_path / "rec" / f"{hour:04d}.jsonl.{_SUFFIX}").unlink()
    r = reader(tmp_path)
    assert [(line["what"], line["last"]) for line in r.damage()] == [(f"no file {n:04d}", False) for n in (0, 2, 3, 4, 5)]


def test_ticks_that_are_gone_from_among_the_files_are_damage_too(tmp_path):
    rec = recording(tmp_path)
    for i in (7, 8, 12):   # the first number is no loss: an earlier recording may have had those before it
        rec.tick(i, "cycle", _START + i, 0.0)
    rec.close()
    rec.flush()
    assert reader(tmp_path).damage() == [{"what": "no tick 9 to 11", "lines": None, "last": False}]


@needs_zstd
def test_only_the_last_file_may_be_one_that_was_never_ended(tmp_path):
    rec = recording(tmp_path)
    first = tmp_path / "rec" / "0000.jsonl.zst"
    rec.tick(1, "cycle", _START, 0.0)
    rec.flush()
    open_still = first.read_bytes()
    rec.tick(2, "cycle", _START + 1, 0.0)
    rec.flush()
    rec.tick(3, "cycle", _START + 3600, 0.0)
    rec.flush()
    first.write_bytes(open_still)   # cut between two flushes: all it holds can be read
    r = reader(tmp_path)
    assert [line["i"] for line in r.ticks()] == [1, 3] and r.damaged == {first.name: 1}
    first.write_bytes(b"")
    r = reader(tmp_path)
    assert [line["i"] for line in r.ticks()] == [3] and r.damaged == {first.name: 0}


def test_the_folders_size(tmp_path):
    assert cycle_log.folder_mb(str(tmp_path / "none")) == 0.0
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f").write_bytes(b"x" * 1024 * 512)
    assert math.isclose(cycle_log.folder_mb(str(tmp_path)), 0.5)


# --- what may never be written, and when it must stop ------------------------- #


@pytest.mark.parametrize("own", ["7", "x-1", 1234567])
def test_a_layout_id_of_any_length_is_replaced(tmp_path, own):
    rec = recording(tmp_path)
    layout = {"thing_ids": {"tag": own, "phone": _DEVICE_ID, "none": None}, "floor": []}
    rec.tick(1, "cycle", _START, 0.0)
    rec.layout(1, layout)
    rec.read(1, "store.layout", (), layout)
    rec.read(1, "tags.levels_now", (), {"id": _DEVICE_ID.lower()})
    rec.flush()
    found = lines(tmp_path)
    ids = found[1]["v"]["thing_ids"]
    assert found[2]["v"]["thing_ids"] == ids and layout["thing_ids"]["tag"] == own
    assert re.fullmatch(r"h_[0-9a-f]{16}", ids["tag"]) and ids["none"] is None
    assert found[3]["v"] == {"id": ids["phone"]}   # one device, one name


_UUID = "-".join((_DEVICE_ID[:8], _DEVICE_ID[8:12], _DEVICE_ID[12:16], _DEVICE_ID[16:20], _DEVICE_ID[20:]))


@pytest.mark.parametrize("written", [
    _UUID.replace("-", "_-"), _UUID.replace("-", " - "), ":".join(_PAIRS), "-:".join(_PAIRS), ". .".join(_PAIRS), "/".join(_PAIRS).lower(),
    " ".join(_DEVICE_ID), _UUID.lower().replace("-", ""), "{" + _UUID + "}", ", ".join(_PAIRS),
])
@pytest.mark.parametrize("taught", [_DEVICE_ID, _UUID, ":".join(_PAIRS).lower()])
def test_an_id_is_found_with_any_few_separators(written, taught):
    scrubber = cycle_log.Scrubber([taught])
    text = json.dumps({"note": f"x {written} y", written: 1}, ensure_ascii=False)
    out = json.loads(scrubber.scrub(text))
    assert re.sub(r"[^0-9a-z]", "", _DEVICE_ID.lower()) not in re.sub(r"[^0-9a-z]", "", json.dumps(out, ensure_ascii=False).lower())


@pytest.mark.parametrize("between", ["\u2013", "\u00a0", "\u200b\u00b7", "\U0001f436", " \u2013 "])
def test_a_character_json_escapes_between_two_of_an_id_is_a_separator(between):
    out = cycle_log.Scrubber([_DEVICE_ID]).scrub(json.dumps({"note": between.join(_PAIRS)}))
    assert re.fullmatch(r"h_[0-9a-f]{16}", json.loads(out)["note"])


def test_an_id_after_a_backslash_and_a_u_is_no_escape():
    scrubber = cycle_log.Scrubber(["1234" + _DEVICE_ID])
    assert "1234a0" not in scrubber.scrub(json.dumps({"note": f"x\\u1234{_DEVICE_ID.lower()}"}))


def test_an_id_is_not_put_together_from_two_values():
    line = json.dumps([_DEVICE_ID[:16], _DEVICE_ID[16:]])
    assert cycle_log.Scrubber([_DEVICE_ID]).scrub(line) == line


@pytest.mark.parametrize("name", [
    f"device_tracker.bermuda_{_OTHER_ID}_bermuda_tracker", f"sensor.bermuda_{_OTHER_ID}_distance",
    "sensor.bermuda_" + "_".join(_OTHER_ID[i:i + 2] for i in range(0, 32, 2)) + "_area", f"sensor.bermuda_{_OTHER_ID}"])
def test_an_id_in_a_name_bermuda_made_is_learned_from_the_line(tmp_path, name):
    rec = recording(tmp_path)
    rec.tick(1, "cycle", _START, 0.0)
    rec.read(1, "state", ("sensor.first",), {"s": f"near {_OTHER_ID}"})   # queued before the name that teaches it
    rec.read(1, "entity_ids", ("sensor",), [name])
    rec.flush()
    assert_absent(tmp_path, _OTHER_ID)


_OLD_BEACONS = [_BEACON, f"{_DASHED}_101_20202", f"{_DASHED} 101 20202", f"{_DASHED}:101:20202", f"{_DASHED.lower().replace('-', '_')}_101_20202",
                f"aabbccddeeff {_DASHED}_101_20202", f"\u00e9{_BEACON}"]   # the last two: hex digits stand before it, in the line of JSON too


@pytest.mark.parametrize("form", _OLD_BEACONS)
@pytest.mark.parametrize("put", [
    lambda rec, form: rec.published({"t": _START, "e": "sensor.x", "s": "on", "a": {"was": form}}),
    lambda rec, form: rec.read(1, "state", (f"sensor.{form}_area",), {"s": "on"}),
    lambda rec, form: rec.read(1, "tags.levels_now", (), cycle_log.Ready({form: 80})),
])
def test_an_old_beacon_id_that_no_answer_teaches_is_learned_from_the_line(tmp_path, put, form):
    rec = recording(tmp_path)
    rec.tick(1, "cycle", _START, 0.0)
    rec.read(1, "state", ("sensor.first",), {"s": f"near {_DASHED}"})   # queued before the line that teaches it
    put(rec, form)
    rec.flush()
    assert_absent(tmp_path, _OTHER_ID)


@pytest.mark.parametrize("text", [_OTHER_ID, _DASHED, f"{_OTHER_ID}_101", f"sensor.{_OTHER_ID}_3_battery", f"{_OTHER_ID}_101_202020"])
def test_as_many_hex_digits_without_major_and_minor_stay(tmp_path, text):
    """Home Assistant's own ids look the same."""
    rec = recording(tmp_path)
    rec.read(1, "state", ("sensor.x",), {"s": text})
    rec.flush()
    assert text in all_text(tmp_path)


def test_the_probes_beacon_is_not_taken_for_a_things(tmp_path):
    """The engine knows it by its UUID (ws.py), and it follows nobody."""
    assert cycle_log._PROBE_BEACON == const.PROBE_BEACON_UUID
    uuid = const.PROBE_BEACON_UUID
    forms = [f"{uuid}_1_2", f"{uuid[:8]}-{uuid[8:12]}-{uuid[12:16]}-{uuid[16:20]}-{uuid[20:]}_1_2".upper()]
    rec = recording(tmp_path)
    rec.read(1, "state", ("sensor.x",), {"s": "on", "a": {"seen": forms}})
    rec.flush()
    assert lines(tmp_path)[0]["v"]["a"]["seen"] == forms


def test_an_error_while_looking_for_a_beacon_does_not_reach_the_engine(tmp_path, monkeypatch):
    rec = recording(tmp_path)
    monkeypatch.setattr(cycle_log, "_beacon_ids", lambda _text: 1 / 0)
    rec.tick(1, "cycle", _START, 0.0)
    rec.flush()
    assert rec.closed == "error"


def test_an_answer_is_recorded_once_a_tick(tmp_path, format_1):
    rec = recording(tmp_path)
    devices = {_DEVICE_ID: {"slug": "a", "unique_id": None}}
    for i in (1, 2):
        rec.tick(i, "cycle", _START + i, 0.0)
        assert not rec.skip(i, "state", ("sensor.x",))
        rec.read(i, "state", ("sensor.x",), {"s": "on"})
        assert rec.skip(i, "state", ("sensor.x",)) and not rec.skip(i, "state", ("sensor.y",))
        rec.read(i, "bermuda.async_get_tracked_devices", (), devices)
        # Asked again: an id that is new in the answer is learned all the same.
        assert not rec.skip(i, "bermuda.async_get_tracked_devices", ())
        rec.read(i, "bermuda.async_get_tracked_devices", (), {_OTHER_ID: {"slug": "b", "unique_id": None}})
    assert not rec.skip(None, "state", ("sensor.x",))
    rec.read(2, "tags.levels_now", (), _OTHER_ID)
    rec.flush()
    assert [line.get("n") for line in lines(tmp_path) if line["k"] == "read"] == ["state", "bermuda.async_get_tracked_devices"] * 2 + ["tags.levels_now"]
    assert_absent(tmp_path, _DEVICE_ID, _OTHER_ID)
    for i in range(3, 1000):
        rec.read(i, "state", ("sensor.x",), {"s": "on"})
    assert len(rec._held._ticks) <= 64


def test_a_disk_that_does_not_keep_up_ends_it(tmp_path, monkeypatch):
    monkeypatch.setattr(cycle_log, "_MAX_QUEUED", 10_000)
    reasons = []
    rec = recording(tmp_path, on_close=reasons.append)
    for i in range(20):   # as much again as the limit, but written in time
        rec.read(i, "state", ("sensor.x",), "x" * 1000)
        rec.flush()
    assert rec.closed is None
    before = len(lines(tmp_path))
    for i in range(20, 40):
        rec.read(i, "state", ("sensor.x",), "x" * 1000)
    assert reasons == ["overload"] and not rec._queue
    rec.flush()
    assert len(lines(tmp_path)) == before


@pytest.mark.parametrize("why", ["disk", "size"])
def test_nothing_follows_a_batch_that_failed_or_filled_it(tmp_path, monkeypatch, why):
    """Also when it was closed by hand while that batch was being written."""
    rec = recording(tmp_path, max_mb=100 if why == "disk" else 0)
    pack = cycle_log.Recording._pack

    def closing(*a):
        rec.close()
        rec.read(9, "state", ("sensor.late",), 1)   # ignored
        if why == "disk":
            raise OSError("disk full")
        return pack(*a)
    for n in (1, 2):
        rec.read(n, "state", (f"sensor.{n}",), n)
    monkeypatch.setattr(cycle_log.Recording, "_pack", closing)
    rec.flush(1)
    monkeypatch.setattr(cycle_log.Recording, "_pack", pack)
    after = lines(tmp_path)
    rec.flush()
    assert lines(tmp_path) == after and len(after) == (0 if why == "disk" else 1)
    assert len(rec._last) == len(after)   # an answer that never reached the disk is nothing to point at


@pytest.mark.parametrize("name", ["tags.levels_now", "store.layout"])
def test_the_error_names_the_reader_and_not_the_answer(tmp_path, caplog, name):
    class Thing:
        def __repr__(self):
            return _DEVICE_ID

    rec = recording(tmp_path)
    rec.read(1, name, (), {"thing_ids": {}, "odd": {_DEVICE_ID: Thing()}})
    assert rec.closed == "error" and name in caplog.text and _DEVICE_ID not in caplog.text


# --- format 2 ----------------------------------------------------------------- #


def fill(rec):
    """Three ticks and a push, with every kind of line."""
    big = {"phone|a": {"distance": 1.5, "age": None, "hist": (-70, -71)}, "tag|b": {"distance": None, "age": 2.0}}
    rec.tick(1, "cycle", _START, 0.0)
    rec.layout(1, {"floor": [1]})
    rec.read(1, "state", ("sensor.x",), {"s": "on"})
    rec.read(1, "zones", (), cycle_log.Ready(big))
    rec.published({"t": _START, "ev": "sextant_moved", "d": {"to": "Office"}})
    rec.flush()
    rec.push(2, "exit_door", ("lock.front",), _START + 1, 1.0)
    rec.read(2, "state", ("sensor.x",), {"s": "on"})
    rec.tick(3, "cycle", _START + 2, 2.0)
    rec.read(3, "zones", (), cycle_log.Ready(dict(big)))
    rec.read(3, "state", ("sensor.x",), {"s": "off"})
    rec.flush()


def assert_filled(r):
    seen = [(line["k"], line["i"], r.answer(line["i"], "state", ("sensor.x",), None), r.answer(line["i"], "zones", (), None)) for line in r.ticks()]
    big = {"phone|a": {"distance": 1.5, "age": None, "hist": [-70, -71]}, "tag|b": {"distance": None, "age": 2.0}}
    assert seen == [("tick", 1, {"s": "on"}, big), ("push", 2, {"s": "on"}, big), ("tick", 3, {"s": "off"}, big)]
    assert r.misses == {} and r.layout_at(3) == {"floor": [1]}
    assert list(r.published()) == [{"k": "pub", "t": _START, "ev": "sextant_moved", "d": {"to": "Office"}}]


@needs_zstd
@pytest.mark.parametrize("ended", [True, False])
def test_format_2_round_trips(tmp_path, ended):
    rec = recording(tmp_path)
    fill(rec)
    if ended:
        rec.close()
        rec.flush()
    r = reader(tmp_path)
    assert r.header["format"] == 2 and [p.name for p in (tmp_path / "rec").glob("*.jsonl.*")] == ["0000.jsonl.zst"]
    frame = cycle_log.zstd.ZstdDecompressor()
    frame.decompress((tmp_path / "rec" / "0000.jsonl.zst").read_bytes())
    assert frame.eof == ended   # one frame for all the flushes
    assert [(line["i"], line["n"]) for line in lines(tmp_path) if line["k"] == "read"] == [(1, "state"), (1, "zones"), (3, "state")]
    assert_filled(r)


@needs_zstd
def test_a_zstd_segment_cut_short_gives_what_came_before_the_cut(tmp_path):
    rec = recording(tmp_path)
    path = tmp_path / "rec" / "0000.jsonl.zst"
    rec.tick(1, "cycle", _START, 0.0)
    rec.flush()
    whole = path.stat().st_size
    rec.tick(2, "cycle", _START, 0.0)
    rec.read(2, "state", ("sensor.x",), "".join(map(chr, range(0x100, 0x400))))
    rec.flush()
    for cut in range(whole, path.stat().st_size, 7):
        path.write_bytes(path.read_bytes()[:-7])
        assert [line["i"] for line in reader(tmp_path).ticks()][:1] == [1]
    path.write_bytes(path.read_bytes()[:whole] + b"not zstd at all, but long enough to be looked at")
    list(reader(tmp_path).ticks())   # no error


def test_format_2_without_zstd_says_what_it_needs(tmp_path, format_1):
    recording(tmp_path)
    (tmp_path / "rec" / "0000.jsonl.zst").write_bytes(b"")
    with pytest.raises(RuntimeError, match="Python 3.14"):
        list(reader(tmp_path).ticks())


@needs_zstd
def test_each_segment_is_a_frame_of_its_own_and_an_unwritten_answer_carries_over(tmp_path):
    rec = recording(tmp_path)
    for i, t in enumerate([0, 3600, 7200], 1):
        rec.tick(i, "cycle", _START + t, 0.0)
        rec.read(i, "state", ("sensor.x",), "on")
        rec.flush()
    rec.close()
    rec.flush()
    for path in (tmp_path / "rec").glob("*.zst"):
        frame = cycle_log.zstd.ZstdDecompressor()
        frame.decompress(path.read_bytes())
        assert frame.eof and not frame.unused_data
    r = reader(tmp_path)
    assert [r.answer(line["i"], "state", ("sensor.x",), None) for line in r.ticks()] == ["on"] * 3 and not r.misses


@pytest.mark.parametrize("fallback", [True, False])
def test_an_answer_that_changed_under_a_later_push_is_still_found_by_the_tick_it_interrupted(tmp_path, monkeypatch, fallback):
    """The reader looks before the tick's own line: a change written after it is not there."""
    if fallback:
        monkeypatch.setattr(cycle_log, "zstd", None)
    rec = recording(tmp_path)
    x = ("sensor.x",)
    rec.tick(1, "cycle", _START, 0.0)
    rec.read(1, "state", x, "old")
    rec.tick(2, "cycle", _START + 1, 1.0)
    rec.push(3, "exit_door", (), _START + 1, 1.0)
    rec.read(3, "state", x, "new")
    rec.read(2, "state", x, "new")
    rec.tick(4, "cycle", _START + 2, 2.0)
    rec.read(4, "state", x, "new")
    rec.flush()
    r = reader(tmp_path)
    assert [r.answer(line["i"], "state", x, None) for line in r.ticks()] == ["old", "new", "new", "new"]
    if cycle_log.zstd:
        assert [line["i"] for line in lines(tmp_path) if line["k"] == "read"] == [1, 3, 2]


def test_without_zstd_it_writes_and_reads_format_1(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "compression", None)
    monkeypatch.setitem(sys.modules, "compression.zstd", None)   # importing it fails
    spec = importlib.util.spec_from_file_location("cycle_log_without_zstd", cycle_log.__file__)
    old = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old)
    monkeypatch.setattr(sys.modules[__name__], "cycle_log", old)
    rec = recording(tmp_path)
    fill(rec)
    assert [p.name for p in (tmp_path / "rec").glob("*.jsonl.*")] == ["0000.jsonl.gz"]
    assert [line["v"] for line in lines(tmp_path) if line["k"] == "read"][2:] == [{"same": True}, {"same": True}, {"s": "off"}]
    r = reader(tmp_path)
    assert r.header["format"] == 1
    assert_filled(r)


# --- answers that are ready to be written --------------------------------------- #


def test_a_ready_answer_is_not_looked_at_before_the_flush(tmp_path, caplog):
    class Thing:
        def __repr__(self):
            return _DEVICE_ID

    reasons = []
    rec = recording(tmp_path, on_close=reasons.append)
    rec.tick(1, "cycle", _START, 0.0)
    rec.read(1, "bermuda.big", (), cycle_log.Ready({"a": 1, _DEVICE_ID: {_DEVICE_ID: Thing()}}))
    assert rec.closed is None
    rec.flush()
    assert rec.closed == "error" and reasons == ["error"] and lines(tmp_path) == []
    assert "bermuda.big" in caplog.text and _DEVICE_ID not in caplog.text


@pytest.mark.parametrize("fallback", [True, False])
@pytest.mark.parametrize("learned", ["from the caller", "from an answer", "from its own name"])
def test_an_id_in_a_ready_answer_learned_later_never_reaches_the_disk(tmp_path, monkeypatch, learned, fallback):
    if fallback:
        monkeypatch.setattr(cycle_log, "zstd", None)
    scrubber = cycle_log.Scrubber([])
    rec = cycle_log.Recording(str(tmp_path / "rec"), {"started": _START}, scrubber, until=_START + 9, max_mb=1)
    slug = f"bermuda_{'_'.join(_PAIRS).lower()}"
    rec.read(1, "state", ("sensor.first",), {"s": f"near {_DEVICE_ID}"})
    rec.read(1, "big", (), cycle_log.Ready({
        f"{slug if learned == 'from its own name' else _DEVICE_ID}\nproxy": {"distance": 1.0},
        "phone\nproxy": {"note": ":".join(_PAIRS), "deep": [{_DEVICE_ID: (_DEVICE_ID.lower(),)}]}}))
    if learned == "from the caller":
        scrubber.add([_DEVICE_ID])
    elif learned == "from an answer":
        rec.read(1, "bermuda.async_get_tracked_devices", (), {_DEVICE_ID.lower(): {"slug": "x", "unique_id": None}})
    rec.flush()
    assert rec.closed is None
    assert_absent(tmp_path, _DEVICE_ID)
    big = next(line["v"] for line in lines(tmp_path) if line.get("n") == "big")
    (first, _), (second, value) = big.items()
    assert first.endswith("\nproxy") and second == "phone\nproxy" and value["note"] in first
    assert len(set(re.findall(r"h_[0-9a-f]{16}", all_text(tmp_path)))) == 1


def test_an_id_of_digits_in_a_ready_answer_leaves_the_line_json(tmp_path):
    rec = recording(tmp_path, secrets=["123456789012"])
    rec.read(1, "big", (), cycle_log.Ready({"a": {"n": 123456789012, "t": (1.5, 2)}, "b": {}}))
    rec.read(1, "none", (), cycle_log.Ready({}))
    rec.flush()
    big, none = (line["v"] for line in lines(tmp_path))
    assert re.fullmatch(r"h_[0-9a-f]{16}", big["a"]["n"]) and big["a"]["t"] == [1.5, 2] and big["b"] == none == {}


def test_ready_answers_count_towards_a_disk_that_does_not_keep_up(tmp_path, monkeypatch):
    monkeypatch.setattr(cycle_log, "_MAX_QUEUED", 100_000)
    rec = recording(tmp_path)
    for i in range(1, 50):
        rec.read(i, "big", (), cycle_log.Ready({str(n): i for n in range(10)}))
        rec.flush()
    assert rec.closed is None
    for i in range(50, 100):
        rec.read(i, "big", (), cycle_log.Ready({str(n): i for n in range(10)}))
    assert rec.closed == "overload" and not rec._queue


def test_ready_answers_queued_while_flushing_are_whole_and_in_order(tmp_path):
    rec = recording(tmp_path)
    done = threading.Event()

    def flusher():
        while not done.is_set():
            rec.flush()

    threads = [threading.Thread(target=flusher) for _ in range(2)]
    for thread in threads:
        thread.start()
    try:
        for i in range(1, 500):
            rec.tick(i, "cycle", _START, 0.0)
            rec.read(i, "big", (), cycle_log.Ready({str(n): [i, n] for n in range(50)}))
        rec.close()   # with some still queued
    finally:
        done.set()
        for thread in threads:
            thread.join()
    rec.flush()
    r = reader(tmp_path)
    assert [r.answer(line["i"], "big", (), None) for line in r.ticks()] == [{str(n): [i, n] for n in range(50)} for i in range(1, 500)]


# --- Bermuda's readings ---------------------------------------------------------- #

_READINGS = {
    "columns": {("phone", _MAC): {"distance": 1.5, "age": 0.5, "ref_power": -55.0, "hist_rssi": (-70, -72), "hist_stamp": (999.0, 998.5)},
                ("tag", _MAC): {"distance": None, "age": None, "hist_rssi": (), "hist_stamp": ()}},
    "history": {("phone", "probe"): {"distance": 1.5, "age": None, "history": [[-70, 999.0], [-72, 998.0]]}},
    "neither": {("phone", "probe"): {"distance": 1, "age": 0.5}},
    "empty": {},
    "none": None,
}


@pytest.mark.parametrize("readings", _READINGS.values(), ids=_READINGS)
def test_the_readings_come_back_as_they_were(readings):
    plain = bermuda_source._plain_readings(readings)
    written = json.loads(json.dumps(plain.mapping if isinstance(plain, world.Ready) else plain))
    # And from a format 1 recording, which kept the keys and the tuples.
    for recorded in (cycle_log.decode(written), round_trip(readings)):
        back = bermuda_source._live_readings((), recorded)
        assert repr(back) == repr(readings)   # its types too


@pytest.mark.parametrize("name", ["async_get_readings", "async_get_readings_by_address"])
def test_a_replay_of_the_readings_gives_the_engine_what_it_had(tmp_path, monkeypatch, name):
    mac = "aa:bb:cc:dd:ee:ff"
    snap = fake_bermuda._snapshot()
    snap["devices"][mac]["scanners"]["11:22:33:44:55:66"].update(hist_rssi=(-70, -72), hist_stamp=(999.0, 998.0))
    api = fake_bermuda._install_featureful_api(monkeypatch, snap)
    api.SNAPSHOT_FEATURES = frozenset(api.SNAPSHOT_FEATURES | {"rssi_history", "rssi_history_columns"})
    read = getattr(bermuda_source, name)
    hass = types.SimpleNamespace(data={})
    off = read(hass, include_history=True)
    rec = recording(tmp_path)
    try:
        world.record(rec)
        assert read(hass, include_history=True) is off   # recording hands out the very same object
        rec.tick(1, "cycle", _START, 0.0)
        rec.flush()
        r = reader(tmp_path)
        next(r.ticks())
        world.replay(r)
        assert repr(read(None, include_history=True)) == repr(off) and off
        assert read(None) is None
    finally:
        world.off()


# --- what a replay must not get wrong ---------------------------------------------- #


def ha_state(entity_id, value, attributes):
    """A State whose attributes are shared with whoever wrote them, as Home Assistant's are: only the outer dictionary is its own."""
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)
    return types.SimpleNamespace(entity_id=entity_id, state=value, attributes=types.MappingProxyType(dict(attributes)),
                                 last_changed=now, last_updated=now)


@pytest.fixture
def house(tmp_path):
    """The states a test fills, and a recording of what is read of them through world.py."""
    states = {}
    hass = types.SimpleNamespace(states=types.SimpleNamespace(get=states.get))
    rec = recording(tmp_path)
    world.record(rec)
    yield types.SimpleNamespace(states=states, hass=hass, rec=rec)
    world.off()


def run_tick(work):
    return world._numbered(lambda hass: work(), lambda sink, i, args, t, m: sink.tick(i, "cycle", _START, m))(None)


def replayed(tmp_path, *names):
    """Per tick, what each entity's state is in a replay: (state, attributes), or None."""
    r = reader(tmp_path)
    out = [[(v := r.answer(line["i"], "state", (name,), None)) and (v["s"], v["a"]) for name in names] for line in r.ticks()]
    return out, r


@pytest.mark.parametrize("attribute", [["one"], {"one": 1}, (["one"],)])
def test_an_attribute_changed_where_it_stands_is_recorded_though_the_state_is_the_same_object(tmp_path, house, attribute):
    house.states["sensor.x"] = ha_state("sensor.x", "on", {"inner": attribute, "n": 1})
    before = json.loads(json.dumps(attribute))
    run_tick(lambda: world.state(house.hass, "sensor.x"))
    inner = attribute[0] if isinstance(attribute, tuple) else attribute
    inner.append("two") if isinstance(inner, list) else inner.update(two=2)
    run_tick(lambda: world.state(house.hass, "sensor.x"))
    house.rec.flush()
    (first, second), r = replayed(tmp_path, "sensor.x")
    assert json.loads(json.dumps(first[0][1]["inner"])) == before and second[0][1]["inner"] == attribute != before
    assert not r.misses


def test_a_late_read_by_a_tick_long_gone_is_not_its_first_answer(tmp_path, house):
    read = lambda name: world.state(house.hass, name)
    house.states["sensor.x"] = ha_state("sensor.x", "A", {})
    run_tick(lambda: read("sensor.x"))

    def long():
        read("sensor.x")
        for n in range(70):
            run_tick(lambda: read(f"sensor.other{n}"))
        house.states["sensor.x"] = ha_state("sensor.x", "B", {})
        read("sensor.x")

    run_tick(long)
    run_tick(lambda: read("sensor.x"))
    house.rec.flush()
    seen, r = replayed(tmp_path, "sensor.x")
    assert [s for ((s, _a),) in seen] == ["A"] * 72 + ["B"]
    assert dict(r.misses) == {("state", ("sensor.x",)): 1}   # a reader cannot tell this from a first read


def test_nor_is_a_late_read_of_anything_else(tmp_path):
    rec = recording(tmp_path)
    for i in (1, 2):
        rec.tick(i, "cycle", _START, 0.0)
        rec.read(i, "room", ("x",), "A")
    for i in range(3, 73):
        rec.tick(i, "cycle", _START, 0.0)
        rec.read(i, "room", ("x",), "A")
    rec.read(2, "room", ("x",), "B")
    rec.tick(73, "cycle", _START, 0.0)
    rec.flush()
    r = reader(tmp_path)
    assert [r.answer(line["i"], "room", ("x",), None) for line in r.ticks()] == ["A"] * 72 + ["B"]


def test_the_oldest_ticks_are_forgotten_first_whatever_order_they_read_in():
    seen = cycle_log.Answered()
    for i in (5, *range(10, 73), 3):   # 3 is the 65th, and the oldest
        seen.add(i, "x")
    assert seen.number(3) is None and seen.number(None) is None and seen.number(5) == 5
    assert seen.has(5, "x") and not seen.has(3, "x")
    seen.add(3, "x")   # stays forgotten
    assert not seen.has(3, "x") and seen.has(5, "x")


def test_an_id_learned_late_has_an_unchanged_state_recorded_under_its_new_name(tmp_path, house):
    name = f"sensor.{_DEVICE_ID.lower()}"
    house.states[name] = ha_state(name, "on", {"n": 1})
    run_tick(lambda: world.state(house.hass, name))
    house.rec.flush()
    house.rec._scrubber.add([_DEVICE_ID])
    run_tick(lambda: world.state(house.hass, name))
    run_tick(lambda: world.state(house.hass, name))
    house.rec.flush()
    new = house.rec._scrubber.scrub(json.dumps(name))
    seen, r = replayed(tmp_path, json.loads(new))
    assert new != json.dumps(name) and [v for (v,) in seen] == [None, ("on", {"n": 1}), ("on", {"n": 1})]
    assert [line["i"] for line in lines(tmp_path) if line["k"] == "read"][1:] == [line["i"] for line in lines(tmp_path) if line["k"] == "tick"][1:2]


@pytest.mark.parametrize("flushed", [True, False])
def test_a_second_answer_in_the_same_tick_is_dropped(tmp_path, flushed):
    """A at tick 1; tick 2 reads A, push 3 writes B, and tick 2 reads again."""
    rec = recording(tmp_path)
    x = ("x",)
    rec.tick(1, "cycle", _START, 0.0)
    rec.read(1, "room", x, "A")
    rec.tick(2, "cycle", _START, 0.0)
    rec.read(2, "room", x, "A")
    rec.push(3, "exit_door", (), _START, 0.0)
    rec.read(3, "room", x, "B")
    if flushed:
        rec.flush()
    rec.read(2, "room", x, "B")
    rec.tick(4, "cycle", _START, 0.0)
    rec.flush()
    r = reader(tmp_path)
    assert [r.answer(line["i"], "room", x, None) for line in r.ticks()] == ["A", "A", "B", "B"]


# --- how a file ends ----------------------------------------------------------------- #


def assert_whole(path):
    """A reader that knows nothing of ours gets to the end of it."""
    with cycle_log.zstd.open(path, "rb") as f:
        assert f.read().endswith(b"\n")


@needs_zstd
@pytest.mark.parametrize("reason", ["overload", "error", "size", "time", "stopped"])
def test_every_close_ends_the_file_and_lets_the_compressor_go(tmp_path, reason):
    rec = recording(tmp_path)
    rec.tick(1, "cycle", _START, 0.0)
    rec.flush()
    assert rec._frame is not None
    rec.tick(2, "cycle", _START, 0.0)
    rec.close(reason)
    rec.flush()
    assert rec._frame is None and [line["i"] for line in lines(tmp_path)] == ([1, 2] if reason in ("time", "stopped") else [1])
    assert_whole(tmp_path / "rec" / "0000.jsonl.zst")


@needs_zstd
def test_an_error_before_anything_is_compressed_leaves_a_whole_file(tmp_path):
    rec = recording(tmp_path)
    rec.tick(1, "cycle", _START, 0.0)
    rec.flush()
    rec.read(1, "big", (), cycle_log.Ready({"a": object()}))
    rec.flush()
    assert rec.closed == "error" and rec._frame is None
    assert_whole(tmp_path / "rec" / "0000.jsonl.zst")


@needs_zstd
def test_nothing_is_added_after_a_write_that_failed_halfway(tmp_path, monkeypatch):
    rec = recording(tmp_path)
    path = tmp_path / "rec" / "0000.jsonl.zst"
    rec.tick(1, "cycle", _START, 0.0)
    rec.flush()

    def half(data):
        monkeypatch.undo()   # once: whatever comes next does reach the file
        with open(path, "ab") as f:
            f.write(data[:5])
        raise OSError("full")

    size = path.stat().st_size + 5
    monkeypatch.setattr(rec, "_append", half)
    rec.tick(2, "cycle", _START, 0.0)
    rec.flush()
    assert path.stat().st_size == size
    rec.flush()
    assert rec.closed == "error" and rec._frame is None and path.stat().st_size == size
    assert [line["i"] for line in reader(tmp_path).ticks()] == [1]


@needs_zstd
def test_the_reader_warns_of_a_cut_only_when_something_is_missing(tmp_path, caplog):
    rec = recording(tmp_path)
    path = tmp_path / "rec" / "0000.jsonl.zst"
    rec.tick(1, "cycle", _START, 0.0)
    rec.flush()
    rec.read(1, "state", ("sensor.x",), [n * 1.1 for n in range(100_000)])   # more than one block
    rec.flush()
    assert len(list(reader(tmp_path).ticks())) == 1 and caplog.text == ""   # never ended, as after a crash
    whole = path.read_bytes()
    for damaged in (*(whole[:-lost] for lost in (1, 2, 3, 4, 50, len(whole) // 2)), whole + b"\0" * 50):
        caplog.clear()
        path.write_bytes(damaged)
        assert len(list(reader(tmp_path).ticks())) == 1 and "cut short" in caplog.text


# --- the readings are held as they are ------------------------------------------------- #


@pytest.mark.parametrize("name", ["async_get_readings", "async_get_readings_by_address"])
def test_the_readings_are_queued_as_plain_made_them(tmp_path, monkeypatch, name):
    """Held by reference until the flush. The outer dictionary is the recording's own; each reading is the engine's."""
    snap = fake_bermuda._snapshot()
    fake_bermuda._install_featureful_api(monkeypatch, snap)
    made, plain = [], world.Ready
    monkeypatch.setattr(world, "Ready", lambda *a: made.append(plain(*a)) or made[-1])
    rec = recording(tmp_path)
    try:
        world.record(rec)
        answer = getattr(bermuda_source, name)(types.SimpleNamespace(data={}))
    finally:
        world.off()
    (ready,), queued = made, rec._queue[-1][-1]
    assert queued is ready and ready.mapping is not answer and len(answer) == len(ready.mapping) > 0
    assert all(a is b for a, b in zip(answer.values(), ready.mapping.values(), strict=True))
    first = next(iter(answer))
    answer.pop(first)   # the engine may do this
    assert f"{first[0]}\n{first[1]}" in ready.mapping


# --- an entity that goes away --------------------------------------------------------- #


@pytest.mark.parametrize("inner", [["one"], "scalar"])
def test_an_entity_that_goes_away_again_is_replayed_as_gone(tmp_path, house, inner):
    there = ha_state("sensor.x", "on", {"inner": inner})
    live = [None, there, None, there, there, None]
    for st in live:
        house.states["sensor.x"] = st
        run_tick(lambda: world.state(house.hass, "sensor.x"))
    house.rec.flush()
    seen, r = replayed(tmp_path, "sensor.x")
    assert [v for (v,) in seen] == [st and ("on", {"inner": inner}) for st in live] and not r.misses


# --- a read by a tick long gone ------------------------------------------------------- #


@pytest.fixture(params=["state", "another reader"])
def long_tick(request, house, monkeypatch):
    """Runs 70 ticks inside one, which then reads x: its number is forgotten by then."""
    values = {}
    if request.param == "state":
        read = lambda name: world.state(house.hass, name)
        put = lambda name, value: house.states.update({name: ha_state(name, value, {})})
    else:
        monkeypatch.setattr(world, "READERS", {})
        read = functools.partial(world.reads("state")(lambda _hass, name: values.get(name)), None)
        put = lambda name, value: values.update({name: {"s": value, "a": {}}})

    def go(*, first, change, seen_first=False):
        put("x", "A")
        run_tick(lambda: read("x"))

        def long():
            if first:
                read("x")
            for n in range(70):
                run_tick(lambda: read(f"other{n}"))
            if change:
                put("x", "B")
            if seen_first:
                run_tick(lambda: read("x"))
            read("x")

        run_tick(long)
        house.rec.flush()
    return go


@pytest.mark.parametrize("seen_first", [False, True])
def test_a_first_read_by_a_tick_long_gone_of_what_has_changed_is_counted(tmp_path, long_tick, seen_first):
    long_tick(first=False, change=True, seen_first=seen_first)
    long = [line["i"] for line in lines(tmp_path) if line["k"] == "tick"][1]
    (late,) = [line for line in lines(tmp_path) if "late" in line]
    assert (late["i"], late["late"], late["a"]) == (None, long, {"__t": ["x"]})
    r = reader(tmp_path)
    for line in r.ticks():
        if line["i"] == long:
            assert r.answer(long, "state", ("x",), None)["s"] == "A"
    assert dict(r.misses) == {("state", ("x",)): 1}


@pytest.mark.parametrize("first", [False, True])
def test_a_read_by_a_tick_long_gone_of_what_has_not_changed_is_written_and_not_counted(tmp_path, long_tick, first):
    long_tick(first=first, change=False)
    r = reader(tmp_path)
    ticks = [line["i"] for line in r.ticks() if r.answer(line["i"], "state", ("x",), None)["s"] == "A"]
    assert len(ticks) == 72 and not r.misses
    assert [line["late"] for line in lines(tmp_path) if "late" in line] == [ticks[1]]


def test_what_a_late_read_saw_is_not_the_first_answer_outside_every_tick(tmp_path):
    rec = recording(tmp_path)
    rec.tick(1, "cycle", _START, 0.0)
    rec.read(1, "room", ("x",), "A")
    rec.tick(2, "cycle", _START, 0.0)
    rec.read(None, "room", ("x",), "B", 1)
    rec.flush()
    r = reader(tmp_path)
    assert [r.answer(None, "room", ("x",), "none") for _line in r.ticks()] == ["none", "A"]


def test_world_forgets_a_tick_though_the_later_ones_told_the_recording_nothing(tmp_path, house):
    read = lambda name: world.state(house.hass, name)
    for name in ("x", *(f"other{n}" for n in range(70))):
        house.states[name] = ha_state(name, "A", {})
    run_tick(lambda: [read(name) for name in house.states])

    def long():
        read("x")
        for n in range(70):
            run_tick(lambda: read(f"other{n}"))   # unchanged, so not handed over
        house.states["x"] = ha_state("x", "B", {})
        read("x")

    run_tick(long)
    house.rec.flush()
    assert house.rec._held._forgotten == 0
    seen, _r = replayed(tmp_path, "x")
    assert [s for ((s, _a),) in seen] == ["A"] * 72
    ticks = [line["i"] for line in lines(tmp_path) if line["k"] == "tick"]
    assert [line["late"] for line in lines(tmp_path) if "late" in line] == [ticks[1]]


# --- the same big answer outside every tick --------------------------------------------- #


def test_a_big_answer_asked_for_again_outside_every_tick_is_queued_once(tmp_path):
    rec = recording(tmp_path)
    big = {f"entry {n}": {"n": n} for n in range(1200)}
    ask = lambda source, times=1: [rec.read(None, "big", (), cycle_log.Ready(dict(source), source)) for _ in range(times)]
    ask(big, 500)
    assert rec.closed is None and rec.queued == 1
    other = dict(big)
    ask(other, 500)
    assert rec.closed is None and rec.queued == 2
    ask(big)   # not the last one
    assert rec.queued == 3
    rec.read(None, "big", (), cycle_log.Ready(big), 1)   # a late one always is
    rec.read(None, "other", (), cycle_log.Ready(big))
    assert rec.queued == 5
    rec.flush()
    rec._scrubber.add([_DEVICE_ID])   # its entries may be named otherwise now
    rec.read(None, "big", (), cycle_log.Ready(big))
    assert rec.queued == 6


# --- the same large answer in tick after tick --------------------------------------------- #


def _pin_store(first=0):
    """A store's answer, some 120,000 characters of it, and a new object each time it is loaded."""
    return {"marks": [{"id": n, "samples": [0.25] * 100} for n in range(first, first + 240)], "next_id": 7}


def _bodies(rec) -> int:
    """How many whole answers of that size wait in the queue."""
    return sum(isinstance(line[-1], str) and len(line[-1]) > 100_000 for line in rec._queue)


def test_a_large_answer_read_again_from_tick_after_tick_is_queued_once(tmp_path, monkeypatch):
    size = len(json.dumps(_pin_store(), separators=(",", ":")))
    monkeypatch.setattr(cycle_log, "_MAX_QUEUED", int(size * 7.3))   # as the real limit stands to the real pin store
    rec = recording(tmp_path)
    for i in range(1, 9):
        rec.tick(i, "radar", _START + i, float(i))
        rec.read(i, "store.truth", (), _pin_store())
    assert rec.closed is None, "eight copies were over the limit"
    assert _bodies(rec) == 1 and rec.waiting < 2 * size
    [body] = [line[-1] for line in rec._queue if isinstance(line[-1], str) and len(line[-1]) > 100_000]
    again = [line[-1].text for line in rec._queue if isinstance(line[-1], cycle_log._Again)]
    assert len(again) == 7 and all(text is body for text in again), "the one text, not seven equal ones"
    rec.flush()
    assert rec.waiting == 0
    reads = [line["v"] for line in lines(tmp_path) if line["k"] == "read"]
    assert reads[0] == _pin_store() and len(reads) == (1 if cycle_log.zstd else 8) and all(v == {"same": True} for v in reads[1:])
    r = reader(tmp_path)
    assert [r.answer(line["i"], "store.truth", (), None) for line in r.ticks()] == [_pin_store()] * 8


def test_a_large_answer_that_changes_is_queued_whole_each_time_it_does(tmp_path):
    rec = recording(tmp_path)
    loads = [_pin_store(), _pin_store(), _pin_store(1), _pin_store(1), _pin_store(), _pin_store()]
    for i, store in enumerate(loads, 1):
        rec.tick(i, "radar", _START + i, float(i))
        rec.read(i, "store.truth", (), store)
        rec.read(i, "store.other", (), store)   # another question's answer is its own
    assert _bodies(rec) == 6
    rec.flush()
    r = reader(tmp_path)
    assert [r.answer(line["i"], "store.truth", (), None) for line in r.ticks()] == loads


@pytest.mark.parametrize("between", [None, cycle_log.Ready({"n": 1})], ids=["nothing", "a ready answer"])
def test_a_large_answer_that_takes_turns_with_a_small_one_is_counted_whole_each_time(tmp_path, between):
    """Each of them is written whole, so each must count as what the writer will hold."""
    size = len(json.dumps(_pin_store(), separators=(",", ":")))
    rec = recording(tmp_path)
    loads = [_pin_store() if i % 2 else between for i in range(1, 9)]
    for i, store in enumerate(loads, 1):
        rec.tick(i, "radar", _START + i, float(i))
        rec.read(i, "store.truth", (), store)
    assert _bodies(rec) == 4 and rec.waiting >= 4 * size
    rec.flush()
    assert rec.waiting == 0
    assert sum(line["k"] == "read" and line["v"] == _pin_store() for line in lines(tmp_path)) == 4
    if between is None:
        r = reader(tmp_path)
        assert [r.answer(line["i"], "store.truth", (), "none") for line in r.ticks()] == loads


def test_a_large_answer_read_again_after_an_id_was_learned_is_written_under_the_new_name(tmp_path):
    scrubber = cycle_log.Scrubber([])
    rec = cycle_log.Recording(str(tmp_path / "rec"), {"started": _START}, scrubber, until=_START + 9, max_mb=1)
    store = lambda: {**_pin_store(), "of": f"tag {_DEVICE_ID}"}
    rec.tick(1, "radar", _START, 0.0)
    rec.read(1, "store.truth", (), store())
    rec.flush()
    scrubber.add([_DEVICE_ID])
    rec.tick(2, "radar", _START + 1, 1.0)
    rec.read(2, "store.truth", (), store())
    assert _bodies(rec) == 1, "it will be written whole, so it counts whole"
    rec.flush()
    assert [line["v"]["of"] for line in lines(tmp_path) if line["k"] == "read"] == [f"tag {_DEVICE_ID}", "tag " + scrubber.stand_in(_DEVICE_ID)]


@pytest.mark.parametrize("name", ["async_get_readings", "async_get_readings_by_address"])
def test_the_readings_asked_for_in_a_loop_do_not_fill_the_queue(tmp_path, monkeypatch, name):
    fake_bermuda._install_featureful_api(monkeypatch, fake_bermuda._snapshot())
    hass = types.SimpleNamespace(data={})
    bermuda_source.hold(hass, True)   # the same readings, however long this takes
    rec = recording(tmp_path)
    count = lambda: sum(isinstance(line[-1], cycle_log.Ready) for line in rec._queue)
    try:
        world.record(rec)
        for _ in range(500):
            getattr(bermuda_source, name)(hass)
        assert count() == 1
        bermuda_source.async_invalidate_cache(hass)
        getattr(bermuda_source, name)(hass)
        assert count() == 2
    finally:
        world.off()


# --- what older recordings hold ----------------------------------------------------------- #


def by_hand(tmp_path, *segments):
    folder = tmp_path / "rec"
    folder.mkdir()
    (folder / "header.json").write_text(json.dumps({"format": 1, "contract": 1, "started": _START}))
    for n, segment in enumerate(segments):
        (folder / f"{n:04d}.jsonl.gz").write_bytes(gzip.compress("".join(json.dumps(line) + "\n" for line in segment).encode()))


def hand_tick(i):
    return {"k": "tick", "i": i, "n": "cycle", "t": _START, "m": 0.0}


def hand_read(i, v):
    return {"k": "read", "i": i, "n": "room", "a": {"__t": ["x"]}, "v": v}


def test_the_first_of_two_lines_of_a_tick_is_its_answer(tmp_path):
    by_hand(tmp_path, [hand_tick(1), hand_read(1, "A"), hand_read(1, "B"), hand_tick(2)])
    r = reader(tmp_path)
    assert [r.answer(line["i"], "room", ("x",), None) for line in r.ticks()] == ["A", "B"]


def test_same_points_at_an_answer_in_an_earlier_file(tmp_path):
    by_hand(tmp_path, [hand_tick(1), hand_read(1, "A")], [hand_tick(2), hand_read(2, {"same": True})])
    r = reader(tmp_path)
    assert [r.answer(line["i"], "room", ("x",), None) for line in r.ticks()] == ["A", "A"] and not r.misses


@pytest.mark.parametrize("replaced", [False, True])
def test_a_reader_asked_with_a_list_does_not_stop_the_recording(tmp_path, house, monkeypatch, replaced):
    monkeypatch.setattr(world, "READERS", {})
    read = world.reads("sum", replaced=lambda _value: replaced)(lambda _hass, numbers: sum(numbers))
    for numbers in ([1, 2], [1, 2], [3]):
        run_tick(lambda: read(None, numbers))
    assert world.mode == "record" and house.rec.closed is None
    house.rec.flush()
    r = reader(tmp_path)
    assert [r.answer(line["i"], "sum", (numbers,), None) for line, numbers in zip(r.ticks(), ([1, 2], [1, 2], [3]))] == [3, 3, 3]


def test_a_reader_newer_than_the_recording_gets_the_default_and_is_counted_apart(tmp_path):
    # A header from before it held the list: that recording knows what release 2026.12.24.7 read.
    for folder, header, new, known in (("old", {}, "registry.has", "state"), ("listed", {"readers": ["registry.has"]}, "state", "registry.has")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "header.json").write_text(json.dumps(header))
        reader = cycle_log.Reader(str(tmp_path / folder))
        assert [reader.answer(1, new, ("sensor.a",), "the default") for _ in range(2)] == ["the default"] * 2
        assert reader.unknown == {new: 2} and not reader.misses
        assert reader.answer(1, known, ("sensor.a",), 7) == 7 and reader.misses == {(known, ("sensor.a",)): 1}


def test_the_readers_of_the_release_before_the_list_are_44():
    engine = Path(cycle_log.__file__).parent
    before = importlib.util.spec_from_file_location("cycle_log_as_it_is", engine / "cycle_log.py")
    module = importlib.util.module_from_spec(before)
    before.loader.exec_module(module)
    assert len(module._READERS_BEFORE) == 44 and not {"registry.device_name", "registry.has", "registry.battery", "registry.device_count"} & module._READERS_BEFORE
