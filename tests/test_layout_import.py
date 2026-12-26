"""sextant.import_layout: floors, rooms, pins and proxies from another integration."""
import asyncio
import copy
import types
from pathlib import Path

import pytest

import sextant
from sextant import layout_import
from sextant import storage as st

from conftest import make_hass

SQUARE = [{"x": 0, "y": 0}, {"x": 400, "y": 0}, {"x": 400, "y": 400}, {"x": 0, "y": 400}]
MAC = "AA:BB:CC:DD:EE:01"


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class _Call:
    def __init__(self, **data):
        self.data = {"dry_run": False, **data}


def _hass(tmp_path, monkeypatch, layout=None):
    hass = make_hass(tmp_path)
    hass.data["sextant"] = {}
    hass.states = types.SimpleNamespace(async_all=lambda domain=None: [], get=lambda e: None)
    run(st.save_layout(hass, layout or {"floor": [], "tuning": {}}))
    hass.events.clear()
    monkeypatch.setattr(sextant.bermuda_source, "async_get_scanner_directory",
                        lambda _h: {MAC.lower(): {"slug": "kitchen_proxy"}})
    handlers = {}
    hass.services = types.SimpleNamespace(async_register=lambda domain, name, handler, schema=None, **_kw: handlers.__setitem__(name, handler))
    sextant._register_calibration_services(hass)
    return hass, handlers["import_layout"]


def _floor(**kw):
    if kw.get("rooms", 0) is None:
        kw.pop("rooms")
        return {k: v for k, v in _floor(**kw).items() if k != "rooms"}
    return {"id": "df1", "name": "Ground", "floor_id": "ground_floor", "scale": 100.0,
            "rooms": [{"id": "r1", "name": "Kitchen", "area_id": "kitchen", "cords": SQUARE}],
            "pins": [{"id": "p1", "name": "NW corner", "x": 0, "y": 0}],
            "proxies": [{"address": MAC, "x": 200, "y": 200, "height": 1.5}], **kw}


def _ground(hass):
    return next(f for f in st.get_layout(hass)["floor"] if f["name"] == "Ground")


def test_creates_a_floor_marks_everything_and_fires_the_event(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    out = run(imp(_Call(source="df", floors=[_floor()])))
    f = _ground(hass)
    assert out["floors"][0]["created"] and f["floor_id"] == "ground_floor" and f["source"] == {"integration": "df", "id": "df1"}
    room, pin, rx = f["zones"][0], f["pins"][0], f["receivers"][0]
    assert room["entity_id"] == "Kitchen" and room["area_id"] == "kitchen" and room["zone_id"].startswith("zone_")
    assert room["source"]["id"] == "r1" and pin["source"]["id"] == "p1" and pin["pin_id"].startswith("pin_")
    assert rx == {"entity_id": "kitchen_proxy", "cords": {"x": 200.0, "y": 200.0}, "type": "receiver",
                  "address": MAC.lower(), "height": 1.5, "source": {"integration": "df", "id": MAC.lower()}}
    assert hass.events == [("sextant_layout_changed", {"floors": ["Ground"], "version": out["version"], "source": "df"})]


def test_reimport_updates_removes_its_own_and_reports_orphans(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    run(imp(_Call(source="df", floors=[_floor()])))
    zone_id = _ground(hass)["zones"][0]["zone_id"]
    layout = st.get_layout_for_edit(hass)
    layout["floor"][0]["subzones"] = [{"sub_zone_id": "s1", "entity_id": "Stool", "parent": zone_id, "poly": True,
                                       "cords": [{"x": 10, "y": 10}, {"x": 50, "y": 10}, {"x": 50, "y": 50}]}]
    run(st.save_layout(hass, layout))
    # Proxy nudged 1 cm: kept where it was. Room gone: removed, its spot reported.
    out = run(imp(_Call(source="df", floors=[_floor(rooms=[], proxies=[{"address": MAC, "x": 201, "y": 200}])])))
    entry = out["floors"][0]
    assert entry["rooms"]["removed"] == ["Kitchen"] and out["orphaned_spots"] == ["Stool"]
    assert entry["proxies"]["updated"] == [] and _ground(hass)["receivers"][0]["cords"] == {"x": 200.0, "y": 200.0}
    out = run(imp(_Call(source="df", floors=[_floor(proxies=[{"address": MAC, "x": 260, "y": 200}])])))
    assert out["floors"][0]["proxies"]["updated"] == [MAC.lower()]
    assert _ground(hass)["receivers"][0]["cords"] == {"x": 260.0, "y": 200.0}
    out = run(imp(_Call(source="df", floors=[_floor(proxies=[])])))
    assert out["floors"][0]["proxies"]["removed"] == [MAC.lower()] and _ground(hass)["receivers"] == []
    # A list left out is not touched.
    run(imp(_Call(source="df", floors=[{"id": "df1", "level": 2}])))
    assert _ground(hass)["level"] == 2 and len(_ground(hass)["zones"]) == 1


def test_sextant_items_need_adopt(tmp_path, monkeypatch):
    mine = {"name": "Ground Floor", "floor_id": "ground_floor", "scale": 50.0, "subzones": [], "pins": [],
            "zones": [{"zone_id": "z0", "entity_id": "Kitchen", "area_id": "kitchen", "poly": True, "cords": SQUARE}],
            "receivers": [{"entity_id": "kitchen_proxy", "address": MAC.lower(), "cords": {"x": 5, "y": 5}, "correction": 1.2}]}
    hass, imp = _hass(tmp_path, monkeypatch, {"floor": [mine], "tuning": {}})
    before = copy.deepcopy(st.get_layout(hass))
    out = run(imp(_Call(source="df", floors=[_floor()])))
    assert "adopt" in out["floors"][0]["skipped"] and st.get_layout(hass) == before and hass.events == []
    out = run(imp(_Call(source="df", floors=[_floor(adopt=True)])))
    f = st.get_layout(hass)["floor"][0]
    assert out["floors"][0]["name_kept"] == "Ground Floor" and f["scale"] == 100.0
    assert f["zones"][0]["zone_id"] == "z0" and f["zones"][0]["source"]["id"] == "r1"
    assert f["receivers"][0]["cords"] == {"x": 200.0, "y": 200.0} and f["receivers"][0]["source"]["integration"] == "df"


def test_a_sextant_room_on_an_imported_floor_is_left_alone(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    run(imp(_Call(source="df", floors=[_floor(rooms=[])])))
    layout = st.get_layout_for_edit(hass)
    layout["floor"][0]["zones"] = [{"zone_id": "z9", "entity_id": "Pantry", "area_id": "kitchen", "poly": True, "cords": SQUARE}]
    run(st.save_layout(hass, layout))
    out = run(imp(_Call(source="df", floors=[_floor()])))
    assert out["floors"][0]["rooms"]["skipped"][0]["id"] == "r1"
    assert [z["entity_id"] for z in _ground(hass)["zones"]] == ["Pantry"]


def test_dry_run_saves_nothing(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    out = run(imp(_Call(source="df", floors=[_floor()], dry_run=True)))
    assert out["dry_run"] and out["floors"][0]["created"] and st.get_layout(hass)["floor"] == [] and hass.events == []


def test_image_is_copied_from_local_and_replaces_the_old_map(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    www = tmp_path / "www" / "df"
    www.mkdir(parents=True)
    (www / "ground.png").write_bytes(b"png")
    maps = Path(st.maps_dir(hass))
    maps.mkdir(parents=True, exist_ok=True)
    (maps / "Ground.jpg").write_bytes(b"old")
    (maps / "Basement.png").write_bytes(b"keep")
    out = run(imp(_Call(source="df", floors=[_floor(image="/local/df/ground.png")])))
    assert out["images"] == ["Ground"]
    assert sorted(p.name for p in maps.iterdir() if p.is_file()) == ["Basement.png", "Ground.png"] and (maps / "Ground.png").read_bytes() == b"png"
    (tmp_path / "secret.png").write_bytes(b"x")
    for bad in ("/local/../secret.png", "/config/secret.png", "/local/df/missing.png"):
        with pytest.raises(Exception, match="must be an image file under /local/"):
            run(imp(_Call(source="df", floors=[_floor(image=bad)])))


def test_changed_floors_ignores_calibration():
    a = {"floor": [{"name": "F", "receivers": [{"entity_id": "r", "correction": 1.0}], "calibration": {"x": 1}}]}
    b = copy.deepcopy(a)
    b["floor"][0]["receivers"][0]["correction"] = 1.3
    b["floor"][0]["calibration"] = {"x": 2}
    assert layout_import.changed_floors(a, b) == []
    b["floor"][0]["receivers"][0]["cords"] = {"x": 1, "y": 1}
    b["floor"].append({"name": "G"})
    assert layout_import.changed_floors(a, b) == ["F", "G"]


def test_bad_imports_are_refused_before_anything_changes(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    twin = {"id": "r2", "name": "Scullery", "area_id": "kitchen", "cords": SQUARE}
    for floors, msg in [
        ([_floor(name="Annex/Ground")], "cannot contain a slash"),
        ([_floor(rooms=[_floor()["rooms"][0], twin])], "area 'kitchen' is on two rooms"),
        ([_floor(), _floor()], "floor id 'df1' is sent twice"),
        ([_floor(pins=[{"id": "a", "name": "N", "x": 0, "y": 0}, {"id": "b", "name": "N", "x": 1, "y": 1}])], "pin name 'N'"),
    ]:
        with pytest.raises(Exception, match=msg):
            run(imp(_Call(source="df", floors=floors)))
    assert st.get_layout(hass)["floor"] == []


def test_null_lists_and_untouched_floors(tmp_path, monkeypatch):
    stray = [{"sub_zone_id": "s", "entity_id": "Stray", "parent": "z", "poly": True,
              "cords": [{"x": 300, "y": 300}, {"x": 600, "y": 300}, {"x": 600, "y": 600}]}]
    other = {"name": "Attic", "scale": 100.0, "subzones": stray,
             "zones": [{"zone_id": "z", "entity_id": "Loft", "poly": True, "cords": SQUARE}]}
    mine = {"name": "Ground", "floor_id": "ground_floor", "scale": 100.0, "zones": None, "pins": None, "receivers": None}
    hass, imp = _hass(tmp_path, monkeypatch, {"floor": [mine, other], "tuning": {}})
    out = run(imp(_Call(source="df", floors=[_floor(adopt=True)])))
    assert out["confined"] == [] and st.get_layout(hass)["floor"][1]["subzones"] == stray
    assert [z["entity_id"] for z in _ground(hass)["zones"]] == ["Kitchen"]


def test_a_proxy_sent_only_to_a_skipped_floor_is_removed(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch, {"floor": [{"name": "Attic", "scale": 100.0}], "tuning": {}})
    run(imp(_Call(source="df", floors=[_floor()])))
    attic = {"id": "df2", "name": "Attic", "proxies": [{"address": MAC, "x": 1, "y": 1}]}
    out = run(imp(_Call(source="df", floors=[_floor(proxies=[]), attic])))
    assert "adopt" in out["floors"][1]["skipped"] and _ground(hass)["receivers"] == []


def test_a_new_image_alone_fires_the_event_and_the_same_one_does_not(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    www = tmp_path / "www"
    www.mkdir()
    (www / "g.png").write_bytes(b"one")
    run(imp(_Call(source="df", floors=[_floor(image="/local/g.png")])))
    hass.events.clear()
    assert run(imp(_Call(source="df", floors=[_floor(image="/local/g.png")])))["images"] == [] and hass.events == []
    (www / "g.png").write_bytes(b"two")
    out = run(imp(_Call(source="df", floors=[_floor(image="/local/g.png")])))
    assert out["images"] == ["Ground"] and [e[1]["floors"] for e in hass.events] == [["Ground"]]
    assert (Path(st.maps_dir(hass)) / "Ground.png").read_bytes() == b"two"


def test_a_failed_save_leaves_the_maps_alone(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    (tmp_path / "www").mkdir()
    (tmp_path / "www" / "g.png").write_bytes(b"new")
    maps = Path(st.maps_dir(hass))
    maps.mkdir(parents=True, exist_ok=True)
    (maps / "Ground.jpg").write_bytes(b"old")

    async def boom(*_a, **_k):
        raise OSError("disk full")
    monkeypatch.setattr(sextant, "save_layout", boom)
    with pytest.raises(OSError):
        run(imp(_Call(source="df", floors=[_floor(image="/local/g.png")])))
    assert sorted(p.name for p in maps.iterdir()) == ["Ground.jpg"]


def test_two_entries_for_one_floor_are_refused(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    run(imp(_Call(source="df", floors=[_floor()])))
    with pytest.raises(Exception, match="two floors sent match 'Ground'"):
        run(imp(_Call(source="df", floors=[_floor(), _floor(id="df9", floor_id=None, rooms=[], proxies=[])])))
    assert len(_ground(hass)["zones"]) == 1


def test_a_proxy_changing_floors_takes_the_new_floors_position(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    run(imp(_Call(source="df", floors=[_floor()])))
    up = {"id": "df2", "name": "Up", "scale": 100.0, "proxies": [{"address": MAC, "x": 200.5, "y": 200}]}
    run(imp(_Call(source="df", floors=[_floor(proxies=[]), up])))
    rx = next(f for f in st.get_layout(hass)["floor"] if f["name"] == "Up")["receivers"]
    assert rx[0]["cords"] == {"x": 200.5, "y": 200.0} and _ground(hass)["receivers"] == []


def test_maps_are_in_place_when_the_event_fires_and_a_replaced_map_is_put_back(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    (tmp_path / "www").mkdir()
    (tmp_path / "www" / "g.png").write_bytes(b"plan")
    maps = Path(st.maps_dir(hass))
    seen = []
    hass.bus.async_fire = lambda name, data=None: seen.append((maps / "Ground.png").exists())
    run(imp(_Call(source="df", floors=[_floor(image="/local/g.png")])))
    assert seen == [True]
    (maps / "Ground.png").write_bytes(b"drawn over in the editor")
    assert run(imp(_Call(source="df", floors=[_floor(image="/local/g.png")])))["images"] == ["Ground"]
    assert (maps / "Ground.png").read_bytes() == b"plan" and not [p for p in maps.iterdir() if p.is_file() and p.name.startswith(".")]


def test_a_failed_install_puts_every_map_back(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    (tmp_path / "www").mkdir()
    (tmp_path / "www" / "g.png").write_bytes(b"new")
    maps = Path(st.maps_dir(hass))
    maps.mkdir(parents=True, exist_ok=True)
    (maps / "Ground.jpg").write_bytes(b"old ground")
    (maps / "Up.png").write_bytes(b"old up")
    real = sextant.os.replace

    failed = []

    def flaky(a, b):
        if Path(b).name == "Up.png" and not failed:
            failed.append(b)
            raise OSError("disk full")
        real(a, b)
    monkeypatch.setattr(sextant.os, "replace", flaky)
    up = {"id": "df2", "name": "Up", "scale": 100.0, "image": "/local/g.png"}
    with pytest.raises(OSError):
        run(imp(_Call(source="df", floors=[_floor(image="/local/g.png"), up])))
    monkeypatch.setattr(sextant.os, "replace", real)
    assert {p.name: p.read_bytes() for p in maps.iterdir()} == {"Ground.jpg": b"old ground", "Up.png": b"old up"}
    assert st.get_layout(hass)["floor"] == []


def test_ha_floor_links_and_dotted_names(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch, {"floor": [{"name": "Main", "floor_id": "ground_floor", "scale": 100.0}], "tuning": {}})
    with pytest.raises(Exception, match="HA floor 'x' is on two floors"):
        run(imp(_Call(source="df", floors=[_floor(id="a", name="A", floor_id="x", proxies=[]), _floor(id="b", name="B", floor_id="x", proxies=[])])))
    run(imp(_Call(source="df", floors=[_floor(id="c", name="C", floor_id="c_floor")])))
    with pytest.raises(Exception, match="already linked to another Sextant floor"):
        run(imp(_Call(source="df", floors=[_floor(id="c", name="C", floor_id="ground_floor")])))
    (tmp_path / "www").mkdir()
    (tmp_path / "www" / "w.png").write_bytes(b"w")
    with pytest.raises(Exception, match="drop the dot"):
        run(imp(_Call(source="df", floors=[_floor(id="w", name="Wing.2", floor_id=None, image="/local/w.png", proxies=[])])))


def test_restoring_an_overwritten_plan_fires_the_event(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    (tmp_path / "www").mkdir()
    (tmp_path / "www" / "g.png").write_bytes(b"plan")
    run(imp(_Call(source="df", floors=[_floor(image="/local/g.png")])))
    (Path(st.maps_dir(hass)) / "Ground.png").write_bytes(b"other")
    hass.events.clear()
    run(imp(_Call(source="df", floors=[_floor(image="/local/g.png")])))
    assert [e[1]["floors"] for e in hass.events] == [["Ground"]]


def test_a_spot_taken_in_by_a_new_room_is_not_orphaned(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    run(imp(_Call(source="df", floors=[_floor()])))
    layout = st.get_layout_for_edit(hass)
    layout["floor"][0]["subzones"] = [{"sub_zone_id": "s1", "entity_id": "Stool", "parent": layout["floor"][0]["zones"][0]["zone_id"],
                                       "poly": True, "cords": [{"x": 10, "y": 10}, {"x": 50, "y": 10}, {"x": 50, "y": 50}]}]
    run(st.save_layout(hass, layout))
    out = run(imp(_Call(source="df", floors=[_floor(rooms=[{"id": "r2", "name": "Galley", "cords": SQUARE}])])))
    assert out["confined"] == ["Stool"] and out["orphaned_spots"] == []


def test_pin_names_never_clash_with_sextant_pins(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    run(imp(_Call(source="df", floors=[_floor()])))
    layout = st.get_layout_for_edit(hass)
    layout["floor"][0]["pins"].append({"pin_id": "mine", "name": "Stair", "cords": {"x": 9, "y": 9}})
    run(st.save_layout(hass, layout))
    out = run(imp(_Call(source="df", floors=[_floor(pins=[{"id": "p1", "name": " Stair ", "x": 0, "y": 0}])])))
    assert out["floors"][0]["pins"]["skipped"][0]["reason"] == "a Sextant pin has this name"
    assert sorted(p["name"] for p in _ground(hass)["pins"]) == ["NW corner", "Stair"]


def test_an_orphaned_spot_loses_its_dead_parent_and_encoded_image_paths_work(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    (tmp_path / "www").mkdir()
    (tmp_path / "www" / "Ground Floor.png").write_bytes(b"p")
    run(imp(_Call(source="df", floors=[_floor(image="/local/Ground%20Floor.png")])))
    layout = st.get_layout_for_edit(hass)
    layout["floor"][0]["subzones"] = [{"sub_zone_id": "s1", "entity_id": "Stool", "parent": layout["floor"][0]["zones"][0]["zone_id"],
                                       "poly": True, "cords": [{"x": 10, "y": 10}, {"x": 50, "y": 10}, {"x": 50, "y": 50}]}]
    run(st.save_layout(hass, layout))
    out = run(imp(_Call(source="df", floors=[_floor(rooms=[])])))
    assert out["orphaned_spots"] == ["Stool"] and _ground(hass)["subzones"][0]["parent"] is None


def test_room_and_pin_names_stay_unique(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    run(imp(_Call(source="df", floors=[_floor()])))
    layout = st.get_layout_for_edit(hass)
    layout["floor"][0]["zones"].append({"zone_id": "z9", "entity_id": "Pantry", "poly": True, "cords": SQUARE})
    layout["floor"][0]["pins"].append({"pin_id": "mine", "name": "Stair", "cords": {"x": 9, "y": 9}})
    run(st.save_layout(hass, layout))
    rooms = [{"id": "r1", "name": "Pantry", "area_id": "kitchen", "cords": SQUARE}]
    pins = [{"id": "p1", "name": "Stair", "x": 0, "y": 0}]
    out = run(imp(_Call(source="df", floors=[_floor(adopt=True, rooms=rooms, pins=pins)])))
    assert out["floors"][0]["rooms"]["skipped"][0]["reason"] == "a Sextant room has this name"
    assert out["floors"][0]["pins"]["skipped"][0]["reason"] == "a Sextant pin has this name"
    assert sorted(z["entity_id"] for z in _ground(hass)["zones"]) == ["Kitchen", "Pantry"]
    with pytest.raises(Exception, match="room name 'A' is used twice"):
        run(imp(_Call(source="df", floors=[_floor(rooms=[{"id": "a", "name": "A", "cords": SQUARE}, {"id": "b", "name": "A", "cords": SQUARE}])])))


def test_round_six_edges(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    with pytest.raises(Exception, match="two floors sent match 'New'"):
        run(imp(_Call(source="df", floors=[_floor(id="a", name="New", floor_id=None, proxies=[]),
                                           _floor(id="b", name="New", floor_id=None, proxies=[])])))
    run(imp(_Call(source="df", floors=[_floor(rooms=[{"id": "a", "name": "A", "cords": SQUARE}, {"id": "b", "name": "B", "cords": SQUARE}])])))
    layout = st.get_layout_for_edit(hass)
    layout["floor"][0]["zones"].append({"zone_id": "z9", "entity_id": "C", "poly": True, "cords": SQUARE})
    run(st.save_layout(hass, layout))
    # a renamed onto b's name while b's rename to the Sextant room "C" is skipped: refused, not doubled
    with pytest.raises(Exception, match="would have two named 'B'"):
        run(imp(_Call(source="df", floors=[_floor(rooms=[{"id": "a", "name": "B", "cords": SQUARE}, {"id": "b", "name": "C", "cords": SQUARE}])])))
    (tmp_path / "www").mkdir()
    (tmp_path / "www" / "g.png").write_bytes(b"p")
    run(imp(_Call(source="df", floors=[_floor(rooms=None, image="/local/g.png")])))
    maps = Path(st.maps_dir(hass))
    (maps / "Ground.jpg").write_bytes(b"rival")
    assert run(imp(_Call(source="df", floors=[_floor(rooms=None, image="/local/g.png")])))["images"] == ["Ground"]
    assert sorted(p.name for p in maps.iterdir() if p.is_file()) == ["Ground.png"]


def test_a_proxy_placed_on_two_floors_keeps_its_other_placement(tmp_path, monkeypatch):
    stair = {"entity_id": "kitchen_proxy", "address": MAC.lower(), "cords": {"x": 5, "y": 5}, "floor_vote": False}
    hass, imp = _hass(tmp_path, monkeypatch, {"floor": [{"name": "Attic", "scale": 100.0, "receivers": [stair]}], "tuning": {}})
    out = run(imp(_Call(source="df", floors=[_floor()])))
    assert out["floors"][0]["proxies"]["created"] == [MAC.lower()]
    assert st.get_layout(hass)["floor"][0]["receivers"] == [stair] and _ground(hass)["receivers"][0]["cords"] == {"x": 200.0, "y": 200.0}
    run(imp(_Call(source="df", floors=[_floor(proxies=[])])))
    assert st.get_layout(hass)["floor"][0]["receivers"] == [stair] and _ground(hass)["receivers"] == []


def test_a_room_sent_without_an_area_loses_its_link(tmp_path, monkeypatch):
    hass, imp = _hass(tmp_path, monkeypatch)
    run(imp(_Call(source="df", floors=[_floor()])))
    out = run(imp(_Call(source="df", floors=[_floor(rooms=[{"id": "r1", "name": "Kitchen", "area_id": "", "cords": SQUARE}])])))
    assert out["floors"][0]["rooms"]["updated"] == ["Kitchen"] and "area_id" not in _ground(hass)["zones"][0]


def test_an_own_room_cannot_take_a_sextant_rooms_area_and_editor_saves_keep_map_sha(tmp_path, monkeypatch):
    from sextant.ws import merge_editor_layout
    hass, imp = _hass(tmp_path, monkeypatch)
    run(imp(_Call(source="df", floors=[_floor()])))
    layout = st.get_layout_for_edit(hass)
    layout["floor"][0]["zones"].append({"zone_id": "z9", "entity_id": "Pantry", "area_id": "pantry", "poly": True, "cords": SQUARE})
    layout["floor"][0]["map_sha"] = "new"
    run(st.save_layout(hass, layout))
    out = run(imp(_Call(source="df", floors=[_floor(rooms=[{"id": "r1", "name": "Kitchen", "area_id": "pantry", "cords": SQUARE}])])))
    assert out["floors"][0]["rooms"]["skipped"][0]["reason"] == "a Sextant room has this area"
    stale = copy.deepcopy(layout)
    stale["floor"][0]["map_sha"] = "old"
    assert merge_editor_layout(st.get_layout(hass), stale)["floor"][0]["map_sha"] == "new"


def test_an_addressless_proxy_is_matched_by_slug(tmp_path, monkeypatch):
    old = {"entity_id": "kitchen_proxy", "cords": {"x": 5, "y": 5}}
    mine = {"name": "Ground", "floor_id": "ground_floor", "scale": 100.0, "receivers": [old]}
    hass, imp = _hass(tmp_path, monkeypatch, {"floor": [mine], "tuning": {}})
    out = run(imp(_Call(source="df", floors=[_floor(adopt=True)])))
    rx = _ground(hass)["receivers"]
    assert len(rx) == 1 and rx[0]["address"] == MAC.lower() and out["floors"][0]["proxies"]["updated"] == [MAC.lower()]


TURN = {"a": 0.0, "b": -2.0, "c": 2.0, "d": 0.0, "tx": 1000.0, "ty": 10.0}   # a quarter turn clockwise, twice the size


def test_move_floor_turns_scales_and_shifts_everything_on_it():
    from sextant import robots
    floor = {"name": "Ground", "zones": [{"zone_id": "z", "cords": [{"x": 10, "y": 0, "r": 5}, {"x": 0, "y": 0}]}],
             "subzones": [{"sub_zone_id": "s", "cords": [{"x": 1, "y": 2}]}], "pins": [{"pin_id": "p", "cords": {"x": 3, "y": 4}}],
             "receivers": [{"entity_id": "r", "cords": {"x": 5, "y": 6}}, {"entity_id": "unplaced", "cords": None}],
             "remarks": [{"remark_id": "m", "cords": {"x": 7, "y": 8}}], "access_points": [{"ap_id": "a", "cords": {"x": 9, "y": 9}}],
             "radars": [{"radar_id": "d", "cords": {"x": 0, "y": 10}, "heading": 300}],
             "bias_field": {"cell_m": 1.0, "cell_px": 100.0, "x0": 0, "y0": 0, "values": [[1.0]]}}
    fit = {"scale": 0.1, "theta": 0.3, "reflect": True, "tx": 50.0, "ty": -20.0}
    layout = {"floor": [floor], "robots": {"vacuum.r": {"floor": "Ground", "fit": {"transform": dict(fit)}},
                                           "vacuum.up": {"floor": "Upstairs", "fit": {"transform": dict(fit)}}}}
    moved = layout_import.move_floor(layout, floor, TURN)
    assert floor["zones"][0]["cords"][0] == {"x": 1000.0, "y": 30.0, "r": 10.0}   # (10, 0) -> (0, 20) + shift
    assert floor["pins"][0]["cords"] == {"x": 992.0, "y": 16.0} and floor["receivers"][1]["cords"] is None
    assert floor["radars"][0]["heading"] == 30.0 and floor["radars"][0]["cords"] == {"x": 980.0, "y": 10.0}
    assert "bias_field" not in floor and moved["bias_field_dropped"]
    assert moved == {"zones": 1, "subzones": 1, "pins": 1, "receivers": 1, "remarks": 1, "access_points": 1,
                     "radars": 1, "bias_field_dropped": True, "robots": 1}
    new = layout["robots"]["vacuum.r"]["fit"]["transform"]
    for p in ((0, 0), (1234, -567)):
        want = layout_import.move_point(TURN, *robots.apply(fit, p))
        assert robots.apply(new, p) == pytest.approx(want, abs=1e-3)
    assert layout["robots"]["vacuum.up"]["fit"]["transform"] == fit
    # Without a turn the bias field moves with the floor.
    floor = {"name": "G", "bias_field": {"cell_m": 1.0, "cell_px": 100.0, "x0": 10, "y0": 20, "values": [[1.0]]}}
    layout_import.move_floor({"floor": [floor]}, floor, {"a": 1.5, "b": 0, "c": 0, "d": 1.5, "tx": 5, "ty": 0})
    assert floor["bias_field"]["x0"] == 20.0 and floor["bias_field"]["y0"] == 30.0 and floor["bias_field"]["cell_px"] == 150.0


def test_a_transform_must_be_a_turn_scale_and_shift_on_an_adopted_floor():
    ok = {"a": 0.98, "b": -0.17, "c": 0.17, "d": 0.98, "tx": 3, "ty": 4}
    assert layout_import.check([{"id": "f", "adopt": True, "transform": ok}]) is None
    assert "adopt" in layout_import.check([{"id": "f", "transform": ok}])
    for bad in ({**ok, "d": -0.98}, {**ok, "b": 0.5}, {**ok, "d": 0.5}, {"a": 20, "b": 0, "c": 0, "d": 20, "tx": 0, "ty": 0},
                {"a": 0, "b": 0, "c": 0, "d": 0, "tx": 0, "ty": 0}):
        assert layout_import.check([{"id": "f", "adopt": True, "transform": bad}]) is not None


def test_adopting_with_a_transform_moves_sextants_items_marks_and_wifi_map(tmp_path, monkeypatch):
    mine = {"name": "Ground Floor", "floor_id": "ground_floor", "scale": 50.0, "pins": [],
            "zones": [{"zone_id": "z0", "entity_id": "Kitchen", "area_id": "kitchen", "poly": True, "cords": SQUARE}],
            "subzones": [{"sub_zone_id": "s0", "entity_id": "Stool", "parent": "z0", "poly": True,
                          "cords": [{"x": 10, "y": 10}, {"x": 20, "y": 10}, {"x": 20, "y": 20}]}],
            "receivers": [{"entity_id": "kitchen_proxy", "address": MAC.lower(), "cords": {"x": 5, "y": 5}},
                          {"entity_id": "hall_proxy", "address": "aa:bb:cc:dd:ee:02", "cords": {"x": 100, "y": 0}}]}
    hass, imp = _hass(tmp_path, monkeypatch, {"floor": [mine], "tuning": {}})
    run(st.save_truth(hass, {"marks": [{"id": 1, "floor": "Ground Floor", "x": 100.0, "y": 0.0},
                                       {"id": 2, "floor": "Upstairs", "x": 1.0, "y": 1.0}], "next_id": 3}))
    heat = {"cells": {"Ground Floor|0|0": {"t": 1}, "Upstairs|0|0": {"t": 1}}, "bias": {}, "last": {}}
    monkeypatch.setattr(sextant, "_wifi_heat", heat)
    shift = {"a": 2.0, "b": 0.0, "c": 0.0, "d": 2.0, "tx": 7.0, "ty": 0.0}
    sent = _floor(adopt=True, transform=shift, rooms=None, pins=None)   # only the kitchen proxy is DF's
    before = copy.deepcopy(st.get_layout(hass))
    out = run(imp(_Call(source="df", floors=[sent], dry_run=True)))
    assert out["floors"][0]["moved"] == {"zones": 1, "subzones": 1, "receivers": 2, "truth_marks": 1, "wifi_map_cells_dropped": 1}
    assert st.get_layout(hass) == before and len(heat["cells"]) == 2
    out = run(imp(_Call(source="df", floors=[sent])))
    f = st.get_layout(hass)["floor"][0]
    assert f["subzones"][0]["cords"][0] == {"x": 27.0, "y": 20.0} and f["zones"][0]["cords"][1] == {"x": 807.0, "y": 0.0}
    by = {r["entity_id"]: r["cords"] for r in f["receivers"]}
    assert by == {"kitchen_proxy": {"x": 200.0, "y": 200.0}, "hall_proxy": {"x": 207.0, "y": 0.0}}
    marks = {m["id"]: (m["x"], m["y"]) for m in run(st.load_truth(hass))["marks"]}
    assert marks == {1: (207.0, 0.0), 2: (1.0, 1.0)} and list(heat["cells"]) == ["Upstairs|0|0"]


def test_transform_review_edges():
    from sextant import truth
    # Points take the matrix as sent; a rounded fit is not squared off.
    assert layout_import.move_point({"a": 1, "b": 0, "c": 0, "d": 1.009, "tx": 0, "ty": 0}, 0, 4000) == (0, 4036.0)
    # A marked dock moves too, with or without a fit.
    layout = {"floor": [{"name": "G"}], "robots": {"vacuum.e": {"floor": "G", "dock_plan": [10.0, 0.0]}}}
    layout_import.move_floor(layout, layout["floor"][0], TURN)
    assert layout["robots"]["vacuum.e"]["dock_plan"] == [1000.0, 30.0]
    # A resized floor sent without a scale gets one to match; a sent scale wins.
    for sent, want in ((None, 100.0), (80.0, 80.0)):
        lay = {"floor": [{"name": "G", "scale": 50.0, "source": {"integration": "df", "id": "f"}}]}
        layout_import.apply(lay, "df", [{"id": "f", "adopt": True, "transform": TURN, **({"scale": sent} if sent else {})}])
        assert lay["floor"][0]["scale"] == want
    # A truth sample's solver geometry follows its mark.
    sample = {"floors": {"G": {"weighted": [(10.0, 0.0, 5.0, 1.0, 2.0)], "bounds": (0.0, 0.0, 10.0, 10.0), "scale": 50.0, "min_wr": 1.5},
                         "Up": {"weighted": [(1.0, 1.0, 1.0, 1.0, 1.0)], "bounds": None, "scale": 50.0}}}
    move = lambda x, y: layout_import.move_point(TURN, x, y)
    assert truth.reframe(sample, "G", move, 2.0) and not truth.reframe(sample, "Gone", move, 2.0)
    assert sample["floors"]["G"] == {"weighted": ((1000.0, 30.0, 10.0, 1.0, 4.0),), "bounds": (980.0, 10.0, 1000.0, 30.0), "scale": 100.0, "min_wr": 3.0}
    # A legacy bias grid (no cell_px) is kept on a straight move, sized from the old scale.
    floor = {"name": "G", "scale": 50.0, "bias_field": {"cell_m": 1.0, "x0": 0, "y0": 0, "values": [[1.0]]}}
    layout_import.move_floor({"floor": [floor]}, floor, {"a": 2, "b": 0, "c": 0, "d": 2, "tx": 0, "ty": 0})
    assert floor["bias_field"]["cell_px"] == 100.0
    # A radar left at the default heading turns too; a non-finite coefficient is refused.
    floor = {"name": "G", "radars": [{"radar_id": "d", "cords": {"x": 0, "y": 0}}]}
    layout_import.move_floor({"floor": [floor]}, floor, TURN)
    assert floor["radars"][0]["heading"] == 90.0
    assert "finite" in layout_import.check([{"id": "f", "adopt": True, "transform": {**TURN, "ty": float("nan")}}])
    assert sample["floors"]["Up"]["weighted"] == [(1.0, 1.0, 1.0, 1.0, 1.0)]


def test_wifi_cells_and_mark_samples_on_the_service_path(tmp_path, monkeypatch):
    mine = {"name": "Ground", "scale": 50.0, "zones": [], "subzones": [], "pins": [], "receivers": []}
    hass, imp = _hass(tmp_path, monkeypatch, {"floor": [mine], "tuning": {}})
    sample = {"floors": {"Ground": {"weighted": [[10.0, 0.0, 5.0, 1.0, 2.0]], "bounds": [0, 0, 10, 10], "scale": 50.0}}}
    run(st.save_truth(hass, {"marks": [{"id": 1, "floor": "Ground", "x": 10.0, "y": 0.0, "samples": [sample]}], "next_id": 2}))
    heat = {"cells": {"Ground|0|0": {}, "Ground|Annex|0|0": {}}, "bias": {}, "last": {}}
    monkeypatch.setattr(sextant, "_wifi_heat", heat)
    from sextant import truth
    buf = truth.Buffer()
    buf._by_entity["cat"] = [{"floors": {"Ground": {}, "Up": {}}}]
    monkeypatch.setattr(sextant, "_truth_buffer", buf)
    sextant._engine.still_spot.update(cat={"at": (5.0, 6.0), "floor": "Ground"}, dog={"at": (5.0, 6.0), "floor": "Up"})
    run(imp(_Call(source="df", floors=[{"id": "f", "name": "Ground", "adopt": True, "transform": TURN}])))
    assert list(buf._by_entity["cat"][0]["floors"]) == ["Up"]
    assert set(sextant._engine.still_spot) == {"dog"}   # a still collar's spot was in the old frame
    sextant._engine.still_spot.clear()
    assert sextant._frame_epoch["Ground"] >= 1
    # The position filter on that floor starts again from the next fix.
    sextant._engine.kf_position_state["cat"] = {"x": None, "P": None, "ts": __import__("time").time(), "floor": "Ground", "scale": 100.0, "frame": 0}
    assert sextant._kalman_position_update(sextant._engine, "cat", "Ground", (5.0, 6.0), 100.0, None) == (5.0, 6.0)
    sextant._engine.kf_position_state.pop("cat", None)
    mark = run(st.load_truth(hass))["marks"][0]
    assert (mark["x"], mark["y"]) == (1000.0, 30.0) and mark["samples"][0]["floors"]["Ground"]["weighted"][0][:3] == [1000.0, 30.0, 10.0]
    assert list(heat["cells"]) == ["Ground|Annex|0|0"] and _ground(hass)["scale"] == 100.0


def test_an_unreadable_truth_store_refuses_and_a_failed_mark_write_puts_the_layout_back(tmp_path, monkeypatch):
    mine = {"name": "Ground", "scale": 50.0, "zones": [], "subzones": [], "pins": [{"pin_id": "p", "name": "A", "cords": {"x": 1, "y": 1}}], "receivers": []}
    hass, imp = _hass(tmp_path, monkeypatch, {"floor": [mine], "tuning": {}})
    run(st.save_truth(hass, {"marks": [{"id": 1, "floor": "Ground", "x": 10.0, "y": 0.0}], "next_id": 2}))
    before = copy.deepcopy(st.get_layout(hass))
    sent = [{"id": "f", "name": "Ground", "adopt": True, "transform": TURN}]

    async def unreadable(_h, strict=False):
        raise OSError("disk")
    monkeypatch.setattr(sextant, "load_truth", unreadable)
    with pytest.raises(sextant.HomeAssistantError, match="truth marks could not be read"):
        run(imp(_Call(source="df", floors=sent)))
    assert st.get_layout(hass)["floor"][0]["pins"] == before["floor"][0]["pins"]
    monkeypatch.setattr(sextant, "load_truth", st.load_truth)

    async def no_write(_h, _d):
        raise OSError("full")
    monkeypatch.setattr(sextant, "save_truth", no_write)
    with pytest.raises(OSError):
        run(imp(_Call(source="df", floors=sent)))
    assert st.get_layout(hass)["floor"][0]["pins"] == before["floor"][0]["pins"]   # nothing moved: a retry moves it once
    assert run(st.load_truth(hass))["marks"][0]["x"] == 10.0
    monkeypatch.setattr(sextant, "save_truth", st.save_truth)

    async def no_layout(*_a, **_k):
        raise OSError("full")
    monkeypatch.setattr(sextant, "save_layout", no_layout)
    with pytest.raises(OSError):
        run(imp(_Call(source="df", floors=sent)))
    assert run(st.load_truth(hass))["marks"][0]["x"] == 10.0   # the marks written first are put back


def test_a_replaced_plan_is_kept_by_its_sha_and_comes_back_with_its_snapshot(tmp_path):
    import hashlib
    maps = tmp_path / "maps"
    maps.mkdir()
    (maps / "Home.png").write_bytes(b"old plan")
    old_sha = hashlib.sha256(b"old plan").hexdigest()[:16]
    new = tmp_path / "new.png"
    new.write_bytes(b"new plan")
    new_sha = hashlib.sha256(b"new plan").hexdigest()[:16]
    sextant._drop_backups(sextant._install_floor_images(str(maps), [("Home", new, new_sha)]))
    assert (maps / "Home.png").read_bytes() == b"new plan"
    assert (maps / ".replaced" / f"{old_sha}.png").read_bytes() == b"old plan"
    assert [p.name for p in maps.iterdir() if p.is_file()] == ["Home.png"], "no backup left lying about"
    # The snapshot names the old revision: its plan is found, and only while the live one differs.
    snap = {"floor": [{"name": "Home", "map_sha": old_sha}]}
    live = {"floor": [{"name": "Home", "map_sha": new_sha}]}
    plans = sextant._plans_to_restore(str(maps), snap, live)
    assert [(n, sha) for n, _f, sha in plans] == [("Home", old_sha)]
    assert sextant._plans_to_restore(str(maps), snap, snap) == []
    assert sextant._plans_to_restore(str(maps), {"floor": [{"name": "Home", "map_sha": "gone"}]}, live) == []
    sextant._drop_backups(sextant._install_floor_images(str(maps), plans))
    assert (maps / "Home.png").read_bytes() == b"old plan"
    assert (maps / ".replaced" / f"{new_sha}.png").is_file(), "the restore can be undone too"
