// Pure: no Lit, so it loads in node tests.
/**
 * The "where is everyone" card's model: turns the Sextant location sensors
 * (and optional person and room occupancy entities) named in the card's
 * config into rows to draw.
 *
 * It reads only hass.states, and only the entities the config names. That is
 * what lets the card work behind Strimmer, which forwards a dashboard just the
 * entity ids written in its config.
 */
import { activityOf } from "./sextant-occupancy-data.js";
import { PRONOUNS } from "./sextant-pronouns.js";
import { pictureFrom } from "./sextant-addons.js";

// Confidence bands, as on the Occupancy page.
export function confLevel(conf) {
  if (!Number.isFinite(conf)) return null;
  if (conf >= 0.7) return { key: "confident", icon: "mdi:crosshairs-gps", color: "var(--green-color, #4caf50)", label: "Confident" };
  if (conf >= 0.4) return { key: "likely", icon: "mdi:crosshairs", color: "var(--amber-color, #ffc107)", label: "Likely" };
  return { key: "unsure", icon: "mdi:crosshairs-question", color: "var(--red-color, #f44336)", label: "Unsure" };
}

// "42m", "3h 5m", "2d 4h"; short drops the second unit.
export function fmtStay(seconds, short = false) {
  if (typeof seconds !== "number" || !(seconds >= 0)) return "";
  const m = Math.floor(seconds / 60);
  if (m < 1) return "now";
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60), d = Math.floor(h / 24);
  if (d >= 1) return short || h % 24 === 0 ? `${d}d` : `${d}d ${h % 24}h`;
  return short || m % 60 === 0 ? `${h}h` : `${h}h ${m % 60}m`;
}

const PET_CLASSES = new Set(["paw", "dog", "cat"]);
const BLANK = new Set(["unknown", "unavailable", "", null, undefined]);
const title = (s) => String(s).replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

// Companion app activity states (iOS, then Android) that mean on the move.
const MOVING = {
  automotive: { label: "Driving", icon: "mdi:car-hatchback" }, in_vehicle: { label: "Driving", icon: "mdi:car-hatchback" },
  cycling: { label: "Cycling", icon: "mdi:bike" }, on_bicycle: { label: "Cycling", icon: "mdi:bike" },
  walking: { label: "Walking", icon: "mdi:walk" }, on_foot: { label: "Walking", icon: "mdi:walk" },
  running: { label: "Running", icon: "mdi:run" },
};

/** One entry of `entities:`, a string or {entity, person, name, pet, activity, place}, as an object. */
export function normEntry(e) {
  return typeof e === "string" ? { entity: e } : { ...(e || {}) };
}

/**
 * A new `entities:` entry for a location sensor, with its person (for photo and name) when
 * person.<same slug> exists, and the activity and geocoded-location sensors of the phone the
 * sensor tracks with (from the entity registry, `entities`), for "Driving near <town>" when away.
 */
export function withPerson(states, id, entities = {}) {
  const m = /^sensor\.(.+)_sextant_(?:person|pet)_location$/.exec(id || "");
  const person = m && states?.[`person.${m[1]}`] ? `person.${m[1]}` : null;
  const dev = entities[states?.[id]?.attributes?.tracker]?.device_id;
  const mine = dev ? Object.keys(entities).filter((x) => entities[x]?.device_id === dev) : [];
  // Android also has sleep activity sensors; its motion one is *_detected_activity, iOS's *_activity.
  const acts = mine.filter((x) => /^sensor\..+_activity$/.test(x) && !/sleep/.test(x));
  const activity = acts.find((x) => /_detected_activity$/.test(x)) || acts[0];
  // No Companion app sensors on the tracker's device: a Life360 tracker answers both itself.
  const tracker = states?.[id]?.attributes?.tracker;
  const l360 = "driving" in (states?.[tracker]?.attributes || {}) ? tracker : undefined;
  // A phone's geocoder, else a pet collar's address sensor (Tractive/TryFi: *_current_place_address).
  const place = mine.find((x) => /^sensor\..+_geocoded_location$/.test(x)) || mine.find((x) => /^sensor\..+_place_address$/.test(x)) || l360;
  // A Sextant tag's battery (a collar's): named so Strimmer forwards it; the glance and faces layouts flag it when low.
  const battery = m && states?.[`sensor.${m[1]}_sextant_battery`] ? `sensor.${m[1]}_sextant_battery` : null;
  const entry = { entity: id, ...(person && { person }), ...((activity || l360) && { activity: activity || l360 }), ...(place && { place }), ...(battery && { battery }) };
  return Object.keys(entry).length > 1 ? entry : id;
}

/**
 * A row per configured entity: name, picture, where, how long, how sure.
 * `now` is epoch seconds.
 */
export function whereRows(states, entries, now) {
  const rows = [];
  for (const raw of entries || []) {
    const e = normEntry(raw);
    const st = states?.[e.entity];
    if (!e.entity) continue;
    const a = st?.attributes || {};
    const person = e.person ? states?.[e.person] : undefined;
    const name = e.name || (person?.attributes?.friendly_name || "").split(" ")[0]
      || (a.friendly_name || "").replace(/ Location$/, "").split(" ")[0]
      || title(e.entity.split(".").pop().split("_")[0]);
    const pet = e.pet ?? (/_pet_location$/.test(e.entity) || PET_CLASSES.has(a.via_class));
    const room = BLANK.has(a.room) ? null : a.room;
    const floor = BLANK.has(a.floor) ? null : a.floor;
    let where, away = false, zone = null, moving = null, place = null, outside = false;
    if (!st || st.state === "unavailable") where = "Unavailable";
    // A dog in the garden: home, in no room (heard faintly, or her collar says home while no proxy hears her).
    else if (a.kind === "outside") { outside = true; where = "Outside"; }
    else if (a.kind === "zone" || a.presence === "away") {
      away = true;
      zone = a.zone && a.zone !== "not_home" ? title(a.zone) : null;
      // A Companion app activity sensor, or a Life360 tracker (its driving flag; its state is a zone, not an activity).
      const act = e.activity ? states?.[e.activity] : null;
      moving = !act || BLANK.has(act.state) ? null
        : e.activity.startsWith("device_tracker.") ? (act.attributes?.driving === true ? MOVING.automotive : null)
        : MOVING[String(act.state).toLowerCase()] || null;
      const gs = e.place ? states?.[e.place] : null;
      const g = gs && !BLANK.has(gs.state) ? gs.attributes || {} : {};  // a dead geocoder keeps its last town
      // A geocoder's town and state; a Life360 tracker's named place, else its street and state.
      place = [g.Locality ?? g.locality, g["Administrative Area"] ?? g.administrative_area ?? g.admin_area].filter((x) => x && x !== "N/A").join(", ")
        // Life360 lagging at its home place: not a place to show. Its places end in " (<circle name>)": dropped.
        || (gs?.state !== "home" && typeof g.place === "string" && ("driving" in g ? g.place.replace(/\s*\([^()]*\)$/, "") : g.place))
        || g.address
        // A sensor whose state is the address itself (a pet collar's).
        || (gs && !BLANK.has(gs.state) && gs.state !== "N/A" && !e.place.startsWith("device_tracker.") ? gs.state : "");
      place ||= null;
      where = zone || (moving ? `${moving.label}${place ? ` near ${place}` : ""}` : place || "Away");
    } else where = room || title(st.state);
    // settled_conf is conf lifted by a long stay while heard (rooms.settled_confidence); a held fix is a frozen
    // position, so its stay is no fresh evidence and only its own conf counts.
    const shown = typeof a.settled_conf === "number" && a.source !== "held" ? a.settled_conf : a.conf;
    // A motion collar's resting / moving ({label, icon}); none away, where the collar is not heard.
    const activity = away || !st || st.state === "unavailable" ? null : activityOf(a);
    rows.push({
      id: e.entity, name, pronouns: e.pronouns || null, pet, away, outside, zone: !!zone, moving, place: zone ? null : place,
      // The entry's resting_picture while the collar says still, its moving_picture while fast (or plain moving from a
      // collar that cannot tell fast), else the person's photo: a pet walking about keeps her own face (David, 2026-12-01).
      // Its holiday pictures (new_year_picture, christmas_picture) beat them all; away, its away_picture beats all
      // but the New Year one. An add-on's picture resolver is asked before any of these.
      picture: pictureFrom(e, { states, st, away: away && isAway(st), spot: (away ? null : heardSpot(st)) ?? null })
        || holidayPicture(states?.[HOLIDAY]?.state, away ? null : heardSpot(st), e.new_year_picture, e.christmas_picture, away && isAway(st) ? e.away_picture : null)
        || (activity &&(activity.key === "still" ? e.resting_picture : activity.key === "shake" ? null : e.moving_picture))
        || person?.attributes?.entity_picture || null,
      where, room: away || !st || st.state === "unavailable" ? null : outside ? "Outside" : room, spot: away || !st || st.state === "unavailable" ? null : (a.spot || null),
      floor: away ? null : floor,
      // Away has no since: time since the sensor last changed, when they left or reached the zone.
      stay: typeof a.since === "number" ? now - a.since : (away || outside) && st?.last_changed ? now - Date.parse(st.last_changed) / 1000 : null,
      conf: typeof shown === "number" ? shown : null,
      level: away || !st || st.state === "unavailable" ? null : confLevel(shown),  // an unavailable sensor keeps its last conf: no ring for it
      via: a.via_class || null, source: a.source || null,
      paired: !!a.with,   // a phone beside the worn watch: the two place them together
      // The phone speaking for them says it is in use (true) or locked (false); null for anything else.
      // An iPhone's in use, or a watch's worn and unlocked: true, false, or null when it has not said (or is something else).
      in_use: (({ phone: a.phones, watch: a.watches })[a.via_class] || {})[a.via] ?? null,
      // A GPS collar: the dog's card even when no tag is heard (via_class comes from the tag, so it is null then).
      roams: pet && (a.via_class === "dog" || !!a.tracker),
      distance: away && typeof a.distance_m === "number" ? a.distance_m : null,
      activity,
      battery: e.battery && /^\d+(\.\d+)?$/.test(states?.[e.battery]?.state ?? "") ? Number(states[e.battery].state) : null,
      steps: e.steps && /^\d+(\.\d+)?$/.test(states?.[e.steps]?.state ?? "") ? Number(states[e.steps].state) : null,
    });
  }
  return rows;
}

/** A room named after the row's own person in their words: "Eilee's Room" is "Her Room" on Eilee's tile, given
 *  her entry's `pronouns: she`. Without pronouns, or another's room, the room as it is. */
export function ownRoom(room, name, pronouns) {
  const poss = PRONOUNS[pronouns]?.poss;
  const straight = (x) => x.replace(/’/g, "'");  // "O’Neil’s Room" is O'Neil's
  const m = poss && room && name && straight(room).match(new RegExp(`^${straight(name).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}'s? (.+)$`, "i"));
  return m ? `${poss[0].toUpperCase()}${poss.slice(1)} ${m[1]}` : room;
}

/** A spot without the room's name at its start: "Eilee Bedside Table" in "Eilee's Room" is "Bedside Table",
 *  "Room Divider" in the Great Room stays; a spot that says only what the room does ("Kitchen") is null. */
export function spotIn(spot, room) {
  if (!spot || !room) return spot || null;
  const bare = (w) => w.toLowerCase().replace(/['’]s?$/, "");
  const said = room.split(/\s+/).map(bare), words = spot.split(/\s+/);
  let i = 0;
  while (i < words.length && i < said.length && bare(words[i]) === said[i]) i++;
  return words.slice(i).join(" ") || null;
}

/** The one most precise place for a row: its spot, room, floor, else "Home"; away keeps its away line. */
export function preciseWhere(r) {
  // Without its room beside it a spot keeps the room's words, and drops only the row's own name ("Socks Basket" is Basket for Socks).
  return r.away || r.where === "Unavailable" ? r.where : (r.spot && spotIn(r.spot, r.name)) || ownRoom(r.room, r.name, r.pronouns) || r.floor || "Home";
}

/** The mode of the room a row is in, from the listed room occupancy sensors: the one for its room,
 *  on its floor when the sensor names one. Null away, outside, or with no mode on. */
export function roomMode(r, roomStates = []) {
  if (r.away || r.outside || !r.room) return null;
  const s = roomStates.find((x) => x?.attributes?.room === r.room && (!x.attributes.floor || x.attributes.floor === r.floor));
  return s?.attributes?.mode || null;
}

/** Occupied rooms in order of first appearance, each with its rows and room mode. Away people are left out: away is not a room. */
export function groupRooms(rows, roomStates = []) {
  const modes = new Map(roomStates.filter(Boolean).map((s) => [s.attributes?.room, s.attributes?.mode]));
  const out = new Map();
  for (const r of rows) {
    if (r.away) continue;
    const key = r.room || r.where;
    if (!out.has(key)) out.set(key, { room: key, floor: r.floor, mode: modes.get(key) || null, rows: [] });
    out.get(key).rows.push(r);
  }
  return [...out.values()];
}

/**
 * The strip's chips: people one each; pets of one class on one floor fold
 * into a cluster ("3 cats") when there are at least `fold` of them.
 */
export function stripChips(rows, fold = 2) {
  const chips = [], groups = new Map();
  for (const r of rows) {
    if (!r.pet || !r.via || r.away) { chips.push({ kind: "one", row: r }); continue; }
    const key = `${r.via}|${r.floor || ""}`;
    if (!groups.has(key)) { const g = { kind: "many", cls: r.via, floor: r.floor, rows: [] }; groups.set(key, g); chips.push(g); }
    groups.get(key).rows.push(r);
  }
  return chips.flatMap((c) => c.kind === "many" && c.rows.length < fold ? c.rows.map((row) => ({ kind: "one", row })) : [c]);
}

/** People (not pets, not away) in the same room and floor as each pet placed confidently from a live reading
 *  (not held), by pet id: "Fry is with David". */
export function petCompany(rows) {
  const people = rows.filter((r) => !r.pet && placed(r));
  return new Map(rows.filter((r) => r.pet).map((p) => [p.id, placed(p) ? people.filter((r) => r.room === p.room && r.floor === p.floor) : []]));
}

// The same bar for both sides of company: in a room, a live fix, and at least Likely (amber or green) - a red ring is no proof of either.
const placed = (r) => !r.away && !r.outside && r.room && r.source !== "held" && (r.level?.key === "confident" || r.level?.key === "likely");

/** For each person and dog, the other people and dogs in the same room and floor, by the same bar as petCompany,
 *  by row id: glance's "with Michelle". Pets that don't roam are left out; they have tiles of their own under the people. */
export function roomCompany(rows) {
  const big = rows.filter((r) => (!r.pet || r.roams) && placed(r));
  return new Map(rows.filter((r) => !r.pet || r.roams).map((p) => [p.id, placed(p) ? big.filter((r) => r.id !== p.id && r.room === p.room && r.floor === p.floor) : []]));
}

/** "David", "David and Michelle", "David, Michelle +1". */
export function joinNames(names) {
  return names.length < 3 ? names.join(" and ") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
}

/** The people with a pet as badges for its ring: a letter each for the first two, then one that counts the rest. */
export function companyBadges(people) {
  const b = people.map((p) => ({ text: p.name[0].toUpperCase(), title: p.name }));
  return b.length <= 2 ? b : [...b.slice(0, 2), { text: `+${b.length - 2}`, title: joinNames(people.slice(2).map((p) => p.name)) }];
}

// US states, as a geocoder ("OH") or a tracker's address ("Ohio") ends a place.
const US_STATE = new RegExp(`, (${["AL","AK","AZ","AR","CA","CO","CT","DE","DC","FL","GA","HI","ID","IL","IN","IA","KS","KY","LA","ME","MD","MA","MI","MN","MS","MO","MT","NE","NV","NH","NJ","NM","NY","NC","ND","OH","OK","OR","PA","RI","SC","SD","TN","TX","UT","VT","VA","WA","WV","WI","WY",
  "Alabama","Alaska","Arizona","Arkansas","California","Colorado","Connecticut","Delaware","Florida","Georgia","Hawaii","Idaho","Illinois","Indiana","Iowa","Kansas","Kentucky","Louisiana","Maine","Maryland","Massachusetts","Michigan","Minnesota","Mississippi","Missouri","Montana","Nebraska","Nevada","New Hampshire","New Jersey","New Mexico","New York","North Carolina","North Dakota","Ohio","Oklahoma","Oregon","Pennsylvania","Rhode Island","South Carolina","South Dakota","Tennessee","Texas","Utah","Vermont","Virginia","Washington","West Virginia","Wisconsin","Wyoming"].join("|")})$`);
/** A place without its trailing US state: "Valley Parkway Connector, Ohio" → "Valley Parkway Connector"; anything else as it is. */
export function dropState(place) {
  return place.replace(US_STATE, "");
}

/** Distance from home, short: "800 m", "3.2 km", "41 km". */
export function fmtDistance(m) {
  if (typeof m !== "number" || !(m >= 0)) return "";
  return m < 1000 ? `${Math.round(m / 10) * 10} m` : m < 10000 ? `${(m / 1000).toFixed(1)} km` : `${Math.round(m / 1000)} km`;
}

/** Columns for n faces at most max across, so every row is full or one short: 5 at 3 → 3 (3 + 2), 6 at 4 → 3 (3 + 3). */
export function balancedCols(n, max) {
  return n > 0 ? Math.ceil(n / Math.ceil(n / Math.max(1, max))) : 1;
}

const FLOOR_PALETTE = ["#26a69a", "#9575cd", "#ffa726", "#42a5f5", "#ec407a", "#9ccc65", "#8d6e63", "#78909c"];
/** A floor's colour: the card's floor_colors entry, else one picked by its name, so every card agrees. */
export function floorColor(floor, colors = {}) {
  if (!floor) return null;
  if (colors?.[floor]) return colors[floor];
  let h = 0;
  for (const c of String(floor)) h = (h * 31 + c.codePointAt(0)) >>> 0;
  return FLOOR_PALETTE[h % FLOOR_PALETTE.length];
}

/** The cat leaderboard's rows from sensor.sextant_cat_activity: [{slug, name, points, picture, person, location}], most
 *  first. span: "day" or "week". A row names its collar (entity) and the person the cat is (person); slug is the
 *  person's. A cat's picture is its holidayPicture from pictures ({christmas, new_year, away}: {slug: url}), else its
 *  person's. Empty when the sensor is missing. */
export function catBoard(states, entity, span = "day", pictures = {}) {
  const rows = states?.[entity]?.attributes?.[span];
  return (Array.isArray(rows) ? rows : []).map((r) => {
    const person = r.person || `person.${r.entity}`, slug = person.split(".")[1];
    const location = `sensor.${slug}_sextant_pet_location`;
    const pic = (kind) => { const m = pictures?.[kind]; return m && Object.hasOwn(m, slug) && typeof m[slug] === "string" ? m[slug] : null; };
    return {
      slug, name: r.name || r.entity,
      points: Number(r.points) || 0,
      person, location,
      picture: holidayPicture(states?.[HOLIDAY]?.state, heardSpot(states?.[location]), pic("new_year"), pic("christmas"), isAway(states?.[location]) ? pic("away") : null)
        || states?.[person]?.attributes?.entity_picture || null,
    };
  });
}

/** Sextant's holiday sensor: new_year (31 December, 1 January), christmas (24-26 December) or none, by the house's day. */
export const HOLIDAY = "sensor.sextant_holiday";

/** A pet's holiday picture, or null: its New Year one beats everything on New Year; its Christmas one shows on
 *  Christmas or whenever it is in a spot named for it, such as "Morning Room Christmas Tree" (a held last-known
 *  spot counts). holiday is sensor.sextant_holiday's state. away is its away picture while it is away (else
 *  null): it beats the Christmas one, since it says where the pet is not. */
export function holidayPicture(holiday, spot, newYear, christmas, away = null) {
  if (holiday === "new_year" && newYear) return newYear;
  if (away) return away;
  return christmas && (holiday === "christmas" || /christmas/i.test(spot || "")) ? christmas : null;
}

// A location sensor's spot while it places the pet at home: none while unknown, unavailable or away (it may keep the last one).
const heardSpot = (st) => (st && !UNSURE.has(st.state) && st.state !== "away" && st.attributes?.presence !== "away" ? st.attributes?.spot : null);

// A location sensor that places its thing away, as whereRows reads it (outside is home): not while unknown or
// unavailable, which may keep the last attributes.
const isAway = (st) => !!st && !UNSURE.has(st.state) && st.attributes?.kind !== "outside"
  && (st.attributes?.kind === "zone" || st.attributes?.presence === "away");

// What a location sensor reads while Sextant does not know (a restart, a reload).
const UNSURE = new Set(["unknown", "unavailable", ""]);
const histRows = (rows) => (rows || []).map((r) => ({ t: r.lc ?? r.lu, v: UNSURE.has(String(r.s ?? "")) ? null : String(r.s) }))
  .filter((r) => typeof r.t === "number" && Number.isFinite(r.t));

/** A person's or pet's last day by place, for the dog card's strip: [{start, end, kind, floor}] oldest first, from Home
 *  Assistant's history rows ({s, lu, lc?}) of their location and floor sensors. kind is "in" (on a floor, or home by
 *  Wi-Fi with none), "out" (a dog in the garden: the location reads Outside) or "away" (away, or a zone's name, with no
 *  floor); null where Sextant did not say. A gap under 2 minutes (a restart) is the place before it, and a dog in for
 *  under 3 minutes between two trips out stays out, so a dash through the kitchen is one trip, not two. */
export function daySpans(locRows, floorRows, now, from = now - 86400) {
  const ev = [...histRows(locRows).map((r) => ({ ...r, k: "loc" })), ...histRows(floorRows).map((r) => ({ ...r, k: "floor" }))].sort((a, b) => a.t - b.t);
  const cur = { loc: null, floor: null }, raw = [];
  for (const e of ev) {
    cur[e.k] = e.v;
    const kind = cur.loc === null ? null : cur.loc === "Outside" ? "out" : cur.floor !== null ? "in" : cur.loc === "home" ? "in" : "away";
    const floor = kind === "in" ? cur.floor : null, last = raw[raw.length - 1];
    if (last && last.kind === kind && last.floor === floor) continue;
    if (last) last.end = e.t;
    raw.push({ start: e.t, end: now, kind, floor });
  }
  const merge = (spans, absorb) => {
    const out = [];
    spans.forEach((s, i) => {
      const last = out[out.length - 1];
      if (last && (absorb(s, last, spans[i + 1]) || (last.kind === s.kind && last.floor === s.floor))) { last.end = s.end; return; }
      out.push({ ...s });
    });
    return out;
  };
  // The location and floor sensors change a moment apart, and a restart reads unknown for seconds.
  let spans = merge(raw, (s) => s.end < now && (s.end - s.start < 5 || (s.kind === null && s.end - s.start < 120)));
  // A dash indoors between two trips out, on one floor or several, under 3 minutes in all: part of the trip.
  const kept = [];
  for (let i = 0; i < spans.length; i++) {
    const last = kept[kept.length - 1];
    let j = i;
    while (spans[j]?.kind === "in") j++;
    if (j > i && last?.kind === "out" && spans[j]?.kind === "out" && spans[j - 1].end - spans[i].start < 180) {
      last.end = spans[j].end; i = j; continue;
    }
    if (last && last.kind === spans[i].kind && last.floor === spans[i].floor) last.end = spans[i].end;
    else kept.push({ ...spans[i] });
  }
  spans = kept;
  return spans.map((s) => ({ ...s, start: Math.max(s.start, from), end: Math.min(s.end, now) })).filter((s) => s.end > s.start);
}

/** How often and how long they were out (a dog in the garden) and away since ``since`` (midnight), from daySpans:
 *  {out: {n, secs}, away: {n, secs}}; a trip that began before midnight counts, its time from midnight. */
export function dayTrips(spans, since) {
  const t = { out: { n: 0, secs: 0 }, away: { n: 0, secs: 0 } };
  for (const s of spans) if (t[s.kind] && s.end > since) { t[s.kind].n += 1; t[s.kind].secs += s.end - Math.max(s.start, since); }
  return t;
}

/** The strip's one line: "Out 6× today · 3h 25m", "Away 2× today · 5h", both as "Out 6× · away 1× today"; none, "Home all day". */
export function tripLine(t) {
  const n = (k, word) => (t[k].n ? `${word} ${t[k].n}×` : null);
  if (t.out.n && t.away.n) return `${n("out", "Out")} · ${n("away", "away")} today`;
  const k = t.out.n ? "out" : t.away.n ? "away" : null;
  return k ? `${n(k, k === "out" ? "Out" : "Away")} today · ${t[k].secs < 60 ? "<1m" : fmtStay(t[k].secs)}` : "Home all day";
}
