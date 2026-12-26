"""The election's state, a table per field, each keyed by thing. The engine holds one (``_engine`` in __init__.py)."""

# The tables forget() empties of a thing.
RELEASE = ("last_floor", "floor_since", "floor_probability", "floor_probability_at", "floor_challenge", "floor_dark_cycles", "floor_arrived",
           "last_r_values", "kf_position_state", "subzone_state", "anchor_state", "outside_state", "nearest_proxy", "nearest_proxy_challenge",
           "arrivals")


class EngineState:
    __slots__ = ("last_floor", "floor_since", "floor_probability", "floor_probability_at", "floor_challenge", "floor_dark_cycles",
                 "floor_arrived", "last_r_values", "kf_position_state", "subzone_state", "anchor_state", "outside_state", "nearest_proxy",
                 "nearest_proxy_challenge", "arrivals", "released")

    def __init__(self) -> None:
        # Per-thing election state, all reset when the thing is pruned:
        # the elected floor, the smoothed floor probabilities (entity -> {floor name: P}), the pending
        # challenge (a floor out-scoring the incumbent: entity -> {"floor": name, "led": since when the incumbent
        # has been behind anyone, "since": only for a lead over the margin}, both wall clock), and since when the incumbent floor has been
        # dark (unsolvable) while a competitor solved (entity -> wall clock).
        self.last_floor = {}
        self.floor_probability = {}
        self.floor_probability_at = {}   # entity -> when its probabilities last moved
        self.floor_challenge = {}
        self.floor_dark_cycles = {}
        # When the incumbent floor was elected (wall clock), for the tenure bonus.
        self.floor_since = {}
        # When a thing last moved from one floor onto another (not a first sighting; not restored), for door_arrival_secs.
        self.floor_arrived = {}
        # Last r-values per sensor and entity (for soft radius-jump weighting).
        self.last_r_values = {}
        # Per-thing Kalman state: entity -> {"x": np.array(4), "P": np.array(4,4),
        # "ts": float, "floor": str}. Reset on floor change, long gap, or prune.
        self.kf_position_state = {}
        # The published sub-zone's dwell state (see _elect_subzone). Reset on floor change and
        # on prune, like the Kalman state.
        self.subzone_state = {}
        # Near-field anchor per thing: {"slug", "floor", "since", "pending": (slug, since) | None}
        self.anchor_state = {}
        # thing -> {"out_since", "in_since", "outside"}: the outside-the-house election.
        self.outside_state = {}
        self.nearest_proxy = {}   # thing -> (the proxy last picked: its address, or the slug when it has none; when it was last heard)
        self.nearest_proxy_challenge = {}   # thing -> (the proxy picked over the held one, since when, last the pick)
        # thing -> {"floor", "x", "y", "since", "away"}: where an owned thing has
        # stayed (within persons.STAY_RADIUS_M) and since when, for persons.pick.
        self.arrivals = {}
        # Things released (release_thing) that their next cycle has yet to start afresh. Not in RELEASE: _start_released uses it up.
        self.released = set()

    def forget(self, ent: str) -> None:
        for name in RELEASE:
            getattr(self, name).pop(ent, None)

    def clear(self) -> None:
        """Empty every table in place."""
        for name in self.__slots__:
            getattr(self, name).clear()
