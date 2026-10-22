// The home screen's left side (#480): PPMA's listening dot with every linked app floating around it,
// each on a line to the dot. A dashed, flowing line means the link works; a red line with a cross
// means it doesn't. With no app linked, the home screen shows the centred empty state instead.
//
// Bubbles are kept across updates, keyed by app: a new app grows out of the dot, an unlinked one
// shrinks away, and the others glide to their new places around the circle.

import { apps } from "./client.js";
import { fill, h } from "./dom.js";
import { listOf, t, tn } from "./i18n.js";
import { modelCopy, onModelChange } from "./readiness.js";

const SVG = "http://www.w3.org/2000/svg";
const POLL_MS = 10_000;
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
  let svg = null;
  let field = null;
  let caption = null;
  let count = null; // null until the first app list
  let currentLinks = [];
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
    const pulse = document.createElementNS(SVG, "circle");
    pulse.setAttribute("class", "orbit-pulse");
    pulse.setAttribute("r", "3.5");
    pulse.setAttribute("cx", String(SIZE / 2));
    pulse.setAttribute("cy", String(SIZE / 2));
    pulse.style.opacity = "0";
    svg.append(line, cross, pulse);
    const logo = h("span", { class: `orbit-logo hue-${hue(link.app_id)}` }, monogram(link.name));
    const name = h("span", { class: "orbit-name" }, link.name);
    const el = h("button", { class: "orbit-app", type: "button", onclick: openApps }, logo, name);
    field.append(el);
    const seed = hue(link.app_id) + link.app_id.length;
    // Hash the full id for a stable per-app offset rather than its six-bucket hue.
    let pulseHash = 2166136261;
    for (const ch of String(link.app_id)) {
      pulseHash = Math.imul(pulseHash ^ ch.charCodeAt(0), 16777619) >>> 0;
    }
    return { el, name, line, cross, pulse, pulseOffset: pulseHash % 2400, angle: slot, target: slot, presence: 0, leaving: false, phase: seed * 1.7, speed: 0.00011 + (seed % 3) * 0.00003 };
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
        node?.pulse.remove();
        node = makeNode(link, slots[index]);
        nodes.set(link.app_id, node);
      }
      node.target = slots[index];
      node.ok = link.status === "connected";
      node.el.classList.toggle("is-bad", !node.ok);
      node.line.setAttribute("class", node.ok ? "orbit-line ok" : "orbit-line bad");
      node.cross.style.display = node.ok ? "none" : "";
      node.pulse.style.display = node.ok && !still ? "" : "none";
      node.el.title = t("{name}: {status}", { name: link.name, status: node.ok ? t("connected") : link.status_detail ?? link.status.replace("_", " ") });
      node.el.setAttribute("aria-label", t("{name}, {status}. Open Link your apps.", { name: link.name, status: node.ok ? t("connected") : t("not connected") }));
      fill(node.name, link.name);
    });
    for (const [id, node] of nodes) if (!seen.has(id)) node.leaving = true;
    const first = count === null;
    count = links.length;
    if (count > 0 || (first && nodes.size === 0)) onCount(count);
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
    node.pulse.remove();
    nodes.delete(id);
  };

  const start = () => {
    if (frame === null) frame = requestAnimationFrame(tick);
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
        onCount(0);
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
      if (node.ok && !still) {
        // Travel from the app towards PPMA; keep the marker on the trimmed, drifting line.
        // Each app has a stable offset so multiple connections do not pulse in lockstep.
        const progress = ((t + node.pulseOffset) % 2400) / 2400;
        const along = endAt + (startAt - endAt) * progress;
        node.pulse.setAttribute("cx", String(SIZE / 2 + dx * along));
        node.pulse.setAttribute("cy", String(SIZE / 2 + dy * along));
        node.pulse.style.opacity = String(p * Math.min(1, progress * 8, (1 - progress) * 8));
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

  const refresh = async () => {
    let next;
    try {
      next = await apps.list();
      if (!Array.isArray(next)) throw new TypeError("the app list is not a list");
    } catch {
      // The first read failed: say "no apps" so the home shows its empty state, not a blank.
      if (shown === null) {
        shown = "[]";
        onCount(0);
      }
      return;
    }
    const json = JSON.stringify(next.map((l) => [l.app_id, l.name, l.status, l.status_detail]));
    if (json === shown) return;
    shown = json;
    update(next);
  };

  refresh();
  const timer = setInterval(refresh, POLL_MS);
  window.addEventListener?.("ppma:apps-changed", refresh);
  return () => {
    unsubscribeModel();
    clearInterval(timer);
    window.removeEventListener?.("ppma:apps-changed", refresh);
    if (frame !== null) cancelAnimationFrame(frame);
  };
}

/** The signed shortest turn from one angle to another, in (-π, π]. */
function shortest(delta) {
  return Math.atan2(Math.sin(delta), Math.cos(delta));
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
