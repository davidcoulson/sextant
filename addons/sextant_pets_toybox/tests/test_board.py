"""The cat board and the holiday (board.py), which must say what the core's own said."""
from datetime import date
from types import SimpleNamespace

import pytest

import sextant
from conftest import make_hass
from sextant import activity, api
from sextant_pets_toybox import board

DAYS = [(2026, 12, 23), (2026, 12, 24), (2026, 12, 26), (2026, 12, 27), (2026, 12, 31), (2027, 1, 1), (2027, 1, 2)]


def _state_of(people):
    return lambda e: SimpleNamespace(attributes={"friendly_name": people[e]}) if e in people else None


def test_the_ranking_uses_the_points_before_rounding():
    things = {"zed": {"buckets": {"0": 1.04}}, "abe": {"buckets": {"0": 1.01}}}
    assert [r["entity"] for r in board.board(things, {"zed": "Zed", "abe": "Abe"}, 100.0, board.DAY_S)] == ["zed", "abe"]


def test_the_board_ranks_cats_by_their_persons_names():
    def thing(cls, owner, buckets):
        return {"class": cls, "owner": owner, "buckets": buckets}

    things = {"willow_tag": thing("cat", "person.willow", {"0": 3.0}), "leela_tag": thing("cat", "person.leela", {"0": 5.0}),
              "primrose_tag": thing("dog", None, {"0": 9.0}), "fry_tag": thing("cat", None, {})}
    state_of = _state_of({"person.willow": "Willow", "person.leela": "Leela"})
    leader, attrs = board.cat_board({"fast_weight": 4, "things": things}, state_of, 1000.0)
    assert leader == "Leela"
    assert [(r["name"], r["points"]) for r in attrs["day"]] == [("Leela", 5.0), ("Willow", 3.0), ("fry_tag", 0)]
    assert [r["person"] for r in attrs["week"]] == ["person.leela", "person.willow", None]
    for each in things.values():
        each["buckets"] = {}
    assert board.cat_board({"fast_weight": 4, "things": things}, state_of, 1000.0)[0] == "none"


NOW = 1_798_000_000.0
HOUR = NOW // 3600 * 3600


def _hours(ago):
    """{hours ago: points} as the core keeps them: by the hour's start."""
    return {str(int(HOUR - h * 3600)): v for h, v in ago.items()}


@pytest.mark.parametrize("now", [NOW, HOUR, HOUR + 3599.9])   # the window's edge, on and off the hour
@pytest.mark.parametrize("activity_of", [
    {},
    {"willow_tag": _hours({0: 1.04, 23: 2.0, 24: 7.0}), "leela_tag": _hours({0: 1.01, 5: 2.0, 167: 3.3, 168: 50.0}),
     "socks_tag": _hours({30: 0.333}), "meg_tag": _hours({0: 3.04}), "primrose_tag": _hours({0: 99.0}), "gone_tag": _hours({0: 9.0})},
    {"willow_tag": _hours({100: 4.0})},   # a week with points and a day with none
])
def test_the_board_from_the_core_s_activity_matches_the_core_s_own(tmp_path, monkeypatch, activity_of, now):
    monkeypatch.setattr(sextant, "_cat_activity", activity_of)
    cats = ["willow_tag", "leela_tag", "socks_tag", "meg_tag", "fry_tag", "lilibet_tag"]
    layout = {"thing_classes": {**dict.fromkeys(cats, "cat"), "primrose_tag": "dog"},
              "thing_owners": {"willow_tag": "person.willow", "leela_tag": "person.leela", "socks_tag": "person.nameless",
                               "meg_tag": "person.not_there", "primrose_tag": "person.primrose"}}
    hass = make_hass(tmp_path)
    hass.states.get = lambda e: SimpleNamespace(attributes={}) if e == "person.nameless" else _state_of(
        {"person.willow": "Willow", "person.leela": "Leela", "person.primrose": "Primrose"})(e)
    hass.data["sextant"] = {"layout": layout, "api": api.SextantApi(hass)}
    # By repr, which also holds the order of the attributes.
    assert repr(board.cat_board(api.get(hass).pet_activity(), hass.states.get, now)) == repr(sextant._cat_board(hass, layout, now))


def test_the_spans_are_the_core_s():
    assert (board.DAY_S, board.WEEK_S) == (activity.DAY_S, activity.WEEK_S)


def test_the_holiday_sensor_names_new_year_and_christmas():
    assert [board.holiday(date(*day)) for day in DAYS] == \
        ["none", "christmas", "christmas", "none", "new_year", "new_year", "none"]
    year = [date.fromordinal(n) for n in range(date(2026, 1, 1).toordinal(), date(2027, 1, 3).toordinal())]
    assert [board.holiday(day) for day in year] == [sextant.holiday(day) for day in year]
