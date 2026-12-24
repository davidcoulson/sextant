"""The recording files (sextant/cycle_log.py): the encoding, the scrubber, the writer and the reader."""
import gzip
import json
import math
import re
import stat
import threading
import types
import weakref
from collections import deque
from datetime import datetime, timezone

import pytest

import sextant  # noqa: F401 - its import registers the readers
from sextant import bermuda_source, cycle_log, world

import test_bermuda_source as fake_bermuda

# Made up: 16 bytes counting up, so no real device can have it.
_DEVICE_ID = "".join(f"{n:02X}" for n in range(0xA0, 0xB0))
_OTHER_ID = "".join(f"{n:02x}" for n in range(0xC0, 0xD0))
_PAIRS = [_DEVICE_ID[i:i + 2] for i in range(0, 32, 2)]
_START = 1_000_000.0


def recording(tmp_path, *, secrets=(), until=_START + 86400, max_mb=100, on_close=None, header=None):
    return cycle_log.Recording(
        str(tmp_path / "rec"), {"format": 1, "started": _START, **(header or {})}, cycle_log.Scrubber(secrets),
        until=until, max_mb=max_mb, on_close=on_close,
    )


def reader(tmp_path):
    return cycle_log.Reader(str(tmp_path / "rec"))


def all_text(tmp_path):
    """Every file of the recording, unpacked."""
    files = sorted(p for p in (tmp_path / "rec").rglob("*") if p.is_file())
    return "\n".join((gzip.decompress(p.read_bytes()) if p.suffix == ".gz" else p.read_bytes()).decode() for p in files)


def lines(tmp_path):
    return [json.loads(line) for p in sorted((tmp_path / "rec").glob("*.gz")) for line in gzip.decompress(p.read_bytes()).splitlines()]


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
    rec.read(1, "state", (f"sensor.{_DEVICE_ID}",), {"s": "on"})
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


def test_a_repeat_answer_is_written_as_same(tmp_path):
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
    assert [line["i"] for line in lines(tmp_path)] == [1] and len(list((tmp_path / "rec").glob("*.gz"))) == 1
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
    assert {p.name: stat.S_IMODE(p.stat().st_mode) for p in folder.iterdir()} == {"header.json": 0o600, "0000.jsonl.gz": 0o600}


def test_it_never_writes_into_an_older_recording(tmp_path):
    recording(tmp_path)
    with pytest.raises(FileExistsError):
        recording(tmp_path)


def test_an_hour_has_its_own_segment_and_the_clock_going_back_does_not_reorder(tmp_path):
    rec = recording(tmp_path)
    for i, t in enumerate([0, 3599, 3600, 3500, 7300], 1):
        rec.tick(i, "cycle", _START + t, 0.0)
        rec.flush()
    assert sorted(p.name for p in (tmp_path / "rec").glob("*.gz")) == ["0000.jsonl.gz", "0001.jsonl.gz", "0002.jsonl.gz"]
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
            assert r.answer(2, "state", x, None) == {"n": 2}
            assert r.answer(2, "state", y, "default") == "default"   # only answered later
        else:
            assert r.answer(3, "state", x, None) == {"n": 2}
            r.answer(3, "state", x, None)["n"] = 99   # the engine may change what it is given
            assert r.answer(3, "state", x, None) == {"n": 2}
            assert r.answer(3, "state", y, "default") is None
    assert seen == [("tick", "cycle", None, _START, 0.0), ("push", "exit_door", ("lock.front", "on"), _START + 1, 1.0),
                    ("tick", "cycle", None, _START + 3700, 2.0)]
    assert dict(r.misses) == {("state", y): 1}


def test_an_answer_in_a_later_segment_than_its_tick_is_known_to_later_ticks(tmp_path):
    rec = recording(tmp_path)
    rec.tick(1, "cycle", _START, 0.0)
    rec.flush()
    rec.tick(2, "cycle", _START + 3700, 1.0)
    rec.read(1, "state", ("sensor.x",), "late")
    rec.tick(3, "cycle", _START + 3701, 2.0)
    rec.flush()
    r = reader(tmp_path)
    assert [r.answer(line["i"], "state", ("sensor.x",), None) for line in r.ticks()] == [None, None, "late"]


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


@pytest.mark.parametrize("walk", ["ticks", "published", "layout_at"])
def test_a_segment_is_let_go_before_the_next_is_loaded(tmp_path, monkeypatch, walk):
    for n in range(4):
        write_segment(tmp_path, n, {"k": "tick", "i": n, "n": "cycle", "t": _START, "m": 0.0},
                      {"k": "read", "i": n, "n": "state", "a": {"__t": ["x"]}, "v": n},
                      {"k": "layout", "i": n, "v": {}}, {"k": "pub", "t": _START})
    r = reader(tmp_path)
    made, alive_at_open = [], []

    class Line(dict):   # a plain dictionary takes no weak reference
        pass

    def loads(text):
        line = Line(json.loads(text))
        made.append(weakref.ref(line))
        return line

    def opened(*args, **kwargs):
        alive_at_open.append(sum(ref() is not None for ref in made))
        return gzip.open(*args, **kwargs)

    monkeypatch.setattr(cycle_log, "json", types.SimpleNamespace(loads=loads, dumps=json.dumps))
    monkeypatch.setattr(cycle_log, "gzip", types.SimpleNamespace(open=opened, BadGzipFile=gzip.BadGzipFile))
    if walk == "layout_at":
        r.layout_at(3)
    else:
        deque(getattr(r, walk)(), maxlen=0)
    assert len(made) == 16 and alive_at_open == [0, 0, 0, 0]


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


def test_a_segment_cut_short_gives_what_came_before_the_cut(tmp_path):
    rec = recording(tmp_path)
    rec.tick(1, "cycle", _START, 0.0)
    rec.flush()
    path = tmp_path / "rec" / "0000.jsonl.gz"
    path.write_bytes(path.read_bytes() + gzip.compress(b'{"k":"tick","i":2}\n')[:-12])
    assert [line["i"] for line in reader(tmp_path).ticks()] == [1]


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


def test_an_answer_is_recorded_once_a_tick(tmp_path):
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
    assert len(rec._held) <= 64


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
    compress = gzip.compress

    def closing(*a):
        rec.close()
        rec.read(9, "state", ("sensor.late",), 1)   # ignored
        if why == "disk":
            raise OSError("disk full")
        return compress(*a)
    for n in (1, 2):
        rec.read(n, "state", (f"sensor.{n}",), n)
    monkeypatch.setattr(cycle_log.gzip, "compress", closing)
    rec.flush(1)
    monkeypatch.setattr(cycle_log.gzip, "compress", compress)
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
