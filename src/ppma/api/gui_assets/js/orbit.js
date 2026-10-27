// The home screen's left side (#480): PPMA's listening dot with every linked app floating around it,
// each on a line to the dot. A dashed, flowing line means the link works; a red line with a cross
// means it doesn't. With no app linked, the home screen shows the centred empty state instead.
//
// Bubbles are kept across updates, keyed by app: a new app grows out of the dot, an unlinked one
// shrinks away, and the others glide to their new places around the circle.
//
// A dot travelling a line is one real message (#1137): out to the app when PPMA issues it a
// command, back in when an event from it is recorded. A link with nothing happening shows none.

import { apps } from "./client.js";
import { fill, h } from "./dom.js";
import { listOf, t, tn } from "./i18n.js";
import { modelCopy, onModelChange } from "./readiness.js";

const SVG = "http://www.w3.org/2000/svg";
const POLL_MS = 2_500; // fresh enough that a dot lands soon after the traffic it stands for
const REQUEST_MS = 10_000; // a poll slower than this is aborted, so the page keeps polling (F9)
const TRAVEL_MS = 1_400; // one dot's trip along its line
const SIZE = 440; // the orbit's square, in CSS pixels
const RADIUS = 150; // the apps' resting distance from the dot
const GLIDE_MS = 1100; // time constant of a bubble gliding to its new place
const FADE_MS = 700; // time constant of a bubble appearing or leaving

/** Render the orbit into ``root``; ``onCount(n)`` hears how many apps are linked. */
export function renderOrbit(root, { onCount, openApps }) {
  const still = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
  const nodes = new Map(); // app_id -> node
  let frame = null;
  let last = null;
  let shown = null;
  let seq = 0; // refreshes started; only the newest answer may draw (PR review F2)
  let inflight = false; // the refresh now running, if any (PR review F7)
  let again = false; // a refresh asked for while one ran: replayed when it finishes (F8)
  let svg = null;
  let field = null;
  let caption = null;
  let count = null; // null until the first app list
  let heard = null; // the count the home screen last heard: a repeat is never announced (#1528)
  let currentLinks = [];
  // The home screen redraws on what it hears, so it hears a count once: on the first list (even 0),
  // then only when the number of linked apps really changes (#1528 §5.1).
  const announce = (n) => {
    if (heard === n) return;
    heard = n;
    onCount(n);
  };
  const drawCaption = () => {
    if (caption) fill(caption, modelCopy() ? `${modelCopy().title} ${modelCopy().detail}` : summary(currentLinks));
  };
  const unsubscribeModel = onModelChange(drawCaption);

  const mount = () => {
    svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("class", "orbit-lines");
    svg.setAttribute("viewBox", `0 0 ${SIZE} ${SIZE}`);
    svg.setAttribute("aria-hidden", "true");
    field = h(
      "div",
      { class: "orbit", role: "group" },
      svg,
      h(
        "div",
        { class: "listening orbit-core", "aria-hidden": "true" },
        h("span", { class: "ring r3" }),
        h("span", { class: "ring r2" }),
        h("span", { class: "ring r1" }),
        h("span", { class: "dot" }),
      ),
    );
    caption = h("p", { class: "orbit-caption", role: "status" });
    fill(root, field, caption);
  };

  const makeNode = (link, slot) => {
    const line = document.createElementNS(SVG, "line");
    const cross = document.createElementNS(SVG, "path");
    cross.setAttribute("class", "orbit-cross");
    svg.append(line, cross);
    const logo = h("span", { class: `orbit-logo hue-${hue(link.app_id)}` }, monogram(link.name));
    const name = h("span", { class: "orbit-name" }, link.name);
    const el = h("button", { class: "orbit-app", type: "button", onclick: openApps }, logo, name);
    field.append(el);
    const seed = hue(link.app_id) + link.app_id.length;
    return {
      el,
      name,
      line,
      cross,
      pulses: [],
      stamps: undefined, // the traffic stamps this page has already shown (none yet)
      angle: slot,
      target: slot,
      presence: 0,
      leaving: false,
      phase: seed * 1.7,
      speed: 0.00011 + (seed % 3) * 0.00003,
    };
  };

  const update = (links) => {
    currentLinks = links;
    if (links.length > 0 && !field) mount();
    const slots = links.map((_, index) => -Math.PI / 2 + (index * 2 * Math.PI) / links.length);
    const seen = new Set();
    links.forEach((link, index) => {
      seen.add(link.app_id);
      let node = nodes.get(link.app_id);
      if (!node || node.leaving) {
        node?.el.remove();
        node?.line.remove();
        node?.cross.remove();
        for (const pulse of node?.pulses ?? []) pulse.el.remove();
        node = makeNode(link, slots[index]);
        nodes.set(link.app_id, node);
      }
      node.target = slots[index];
      node.ok = link.status === "connected";
      node.el.classList.toggle("is-bad", !node.ok);
      node.line.setAttribute("class", node.ok ? "orbit-line ok" : "orbit-line bad");
      node.cross.style.display = node.ok ? "none" : "";
      node.el.title = t("{name}: {status}", { name: link.name, status: node.ok ? t("connected") : link.status_detail ?? link.status.replace("_", " ") });
      node.el.setAttribute("aria-label", t("{name}, {status}. Open Configure app.", { name: link.name, status: node.ok ? t("connected") : t("not connected") }));
      fill(node.name, link.name);
      // Real traffic only (#1137): a new event stamp fires one dot in from the app, a new
      // command stamp one out to it, and a poll that reports nothing new leaves the line still.
      // Only a card whose stamps the ledger vouches for may fire anything (F5).
      const stamps = { event: link.last_event_at ?? null, command: link.last_command_at ?? null };
      if (link.traffic_known && !still)
        for (const direction of traffic(node.stamps, stamps)) firePulse(node, direction);
      node.stamps = knownStamps(link, node.stamps);
    });
    for (const [id, node] of nodes) if (!seen.has(id)) node.leaving = true;
    const first = count === null;
    count = links.length;
    if (count > 0 || (first && nodes.size === 0)) announce(count);
    if (field) {
      field.setAttribute(
        "aria-label",
        t("Linked apps"),
      );
      drawCaption();
    }
    if (still) settle();
    start();
  };

  // Reduced motion: every bubble jumps to where it is going.
  const settle = () => {
    for (const [id, node] of nodes) {
      node.angle = node.target;
      node.presence = node.leaving ? 0 : 1;
      if (node.leaving) drop(id, node);
    }
  };

  const drop = (id, node) => {
    node.el.remove();
    node.line.remove();
    node.cross.remove();
    for (const pulse of node.pulses) pulse.el.remove();
    nodes.delete(id);
  };

  const start = () => {
    if (frame === null) frame = requestAnimationFrame(tick);
  };

  // One dot per real message: born on the line when the traffic is seen, gone when its trip ends.
  const firePulse = (node, direction) => {
    const dot = document.createElementNS(SVG, "circle");
    dot.setAttribute("class", "orbit-pulse");
    dot.setAttribute("r", "3.5");
    svg.append(dot);
    node.pulses.push({ direction, start: performance.now(), el: dot });
  };

  const tick = (t) => {
    frame = null;
    if (!root.isConnected) return;
    const dt = last === null ? 16 : Math.min(t - last, 100);
    last = t;
    const glide = 1 - Math.exp(-dt / (GLIDE_MS / 3));
    const fade = 1 - Math.exp(-dt / (FADE_MS / 3));
    for (const [id, node] of nodes) {
      if (!still) {
        node.angle += shortest(node.target - node.angle) * glide;
        node.presence += ((node.leaving ? 0 : 1) - node.presence) * fade;
      }
      if (node.leaving && node.presence < 0.02) drop(id, node);
    }
    place(still ? 0 : t);
    if (nodes.size === 0) {
      // The last app left: only now does the home screen go back to the centred empty state.
      if (count === 0) {
        field = null;
        fill(root);
        announce(0);
      }
      return;
    }
    if (!still) frame = requestAnimationFrame(tick);
  };

  // Slow drift: each app sways around its place and breathes in and out a little. A bubble that
  // is arriving or leaving sits closer to the dot and smaller, so it grows out of it or sinks in.
  const place = (t) => {
    for (const node of nodes.values()) {
      const p = ease(node.presence);
      const angle = node.angle + 0.22 * Math.sin(t * node.speed + node.phase);
      const r = (RADIUS + 14 * Math.sin(t * node.speed * 1.9 + node.phase * 2)) * (0.35 + 0.65 * p);
      const x = SIZE / 2 + r * Math.cos(angle);
      const y = SIZE / 2 + r * Math.sin(angle);
      node.el.style.left = `${(x / SIZE) * 100}%`;
      node.el.style.top = `${(y / SIZE) * 100}%`;
      node.el.style.opacity = String(p);
      node.el.style.transform = `translate(-50%, -50%) scale(${0.4 + 0.6 * p})`;
      // The line stops short of the logo and of the dot's rings.
      const dx = x - SIZE / 2;
      const dy = y - SIZE / 2;
      const len = Math.max(Math.hypot(dx, dy), 1);
      const startAt = Math.min(34 / len, 1);
      const endAt = Math.max((len - 40) / len, startAt);
      node.line.setAttribute("x1", String(SIZE / 2 + dx * startAt));
      node.line.setAttribute("y1", String(SIZE / 2 + dy * startAt));
      node.line.setAttribute("x2", String(SIZE / 2 + dx * endAt));
      node.line.setAttribute("y2", String(SIZE / 2 + dy * endAt));
      node.line.style.opacity = String(p);
      node.cross.style.opacity = String(p);
      if (node.pulses.length > 0) {
        // Each dot makes one trip along the trimmed, drifting line: "out" leaves PPMA for the
        // app (a command PPMA issued), "in" arrives from it (an event PPMA recorded). A dot
        // whose trip is over is removed, so a quiet link shows none.
        node.pulses = node.pulses.filter((pulse) => {
          const progress = (t - pulse.start) / TRAVEL_MS;
          if (progress < 0 || progress >= 1) {
            pulse.el.remove();
            return false;
          }
          const along = travel(startAt, endAt, progress, pulse.direction);
          pulse.el.setAttribute("cx", String(SIZE / 2 + dx * along));
          pulse.el.setAttribute("cy", String(SIZE / 2 + dy * along));
          pulse.el.style.opacity = String(p * Math.min(1, progress * 8, (1 - progress) * 8));
          return true;
        });
      }
      if (!node.ok) {
        // Center the failure marker on the trimmed line segment. Its center point
        // stays on the connector while its strokes stop short of the app bubble.
        const mx = SIZE / 2 + dx * ((startAt + endAt) / 2);
        const my = SIZE / 2 + dy * ((startAt + endAt) / 2);
        const s = 6;
        const ux = dx / len;
        const uy = dy / len;
        const px = -uy;
        const py = ux;
        const markerAt = (along, across) => `${mx + ux * along + px * across} ${my + uy * along + py * across}`;
        node.cross.setAttribute(
          "d",
          `M${markerAt(-s, -s)}L${markerAt(s, s)}M${markerAt(s, -s)}L${markerAt(-s, s)}`,
        );
      }
    }
  };

  const refresh = async (urgent) => {
    // A poll must not stack on one still running: with answers discarded whenever a newer
    // refresh started, a request slower than the poll interval would always answer stale and
    // the orbit would never draw. A timer tick that lands mid-flight is dropped — the running
    // poll's answer is drawn and the next tick reads again, so a slow /_local/apps keeps the
    // poll's cadence — while a ppma:apps-changed (a link or unlink the running poll may never
    // see) is urgent: it is remembered and replayed when the running one finishes (F7, F8, F11).
    if (inflight) { if (urgent) again = true; return; }
    inflight = true;
    const mine = ++seq;
    try {
      let next;
      try {
        next = await apps.list(abortAfter(REQUEST_MS));
        if (!Array.isArray(next)) throw new TypeError("the app list is not a list");
      } catch {
        // The first read failed: say "no apps" so the home shows its empty state, not a blank —
        // but a stale failure must not, while a newer refresh is still in flight (F4).
        if (mine !== seq) return;
        if (shown === null) {
          shown = "[]";
          announce(0);
        }
        return;
      }
      // An older poll answered after a newer one: its list is stale, so it draws nothing. Regressed
      // stamps would fire dots for messages already shown, then duplicates when the next poll
      // re-advances them (#1137 review F2).
      if (mine !== seq) return;
      // The traffic stamps belong in the key: a poll that cannot see them cannot fire dots. The
      // known flag travels too, so a recovered read re-seeds a baseline a degraded poll missed.
      const json = JSON.stringify(
        next.map((l) => [l.app_id, l.name, l.status, l.status_detail, l.last_event_at ?? null, l.last_command_at ?? null, l.traffic_known ?? false]),
      );
      if (json === shown) return;
      shown = json;
      update(next);
    } finally {
      inflight = false;
      if (again) { again = false; refresh(true); }
    }
  };

  refresh();
  const timer = setInterval(refresh, POLL_MS);
  const changed = () => refresh(true); // a link or unlink redraws at once, mid-poll or not
  window.addEventListener?.("ppma:apps-changed", changed);
  return () => {
    unsubscribeModel();
    clearInterval(timer);
    window.removeEventListener?.("ppma:apps-changed", changed);
    if (frame !== null) cancelAnimationFrame(frame);
  };
}

/** The signed shortest turn from one angle to another, in (-π, π]. */
function shortest(delta) {
  return Math.atan2(Math.sin(delta), Math.cos(delta));
}

/**
 * Which dots a poll fires, given the stamps it saw last and the stamps it sees now: one per
 * direction whose stamp moved to a newer one ("in" for a recorded event, "out" for an issued
 * command). The first sight of an app fires none — history, whenever it happened, is not
 * traffic now — and neither does a poll whose stamps are gone, so a degraded read of the
 * cards never animates a quiet link (PR review F1).
 */
export function traffic(before, after) {
  if (before === undefined) return [];
  const directions = [];
  if (after.event !== null && after.event !== before.event) directions.push("in");
  if (after.command !== null && after.command !== before.command) directions.push("out");
  return directions;
}

/**
 * The stamps to keep as the baseline after a poll. A card the ledger's projection never
 * touched — a degraded read serves the bridge's metadata-only card — says nothing about
 * traffic, so the last known stamps stand and the recovered read stays quiet (F1). A known
 * card's stamps are the truth even when null: null then means "no traffic yet", which seeds
 * the baseline so a quiet app's first message still fires its dot (F3).
 */
export function knownStamps(link, before) {
  return link.traffic_known
    ? { event: link.last_event_at ?? null, command: link.last_command_at ?? null }
    : before;
}

/**
 * A dot's place on the trimmed line: ``progress`` 0→1 runs from PPMA to the app ("out", a
 * command PPMA issued) or from the app back to PPMA ("in", an event PPMA recorded).
 */
export function travel(startAt, endAt, progress, direction) {
  return direction === "out"
    ? startAt + (endAt - startAt) * progress
    : endAt + (startAt - endAt) * progress;
}

/**
 * The signal that ends a request after ``ms``: ``AbortSignal.timeout`` where it exists, and a
 * plain controller aborted on a timer where it does not, so the bound never silently
 * disappears. Its rejection is a TimeoutError or an AbortError — either is cancellation, and
 * ``call`` rethrows both rather than call PPMA unreachable, so a slow poll keeps the last
 * cards instead of flipping the page to its preview (PR review F10).
 */
export function abortAfter(ms) {
  if (AbortSignal.timeout) return AbortSignal.timeout(ms);
  const controller = new AbortController();
  setTimeout(() => controller.abort(), ms);
  return controller.signal;
}

function ease(p) {
  return p * p * (3 - 2 * p);
}

function summary(links) {
  if (links.length === 0) return t("No apps linked."); // the last one is fading out
  const bad = links.filter((l) => l.status !== "connected");
  const ok = links.length - bad.length;
  const linked = tn(links.length, "{n} app linked", "{n} apps linked");
  if (bad.length === 0) return t("{linked}. PPMA is listening to all of them.", { linked });
  const names = listOf(bad.map((l) => l.name));
  if (bad.length === 1 && ok) return t("{linked}. {apps} isn't reaching PPMA.", { linked, apps: names });
  if (bad.length === 1) return t("{linked}. {apps} isn't reaching PPMA yet.", { linked, apps: names });
  if (ok) return t("{linked}. {apps} aren't reaching PPMA.", { linked, apps: names });
  return t("{linked}. {apps} aren't reaching PPMA yet.", { linked, apps: names });
}

function monogram(name) {
  const words = String(name).replace(/\(.*\)/, "").trim().split(/\s+/);
  return (words.length > 1 ? words[0][0] + words[1][0] : words[0].slice(0, 2)).toUpperCase();
}

/** A stable colour slot (0–5) per app, so an app keeps its colour across redraws. */
function hue(id) {
  let sum = 0;
  for (const ch of String(id)) sum = (sum * 31 + ch.charCodeAt(0)) >>> 0;
  return sum % 6;
}
