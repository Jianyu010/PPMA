// The engine preference dial's own rules (#773 §9, ADR-0033). One 0-100 integer says which engine
// PPMA tries first: 0 the local model, 100 the API. It is a preference, not a data clearance — both
// ends still allow one failure switch, and no position forbids the other engine — so nothing here
// reads or changes what an engine may see.
//
// Kept apart from the page, with no imports, so a test can check the arithmetic without a DOM.

/** The dial's ends: an integer position, never a float, a bool or a string (StrictPercentage). */
export const DIAL_MIN = 0;
export const DIAL_MAX = 100;

/**
 * The integer the dial shows for a saved position: 0-100, rounded, or null when there is no number
 * to show at all. A saved value outside the range is shown at its nearest end rather than sliding
 * the thumb off the track; the backend still refuses one on save, so the display never claims a
 * position the engine was not given.
 */
export function dialPosition(value) {
  const number = typeof value === "string" && value.trim() !== "" ? Number(value) : value;
  if (typeof number !== "number" || !Number.isFinite(number)) return null;
  return Math.min(DIAL_MAX, Math.max(DIAL_MIN, Math.round(number)));
}

/**
 * Which engine the dial asks for first: below 50 the local model, 50 and above the API, because a
 * tie goes to the API (§10.3). Null when the dial has no position.
 */
export function preferredEngine(position) {
  if (typeof position !== "number" || !Number.isFinite(position)) return null;
  return position < 50 ? "local" : "api";
}
