"""The election's state, a table per field, each keyed by thing. The engine holds one (``_engine`` in __init__.py)."""

# The tables forget() empties of a thing.
RELEASE = ("last_floor", "floor_since", "floor_probability", "floor_probability_at", "floor_challenge", "floor_dark_cycles", "floor_arrived",
           "last_r_values", "kf_position_state")


class EngineState:
    __slots__ = ("last_floor", "floor_since", "floor_probability", "floor_probability_at", "floor_challenge", "floor_dark_cycles",
                 "floor_arrived", "last_r_values", "kf_position_state")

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

    def forget(self, ent: str) -> None:
        for name in RELEASE:
            getattr(self, name).pop(ent, None)

    def clear(self) -> None:
        """Empty every table in place."""
        for name in self.__slots__:
            getattr(self, name).clear()
