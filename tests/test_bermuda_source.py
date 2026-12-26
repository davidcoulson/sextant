"""Tests for the direct Bermuda data path (sextant.bermuda_source).

Sextant used to source thing<->receiver distances by scraping
``sensor.<device>_distance_to_<scanner>`` out of the state machine, which
forces every one of those entities to be enabled. These cover the replacement
path that reads Bermuda's in-memory snapshot instead, and — importantly — that
Sextant still falls back to entity scraping when Bermuda's API is not available.

Everything here is built from the live snapshot alone. An earlier version of
this module (and these tests) mocked the entity registry too, on the theory
that Bermuda's frozen entity_ids were a more reliable join key than a
recomputed slug. That stopped being true once `create_scanner_entities=False`
became a supported Bermuda configuration: with no entities being created,
there is nothing in the registry to mock meaningfully, and every test that
still faked one would just be exercising code this module no longer has.
"""

import json
import sys
import types

import sextant
from sextant import bermuda_source

from test_positioning import SCALE, run


def _floor_json(scanner_slug):
    """A minimal coordinates_json with one floor and one placed receiver."""
    return json.dumps({"floor": [{"name": "F1", "receivers": [{"entity_id": scanner_slug, "scanner_uid": None}]}]})


# --- fakes ------------------------------------------------------------------ #


def _install_bermuda_api(monkeypatch, snapshot, coordinator=object()):
    """Install a fake `custom_components.bermuda.api` in sys.modules."""
    parent = sys.modules.get("custom_components") or types.ModuleType("custom_components")
    pkg = types.ModuleType("custom_components.bermuda")
    api = types.ModuleType("custom_components.bermuda.api")
    api.SNAPSHOT_VERSION = 1
    api.async_get_coordinator = lambda _hass: coordinator
    api.async_get_advert_snapshot = lambda _hass, *a, **kw: snapshot
    pkg.api = api
    parent.bermuda = pkg
    monkeypatch.setitem(sys.modules, "custom_components", parent)
    monkeypatch.setitem(sys.modules, "custom_components.bermuda", pkg)
    monkeypatch.setitem(sys.modules, "custom_components.bermuda.api", api)
    return api


def _snapshot(distance=2.3, age=1.0, version=1, tracked=True):
    return {
        "version": version,
        "stamp": 1000.0,
        "devices": {
            "aa:bb:cc:dd:ee:ff": {
                "name": "Phone",
                "slug": "phone",
                "unique_id": "aa:bb:cc:dd:ee:ff",
                "tracked": tracked,
                "area_id": None,
                "area_name": None,
                "scanners": {
                    "11:22:33:44:55:66": {
                        "name": "Probe",
                        "slug": "probe",
                        "address": "11:22:33:44:55:66",
                        "unique_id": "99:88:77:66:55:44",
                        "address_wifi_mac": "99:88:77:66:55:44",
                        "area_id": None,
                        "area_name": None,
                        "distance": distance,
                        "distance_raw": distance,
                        "rssi": -70,
                        "stamp": 999.0,
                        "age": age,
                    }
                },
            }
        },
    }


# --- slug map --------------------------------------------------------------- #


def test_slug_map_joins_from_the_snapshot(monkeypatch):
    """Built entirely from the live snapshot - no entity registry involved,
    since with create_scanner_entities=False there may be no registry entries
    to read at all."""
    _install_bermuda_api(monkeypatch, _snapshot())

    mapping = bermuda_source.async_build_slug_map(object())

    assert mapping[("phone", "probe")] == ("aa:bb:cc:dd:ee:ff", "99:88:77:66:55:44")


def _two_device_snapshot():
    """One device (newcat) has only been heard by "probe" so far; another
    (oldcat) has also been heard by "kitchen". Both are tracked. Standalone
    (not layered on `_snapshot()`) so there is no risk of an unrelated fixture
    device also reporting a same-named scanner and making the borrow
    ambiguous."""
    base = {"version": 1, "stamp": 1000.0, "devices": {}}
    base["devices"]["newcat-addr"] = {
        "name": "Newcat",
        "slug": "newcat",
        "unique_id": "newcat-uid",
        "tracked": True,
        "area_id": None,
        "area_name": None,
        "scanners": {
            "probe-addr": {
                "name": "Probe",
                "slug": "probe",
                "address": "probe-addr",
                "unique_id": "probe-addr",
                "address_wifi_mac": None,
                "area_id": None,
                "area_name": None,
                "distance": 1.2,
                "distance_raw": 1.2,
                "rssi": -60,
                "stamp": 999.0,
                "age": 0.5,
            }
        },
    }
    base["devices"]["oldcat-addr"] = {
        "name": "Oldcat",
        "slug": "oldcat",
        "unique_id": "oldcat-uid",
        "tracked": True,
        "area_id": None,
        "area_name": None,
        "scanners": {
            "kitchen-addr": {
                "name": "Kitchen",
                "slug": "kitchen",
                "address": "kitchen-addr",
                "unique_id": "kitchen-addr",
                "address_wifi_mac": None,
                "area_id": None,
                "area_name": None,
                "distance": 3.1,
                "distance_raw": 3.1,
                "rssi": -70,
                "stamp": 999.0,
                "age": 1.5,
            }
        },
    }
    return base


def test_slug_map_borrows_scanner_coverage_across_devices(monkeypatch):
    """A device only recently tracked (a replaced collar, say) may only have
    been HEARD by a handful of scanners so far, while a long-tracked device
    has been heard by nearly all of them. Since a scanner's slug depends only
    on its own name, the map must offer every scanner seen by ANY device to
    every tracked device, not just the ones that device's own adverts happen
    to include yet — measured in production as 18 of 48 receivers reachable
    for a just-swapped thing versus 45+ for everything else, which silently
    starved that thing's solve."""
    _install_bermuda_api(monkeypatch, _two_device_snapshot())

    mapping = bermuda_source.async_build_slug_map(object())

    # newcat has not been heard by "kitchen" yet, but can still resolve
    # against it via oldcat's live advert of that scanner.
    assert mapping[("newcat", "kitchen")] == ("newcat-uid", "kitchen-addr")
    assert mapping[("newcat", "probe")] == ("newcat-uid", "probe-addr")
    assert mapping[("oldcat", "probe")] == ("oldcat-uid", "probe-addr")


def test_readings_resolve_for_a_scanner_the_device_has_no_advert_for(monkeypatch):
    """End-to-end: a device hasn't been heard by a scanner yet, but another
    tracked device has — the borrowed slug map must still produce nothing for
    the pair that genuinely has no reading (no advert, no reading), while a
    device WITH an advert for a scanner resolves normally."""
    _install_bermuda_api(monkeypatch, _two_device_snapshot())

    readings = bermuda_source.async_get_readings(object())

    assert readings[("oldcat", "kitchen")] == {"distance": 3.1, "age": 1.5}
    # newcat was never heard by "kitchen", so there is no live data to report
    # even though the slug map offers the pair - readings only exist where
    # Bermuda actually has an advert for that exact (device, scanner) pair.
    assert ("newcat", "kitchen") not in readings


# --- readings --------------------------------------------------------------- #


def test_readings_resolve_distance_and_age(monkeypatch):
    _install_bermuda_api(monkeypatch, _snapshot(distance=4.5, age=2.0))

    readings = bermuda_source.async_get_readings(object())

    assert readings == {("phone", "probe"): {"distance": 4.5, "age": 2.0}}


def test_readings_none_when_bermuda_absent(monkeypatch):
    """No Bermuda -> None, so the caller falls back to entity scraping."""
    monkeypatch.setitem(sys.modules, "custom_components.bermuda", None)
    assert bermuda_source.async_get_readings(object()) is None
    assert bermuda_source.async_api_available(object()) is False


def test_readings_none_on_unknown_snapshot_version(monkeypatch):
    """A future, incompatible snapshot must fall back rather than be misread."""
    _install_bermuda_api(monkeypatch, _snapshot(version=999))

    assert bermuda_source.async_get_readings(object()) is None


def test_readings_none_when_bermuda_not_set_up(monkeypatch):
    """Bermuda installed but no config entry -> snapshot is None."""
    _install_bermuda_api(monkeypatch, None, coordinator=None)

    assert bermuda_source.async_get_readings(object()) is None


def test_subscribe_uses_the_coordinator_listener(monkeypatch):
    """Push path is the coordinator's own listener — no bespoke event, nothing
    crossing the websocket."""
    calls = []

    class _Coord:
        def async_add_listener(self, cb):
            calls.append(cb)
            return "unsub"

    _install_bermuda_api(monkeypatch, _snapshot(), coordinator=_Coord())

    def _cb():
        pass

    assert bermuda_source.async_subscribe(object(), _cb) == "unsub"
    assert calls == [_cb]


# --- end-to-end through update_receiver_radii -------------------------------- #


class _NoStates:
    """A hass whose state machine is EMPTY — proves the direct path needs no
    entities at all."""

    states = type("S", (), {"get": staticmethod(lambda _eid: None)})()


def _run_radii_direct(monkeypatch, distance, age=1.0, max_age=None):
    _install_bermuda_api(monkeypatch, _snapshot(distance=distance, age=age))

    rec = {"entity_id": "probe", "cords": {"x": 0, "y": 0}}
    data = {"floor": [{"name": "F", "scale": SCALE, "receivers": [rec]}]}
    if max_age is not None:
        data["reading_max_age"] = max_age
    run(sextant.update_receiver_radii(_NoStates(), {"entity": "phone", "data": data}))
    return rec


def test_radii_computed_with_no_entities_in_the_state_machine(monkeypatch):
    """The whole point: same result as the entity path, zero entities."""
    rec = _run_radii_direct(monkeypatch, 2.3)

    assert abs(rec["distance"] - 2.3) < 1e-9
    assert abs(rec["cords"]["r"] - SCALE * 2.3) < 1e-6


def test_direct_path_honours_stale_reading_max_age(monkeypatch):
    """`age` from the snapshot is seconds since the scanner last HEARD the
    device, and must gate exactly like the entity path's last_updated did."""
    rec = _run_radii_direct(monkeypatch, 2.3, age=120.0, max_age=30)

    assert "distance" not in rec


def test_a_near_zero_distance_is_no_reading(monkeypatch):
    """~0 m is a scanner's sentinel (a wall tablet read a phone across the house
    at 0.0), not a measurement: it would anchor the thing to that scanner."""
    assert "distance" not in _run_radii_direct(monkeypatch, 0.003)
    assert abs(_run_radii_direct(monkeypatch, 0.2)["distance"] - 0.2) < 1e-9


def test_near_only_proxy_counts_only_inside_its_cut_off(monkeypatch):
    """near_only_m compares Bermuda's raw distance, before correction: a raw
    reading past the cut-off is dropped even when the correction shrinks it."""
    def go(distance, **rx):
        _install_bermuda_api(monkeypatch, _snapshot(distance=distance))
        rec = {"entity_id": "probe", "cords": {"x": 0, "y": 0}, "distance": 9.9, **rx}
        data = {"floor": [{"name": "F", "scale": SCALE, "receivers": [rec]}]}
        run(sextant.update_receiver_radii(_NoStates(), {"entity": "phone", "data": data}))
        return rec

    assert "distance" not in go(0.8, near_only_m=0.4)
    assert "distance" not in go(0.4, near_only_m=0.4)
    assert abs(go(0.3, near_only_m=0.4)["distance"] - 0.3) < 1e-9
    # Corrected to 0.25 m, but Bermuda read 0.5 m: still past the cut-off.
    assert "distance" not in go(0.5, near_only_m=0.4, correction=0.5)
    assert abs(go(0.8, near_only_m=0)["distance"] - 0.8) < 1e-9
    assert abs(go(0.8, near_only_m=True)["distance"] - 0.8) < 1e-9


def test_a_slant_well_under_the_mount_height_is_no_reading(monkeypatch):
    """A ceiling proxy 2.4 m up cannot hear a cat (0.2 m) at 1.7 m; a carried phone's height is a guess."""
    def go(distance, thing_h, **rx):
        _install_bermuda_api(monkeypatch, _snapshot(distance=distance))
        rec = {"entity_id": "probe", "cords": {"x": 0, "y": 0}, "distance": 9.9, "height": 2.4, **rx}
        data = {"floor": [{"name": "F", "scale": SCALE, "receivers": [rec]}], "thing_heights": {"phone": thing_h}}
        run(sextant.update_receiver_radii(_NoStates(), {"entity": "phone", "data": data}))
        return rec

    assert "distance" not in go(1.7, 0.2)
    assert abs(go(2.1, 0.2)["distance"] - 2.1) < 1e-9
    assert abs(go(1.2, 1.0)["distance"] - 1.2) < 1e-9               # phone held higher: kept
    assert abs(go(0.3, 0.2, height=1.1)["distance"] - 0.3) < 1e-9   # under 1 m above: no rule
    assert abs(go(0.8, 0.2, near_only_m=1.0)["distance"] - 0.8) < 1e-9   # near-only keeps its cut-off


def test_direct_path_drops_receiver_when_bermuda_reports_no_distance(monkeypatch):
    """distance None is Bermuda's own 'this scanner can no longer hear it'
    timeout, and must take the receiver out of the solve."""
    _install_bermuda_api(monkeypatch, _snapshot(distance=None))

    rec = {"entity_id": "probe", "cords": {"x": 0, "y": 0}, "distance": 9.9}
    data = {"floor": [{"name": "F", "scale": SCALE, "receivers": [rec]}]}
    run(sextant.update_receiver_radii(_NoStates(), {"entity": "phone", "data": data}))

    assert "distance" not in rec


def test_falls_back_to_entities_when_api_unavailable(monkeypatch):
    """With no Bermuda API, the original entity path must still work — this is
    what keeps existing installs running."""
    monkeypatch.setitem(sys.modules, "custom_components.bermuda", None)

    class St:
        state = "2.3"
        attributes = {"unit_of_measurement": "m"}

    class Hass:
        states = type("S", (), {"get": staticmethod(lambda _eid: St())})()

    rec = {"entity_id": "probe", "cords": {"x": 0, "y": 0}}
    data = {"floor": [{"name": "F", "scale": SCALE, "receivers": [rec]}]}
    run(sextant.update_receiver_radii(Hass(), {"entity": "phone", "data": data}))

    assert abs(rec["distance"] - 2.3) < 1e-9


# --- discovery: which devices are trackable ---------------------------------- #


def test_tracked_prefixes_come_from_bermuda_not_from_entities(monkeypatch):
    """The regression that mattered: Sextant decided what it could track by
    enumerating distance ENTITIES, so with them disabled it found nothing and
    logged "no devices present to track". Discovery must follow Bermuda's own
    tracked flag instead."""
    _install_bermuda_api(monkeypatch, _snapshot(tracked=True))

    assert bermuda_source.async_get_tracked_device_prefixes(object()) == {"phone"}


def test_untracked_devices_are_not_offered(monkeypatch):
    """Bermuda knows about hundreds of transient MACs; only the ones the user
    configured it to track (create_sensor) get distance entities, and only
    those should reach Sextant."""
    _install_bermuda_api(monkeypatch, _snapshot(tracked=False))

    assert bermuda_source.async_get_tracked_device_prefixes(object()) == set()


def test_renamed_device_is_never_offered_under_more_than_one_prefix(monkeypatch):
    """Regression for a production incident: a device renamed after its
    entities were first created (a generic tag name replaced with a pet's
    name) used to have TWO device_prefixes in the entity registry pointing at
    the same physical device, since Bermuda's entity_ids are frozen at
    creation and never follow a later rename - which spawned a second,
    duplicate Sextant thing for what is physically one device.

    Reading the prefix directly from the snapshot's CURRENT slug makes this
    structurally impossible rather than merely deduplicated after the fact:
    a stale entity_id under the device's old name is never consulted at all
    (this module does not read the entity registry for anything), so there
    is nothing left that could produce a second prefix - proven here simply
    by there being only one live slug, "newname", regardless of what history
    the (untouched) entity registry might still be holding onto."""
    snapshot = _snapshot()
    snapshot["devices"]["aa:bb:cc:dd:ee:ff"]["slug"] = "newname"
    _install_bermuda_api(monkeypatch, snapshot)

    prefixes = bermuda_source.async_get_tracked_device_prefixes(object())

    assert prefixes == {"newname"}


def test_tracked_prefixes_none_without_api(monkeypatch):
    monkeypatch.setitem(sys.modules, "custom_components.bermuda", None)
    assert bermuda_source.async_get_tracked_device_prefixes(object()) is None


def test_snapshot_distance_pairs_need_no_registry_entities(monkeypatch):
    """The receiver picker and debug views used to read these ids from the
    entity registry, which survived entities being disabled. That breaks
    entirely once create_scanner_entities=False stops any from being created
    at all - so this must work with a completely empty (unpatched) registry,
    built only from the live snapshot's tracked devices and their adverts."""
    _install_bermuda_api(monkeypatch, _snapshot())

    ids = bermuda_source.async_get_snapshot_distance_pairs(object())

    assert ids == ["sensor.phone_distance_to_probe"]


def test_snapshot_distance_pairs_none_without_api(monkeypatch):
    monkeypatch.setitem(sys.modules, "custom_components.bermuda", None)
    assert bermuda_source.async_get_snapshot_distance_pairs(object()) is None


def test_discovery_survives_with_an_empty_state_machine(monkeypatch):
    """End-to-end through Sextant's own helper: zero entities in hass.states, yet
    the tracked device and its receiver slug are still discovered."""
    _install_bermuda_api(monkeypatch, _snapshot())

    ids = sextant._bermuda_distance_sensor_ids(_NoStates())
    assert ids == ["sensor.phone_distance_to_probe"]

    slugs, with_reading = sextant._scanner_slugs_and_readings(_NoStates())
    assert slugs == {"probe"}
    # "has a live reading" now means Bermuda reports a distance, not that an
    # entity state is non-unknown.
    assert with_reading == {"probe"}


def test_receiver_with_no_distance_is_not_counted_as_live(monkeypatch):
    _install_bermuda_api(monkeypatch, _snapshot(distance=None))

    slugs, with_reading = sextant._scanner_slugs_and_readings(_NoStates())
    assert slugs == {"probe"}
    assert with_reading == set()


# --- debug views (receiver linking / beacon links) --------------------------- #


def test_scanner_linking_uses_live_readings_not_entity_state(monkeypatch):
    """The receivers debug view used to read hass.states directly, which
    cannot work at all once distance entities are disabled or, with
    create_scanner_entities=False, never created. It must report "live" from
    Bermuda's own reading instead."""
    _install_bermuda_api(monkeypatch, _snapshot(distance=2.3))
    coordinates_json = _floor_json("probe")

    result = sextant._scanner_linking(_NoStates(), coordinates_json)

    assert len(result["placed"]) == 1
    row = result["placed"][0]
    assert row["status"] == "live"
    assert row["sensors"] == [{"device": "phone", "entity_id": "sensor.phone_distance_to_probe", "state": "2.3"}]


def test_scanner_linking_reports_silent_when_reading_times_out(monkeypatch):
    """distance=None (Bermuda's own timeout) is a receiver that is linked but
    not currently reporting - "silent", not "unmatched"."""
    _install_bermuda_api(monkeypatch, _snapshot(distance=None))
    coordinates_json = _floor_json("probe")

    result = sextant._scanner_linking(_NoStates(), coordinates_json)

    assert result["placed"][0]["status"] == "silent"


def test_beacon_links_uses_live_readings_not_entity_state(monkeypatch):
    """Same data-source switch as the receivers view, for the beacons view."""
    _install_bermuda_api(monkeypatch, _snapshot(distance=2.3))

    result = sextant._beacon_links(_NoStates())

    assert result == [{"device": "phone", "receivers": [{"scanner": "probe", "distance": 2.3, "unit": "m"}]}]


def test_cache_is_per_hass_not_module_global(monkeypatch):
    """The cache must live in hass.data. A module global is shared by every
    hass in the process and leaks stale readings between them."""
    _install_bermuda_api(monkeypatch, _snapshot(distance=1.0))

    class _HassWithData:
        def __init__(self):
            self.data = {}

    hass_a = _HassWithData()
    assert bermuda_source.async_get_readings(hass_a)[("phone", "probe")]["distance"] == 1.0
    assert bermuda_source._CACHE_KEY in hass_a.data

    # A different hass must not see hass_a's cached value.
    _install_bermuda_api(monkeypatch, _snapshot(distance=9.0))
    hass_b = _HassWithData()
    assert bermuda_source.async_get_readings(hass_b)[("phone", "probe")]["distance"] == 9.0


# --- additive Bermuda features (SNAPSHOT_FEATURES) --------------------------- #


def _hass_with_data():
    """A hass stand-in that can hold the per-hass cache (unlike object())."""
    return types.SimpleNamespace(data={})


def _install_featureful_api(monkeypatch, snapshot, *, tracked=None, scanners=None):
    """A fake Bermuda that advertises the additive features and records how
    the snapshot was requested."""
    api = _install_bermuda_api(monkeypatch, snapshot)
    api.SNAPSHOT_FEATURES = frozenset({"tracked_only", "tracked_devices", "scanners"})
    api.calls = []

    def _snap(_hass, *a, **kw):
        api.calls.append(kw)
        return snapshot

    api.async_get_advert_snapshot = _snap
    api.async_get_tracked_devices = lambda _hass: tracked
    api.async_get_scanners = lambda _hass: scanners
    return api


def test_snapshot_is_requested_tracked_only_when_supported(monkeypatch):
    """Every consumer here reads tracked devices only, so Bermuda should be
    asked to skip the untracked majority before doing any per-advert work."""
    api = _install_featureful_api(monkeypatch, _snapshot())

    bermuda_source.async_get_readings(object())

    assert api.calls and api.calls[-1] == {"tracked_only": True}


def test_snapshot_is_not_passed_unknown_kwargs_on_a_plain_v1_build(monkeypatch):
    """A Bermuda without SNAPSHOT_FEATURES must get the bare v1 call."""
    api = _install_bermuda_api(monkeypatch, _snapshot())
    api.calls = []

    def _snap(_hass, *a, **kw):
        api.calls.append(kw)
        return _snapshot()

    api.async_get_advert_snapshot = _snap

    bermuda_source.async_get_readings(_hass_with_data())

    assert api.calls == [{}]


def test_snapshot_is_shared_within_a_cycle(monkeypatch):
    """The readings, the slug map and the pair listing all run in one cycle;
    they must share one snapshot build rather than each taking their own."""
    api = _install_featureful_api(monkeypatch, _snapshot())
    hass = _hass_with_data()

    bermuda_source.async_get_readings(hass)
    bermuda_source.async_get_snapshot_distance_pairs(hass)
    bermuda_source.async_build_slug_map(hass)

    assert len(api.calls) == 1


def test_tracked_prefixes_use_the_cheap_accessor_when_available(monkeypatch):
    """With the tracked_devices feature the ~1 Hz change check must not build
    a snapshot at all."""
    api = _install_featureful_api(
        monkeypatch,
        _snapshot(),
        tracked={"aa:bb:cc:dd:ee:ff": {"name": "Phone", "slug": "phone", "unique_id": "x"}},
    )

    prefixes = bermuda_source.async_get_tracked_device_prefixes(object())

    assert prefixes == {"phone"}
    assert api.calls == []


def test_tracked_prefixes_are_cached_for_the_ttl(monkeypatch):
    api = _install_featureful_api(
        monkeypatch,
        _snapshot(),
        tracked={"a": {"name": "Phone", "slug": "phone", "unique_id": "x"}},
    )
    hass = _hass_with_data()
    hits = []
    api.async_get_tracked_devices = lambda _hass: (hits.append(1), {"a": {"slug": "phone"}})[1]

    first = bermuda_source.async_get_tracked_device_prefixes(hass)
    second = bermuda_source.async_get_tracked_device_prefixes(hass)

    assert first == second == {"phone"}
    assert len(hits) == 1
    # Invalidation forces a re-read.
    bermuda_source.async_invalidate_cache(hass)
    bermuda_source.async_get_tracked_device_prefixes(hass)
    assert len(hits) == 2


def test_tracked_prefixes_fall_back_to_the_snapshot_on_a_v1_build(monkeypatch):
    _install_bermuda_api(monkeypatch, _snapshot(tracked=True))

    assert bermuda_source.async_get_tracked_device_prefixes(object()) == {"phone"}


def test_scanner_ages_come_from_the_scanner_map(monkeypatch):
    _install_featureful_api(
        monkeypatch,
        _snapshot(),
        scanners={
            "11:22:33:44:55:66": {"slug": "probe", "last_seen_age": 4.5},
            "ab:cd:ef:00:00:02": {"slug": "garage_proxy", "last_seen_age": None},
            "no-slug": {"slug": "", "last_seen_age": 1.0},
        },
    )

    ages = bermuda_source.async_get_scanner_ages(object())

    assert ages["probe"] == 4.5
    assert ages["garage_proxy"] == float("inf")  # never relayed anything
    assert set(ages) == {"probe", "garage_proxy"}


def test_scanner_ages_are_none_without_the_feature(monkeypatch):
    """Callers must fall back to bermuda.dump_devices on an older Bermuda."""
    _install_bermuda_api(monkeypatch, _snapshot())

    assert bermuda_source.async_get_scanner_ages(object()) is None


def test_readings_carry_history_and_path_loss_when_asked(monkeypatch):
    snap = _snapshot()
    scanner = snap["devices"]["aa:bb:cc:dd:ee:ff"]["scanners"]["11:22:33:44:55:66"]
    scanner.update({"ref_power": -55.0, "attenuation": 3.0, "rssi_offset": 2,
                    "history": [[-70, 999.0], [-72, 998.0]]})
    api = _install_featureful_api(monkeypatch, snap)
    api.SNAPSHOT_FEATURES = frozenset(api.SNAPSHOT_FEATURES | {"rssi_history"})
    hass = _hass_with_data()

    plain = bermuda_source.async_get_readings(hass)
    assert plain[("phone", "probe")]["ref_power"] == -55.0
    assert "history" not in plain[("phone", "probe")]
    assert api.calls[-1] == {"tracked_only": True}

    with_hist = bermuda_source.async_get_readings(hass, include_history=True)
    assert with_hist[("phone", "probe")]["history"] == [[-70, 999.0], [-72, 998.0]]
    assert api.calls[-1] == {"tracked_only": True, "include_history": True}
    # A history-bearing snapshot then serves a plain request from cache.
    bermuda_source.async_get_readings(hass)
    assert len(api.calls) == 2


def test_history_is_not_requested_from_a_build_without_the_feature(monkeypatch):
    api = _install_featureful_api(monkeypatch, _snapshot())
    hass = _hass_with_data()
    bermuda_source.async_get_readings(hass, include_history=True)
    assert api.calls[-1] == {"tracked_only": True}
    # ... and its plain snapshot answers the next history request from cache.
    bermuda_source.async_get_readings(hass, include_history=True)
    assert len(api.calls) == 1


def test_rssi_offset_helpers_pass_through_when_the_feature_exists(monkeypatch):
    api = _install_featureful_api(monkeypatch, _snapshot(),
                                  scanners={"aa:01": {"slug": "kitchen", "last_seen_age": 1}, "aa:02": {"slug": "", "last_seen_age": 1}})
    api.SNAPSHOT_FEATURES = frozenset(api.SNAPSHOT_FEATURES | {"rssi_offsets"})
    api.async_get_rssi_offsets = lambda _hass: {"offsets": {"aa:01": 2.0}, "attenuation": 3.0, "ref_power": -55.0}
    api.async_set_rssi_offsets = lambda _hass, offsets: {"aa:01": 2.0, **offsets}

    assert bermuda_source.async_get_rssi_offsets(object())["offsets"] == {"aa:01": 2.0}
    assert bermuda_source.async_set_rssi_offsets(object(), {"aa:03": -1.0}) == {"aa:01": 2.0, "aa:03": -1.0}
    assert bermuda_source.async_get_scanner_addresses_by_slug(object()) == {"kitchen": "aa:01"}


def test_rssi_offset_helpers_are_none_without_the_feature(monkeypatch):
    _install_featureful_api(monkeypatch, _snapshot())  # no rssi_offsets feature
    assert bermuda_source.async_get_rssi_offsets(object()) is None
    assert bermuda_source.async_set_rssi_offsets(object(), {"aa:01": 1.0}) is None
    _install_bermuda_api(monkeypatch, _snapshot())  # plain v1: no scanners either
    assert bermuda_source.async_get_scanner_addresses_by_slug(object()) is None


def test_scanner_directory_carries_each_proxys_area(monkeypatch):
    """The Edit page's proxy picker shows where each proxy is: the directory
    passes Bermuda's area through (it used to drop it, so it was always blank)."""
    api = _install_bermuda_api(monkeypatch, _snapshot())
    api.SNAPSHOT_FEATURES = ("scanners",)
    api.async_get_scanners = lambda _hass: {
        "AA:BB:CC:DD:EE:01": {"name": "Kitchen proxy", "slug": "kitchen_proxy", "unique_id": "aa:bb:cc:dd:ee:00",
                              "address_wifi_mac": "aa:bb:cc:dd:ee:00", "area_id": "kitchen", "area_name": "Kitchen",
                              "last_seen_age": 2.0},
        "AA:BB:CC:DD:EE:02": {"name": "Shed proxy", "slug": "shed_proxy", "area_id": None, "area_name": "", "last_seen_age": None},
    }
    d = bermuda_source.async_get_scanner_directory(object())
    assert d["aa:bb:cc:dd:ee:01"]["area_id"] == "kitchen" and d["aa:bb:cc:dd:ee:01"]["area_name"] == "Kitchen"
    assert d["aa:bb:cc:dd:ee:02"]["area_id"] is None and d["aa:bb:cc:dd:ee:02"]["area_name"] is None


def test_registry_devices_are_walked_without_the_deprecated_mapping():
    """Sextant reads every device through _iter_registry_devices: on current
    cores ``devices`` iterates entries (``.values()`` is deprecated, removed
    in 2027.9); on older ones it iterates ids, resolved through the mapping."""
    from sextant import _iter_registry_devices

    entry = types.SimpleNamespace(id="d1", name="Kitchen proxy")

    class NewView:
        def __iter__(self):
            return iter([entry])

        def values(self):
            raise AssertionError("deprecated .values() used")

    assert list(_iter_registry_devices(types.SimpleNamespace(devices=NewView()))) == [entry]
    assert list(_iter_registry_devices(types.SimpleNamespace(devices={"d1": entry}))) == [entry]


def _new_style_registry(entries):
    """A device registry like Home Assistant 2026.10's: ``devices`` iterates
    entries and its deprecated mapping use raises."""
    class View:
        def __iter__(self):
            return iter(entries)

        def values(self):
            raise AssertionError("deprecated .devices.values() used")

        def __getitem__(self, key):
            raise AssertionError("deprecated .devices[...] used")

    return types.SimpleNamespace(devices=View(), async_get=lambda device_id: None)


def test_unifi_and_wifi_access_points_read_a_new_style_registry(monkeypatch):
    """The call sites, not just the helper: both read names and areas through
    a registry whose deprecated mapping use raises. _unifi_access_points
    swallows exceptions, so the registry-derived name is what proves it."""
    import sextant as core

    # The test environment's Home Assistant is a stub: give it the two
    # registry modules the call sites import.
    helpers = sys.modules.get("homeassistant.helpers") or types.ModuleType("homeassistant.helpers")
    dr, ar = types.ModuleType("homeassistant.helpers.device_registry"), types.ModuleType("homeassistant.helpers.area_registry")
    for name, mod in (("device_registry", dr), ("area_registry", ar)):
        monkeypatch.setitem(sys.modules, f"homeassistant.helpers.{name}", mod)
        monkeypatch.setattr(helpers, name, mod, raising=False)
    monkeypatch.setitem(sys.modules, "homeassistant.helpers", helpers)

    kitchen = types.SimpleNamespace(id="d1", name="U7 ctrl name", name_by_user="Kitchen E7", manufacturer="Ubiquiti Inc.",
                                    area_id="kitchen", connections={("mac", "aa:bb:cc:00:01:01")})
    registry = _new_style_registry([kitchen])
    dr.async_get = lambda hass: registry
    ar.async_get = (lambda hass: types.SimpleNamespace(
        async_get_area=lambda area_id: types.SimpleNamespace(floor_id="ground") if area_id == "kitchen" else None))
    hub = types.SimpleNamespace(api=types.SimpleNamespace(devices={"a": types.SimpleNamespace(
        raw={"type": "uap", "mac": "aa:bb:cc:00:01:01", "name": "U7 ctrl name", "num_sta": 3, "state": 1})}))

    class Hass:
        config_entries = types.SimpleNamespace(async_entries=lambda domain: [types.SimpleNamespace(runtime_data=hub)] if domain == "unifi" else [])

    aps = core._unifi_access_points(Hass())
    assert [(a["name"], a["area_id"]) for a in aps] == [("Kitchen E7", "kitchen")]   # from the registry

    layout = {"floor": [{"name": "Ground", "floor_id": "ground", "zones": [
        {"entity_id": "Kitchen", "area_id": "kitchen", "cords": [{"x": 0, "y": 0}, {"x": 1, "y": 0}, {"x": 1, "y": 1}]}]}]}
    placed = core._wifi_access_points(Hass(), layout, ["aa:bb:cc:00:01:01"])
    assert placed["aa:bb:cc:00:01:01"]["room"] == "Kitchen" and placed["aa:bb:cc:00:01:01"]["name"] == "Kitchen E7"


def test_a_device_not_heard_since_a_reload_keeps_its_real_slug(monkeypatch):
    """After a Bermuda reload an away iBeacon car is tracked under the
    placeholder name bermuda_<address> until it is heard. Its slug must stay
    the one its Bermuda tracker entity has, or Sextant deletes the car's
    sensors and revives a placeholder thing (2026-12-04, Tesla 30781)."""
    from homeassistant.helpers import entity_registry as er

    _install_featureful_api(monkeypatch, _snapshot(), tracked={
        "d8:b6:73:57:96:12": {"name": "bermuda_d8_b6_73_57_96_12", "slug": "bermuda_d8_b6_73_57_96_12",
                              "unique_id": "d8:b6:73:57:96:12", "last_seen_age": None},
        "aa:bb:cc:dd:ee:ff": {"name": "bermuda_aa_bb_cc_dd_ee_ff", "slug": "bermuda_aa_bb_cc_dd_ee_ff",
                              "unique_id": "aa:bb:cc:dd:ee:ff", "last_seen_age": None},
        "a0:6c:65:a7:47:c0": {"name": "car_one", "slug": "car_one", "unique_id": "a0:6c:65:a7:47:c0"},
    })
    hass = _hass_with_data()
    reg = er.async_get(hass)
    reg.add("device_tracker.car_two_bermuda_tracker", platform="bermuda", unique_id="d8:b6:73:57:96:12")
    reg.add("device_tracker.car_two_bermuda_tracker_x", platform="other", unique_id="aa:bb:cc:dd:ee:ff")

    devices = bermuda_source.async_get_tracked_devices(hass)

    assert devices["d8:b6:73:57:96:12"]["slug"] == "car_two"
    # No Bermuda tracker entity to read it from: Bermuda's answer stands.
    assert devices["aa:bb:cc:dd:ee:ff"]["slug"] == "bermuda_aa_bb_cc_dd_ee_ff"
    assert bermuda_source.async_get_tracked_device_prefixes(hass) == {"car_two", "bermuda_aa_bb_cc_dd_ee_ff", "car_one"}


def test_an_unheard_device_takes_its_last_live_slug_and_never_another_devices(monkeypatch):
    """The slug Bermuda last gave the device wins over a (renamed) tracker
    entity id, and a slug another device reports is never borrowed."""
    from homeassistant.helpers import entity_registry as er

    api = _install_featureful_api(monkeypatch, _snapshot(), tracked={
        "d8:b6:73:57:96:12": {"name": "Car Two", "slug": "car_two", "unique_id": "d8:b6:73:57:96:12"},
    })
    hass = _hass_with_data()
    er.async_get(hass).add("device_tracker.old_name_bermuda_tracker", platform="bermuda", unique_id="d8:b6:73:57:96:12")
    er.async_get(hass).add("device_tracker.phone_bermuda_tracker", platform="bermuda", unique_id="11:22:33:44:55:66")
    bermuda_source.async_get_tracked_devices(hass)   # heard: car_two is remembered

    api.async_get_tracked_devices = lambda _hass: {
        "d8:b6:73:57:96:12": {"slug": "bermuda_d8_b6_73_57_96_12", "unique_id": "d8:b6:73:57:96:12"},
        "11:22:33:44:55:66": {"slug": "bermuda_11_22_33_44_55_66", "unique_id": "11:22:33:44:55:66"},
        "aa:aa:aa:aa:aa:aa": {"slug": "phone", "unique_id": "aa:aa:aa:aa:aa:aa"},
    }
    devices = bermuda_source.async_get_tracked_devices(hass)

    assert devices["d8:b6:73:57:96:12"]["slug"] == "car_two"
    assert devices["11:22:33:44:55:66"]["slug"] == "bermuda_11_22_33_44_55_66"


def test_a_held_cycle_builds_one_snapshot(monkeypatch):
    """While the positioning cycle holds, a snapshot built in it serves the
    whole cycle however long it runs; one built before the hold (past its TTL)
    is not passed off as this cycle's, and releasing restores the TTL."""
    api = _install_featureful_api(monkeypatch, _snapshot())
    hass = _hass_with_data()
    clock = [100.0]
    monkeypatch.setattr(bermuda_source.time, "monotonic", lambda: clock[0])

    bermuda_source.async_get_readings(hass)                  # last cycle's build
    clock[0] += 3.0
    bermuda_source.hold(hass, True)
    bermuda_source.async_get_readings(hass)                  # stale: rebuilt
    assert len(api.calls) == 2
    clock[0] += 2.0                                          # well past the TTL
    bermuda_source.async_get_readings_by_address(hass)
    bermuda_source.async_get_snapshot_distance_pairs(hass)
    assert len(api.calls) == 2
    bermuda_source.hold(hass, False)
    bermuda_source.async_get_readings(hass)
    assert len(api.calls) == 3


def test_derived_readings_expire_with_their_snapshot(monkeypatch):
    """Readings derived late from a snapshot are as old as it: once a new
    snapshot is built, neither derived cache serves the old one's data."""
    api = _install_featureful_api(monkeypatch, _snapshot())
    hass = _hass_with_data()
    clock = [100.0]
    monkeypatch.setattr(bermuda_source.time, "monotonic", lambda: clock[0])

    bermuda_source.async_get_readings(hass)                   # snapshot A
    clock[0] += 0.4
    bermuda_source.async_get_readings_by_address(hass)        # derived from A late
    clock[0] += 0.3                                           # A past its TTL
    bermuda_source.async_get_readings_by_address(hass)
    assert len(api.calls) == 2                                # rebuilt, not A's leftovers


def test_invalidation_keeps_the_cycles_hold(monkeypatch):
    api = _install_featureful_api(monkeypatch, _snapshot())
    hass = _hass_with_data()
    clock = [100.0]
    monkeypatch.setattr(bermuda_source.time, "monotonic", lambda: clock[0])

    bermuda_source.hold(hass, True)
    bermuda_source.async_invalidate_cache(hass)
    bermuda_source.async_get_readings(hass)
    clock[0] += 2.0
    bermuda_source.async_get_readings(hass)
    assert len(api.calls) == 1
    bermuda_source.hold(hass, False)


def test_history_columns_are_asked_for_and_passed_through(monkeypatch):
    snap = _snapshot()
    scanner = snap["devices"]["aa:bb:cc:dd:ee:ff"]["scanners"]["11:22:33:44:55:66"]
    scanner.update({"ref_power": -55.0, "attenuation": 3.0, "hist_rssi": (-70, -72), "hist_stamp": (999.0, 998.0)})
    api = _install_featureful_api(monkeypatch, snap)
    api.SNAPSHOT_FEATURES = frozenset(api.SNAPSHOT_FEATURES | {"rssi_history", "rssi_history_columns"})
    hass = _hass_with_data()

    got = bermuda_source.async_get_readings(hass, include_history=True)[("phone", "probe")]
    assert api.calls[-1] == {"tracked_only": True, "include_history": True, "history_columns": True}
    assert got["hist_rssi"] == (-70, -72) and got["hist_stamp"] == (999.0, 998.0)
    by_addr = bermuda_source.async_get_readings_by_address(hass, include_history=True)
    assert next(iter(by_addr.values()))["hist_rssi"] == (-70, -72)
