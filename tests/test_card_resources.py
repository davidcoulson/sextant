"""Setup points Sextant's dashboard resources at the running version's path."""
import asyncio
import types

import sextant


class _Resources:
    def __init__(self, items):
        self.items = {i["id"]: dict(i) for i in items}
        self.loaded = False   # as Home Assistant's: nothing to list before the first async_get_info

    async def async_get_info(self):
        self.loaded = True
        return {"resources": len(self.items)}

    def async_items(self):
        return list(self.items.values()) if self.loaded else []

    async def async_update_item(self, item_id, updates):
        self.items[item_id].update(updates)

    async def async_delete_item(self, item_id):
        del self.items[item_id]


def test_card_resources_follow_the_running_version(hass, monkeypatch):
    monkeypatch.setattr(sextant, "_CODE_VERSION", "9.9.9")
    res = _Resources([
        {"id": "a", "type": "module", "url": "/sextant/v/1.0/sextant-where-card.js"},
        {"id": "b", "type": "module", "url": "/sextant/sextant-room-chip.js?v=3"},
        {"id": "c", "type": "module", "url": "/sextant/v/1.0/no-such-file.js"},       # not ours: left alone
        {"id": "d", "type": "module", "url": "/hacsfiles/mushroom/mushroom.js"},
        {"id": "e", "type": "module", "url": "/sextant/v/9.9.9/sextant-conditional-card.js"},
    ])
    hass.data["lovelace"] = types.SimpleNamespace(resources=res)
    asyncio.run(sextant._bump_card_resources(hass))
    assert {k: v["url"] for k, v in res.items.items()} == {
        "a": "/sextant/v/9.9.9/sextant-where-card.js",
        "b": "/sextant/v/9.9.9/sextant-room-chip.js",
        "c": "/sextant/v/1.0/no-such-file.js",
        "d": "/hacsfiles/mushroom/mushroom.js",
        "e": "/sextant/v/9.9.9/sextant-conditional-card.js",
    }


def test_yaml_resources_and_no_lovelace_are_left_alone(hass):
    asyncio.run(sextant._bump_card_resources(hass))   # no lovelace data: nothing to do, no error
    hass.data["lovelace"] = types.SimpleNamespace(resources=types.SimpleNamespace(async_items=lambda: []))
    asyncio.run(sextant._bump_card_resources(hass))   # YAML mode has no async_update_item


def test_the_core_s_own_cat_board_resource_goes_with_its_file(hass, monkeypatch):
    """The card is Sextant Pets Toybox's now, which loads it itself: the core's resource would name a file that is gone."""
    monkeypatch.setattr(sextant, "_CODE_VERSION", "9.9.9")
    assert not (sextant.FRONTEND_PATH / "sextant-cat-board.js").exists()
    res = _Resources([
        {"id": "a", "type": "module", "url": "/sextant/v/1.0/sextant-where-card.js"},
        {"id": "b", "type": "module", "url": "/sextant/v/1.0/sextant-cat-board.js"},
        {"id": "c", "type": "module", "url": "/sextant/sextant-cat-board.js?v=2"},
        {"id": "d", "type": "module", "url": "/sextant/v/9.9.9/sextant-room-chip.js"},
        {"id": "e", "type": "module", "url": "/local/sextant-cat-board.js"},                              # not the core's
        {"id": "f", "type": "module", "url": "/sextant_pets_toybox/1.0/sextant-pets-toybox.js"},          # nor this
    ])
    hass.data["lovelace"] = types.SimpleNamespace(resources=res)
    asyncio.run(sextant._bump_card_resources(hass))
    assert {k: v["url"] for k, v in res.items.items()} == {
        "a": "/sextant/v/9.9.9/sextant-where-card.js", "d": "/sextant/v/9.9.9/sextant-room-chip.js",
        "e": "/local/sextant-cat-board.js", "f": "/sextant_pets_toybox/1.0/sextant-pets-toybox.js"}


def test_a_yaml_cat_board_resource_is_left_and_named_in_the_log(hass, caplog):
    items = [{"type": "module", "url": "/sextant/v/1.0/sextant-cat-board.js"}, {"type": "module", "url": "/sextant/v/1.0/sextant-where-card.js"}]
    hass.data["lovelace"] = types.SimpleNamespace(resources=types.SimpleNamespace(async_items=lambda: items))
    with caplog.at_level("WARNING"):
        asyncio.run(sextant._bump_card_resources(hass))
    assert len(items) == 2
    assert [r.levelname for r in caplog.records] == ["WARNING"] and "/sextant/v/1.0/sextant-cat-board.js" in caplog.text
