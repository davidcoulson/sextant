"""The cat activity board, from what the core's pet_activity() gives, and the holiday."""

DAY_S, WEEK_S = 86400, 7 * 86400


def holiday(day):
    """sensor.sextant_holiday's state for a date: new_year on 31 December and 1 January, christmas on 24-26 December, else none."""
    md = (day.month, day.day)
    return "new_year" if md in ((12, 31), (1, 1)) else "christmas" if (12, 24) <= md <= (12, 26) else "none"


def points(buckets, now, span):
    """Points over the last ``span`` seconds, from one thing's {hour start: points}.

    shortcut: whole hourly buckets, so the oldest hour of the window is dropped (up to an hour short);
    use smaller buckets if a close race ever needs it."""
    return sum(v for k, v in buckets.items() if float(k) > now - span)


def board(things, names, now, span):
    """[{"entity", "name", "points", "raw"}], most points first (by raw, unrounded), for the given things ({slug: name})."""
    raw = sorted(((points(things[e]["buckets"], now, span), n, e) for e, n in names.items()), key=lambda r: (-r[0], r[1]))
    return [{"entity": e, "name": n, "points": round(p, 1), "raw": p} for p, n, e in raw]


def cat_board(activity, state_of, now):
    """The leaderboard: (the day's leader or "none", {"day", "week": ranked rows, "fast_weight"}). Cats only, by the
    name of the person each stands for (each row's person); one whose collar sends no motion slots shows 0."""
    things = activity["things"]
    cats = {}
    for slug, thing in things.items():
        if thing["class"] == "cat":
            person = state_of(thing["owner"] or "")
            cats[slug] = (getattr(person, "attributes", {}) or {}).get("friendly_name") or slug
    day, week = (board(things, cats, now, span) for span in (DAY_S, WEEK_S))
    leader = day[0]["name"] if day and day[0]["raw"] > 0 else "none"
    for row in (*day, *week):
        del row["raw"]
        row["person"] = things[row["entity"]]["owner"]
    return leader, {"day": day, "week": week, "fast_weight": activity["fast_weight"]}
