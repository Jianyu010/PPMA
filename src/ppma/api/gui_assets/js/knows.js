// What PPMA knows (#480 point 4): what you told PPMA, what it worked out (and what your apps
// reported), and the work it has at hand and has done. It reads the about_me memory view, the
// dispatches and the Commander's plans (#781), all owner routes of the north contract, and the
// owner's requests PPMA is still on (the feed's working "request" items, #662).
//
// Each editable statement offers Edit, That's wrong and Forget this (#1032). Each is reported as a
// user.correction naming the statement (POST /_local/corrections, posted by the inbox); the Core
// applies it (rule 18), so the panel shows the change once a fresh read has it, never before.
// An app's own record stays until its app changes it (rule 10): a correction of one challenges it
// (#1143), so the panel shows the user's statement, notes that the app itself is unchanged, and
// hides the record the correction prevails over.
//
// The four sections show as compact cards (#778): title, count, and a one-line preview of the first
// item (or the empty text). A card is a button; opening it shows that section's full list with a
// Back control. Because a card previews one line only, a section that keeps growing never pushes the
// other cards out of view.

import { feed, memory, sources } from "./client.js";
import { ago, fill, h, inZone } from "./dom.js";
import { locale, t, tx } from "./i18n.js";

const OPEN = new Set(["queued", "running", "reviewing"]);
const REREAD_MS = 1000;
const REREADS = 20; // how long the panel waits for PPMA to take a correction in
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
  const state = { loaded: false, statements: [], dispatches: [], plans: [], held: [], requests: [], error: null, open: null, focus: null };
  // Statement id -> { mode: "edit" | "forget" | "sending" | "sent", draft, error } (#1032).
  const fixing = new Map();

  // Each read keeps its own result: one failing never hides what the other found.
  const load = async () => {
    const [view, dispatches, items, plans, held] = await Promise.allSettled([
      memory.aboutMe(), memory.dispatches(), feed.list(), memory.plans(), memory.heldMissions(),
    ]);
    const errors = [];
    if (view.status === "fulfilled") state.statements = view.value.statements ?? [];
    else errors.push(t("Couldn't read what PPMA knows: {reason}", { reason: view.reason?.message ?? view.reason }));
    if (dispatches.status === "fulfilled") state.dispatches = dispatches.value ?? [];
    else errors.push(t("Couldn't read PPMA's work: {reason}", { reason: dispatches.reason?.message ?? dispatches.reason }));
    if (plans.status === "fulfilled") state.plans = plans.value ?? [];
    else errors.push(t("Couldn't read PPMA's plans: {reason}", { reason: plans.reason?.message ?? plans.reason }));
    if (held.status === "fulfilled") state.held = held.value ?? [];
    else errors.push(t("Couldn't read PPMA's held missions: {reason}", { reason: held.reason?.message ?? held.reason }));
    // The owner's requests PPMA is still on (#662): shown as work until PPMA has decided on them.
    if (items.status === "fulfilled") state.requests = (items.value ?? []).filter((i) => i.kind === "request" && i.status === "working");
    else errors.push(t("Couldn't read your requests: {reason}", { reason: items.reason?.message ?? items.reason }));
    state.error = errors.length ? errors.join(" ") : null;
    state.loaded = true;
    // A sent correction is done once the statement it named has left the view (rule 18 retires it)
    // or, for an app's record that stays (rule 10), once a new statement challenges it (#1143).
    const byId = new Map(state.statements.map((s) => [s.id, s]));
    for (const [id, fix] of fixing) {
      if (fix.mode !== "sent") continue;
      const now = byId.get(id);
      if (!now || (now.origin === "app" && now.challenged_by && now.challenged_by !== fix.before)) fixing.delete(id);
    }
    draw();
  };

  // Re-read until every sent correction has been taken in, or the wait runs out.
  let rereading = null;
  const reread = (left = REREADS) => {
    clearTimeout(rereading);
    if (![...fixing.values()].some((fix) => fix.mode === "sent")) return;
    if (left <= 0) {
      // Never "Sent…" forever: give the actions back, saying the change hasn't shown up yet.
      for (const [id, fix] of fixing)
        if (fix.mode === "sent") fixing.set(id, { mode: null, error: t("PPMA hasn't taken this in yet. Try again, or reopen this panel later.") });
      draw();
      return;
    }
    rereading = setTimeout(async () => {
      // The panel was closed or replaced: stop reading and never draw into it (review F9). Only the
      // re-reads check: the first read fills a root that may not be attached yet (review F11).
      if (root.isConnected === false) return;
      await load();
      reread(left - 1);
    }, REREAD_MS);
  };

  const send = async (s, action, words) => {
    // The server keeps the trimmed text; keep the same, so "done" compares like with like (F17).
    const text = words.trim();
    fixing.set(s.id, { mode: "sending" });
    draw();
    try {
      await memory.correct(s.id, action, text);
      fixing.set(s.id, { mode: "sent", action, text, before: s.challenged_by ?? null });
      reread();
    } catch (error) {
      fixing.set(s.id, { mode: action === "replace" ? "edit" : null, draft: text, error: t("Couldn't send your correction: {reason}", { reason: error?.message ?? error }) });
    }
    draw();
  };

  const corrections = {
    // Only a live PPMA takes corrections: the preview's samples are nobody's memory.
    allowed: (s) => s.editable && sources.memory.mode === "live",
    of: (id) => fixing.get(id) ?? null,
    edit: (s) => { fixing.set(s.id, { mode: "edit", draft: s.text }); draw(); root.querySelector?.(`[data-knows-edit="${s.id}"]`)?.focus?.(); },
    draft: (s, value) => { const fix = fixing.get(s.id); if (fix) fix.draft = value; },
    save: (s) => {
      const text = (fixing.get(s.id)?.draft ?? "").trim();
      if (!text) { fixing.set(s.id, { mode: "edit", draft: "", error: t("Say what is true instead.") }); draw(); return; }
      if (text === s.text.trim()) { fixing.delete(s.id); draw(); return; }
      send(s, "replace", text);
    },
    wrong: (s) => send(s, "wrong", t("Not true: {text}", { text: s.text })),
    askForget: (s) => { fixing.set(s.id, { mode: "forget" }); draw(); },
    forget: (s) => send(s, "forget", t("Forget: {text}", { text: s.text })),
    cancel: (s) => { fixing.delete(s.id); draw(); },
  };

  const draw = () => {
    // A redraw (the re-reads after a correction, #1109 review F7) rebuilds an open editor: keep
    // the user's place in it, caret and selection included.
    const editing = typeof document !== "undefined" ? document.activeElement : null;
    const editId = editing?.dataset?.knowsEdit ?? null;
    const caret = editId ? [editing.selectionStart, editing.selectionEnd] : null;
    if (!state.loaded) {
      fill(root, h("p", { class: "panel-intro" }, t("Reading what PPMA knows…")));
      return;
    }
    // A statement another one prevails over is not shown: the prevailing one is (#1143).
    const shown = new Set(state.statements.map((s) => s.id));
    const visible = state.statements.filter((s) => !(s.challenged_by && shown.has(s.challenged_by)));
    const overrides = new Set(
      state.statements.filter((s) => s.origin === "app" && s.challenged_by).map((s) => s.challenged_by),
    );
    const told = visible.filter((s) => s.origin === "user");
    const learned = visible.filter((s) => s.origin !== "user");
    const activePlans = state.plans
      .filter((p) => p.status === ACTIVE_PLAN)
      .map((p) => ({ ...p, kind: "plan" }));
    const finishedPlans = state.plans
      .filter((p) => p.status !== ACTIVE_PLAN)
      .map((p) => ({ ...p, kind: "plan" }));
    const atHand = [
      ...state.requests.map((r) => ({ kind: "request", title: t("You asked: {body}", { body: r.body }), summary: null, status: "request", updated_at: r.created_at })),
      ...activePlans,
      ...state.held.map((m) => ({ ...m, kind: "held" })),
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
        row: (s) => statement(s, null, corrections, overrides.has(s.id)),
      },
      {
        key: "learned",
        title: t("What PPMA has worked out"),
        hint: t("From your apps' records, and patterns PPMA noticed. The bar is how sure it is."),
        empty: t("Nothing yet. PPMA learns as your apps tell it what happens."),
        preview: learned[0]?.text ?? null,
        items: learned,
        row: (s) => statement(s, s.origin === "app" ? t("From your apps") : t("Noticed"), corrections),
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
    else if (editId) {
      const field = root.querySelector?.(`[data-knows-edit="${editId}"]`);
      field?.focus?.();
      if (caret && field?.setSelectionRange) field.setSelectionRange(...caret);
    }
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
function statement(s, tag, corrections, overridesApp = false) {
  // The bar's width goes through the CSSOM: the page's CSP refuses style attributes.
  const fillBar = h("span", { class: "confidence-fill" });
  if (fillBar.style) fillBar.style.width = `${Math.round(s.confidence * 100)}%`;
  const fix = corrections.of(s.id);
  return h(
    "li",
    { class: "knows-item" },
    fix?.mode === "edit" ? editor(s, fix, corrections) : h("p", { class: "knows-text" }, s.text),
    h(
      "p",
      { class: "knows-meta" },
      tag && h("span", { class: `knows-tag origin-${s.origin}` }, tag),
      tag && h("span", { class: "confidence", title: t("{n}% sure", { n: Math.round(s.confidence * 100) }) }, fillBar),
      ago(s.updated_at),
    ),
    overridesApp &&
      h("p", { class: "knows-sub" }, t("You corrected an app's record. PPMA goes by your word; the app itself is unchanged until PPMA changes it there.")),
    corrections.allowed(s) && fixActions(s, fix, corrections),
    fix?.error && h("p", { class: "message error" }, fix.error),
  );
}

// Edit in place: the statement's text in a field, saved as what is true instead.
function editor(s, fix, corrections) {
  const field = h("input", {
    class: "knows-edit",
    type: "text",
    value: fix.draft ?? s.text,
    "aria-label": t("What is true instead"),
    "data-knows-edit": s.id,
    oninput: (event) => corrections.draft(s, event.target.value),
    onkeydown: (event) => {
      // Enter also confirms an input method's candidate (Chinese, Japanese, Korean): never save
      // the half-composed text (#1109 review F14).
      if (event.isComposing || event.keyCode === 229) return;
      if (event.key === "Enter") corrections.save(s);
      else if (event.key === "Escape") corrections.cancel(s);
    },
  });
  if ("value" in field) field.value = fix.draft ?? s.text;
  return field;
}

// Edit, That's wrong, Forget this; while one is open or on its way, what it is doing instead.
function fixActions(s, fix, corrections) {
  const button = (label, onclick, kind = "link-btn") => h("button", { class: kind, type: "button", onclick }, label);
  if (fix?.mode === "sending")
    return h("p", { class: "knows-fix muted", "aria-live": "polite", "aria-busy": "true" }, t("Sending your correction…"));
  if (fix?.mode === "sent")
    return h(
      "p",
      { class: "knows-fix muted", "aria-live": "polite" },
      fix.action === "forget" ? t("Sent. PPMA is letting this go…") : t("Sent. PPMA is taking in your correction…"),
    );
  if (fix?.mode === "edit")
    return h("div", { class: "knows-fix" }, button(t("Save"), () => corrections.save(s), "btn btn-primary"), button(t("Cancel"), () => corrections.cancel(s)));
  if (fix?.mode === "forget")
    return h(
      "div",
      { class: "knows-fix" },
      h(
        "span",
        { class: "knows-sub" },
        s.origin === "app"
          ? t("PPMA will stop relying on this. The app itself keeps it.")
          : t("PPMA will no longer hold this."),
      ),
      button(t("Forget this"), () => corrections.forget(s), "btn danger"),
      button(t("Cancel"), () => corrections.cancel(s)),
    );
  return h(
    "div",
    { class: "knows-fix" },
    button(t("Edit"), () => corrections.edit(s)),
    button(t("That's wrong"), () => corrections.wrong(s)),
    // On an app's record, PPMA stops relying on it; the record stays in the app (#1143).
    button(t("Forget this"), () => corrections.askForget(s)),
  );
}

function work(item) {
  if (item.kind === "plan") return plan(item);
  if (item.kind === "held") return heldMission(item);
  return dispatchWork(item);
}

function heldMission(m) {
  // A mission decided with the work that holds it (#839): what is coming, and what it waits
  // for. A question is the owner's to answer; a read is PPMA's own, so the owner is not told to
  // answer it (#839 F2), in the subline or in the tag (#839 review F4).
  const first = m.waiting_on?.[0];
  const waiting = first
    ? t(first.answerable ? "Waiting for your answer to: {what}" : "Waiting for PPMA to finish: {what}", {
        what: first.what,
      })
    : null;
  return h(
    "li",
    { class: "knows-item" },
    h("p", { class: "knows-text" }, m.title || t("A mission")),
    waiting && h("p", { class: "knows-sub" }, waiting),
    h(
      "p",
      { class: "knows-meta" },
      h("span", { class: "knows-tag work-held" }, t(first?.answerable === false ? "Waiting" : "Waiting for you")),
      m.created_at ? ago(m.created_at) : null, // null would read as 1970 (#836 F3)
    ),
  );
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
