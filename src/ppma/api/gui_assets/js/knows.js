// What PPMA knows (#480 point 4): what you told PPMA, what it worked out (and what your apps
// reported), and the work it has at hand and has done. Read-only: the about_me memory view, the
// dispatches and the Commander's plans (#781), all owner routes of the north contract, and the
// owner's requests PPMA is still on (the feed's working "request" items, #662).
//
// The four sections show as compact cards (#778): title, count, and a one-line preview of the first
// item (or the empty text). A card is a button; opening it shows that section's full list with a
// Back control. Because a card previews one line only, a section that keeps growing never pushes the
// other cards out of view.

import { feed, memory, sources } from "./client.js";
import { ago, fill, h, inZone } from "./dom.js";
import { locale, t, tx } from "./i18n.js";

const OPEN = new Set(["queued", "running", "reviewing"]);
const ACTIVE_PLAN = "active";
const STATUS_TEXT = {
  queued: t("Waiting to start"),
  running: t("Working on it"),
  reviewing: t("Checking the result"),
  completed: t("Done"),
  failed: t("Didn't work out"),
  cancelled: t("Stopped"),
  request: t("Taking it in"),
};

export function renderKnows(root) {
  const state = { loaded: false, statements: [], dispatches: [], plans: [], requests: [], error: null, open: null, focus: null };

  // Each read keeps its own result: one failing never hides what the other found.
  const load = async () => {
    const [view, dispatches, items, plans] = await Promise.allSettled([
      memory.aboutMe(), memory.dispatches(), feed.list(), memory.plans(),
    ]);
    const errors = [];
    if (view.status === "fulfilled") state.statements = view.value.statements ?? [];
    else errors.push(t("Couldn't read what PPMA knows: {reason}", { reason: view.reason?.message ?? view.reason }));
    if (dispatches.status === "fulfilled") state.dispatches = dispatches.value ?? [];
    else errors.push(t("Couldn't read PPMA's work: {reason}", { reason: dispatches.reason?.message ?? dispatches.reason }));
    if (plans.status === "fulfilled") state.plans = plans.value ?? [];
    else errors.push(t("Couldn't read PPMA's plans: {reason}", { reason: plans.reason?.message ?? plans.reason }));
    // The owner's requests PPMA is still on (#662): shown as work until PPMA has decided on them.
    if (items.status === "fulfilled") state.requests = (items.value ?? []).filter((i) => i.kind === "request" && i.status === "working");
    else errors.push(t("Couldn't read your requests: {reason}", { reason: items.reason?.message ?? items.reason }));
    state.error = errors.length ? errors.join(" ") : null;
    state.loaded = true;
    draw();
  };

  const draw = () => {
    if (!state.loaded) {
      fill(root, h("p", { class: "panel-intro" }, t("Reading what PPMA knows…")));
      return;
    }
    const told = state.statements.filter((s) => s.origin === "user");
    const learned = state.statements.filter((s) => s.origin !== "user");
    const activePlans = state.plans
      .filter((p) => p.status === ACTIVE_PLAN)
      .map((p) => ({ ...p, kind: "plan" }));
    const finishedPlans = state.plans
      .filter((p) => p.status !== ACTIVE_PLAN)
      .map((p) => ({ ...p, kind: "plan" }));
    const atHand = [
      ...state.requests.map((r) => ({ kind: "request", title: t("You asked: {body}", { body: r.body }), summary: null, status: "request", updated_at: r.created_at })),
      ...activePlans,
      ...state.dispatches.filter((d) => OPEN.has(d.status)).map((d) => ({ ...d, kind: "dispatch" })),
    ];
    const done = [
      ...finishedPlans,
      ...state.dispatches.filter((d) => !OPEN.has(d.status)).map((d) => ({ ...d, kind: "dispatch" })),
    ].sort((a, b) => String(b.updated_at ?? "").localeCompare(String(a.updated_at ?? "")));
    const sections = [
      {
        key: "told",
        title: t("What you told PPMA"),
        hint: null,
        empty: t("Nothing yet. When you correct PPMA or tell it something, it shows up here and PPMA never overrides it."),
        preview: told[0]?.text ?? null,
        items: told,
        row: (s) => statement(s, null),
      },
      {
        key: "learned",
        title: t("What PPMA has worked out"),
        hint: t("From your apps' records, and patterns PPMA noticed. The bar is how sure it is."),
        empty: t("Nothing yet. PPMA learns as your apps tell it what happens."),
        preview: learned[0]?.text ?? null,
        items: learned,
        row: (s) => statement(s, s.origin === "app" ? t("From your apps") : t("Noticed")),
      },
      { key: "hand", title: t("Work at hand"), hint: null, empty: t("Nothing in progress."), preview: atHand[0]?.title ?? null, items: atHand, row: work },
      { key: "done", title: t("Work done"), hint: null, empty: t("Nothing finished yet."), preview: done[0]?.title ?? null, items: done, row: work },
    ];
    const open = sections.find((s) => s.key === state.open);
    fill(
      root,
      h("p", { class: "panel-intro" }, t("Everything PPMA holds about you, and what it is doing with it. It only keeps what your apps and you told it.")),
      sources.memory.mode === "preview" &&
        h("div", { class: "note" }, ...tx("{label}PPMA isn't connected ({reason}), so this is sample content.", { label: h("strong", {}, t("Preview. ")), reason: sources.memory.reason })),
      sources.memory.mode === "live" &&
        sources.work.mode === "preview" &&
        h("div", { class: "note" }, ...tx("{label}This PPMA doesn't list its work yet ({reason}).", { label: h("strong", {}, t("Work isn't shown. ")), reason: sources.work.reason })),
      state.error && h("p", { class: "message error" }, state.error),
      open
        ? openList(open, () => { state.focus = state.open; state.open = null; draw(); })
        : cardGrid(sections, (key) => { state.open = key; state.focus = "back"; draw(); }),
    );
    // Redrawing removes the button that had focus: put it where the user is now, so a keyboard
    // user lands on Back after opening a card and on that card after Back (#824 review F2).
    const target = state.focus === "back" ? ".knows-back" : state.focus && `[data-knows-card="${state.focus}"]`;
    state.focus = null;
    if (target) root.querySelector?.(target)?.focus?.();
  };

  draw();
  load();
}

// The four sections at a glance: a button each, so opening works with a mouse or a keyboard.
function cardGrid(sections, open) {
  return h(
    "div",
    { class: "knows-cards" },
    sections.map((section) =>
      h(
        "button",
        { class: "knows-card", type: "button", "data-knows-card": section.key, onclick: () => open(section.key) },
        h(
          "span",
          { class: "knows-card-head" },
          h("span", { class: "knows-card-title" }, section.title),
          h("span", { class: "knows-card-count" }, String(section.items.length)),
        ),
        h("span", { class: "knows-card-preview" }, section.items.length ? section.preview : section.empty),
      ),
    ),
  );
}

// One section's full list, with a Back control to the cards. Only the open section's rows are
// built: a long history costs nothing while the cards are shown (#824 review F1).
function openList(section, back) {
  return h(
    "section",
    { class: "slot knows" },
    h("button", { class: "link-btn knows-back", type: "button", onclick: back }, t("Back")),
    h(
      "div",
      { class: "knows-open-head" },
      h("h3", { class: "slot-title" }, section.title),
      h("span", { class: "knows-card-count" }, String(section.items.length)),
    ),
    section.items.length
      ? [section.hint && h("p", { class: "slot-sub" }, section.hint), h("ul", { class: "knows-list" }, section.items.map(section.row))]
      : h("p", { class: "slot-sub" }, section.empty),
  );
}

// The card preview is the first item; for a statement that is its text, for work its title.
function statement(s, tag) {
  // The bar's width goes through the CSSOM: the page's CSP refuses style attributes.
  const fillBar = h("span", { class: "confidence-fill" });
  if (fillBar.style) fillBar.style.width = `${Math.round(s.confidence * 100)}%`;
  return h(
    "li",
    { class: "knows-item" },
    h("p", { class: "knows-text" }, s.text),
    h(
      "p",
      { class: "knows-meta" },
      tag && h("span", { class: `knows-tag origin-${s.origin}` }, tag),
      tag && h("span", { class: "confidence", title: t("{n}% sure", { n: Math.round(s.confidence * 100) }) }, fillBar),
      ago(s.updated_at),
    ),
  );
}

function work(item) {
  return item.kind === "plan" ? plan(item) : dispatchWork(item);
}

function dispatchWork(d) {
  return h(
    "li",
    { class: "knows-item" },
    h("p", { class: "knows-text" }, d.title),
    d.summary && h("p", { class: "knows-sub" }, d.summary),
    h("p", { class: "knows-meta" }, h("span", { class: `knows-tag work-${d.status}` }, STATUS_TEXT[d.status] ?? d.status), ago(d.updated_at)),
  );
}

const PLAN_STATUS = { active: t("Planned"), stopped: t("Stopped"), ended: t("Done") };

function plan(p) {
  const next = p.next_step;
  // A plan with no about entries is titled by its next step: never say that step twice (#836 F1).
  const step = next?.what && next.what !== p.title ? next.what : null;
  const what = [step, next?.at && t("Due {when}", { when: when(next.at) })].filter(Boolean).join(" · ");
  return h(
    "li",
    { class: "knows-item" },
    h("p", { class: "knows-text" }, p.title || t("A plan")),
    what && h("p", { class: "knows-sub" }, what),
    h(
      "p",
      { class: "knows-meta" },
      h("span", { class: `knows-tag work-${p.status}` }, PLAN_STATUS[p.status] ?? t("Plan")),
      p.updated_at ? ago(p.updated_at) : null, // null would read as 1970 (#836 F3)
    ),
  );
}

/** A future time in the user's timezone (the zone page times are shown in, #668). */
function when(iso) {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "";
  return at.toLocaleString(locale(), inZone({ weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }));
}
