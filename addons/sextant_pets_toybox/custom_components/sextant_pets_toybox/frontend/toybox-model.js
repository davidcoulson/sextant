// Pure: no Lit, so it loads in node tests.
// The picture rules are copies of the core's (its sextant-where.js): an add-on imports none of its files.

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

/** What this add-on answers Sextant's where card; the contract is the header of the core's sextant-addons.js. */
export const resolver = {
  id: "sextant_pets_toybox",
  entities: (entry) => (entry.christmas_picture || entry.new_year_picture ? [HOLIDAY] : []),
  picture: (entry, ctx) => holidayPicture(ctx.states?.[HOLIDAY]?.state, ctx.spot, entry.new_year_picture, entry.christmas_picture, ctx.away ? entry.away_picture : null),
};

/** Offer a resolver to the where cards, in place of an earlier one with its id: a page can load this module twice.
 *  Anyone can write the global, so a broken one costs the pictures, never the page. */
export function register(mine) {
  try {
    const { pictures } = (globalThis.sextantAddons ||= { interface: 1, pictures: [] });
    if (!Array.isArray(pictures)) return;
    const at = pictures.findIndex((r) => r?.id === mine.id);
    at < 0 ? pictures.push(mine) : (pictures[at] = mine);
    window.dispatchEvent(new Event("sextant-addons"));
  } catch (err) { console.warn("Sextant Pets Toybox: could not offer its pictures", err); }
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

// A location sensor's spot while it places the pet at home: none while unknown, unavailable or away (it may keep the last one).
const heardSpot = (st) => (st && !UNSURE.has(st.state) && st.state !== "away" && st.attributes?.presence !== "away" ? st.attributes?.spot : null);

// A location sensor that places its thing away, as whereRows reads it (outside is home): not while unknown or
// unavailable, which may keep the last attributes.
const isAway = (st) => !!st && !UNSURE.has(st.state) && st.attributes?.kind !== "outside"
  && (st.attributes?.kind === "zone" || st.attributes?.presence === "away");

// What a location sensor reads while Sextant does not know (a restart, a reload).
const UNSURE = new Set(["unknown", "unavailable", ""]);
