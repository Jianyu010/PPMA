// The engine preference card's own rules (#773 §9, §8.4, §16, ADR-0033). One 0-100 integer says
// which engine PPMA tries first: 0 the local model, 100 the API. It is a preference, not a data
// clearance — both ends still allow one failure switch, and no position forbids the other engine —
// so nothing here reads or changes what an engine may see. The same file holds what routing did
// since this PPMA started, and what one install job's numbers mean.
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
// started: how many replies were answered, how many came from the local model, how many were
// answered without asking it at all, how many the other engine answered after the first did not,
// how many got nothing, and why the last reply did not use the local model. They are counts, so the
// line never says which reply, and they reset with the process, so the line says "since PPMA
// started" rather than pretending to be a lifetime record.
//
// Pure on purpose: no DOM, no i18n import, no network. Each item is a key plus its variables, and
// the card asks `t()` for the words — so a test can check which lines appear for a given count
// without a stub page.

/**
 * Why an engine that was actually asked gave up, in words: never a machine name, never a verdict.
 * Only the five transport causes. A filter that kept the local model from being asked at all is not
 * a failure and lives below, because calling one a failure would turn a deliberate routing
 * decision into a broken engine (§16).
 */
export const FAILURE_WORDS = {
  timeout: "no answer in time",
  unreachable: "could not be reached",
  "not-cleared": "was not cleared to answer",
  "out-of-time": "ran out of time",
  error: "returned an error",
};

/**
 * Why the local model was never asked, as whole sentences of their own (§20 R13, §10.3 step 2).
 *
 * These four are decided before anything is sent, so none is a failure and none is worded as one.
 * Each is recorded only when the API then answered — the local model was dropped from the order,
 * not tried and broken — so every sentence here is true as written.
 */
export const FILTER_WORDS = {
  "too-large": "The local model was not asked: the ask is bigger than the window it reads.",
  "no-media": "The local model was not asked: it does not read this kind of file.",
  "too-slow": "The local model was not asked: its own answers take longer than one attempt.",
  "text-dropped": "The local model was not asked: the text is longer than one message shows.",
};

/**
 * The one sentence for a recorded reason, as the whole key `t()` looks up.
 *
 * A filter gets a sentence of its own rather than "Last failure:", which would claim an engine
 * broke when the router decided not to ask it. A name this build does not know is still named, and
 * named as unknown: guessing which of the two it is would be the same claim in the other direction.
 */
export function reasonSentence(reason) {
  if (Object.hasOwn(FILTER_WORDS, reason)) return FILTER_WORDS[reason];
  if (Object.hasOwn(FAILURE_WORDS, reason)) return `Last failure: ${FAILURE_WORDS[reason]}.`;
  return `Unknown routing reason: ${reason}.`;
}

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
  // The count is every ask the router handled with routing engaged, answered or not: `record` puts
  // each one in exactly one of three outcomes, so this number is `answered_local + answered_api +
  // failed`, and the "of them" in the lines below refers to this set. Naming it "replies answered"
  // claimed an answer for an ask that got none, one line under the sentence that says so — and
  // "1 replies answered" was not a sentence either. Count then verb is true at every n.
  const items = [{ key: "Since PPMA started: {n} went through routing.", vars: { n: asks } }];
  const local = count(counts?.answered_local);
  if (local) items.push({ key: "The local model answered {n} of them.", vars: { n: local } });
  const notAsked = count(counts?.not_asked);
  if (notAsked) {
    // A step-2 filter took the local leg out of the order before anything was sent, so nothing was
    // tried and nothing failed. Counted on a line of its own, because `switched` beside it would
    // otherwise let a careful router read as a broken local engine (§16, §20 R13).
    items.push({ key: "The local model was not asked for {n} of them.", vars: { n: notAsked } });
  }
  const switched = count(counts?.switched);
  if (switched) {
    items.push({ key: "{n} switched to the other engine.", vars: { n: switched } });
  }
  const failed = count(counts?.failed);
  if (failed) items.push({ key: "{n} got no answer from either engine.", vars: { n: failed } });
  const reason = counts?.last_reason;
  if (typeof reason === "string" && reason !== "") {
    // The whole sentence is the key, so the reason is translated with it: a placeholder holding
    // English would slip past the catalog. Which sentence it is matters — a filter that kept the
    // local model from being asked is described as that, never as a failure (reasonSentence).
    items.push({ key: reasonSentence(reason), vars: {} });
  }
  const elapsed = counts?.last_latency_ms;
  if (typeof elapsed === "number" && elapsed >= 0) {
    // §16's full reply latency, as this router could see it: from its first send to the answer or
    // the last failure, so it reads against the bound it had to stay inside. Seconds with one
    // decimal — whole milliseconds are unreadable on a card, and whole seconds would show a fast
    // local reply as "0 s". It is a duration, not a count, so it carries no "of them", and it is
    // said of the last *ask* whatever its outcome: one that failed took that long to fail.
    items.push({ key: "The last ask took {n} s.", vars: { n: (elapsed / 1000).toFixed(1) } });
  }
  return items;
}

// ------------------------------------------------------- what one install job's numbers mean (§8.4)
//
// Installing is a background job: it downloads a multi-GB model, then verifies it, starts the local
// service and asks it one test question. The card shows the phase and the bytes while that happens,
// so the rules that read a job's numbers live here — without a DOM, and without deciding anything:
// a phase is described here, never judged.

/** The phases PPMA still works through, oldest first: the ones that can be stopped and waited on. */
export const INSTALL_WALKING = [
  "preparing_runtime", "downloading", "verifying", "starting", "benchmarking",
];

/** The one phase that stopped without ending: what a resume button belongs to. */
export const INSTALL_PAUSED = "paused";

/** Whether PPMA is still working on this job. */
export function installRunning(phase) {
  return INSTALL_WALKING.includes(phase);
}

/** Whether the job stopped and may go on: the only phase that offers to resume. */
export function installResumable(phase) {
  return phase === INSTALL_PAUSED;
}

/**
 * The job a page should watch, or null: the newest one PPMA is still working on or paused in.
 *
 * Finished, stopped and failed attempts are left out on purpose. They are records the owner can
 * come back to, but a page opened a week later must not present an old failure as the state of the
 * local model today.
 */
export function watchedInstall(jobs) {
  if (!Array.isArray(jobs)) return null;
  return jobs.find((job) => installRunning(job?.phase) || installResumable(job?.phase)) ?? null;
}

/** Bytes as a short size ("4.9 GB"), or null when the number is not a whole non-negative one. */
export function installSize(bytes) {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) return null;
  const units = [["GB", 1024 ** 3], ["MB", 1024 ** 2], ["KB", 1024]];
  for (const [unit, scale] of units) {
    if (bytes >= scale) {
      const value = bytes / scale;
      // One decimal while it matters, none once the number is large enough not to.
      return `${value >= 10 ? Math.round(value) : Math.round(value * 10) / 10} ${unit}`;
    }
  }
  return `${Math.round(bytes)} B`;
}

/**
 * How far the download got, as a whole 0-100 percent, or null when the total is unknown.
 *
 * Null is not zero: a manifest without a size leaves the card saying what it knows ("1.2 GB so
 * far") instead of drawing a bar of nothing (§8.5).
 */
export function installPercent(job) {
  const total = job?.total_bytes;
  if (typeof total !== "number" || !Number.isFinite(total) || total <= 0) return null;
  const done = Math.max(0, Number(job?.completed_bytes) || 0);
  return Math.min(100, Math.max(0, Math.round((done / total) * 100)));
}
