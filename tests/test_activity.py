"""The cat leaderboard's points (activity.py) and how they survive a restart."""
import json

from sextant import activity, runtime


def test_points_are_moving_minutes_with_fast_counting_four():
    store = {}
    activity.add(store, "willow", None, 0.0, True, False)        # first framed cycle: nothing to credit yet
    activity.add(store, "willow", 0.0, 30.0, True, False)        # 30 s moving
    activity.add(store, "willow", 30.0, 60.0, False, True)       # 30 s fast: 4x
    activity.add(store, "willow", 60.0, 90.0, False, False)      # still earns nothing
    activity.add(store, "willow", 90.0, 990.0, True, False)      # out of earshot 15 min: 30 s at most
    assert store == {"willow": {"0": 0.5 + 2.0 + 0.5}}   # the board over these is Sextant Pets Toybox's (its test_board.py)
    assert not {"points", "board", "DAY_S", "WEEK_S"} & set(vars(activity))


def test_old_buckets_are_dropped_after_a_week():
    store = {}
    activity.add(store, "leela", 0.0, 30.0, True, False)
    later = activity.KEEP_S + 2 * activity.BUCKET_S
    activity.add(store, "leela", later, later + 30.0, True, False)
    assert list(store["leela"]) == [str(int((later + 30.0) // 3600 * 3600))]


def test_the_points_come_back_whatever_the_gap():
    snap = runtime.snapshot(1000.0, activity={"leela": {"0": 2.5}, "fry": {}})
    assert snap["activity"] == {"leela": {"0": 2.5}}
    back = runtime.restore(json.loads(json.dumps(snap)), 1000.0 + 5 * 86400)
    assert back["activity"] == {"leela": {"0": 2.5}}
    damaged = {"leela": {"0": "lots", "3600": 1.5, "7200": "inf"}, "fry": [1]}
    assert runtime.restore({**snap, "activity": damaged}, 1000.0)["activity"] == {"leela": {"3600": 1.5}}
