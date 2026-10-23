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

// ---------------------------------------------------------------- what routing actually did (#773 §16)
//
// The counters PPMA answers at /_local/routing/diagnostics describe what happened since this PPMA
// started: how many replies were answered, how many came from the local model, how many switched
// after the first engine failed, how many got nothing, and why the last failure happened. They are
// counts, so the line never says which reply, and they reset with the process, so the line says
// "since PPMA started" rather than pretending to be a lifetime record.
//
// Pure on purpose: no DOM, no i18n import, no network. Each item is a key plus its variables, and
// the card asks `t()` for the words — so a test can check which lines appear for a given count
// without a stub page.

/** Why the first engine gave up, in words: never a machine name and never a quality verdict. */
export const FAILURE_WORDS = {
  timeout: "no answer in time",
  unreachable: "could not be reached",
  "not-cleared": "was not cleared to answer",
  "out-of-time": "ran out of time",
  error: "returned an error",
};

/** A counter as a whole number at or above zero, or null when it is not one. */
function count(value) {
  if (typeof value !== "number" || !Number.isFinite(value)) return null;
  return Math.max(0, Math.trunc(value));
}

/**
 * The sentences that describe what routing did, in order, each as `{ key, vars }` for `t()`.
 * An empty list means "nothing to say yet": either no routed reply has happened, or the counts
 * were not readable, and in both cases the card shows no line instead of a row of zeroes.
 */
export function activityItems(counts) {
  const asks = count(counts?.asks);
  if (asks === null || asks < 1) return [];
  const items = [{ key: "Since PPMA started: {n} replies answered.", vars: { n: asks } }];
  const local = count(counts?.answered_local);
  if (local) items.push({ key: "The local model answered {n} of them.", vars: { n: local } });
  const switched = count(counts?.switched);
  if (switched) {
    items.push({ key: "{n} switched to the other engine.", vars: { n: switched } });
  }
  const failed = count(counts?.failed);
  if (failed) items.push({ key: "{n} got no answer from either engine.", vars: { n: failed } });
  const reason = counts?.last_reason;
  if (typeof reason === "string" && reason !== "") {
    // The whole sentence is the key, so the reason is translated with it: a placeholder holding
    // English would slip past the catalog. A reason this build does not know is shown as PPMA's
    // own word for it rather than hidden — a name is honest, an omitted failure is not.
    items.push({ key: `Last failure: ${FAILURE_WORDS[reason] ?? reason}.`, vars: {} });
  }
  return items;
}
