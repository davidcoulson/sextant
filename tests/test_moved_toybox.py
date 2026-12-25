"""The Repairs notice for a house that used what moved to Sextant Pets Toybox and has no Toybox entry."""
import json
import types
from pathlib import Path

import pytest

import sextant
from sextant import storage as st
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange, ConfigEntryState
from sextant.const import ADDON_TOYBOX

from test_addon_notice import _with_addon
from test_card_resources import _Resources
from test_requires import house, issues  # noqa: F401 - house is a fixture
from test_setup import run

NOTICE = ("sextant", "moved_pets_toybox")
URL = "https://github.com/davidcoulson/sextant-pets-toybox"
CAT_BOARD = {"id": "b", "type": "module", "url": "/sextant/v/1.0/sextant-cat-board.js"}
WHERE = {"id": "a", "type": "module", "url": "/sextant/v/1.0/sextant-where-card.js"}


class _Dashboard:
    def __init__(self, config, mode="storage"):
        self.config, self.mode, self.loads = config, mode, 0

    async def async_load(self, force):
        self.loads += 1
        if self.config is None:
            raise RuntimeError("ConfigNotFound")   # a dashboard nobody has edited yet
        return self.config


def _card(**entry):
    return {"views": [{"cards": [{"type": "custom:sextant-where-card", "entities": [{"entity": "sensor.p_sextant_pet_location", **entry}]}]}]}


@pytest.fixture
def home(house, monkeypatch):  # noqa: F811
    """No Toybox entry, and the resources and dashboards of a house that never used any of it."""
    _with_addon(house, monkeypatch, ADDON_TOYBOX).addons.clear()
    house.resources = _Resources([WHERE])
    house.dashboards = {"lovelace": _Dashboard(_card(resting_picture="/p.jpg")), "empty": _Dashboard(None)}
    house.hass.data["lovelace"] = types.SimpleNamespace(resources=house.resources, dashboards=house.dashboards)
    return house


def _start(home):
    assert run(sextant.async_setup_entry(home.hass, home.entry)) is True
    return issues(home.hass).get(NOTICE)


def test_a_house_that_never_used_it_is_told_nothing(home):
    assert _start(home) is None
    assert home.dashboards["lovelace"].loads == 1


def test_a_house_with_the_cat_board_and_no_toybox_is_told_where_it_went(home):
    home.resources.items["b"] = dict(CAT_BOARD)
    notice = _start(home)
    assert notice["translation_key"] == "moved_pets_toybox" and notice["severity"] == "warning" and notice["is_fixable"] is False
    assert notice["translation_placeholders"] == {"url": URL} and notice["learn_more_url"] == URL
    assert set(home.resources.items) == {"a"}, "the resource of the file that is gone is removed, the where card's stays"
    # The sign went with the resource: the notice must outlive that, and a restart.
    assert notice["is_persistent"] is True
    run(sextant.async_unload_entry(home.hass, home.entry))
    loads = home.dashboards["lovelace"].loads
    assert _start(home) is notice
    assert home.dashboards["lovelace"].loads == loads, "already said: the dashboards are not read again"


@pytest.mark.parametrize("config", [
    _card(christmas_picture="/x.jpg"), _card(new_year_picture="/n.jpg"), _card(away_picture="/a.jpg"),
    {"views": [{"sections": [{"cards": [{"type": "custom:sextant-cat-board", "span": "week"}]}]}]},
    {"views": [{"cards": [{"type": "entity", "entity": "sensor.sextant_cat_activity"}]}]},
    {"views": [{"cards": [{"type": "markdown", "content": "{{ states('sensor.sextant_holiday') }}"}]}]},
])
def test_a_dashboard_that_uses_one_of_them_is_a_sign(home, config):
    home.dashboards["pets"] = _Dashboard(config)
    assert _start(home) is not None


@pytest.mark.parametrize("config", [
    {"views": [{"cards": [{"type": "entity", "entity": "sensor.sextant_holiday_countdown"}]}]},     # another sensor
    {"views": [{"cards": [{"type": "markdown", "content": "set away_picture: /x.jpg on an entry"}]}]},   # talk, not a key
    {"views": [{"cards": [{"type": "custom:other", "far_away_picture": "/x.jpg"}]}]},
])
def test_a_dashboard_that_only_looks_like_it_is_no_sign(home, config):
    home.dashboards["pets"] = _Dashboard(config)
    assert _start(home) is None


def test_the_cat_board_s_own_picture_keys_are_a_sign(home):
    home.dashboards["pets"] = _Dashboard({"views": [{"cards": [{"type": "custom:renamed", "away_pictures": {"p": "/a.jpg"}}]}]})
    assert _start(home) is not None


def test_toybox_added_while_the_dashboards_are_read_leaves_no_notice(home):
    """Its ADDED comes before the search ends, and finds no notice to clear."""
    class Slow(_Dashboard):
        async def async_load(self, force):
            added = types.SimpleNamespace(entry_id="toy", domain=ADDON_TOYBOX, state=ConfigEntryState.NOT_LOADED, disabled_by=None)
            home.addons.append(added)
            sextant.async_dispatcher_send(home.hass, SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange.ADDED, added)
            return await super().async_load(force)

    home.dashboards["pets"] = Slow(_card(away_picture="/a.jpg"))
    assert _start(home) is None


def test_resources_that_cannot_be_listed_do_not_hide_a_dashboard_s_sign(home):
    async def broken():
        raise OSError("storage")

    home.resources.async_get_info = broken
    home.dashboards["pets"] = _Dashboard(_card(away_picture="/a.jpg"))
    assert _start(home) is not None


@pytest.mark.parametrize("thing, owner, points, told", [
    # The panel's pop-up for a pet looked its person's slug up among the board's things: shown only where the two are one.
    ("leela", "person.leela", {"3600": 2.5}, True),
    ("leela_tag", "person.leela", {"3600": 2.5}, False),   # a tag of another name: the panel never showed her points
    ("leela", None, {"3600": 2.5}, False),                 # nobody's: no pop-up
    ("leela", "person.leela", {}, False),                  # a collar that sends no motion: only ever "0 pts"
    ("leela", "person.leela", {"-999999": 2.5}, False),    # points older than the board's week, never pruned since
])
def test_a_cat_whose_points_the_panel_showed_is_a_sign_without_any_dashboard(home, monkeypatch, thing, owner, points, told):
    run(st.save_layout(home.hass, {"thing_classes": {thing: "cat", "rex": "dog"}, "thing_owners": {thing: owner, "rex": "person.rex"}}))
    monkeypatch.setattr(sextant, "_cat_activity", {thing: points, "rex": {"3600": 9.0}})
    monkeypatch.setattr(sextant.time, "time", lambda: 7200.0)
    assert (_start(home) is not None) is told


def test_a_yaml_dashboard_is_not_read_and_a_yaml_resource_is_a_sign(home):
    home.dashboards["pets"] = yaml = _Dashboard(_card(christmas_picture="/x.jpg"), mode="yaml")
    assert _start(home) is None and yaml.loads == 0
    run(sextant.async_unload_entry(home.hass, home.entry))
    home.hass.data["lovelace"].resources = types.SimpleNamespace(async_items=lambda: [CAT_BOARD])
    assert _start(home) is not None


def test_a_lovelace_that_cannot_be_read_fails_no_setup(home, caplog):
    home.hass.data["lovelace"] = types.SimpleNamespace(resources=None, dashboards={"x": _Dashboard(object()), "empty": _Dashboard(None)})   # no JSON
    with caplog.at_level("DEBUG", logger="sextant"):
        assert _start(home) is None
    said = [r for r in caplog.records if "for what moved to Sextant Pets Toybox" in r.getMessage()]
    assert [r.levelname for r in said] == ["DEBUG", "DEBUG"] and all(r.exc_info for r in said), "each skipped dashboard leaves a trace"
    home.hass.data["lovelace"] = None
    run(sextant.async_unload_entry(home.hass, home.entry))
    assert _start(home) is None


def test_with_a_toybox_entry_there_is_no_notice_and_the_dashboards_are_not_read(home):
    home.resources.items["b"] = dict(CAT_BOARD)
    home.hass.data.setdefault("issues", {})[NOTICE] = {"an": "old one"}
    home.addons.append(types.SimpleNamespace(entry_id="toy", domain=ADDON_TOYBOX, state=ConfigEntryState.LOADED, disabled_by="user"))
    assert _start(home) is None
    assert home.dashboards["lovelace"].loads == 0 and set(home.resources.items) == {"a"}


def test_installing_toybox_clears_the_notice_without_a_reload_of_the_core(home):
    home.resources.items["b"] = dict(CAT_BOARD)
    assert _start(home)
    added = types.SimpleNamespace(entry_id="toy", domain=ADDON_TOYBOX, state=ConfigEntryState.NOT_LOADED, disabled_by=None)
    home.addons.append(added)
    sextant.async_dispatcher_send(home.hass, SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange.ADDED, added)
    assert NOTICE not in issues(home.hass) and home.reloads == []


def test_the_text():
    text = json.loads((Path(sextant.__file__).parent / "translations/en.json").read_text(encoding="utf-8"))["issues"]["moved_pets_toybox"]
    assert "Sextant Pets Toybox" in text["title"].format() and "]({url})" in text["description"]
    assert URL in text["description"].format(url=URL)
    assert "YAML" in text["description"] and "sextant-cat-board.js" in text["description"] and "refresh" in text["description"].lower()
    assert "restart Home Assistant" in text["description"] and "receiver" not in text["description"].lower()
    assert all(entity_id in text["description"] for entity_id in ("sensor.sextant_cat_activity", "sensor.sextant_holiday"))
