"""The election's state, a table per field, each keyed by thing. The engine holds one (``_engine`` in __init__.py)."""

# The tables forget() empties of a thing.
RELEASE = ("last_floor", "floor_since", "floor_probability", "floor_probability_at", "floor_challenge", "floor_dark_cycles", "floor_arrived",
           "last_r_values", "kf_position_state", "subzone_state", "anchor_state", "outside_state", "nearest_proxy", "nearest_proxy_challenge",
           "arrivals")
# The tables forget_identity() empties: what a tag's own collar has said, which must not pass to a new tag under the same name.
IDENTITY = ("minor_counts", "last_moving", "still_spot", "shown_activity", "activity_at", "still_since", "collar_run", "slot_runs")


class EngineState:
    __slots__ = ("last_floor", "floor_since", "floor_probability", "floor_probability_at", "floor_challenge", "floor_dark_cycles",
                 "floor_arrived", "last_r_values", "kf_position_state", "subzone_state", "anchor_state", "outside_state", "nearest_proxy",
                 "nearest_proxy_challenge", "arrivals", "released", "minor_counts", "last_moving", "still_spot", "shown_activity",
                 "activity_at", "still_since", "collar_run", "slot_runs", "tag_beacons", "tag_activity")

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
        self.minor_counts = {}     # slug -> Counter of the cycles each motion-slot minor was heard in
        self.last_moving = {}      # slug -> when its collar last said it was moving
        self.still_spot = {}       # slug -> where its collar last said moving, and its fix's far spell (_still_hold)
        self.shown_activity = {}   # slug -> the activity its sensors last showed, kept through a cycle that heard no frame
        self.activity_at = {}      # slug -> when its collar last gave an activity
        self.still_since = {}      # slug -> when its collar's current run of still began
        self.collar_run = {}       # slug -> [when its collar's unbroken run of still began (None while it moves), when last heard]
        self.slot_runs = {}        # slug -> deque of (t, heard Shake, heard Fall), one per cycle that heard a Holy-IoT frame
        # Both emptied at the start of every cycle, so in neither RELEASE nor IDENTITY.
        self.tag_beacons = {}      # slug -> its latest advert's iBeacon minors (tag_battery.beacons_now), for the election log
        self.tag_activity = {}     # slug -> this cycle's _activity of that advert, read once at the start of the cycle

    def forget(self, ent: str) -> None:
        for name in RELEASE:
            getattr(self, name).pop(ent, None)

    def forget_identity(self, ent: str) -> None:
        for name in IDENTITY:
            getattr(self, name).pop(ent, None)

    def clear(self) -> None:
        """Empty every table in place."""
        for name in self.__slots__:
            getattr(self, name).clear()
