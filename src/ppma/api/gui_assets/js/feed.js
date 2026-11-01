// The home screen: PPMA's feed (#286). Questions that need you on top, everything else below.
//
// The Feed is mounted once and patched in place (#1528). A background read — app traffic, a
// connection status, an SSE heartbeat or a reconnect — leaves every card exactly as it was: the
// same <article>, the same textarea, the same open Details, the same focus. Only what really
// changed is written, and only a genuinely new message plays the entry animation. `redraw()` is
// kept for its callers but is idempotent: with nothing new it touches nothing.

import { downloadArtifact, feed, interruptions, onSourceChange, sources } from "./client.js";
import { ago, fill, h, icon, inZone } from "./dom.js";
import { cardProjection, sig, slot, syncChildren, syncSlots } from "./feed-cards.js";
import { locale, t, tn, tx } from "./i18n.js";
import { busyLabel, spinner } from "./pending.js";
import { modelCopy, onModelChange } from "./readiness.js";

const KIND_ICON = { notification: "bell", question: "ask", confirmation: "ask", brief: "brief", request: "check", answer: "brief" };
// What the owner answers to an app's own confirmation (#1650), by the choice's own label: a
// question may offer only some of them (Obsidian's "cannot show you" offers no Allow, #1660 F2).
const CONFIRM_ACTIONS = { Allow: "allow", "Don't allow": "dont_allow" };
/** Waits for the owner: an open question PPMA asked, an app asking before it acts (#1650), or a
 *  publication the target withheld until the owner activates it (#2211, #2223). */
const waiting = (i) =>
  ((i.kind === "question" || i.kind === "confirmation") && i.status === "pending") ||
  (i.promotion === "pending" && i.status === "pending");
const BODY_PREVIEW_LIMIT = 240;
// The request box waits this long for PPMA to take a request in (a local write, normally a few
// milliseconds) before it says it could not confirm the send (#739).
const SEND_WAIT_MS = 15000;
// A sent request shows at once; it stays shown this long while the feed has not listed it yet.
const POSTED_KEPT_MS = 60000;
// A new card plays `rise` once (#1528). The class goes when the animation ends, and at the latest
// after this long, so a card never keeps a running animation.
const NEW_CARD_MS = 700;
// "12 min ago" keeps up by itself: only that one text node is rewritten, never the card.
const AGO_TICK_MS = 60000;

// The pill on a warning or critical card; an unknown severity shows as it came.
const SEVERITY_TEXT = { warning: t("warning"), critical: t("critical") };

// The entry animation's own bound: a card's `is-new` goes when the animation ends, and at the
// latest this much later. It is deliberately not one of the owner's waits below, and it must not
// hold a headless page open.
const later = (fn, milliseconds) => {
  const id = globalThis.setTimeout(fn, milliseconds);
  id?.unref?.();
  return id;
};
const cancelLater = (id) => globalThis.clearTimeout(id);

const KEEP_SHOWING = () => t("Could not refresh. Showing the last messages.");
const UNREADABLE = () => t("The feed sent something unreadable. Showing the last messages.");

export function renderFeed(root, { openApps, linked = () => 0, notice = null, onFirstList = () => {} }) {
  // linked() is null until the app list first answers: the feed then shows no empty state yet,
  // so a returning user never sees "Configure app" flash before their apps are known.
  let items = [];
  let linkedNow = linked();
  const openWhy = new Set();
  const openDetails = new Set();
  const reasons = new Map(); // id -> Promise<Explanation>, so redraws don't refetch
  const drafts = new Map(); // id -> free-text answer being typed, so redraws don't lose it
  const submitting = new Map(); // id -> { answer, state }, held until the outcome reaches the feed
  const confirmed = new Map(); // bounded terminal states; older snapshots cannot reopen them
  const reinserted = new Set(); // cards absent on wire, briefly retained during submission
  const answerTimers = new Map(); // id -> bounded wait for the asynchronous command outcome
  const errors = new Map(); // id -> why the last answer/dismiss failed
  const activationNoted = new Set(); // ids whose error is the activation's own, not another action's
  const detached = new Map(); // id -> title for a timed-out card omitted from the server Feed
  const shownDismissed = new Set(); // delivered notices/briefs taken off the Feed before a read confirms it (#647)
  const posted = new Map(); // request id -> its card, shown before the feed lists it (#739)
  const cards = new Map(); // item id -> its one stable card view, patched in place
  let wanted = null; // the item a desktop notification's click asked to see (#629)
  const asking = { draft: "", sending: false, note: null, failed: false }; // the request box (#653)
  let proposedBudget = null;
  let readError = null; // a read failed: the last content stays, this one line says so
  let booted = false; // the first list is history, not news: it never plays the entry animation
  let loaded = false; // a list has arrived: before that the page is loading, not empty (#1528 §8)
  let disposed = false;
  let frames = 0; // snapshots the subscription pushed; a read older than one of these is stale
  let refreshes = 0; // reads started; only the newest answer may draw
  let announced = false; // onFirstList runs once, whether the first read worked or not
  let shell = null;
  let headSig = null;
  let requestSig = null;
  let statusSig = null;
  let noticeSig = null;
  let emptySig = null;

  const listed = () => {
    if (announced) return;
    announced = true;
    onFirstList();
  };

  // ------------------------------------------------------------------ the shell (mounted once)
  const greetingNow = () => {
    const today = new Date();
    const hour = Number(new Intl.DateTimeFormat("en-US", inZone({ hour: "numeric", hourCycle: "h23" })).format(today));
    return hour < 5 ? t("Good night.") : hour < 12 ? t("Good morning.") : hour < 18 ? t("Good afternoon.") : t("Good evening.");
  };

  const sectionShell = (title) => {
    const titleNode = h("h2", { class: "section-title" }, title);
    const list = h("div", { class: "feed-cards" });
    return { node: h("section", { class: "feed-section" }, titleNode, list), title: titleNode, text: title, list };
  };

  // The owner asks PPMA (#653): the text goes in as a user.request from the PPMA app. The feed
  // shows the request at once as a "request" card (#695), working until PPMA has decided on it.
  // An "answer" card from what PPMA holds follows within one model call (ADR-0040, #662); what
  // PPMA does about the request comes back as cards of their own.
  const requestShell = () => {
    const input = h("input", {
      class: "input",
      type: "text",
      placeholder: t("Ask PPMA to do something…"),
      "aria-label": t("Ask PPMA"),
      dataset: { draft: "__request" },
    });
    input.addEventListener("input", (event) => {
      asking.draft = event.target.value;
    });
    const button = h("button", { class: "btn btn-primary", type: "submit" }, t("Ask"));
    const proposal = h("div", { class: "request-proposal" });
    const note = h("div", { class: "request-note" });
    const form = h(
      "form",
      {
        class: "request-box",
        onsubmit: (event) => {
          event.preventDefault();
          const text = asking.draft.trim();
          if (text && !asking.sending) sendRequest(text);
        },
      },
      h("div", { class: "request-row" }, input, button),
      proposal,
      note,
    );
    return { form, input, button, proposal, note };
  };

  const mountShell = () => {
    const eyebrow = h("p", { class: "eyebrow" });
    const greeting = greetingNow();
    const greetingNode = h("h1", { class: "greeting" }, greeting);
    const lede = h("p", { class: "lede" });
    const head = h("header", { class: "feed-head" }, eyebrow, greetingNode, lede);
    const status = h("div", { class: "feed-status", role: "status", hidden: true });
    const request = requestShell();
    const notices = h("div", { class: "feed-notices" });
    const empty = h("div", { class: "feed-empty" });
    const needs = sectionShell(t("Needs you"));
    const earlier = sectionShell(t("Earlier"));
    const body = h("div", { class: "feed-body" }, notices, empty, needs.node, earlier.node);
    shell = { head, eyebrow, greetingNode, lede, status, request, notices, empty, needs, earlier, body };
    // One append per child: the shell is placed here once and never filled as a whole again.
    for (const node of [head, status, request.form, notice, body]) if (node) root.append(node);
    return shell;
  };

  // ------------------------------------------------------------------ header and request box
  const renderHead = () => {
    const today = new Date();
    const eyebrow = today.toLocaleDateString(locale(), inZone({ weekday: "long", month: "long", day: "numeric" }));
    const greeting = greetingNow();
    const pending = items.filter(waiting).length;
    const lede = !loaded
      ? "" // still loading: an empty page is not yet news
      : items.length === 0
        ? t("Nothing new yet.")
        : pending > 0
          ? tn(pending, "One thing needs you.", "{n} things need you.")
          : t("You're all caught up.");
    const projection = sig([eyebrow, greeting, lede]);
    if (projection === headSig) return;
    headSig = projection;
    fill(shell.eyebrow, eyebrow);
    fill(shell.greetingNode, greeting);
    fill(shell.lede, lede);
  };

  const proposalNote = () =>
    h(
      "div",
      { class: "note", role: "status" },
      h("p", {}, t("Pin quiet hours from {start} to {end}?", proposedBudget.pinned_quiet_hours)),
      h(
        "button",
        { type: "button", class: "btn btn-primary", disabled: asking.sending, onclick: async () => {
          asking.sending = true;
          render();
          try {
            // Preserve a cap pin changed in another window since the proposal was shown.
            const current = await interruptions.get();
            await interruptions.set({ ...proposedBudget, pinned_cap: current.pinned_cap ?? null });
            proposedBudget = null;
            asking.note = t("Interruption settings saved.");
            asking.failed = false;
          } catch (error) {
            asking.note = String(error?.message ?? error);
            asking.failed = true;
          }
          asking.sending = false;
          render();
        } },
        t("Confirm quiet hours"),
      ),
      h("button", { type: "button", class: "btn", disabled: asking.sending, onclick: () => { proposedBudget = null; render(); } }, t("Cancel")),
    );

  // Only the request box's own state is written: the input keeps its node, its caret, its selection.
  const renderRequest = () => {
    const box = shell.request;
    const projection = sig([
      asking.sending,
      asking.note,
      asking.failed,
      proposedBudget ? [proposedBudget.pinned_quiet_hours ?? null, proposedBudget.pinned_cap ?? null] : null,
    ]);
    if (projection !== requestSig) {
      requestSig = projection;
      box.input.disabled = asking.sending;
      box.button.disabled = asking.sending;
      box.button.setAttribute("aria-busy", asking.sending ? "true" : "false");
      fill(box.button, busyLabel(asking.sending, t("Ask"), t("Sending…")));
      fill(box.proposal, proposedBudget ? proposalNote() : null);
      fill(box.note, asking.note ? h("p", { class: asking.failed ? "message error" : "fineprint" }, asking.note) : null);
    }
    // The draft is the truth: a redraw (a failed send, a proposal) never loses typed text.
    if (box.input.value !== asking.draft) box.input.value = asking.draft;
  };

  // A failed read keeps the last real messages and says so in one short line (#1528 §8.2).
  const renderStatus = () => {
    const projection = sig([readError]);
    if (projection === statusSig) return;
    statusSig = projection;
    shell.status.hidden = !readError;
    fill(shell.status, readError ? h("p", { class: "fineprint" }, readError) : null);
  };

  // ------------------------------------------------------------------ the body: notices, cards
  const emptyState = () =>
    linkedNow === null || !loaded
      ? h("div", { class: "empty quiet", "aria-busy": "true" })
      : linkedNow > 0
        ? h(
            "div",
            { class: "empty quiet" },
            h("p", { class: "empty-title", role: "status" }, modelCopy()?.title ?? t("PPMA is listening.")),
            h("p", { class: "empty-text" }, modelCopy()?.detail ?? t("When it notices something in your apps, suggests a change or needs an answer, it shows up here.")),
            sources.feed.mode === "preview" && h("p", { class: "fineprint" }, ...tx("Feed not connected yet: {reason}.", { reason: sources.feed.reason })),
          )
        : h(
            "div",
            { class: "empty" },
            h(
              "div",
              { class: "listening", "aria-hidden": "true" },
              h("span", { class: "ring r3" }),
              h("span", { class: "ring r2" }),
              h("span", { class: "ring r1" }),
              h("span", { class: "dot" }),
            ),
            h("p", { class: "empty-title", role: "status" }, modelCopy()?.title ?? t("PPMA is listening.")),
            h("p", { class: "empty-text" }, modelCopy()?.detail ?? t("Link an app and what PPMA notices, suggests and asks will show up here.")),
            h("button", { class: "btn btn-primary", type: "button", "aria-label": t("Configure app to link your first one"), onclick: openApps }, icon("link", 16), t("Configure app")),
            sources.feed.mode === "preview" &&
              h("p", { class: "fineprint" }, ...tx("Feed not connected yet: {reason}.", { reason: sources.feed.reason })),
          );

  const renderEmpty = (show) => {
    if (!show) {
      if (!shell.empty.hidden) {
        shell.empty.hidden = true;
        fill(shell.empty);
      }
      emptySig = null;
      return;
    }
    shell.empty.hidden = false;
    const projection = sig([loaded, linkedNow, modelCopy()?.title ?? null, modelCopy()?.detail ?? null, sources.feed.mode, sources.feed.reason]);
    if (projection === emptySig) return;
    emptySig = projection;
    fill(shell.empty, emptyState());
  };

  // A timed-out, re-inserted card must not become actionable again, but its error must remain
  // visible even when the server has stopped listing the question (F11).
  const renderNotices = (list) => {
    const projection = sig(list.map(([id, title]) => [id, title, errors.get(id) ?? null]));
    if (projection === noticeSig) return;
    noticeSig = projection;
    fill(shell.notices, list.map(([id, title]) => h("p", { class: "message error", role: "alert" }, `${title}: ${errors.get(id)}`)));
  };

  const renderSection = (section, title, list) => {
    section.node.hidden = list.length === 0;
    if (section.text !== title) {
      section.text = title;
      fill(section.title, title);
    }
    syncChildren(section.list, list.map(cardFor));
  };

  const renderBody = () => {
    const visible = items
      .filter((item) => item.status !== "dismissed" && !shownDismissed.has(item.id))
      .reverse();
    // The alerts sit in the shell body, above the cards and the empty state (F11).
    const notices = [...detached].filter(([id]) => errors.has(id) && !items.some((item) => item.id === id));
    const needs = visible.filter(waiting);
    const rest = visible.filter((item) => !needs.includes(item));
    renderNotices(notices);
    renderEmpty(visible.length === 0);
    renderSection(shell.needs, t("Needs you"), needs);
    renderSection(shell.earlier, needs.length > 0 ? t("Earlier") : t("Latest"), rest);
    const live = new Set(visible.map((item) => item.id));
    for (const [id, view] of [...cards]) {
      if (live.has(id)) continue;
      releaseCard(view);
      cards.delete(id);
    }
  };

  // ------------------------------------------------------------------ one card, patched by ID
  const cardClass = (item, view) =>
    `card kind-${item.kind} sev-${item.severity}${item.status === "answered" || item.status === "expired" ? " is-done" : ""}` +
    (view.isNew ? " is-new" : "") +
    (view.focused ? " is-focused" : "");

  const createCard = (item) => {
    const view = {
      node: h("article", { class: cardClass(item, { isNew: false, focused: false }), dataset: { item: item.id } }),
      item,
      slots: new Map(),
      projection: null,
      ago: null,
      agoText: null,
      reply: null,
      why: null,
      isNew: false,
      focused: false,
      timer: null,
    };
    cards.set(item.id, view);
    return view;
  };

  const releaseCard = (view) => {
    if (view.timer !== null) cancelLater(view.timer);
    view.timer = null;
    view.why = null;
    view.reply = null;
  };

  // A genuinely new message enters once; history, a reconnect's same list and an ID moving
  // between sections never do (#1528 §5).
  const markNew = (view) => {
    view.isNew = true;
    view.node.className = cardClass(view.item, view);
    const done = () => {
      if (view.timer !== null) {
        cancelLater(view.timer);
        view.timer = null;
      }
      if (!view.isNew) return;
      view.isNew = false;
      view.node.className = cardClass(view.item, view);
    };
    view.node.addEventListener("animationend", done, { once: true });
    view.timer = later(done, NEW_CARD_MS);
  };

  // Only the "12 min ago" text node is rewritten, so a minute passing never redraws a card.
  const updateAgo = (view, item) => {
    if (!view.ago) return;
    const text = ago(item.created_at);
    if (view.agoText === text) return;
    view.agoText = text;
    fill(view.ago, text);
  };

  const sizeReply = (field) => {
    field.style.height = "auto";
    field.style.height = `${Math.min(field.scrollHeight, 180)}px`;
  };

  /** Whether an answer card from PPMA already follows this request (#695). */
  const answerFor = (id) => items.some((other) => other.kind === "answer" && other.request_id === id);

  const pendingReply = (current) =>
    h(
      "p",
      { class: "card-answer muted", "aria-live": "polite",
        "aria-busy": ["sending", "dismissing"].includes(current.state) ? "true" : "false" },
      spinner(),
      " ",
      current.state === "dismissing"
        ? t("Dismissing this question…")
        : current.state === "dismissed"
          ? t("Dismissed. Waiting for PPMA to close it…")
          : current.state === "sending"
            ? tx("Sending your reply… {answer}", { answer: current.answer?.answer ?? "" })
            : tx("Received. PPMA is acting on your reply: {answer}", { answer: current.answer?.answer ?? "" }),
    );

  const questionActions = (view, item) => {
    const textarea = item.allow_free_text
      ? h("textarea", {
          class: "input",
          rows: "2",
          placeholder: t("Or answer in your own words"),
          "aria-label": t("Your answer"),
          dataset: { draft: item.id },
          oninput: (event) => {
            drafts.set(item.id, event.target.value);
            sizeReply(event.target);
          },
        })
      : null;
    if (textarea) {
      textarea.value = drafts.get(item.id) ?? "";
      view.reply = textarea;
    }
    const send = (answer) => submitAnswer(item.id, answer);
    return h(
      "div",
      { class: "card-actions" },
      (item.options ?? []).map((option, index) =>
        h(
          "button",
          { class: index === 0 ? "btn btn-primary" : "btn", type: "button", onclick: () => send({ answer: option, option_index: index }) },
          option,
        ),
      ),
      textarea &&
        h(
          "form",
          {
            class: "free-text",
            onsubmit: (event) => {
              event.preventDefault();
              const text = textarea.value.trim();
              if (text) send({ answer: text, option_index: null });
            },
          },
          textarea,
          h("button", { class: "btn", type: "submit" }, t("Send")),
        ),
    );
  };

  // How far PPMA is with an owner's request (#739): received at once, then answered, then decided.
  const requestStatus = (item, answered) => {
    const working = item.status === "working";
    return h(
      "p",
      { class: `card-answer${item.status === "failed" ? " error" : " muted"}`, "aria-live": "polite", "aria-busy": working ? "true" : "false" },
      working && spinner(),
      working && " ",
      working
        ? answered
          ? t("Answered above. PPMA is still deciding whether to act on it…")
          : t("Received. PPMA is thinking about it; its answer shows up here.")
        : item.status === "failed"
          ? t("PPMA could not take this in. Try again in a moment.")
          : t("PPMA has looked at this."),
    );
  };

  // Only the local artifact route becomes interactive; arbitrary model Markdown stays text.
  const artifactActions = (item, links) =>
    h("div", { class: "card-actions" }, links.map(([name, path]) =>
      h("button", { class: "btn", type: "button", onclick: async (event) => {
        const button = event.currentTarget;
        button.disabled = true;
        button.setAttribute("aria-busy", "true");
        button.textContent = t("Downloading…");
        try {
          const blob = await downloadArtifact(path);
          const url = URL.createObjectURL(blob);
          const link = h("a", { href: url, download: name.replace(/.*[\\/]/, ""), hidden: true });
          document.body.append(link);
          link.click();
          link.remove();
          setTimeout(() => URL.revokeObjectURL(url), 60000);
          errors.delete(item.id);
        } catch (error) {
          errors.set(item.id, error.message || String(error));
        } finally {
          button.disabled = false;
          button.removeAttribute("aria-busy");
          // The artifacts slot is keyed by its links alone, so `render()` reuses this very
          // button: the busy label must be undone here or it outlives the download (#1528).
          button.textContent = t("Download {name}", { name });
          render();
        }
      } }, t("Download {name}", { name }))));

  const detailsId = (id) => `feed-details-${id}`;

  const whyPanel = (view, item) => {
    const panel = h("div", { class: "why" }, h("p", { class: "muted busy-line", "aria-busy": "true" }, spinner(), t("Loading the reasons…")));
    if (!reasons.has(item.id)) {
      reasons.set(item.id, feed.why(item.id));
      // A long-lived desktop session may inspect thousands of items: bound the cache (F18).
      if (reasons.size > 250) reasons.delete(reasons.keys().next().value);
    }
    const promise = reasons.get(item.id);
    promise
      .then((explanation) => {
        // A slow answer must not overwrite a panel that was closed or rebuilt since (#1528 §7).
        if (disposed || view.why !== panel) return;
        const basis = distinctBasis(explanation.basis);
        // Preserve distinct provenance: rows with matching visible notes must show their refs.
        const count = new Map();
        for (const b of basis) {
          const key = JSON.stringify([b.kind, b.note ?? b.ref]);
          count.set(key, (count.get(key) ?? 0) + 1);
        }
        fill(
          panel,
          h("p", { class: "why-rationale" }, explanation.rationale),
          basis.length > 0 &&
            h(
              "ul",
              { class: "why-basis" },
              basis.map((b) => h("li", {},
                h("span", { class: "basis-kind" }, b.kind),
                b.note ?? b.ref,
                count.get(JSON.stringify([b.kind, b.note ?? b.ref])) > 1 &&
                  h("span", { class: "muted" }, t(" (ref: {ref})", { ref: b.ref ?? t("unknown") })),
              )),
            ),
        );
      })
      .catch((error) => {
        // A slow rejected promise must not evict a newer request for the same item.
        if (reasons.get(item.id) === promise) reasons.delete(item.id);
        if (disposed || view.why !== panel) return;
        fill(panel, h("p", { class: "error" }, String(error.message ?? error)));
      });
    view.why = panel;
    return panel;
  };

  /** The card's slots in DOM order; a slot is rebuilt only when its own projection changed. */
  const cardSlots = (view, item) => {
    const answered = item.status === "answered";
    const expired = item.status === "expired";
    const body = typeof item.body === "string" ? item.body : "";
    const longBody = item.kind !== "confirmation" && body.length > BODY_PREVIEW_LIMIT;
    const detailsOpen = openDetails.has(item.id);
    const pending = waiting(item);
    const current = submitting.get(item.id) ?? null;
    const error = errors.get(item.id) ?? null;
    const links = artifactLinks(body);
    const slots = [];

    slots.push(slot("top", sig([item.kind, item.severity, answered || expired]), () => {
      const when = h("span", { class: "card-ago" }, ago(item.created_at));
      view.ago = when;
      view.agoText = ago(item.created_at);
      return h(
        "div",
        { class: "card-top" },
        h("span", { class: "card-icon" }, icon(KIND_ICON[item.kind] ?? "bell", 16)),
        h("span", { class: "card-meta" }, labelFor(item), " · ", when),
        item.severity !== "info" && h("span", { class: `sev-pill sev-${item.severity}` }, SEVERITY_TEXT[item.severity] ?? item.severity),
      );
    }));
    slots.push(slot("title", sig([item.title]), () => h("h3", { class: "card-title" }, item.tool === "inbox.deliver_mission" ? t(item.title) : item.title)));
    if (body) {
      // A confirmation is shown whole: the owner is being asked to decide on exactly this text
      // (#1650), so it never gets the preview treatment that hides the tail of a message.
      slots.push(slot("body", sig([body, longBody && detailsOpen, item.kind]), () =>
        h("p", { class: `card-body${item.kind === "confirmation" ? " card-body-exact" : ""}${longBody && !detailsOpen ? " card-body-preview" : ""}` },
          longBody && !detailsOpen ? `${body.slice(0, BODY_PREVIEW_LIMIT).trimEnd()}…` : body)));
    }
    if (item.delivery_url && /^https:\/\/github\.com\/[^/]+\/[^/]+\/pull\/\d+$/.test(item.delivery_url)) {
      slots.push(slot("delivery", item.delivery_url, () => h("a", {
        href: item.delivery_url, target: "_blank", rel: "noopener noreferrer", class: "btn",
      }, t("Open pull request"))));
    }
    // A publication the target withheld (#2211): the owner's policy asked, so the card says what
    // waits and offers the owner's own click — the one thing that activates exactly what it names
    // (#2223). The record, not the click, decides what the card says next.
    if (item.promotion === "pending" && typeof item.delivery_id === "string") {
      slots.push(slot("activation", sig([current?.state ?? null, item.target ?? null]), () =>
        current?.state === "activating" || current?.state === "activated"
          ? h("p", { class: "card-answer muted", "aria-live": "polite", "aria-busy": "true" },
              spinner(), " ", t("Activating…"))
          : h("div", { class: "card-actions" },
              h("p", { class: "muted" }, tx(
                "PPMA published this to {target} but left it inactive. Activate it when you are ready.",
                { target: item.target ?? item.delivery_url ?? "" },
              )),
              h("button", {
                class: "btn btn-primary", type: "button", onclick: () => activate(item),
              }, t("Activate")))));
    }
    if (links.length) slots.push(slot("artifacts", sig(links), () => artifactActions(item, links)));
    // Only a question is answered from PPMA's own options: an app's confirmation answers through
    // its choices, in its own slot below (#1650).
    if (item.kind === "question" && item.status === "pending") {
      slots.push(slot("question", sig([
        current?.state ?? null,
        item.options ?? null,
        Boolean(item.allow_free_text),
        current?.answer?.answer ?? null,
        current?.answer?.option_index ?? null,
      ]), () => (current ? pendingReply(current) : questionActions(view, item))));
    }
    // An app asking before it acts (#1650): the answer goes to the app, not to PPMA.
    if (item.kind === "confirmation" && item.status === "pending") {
      slots.push(slot("confirmation", sig([
        current?.state ?? null,
        current?.answer?.answer ?? null,
        item.choices ?? null,
      ]), () => (current
        ? h("p", { class: "card-answer muted", "aria-live": "polite", "aria-busy": "true" }, spinner(), " ",
            tx("Telling {app}: {answer}", { app: item.app, answer: current.answer?.answer ?? "" }))
        : confirmActions(item))));
    }
    if (item.kind === "request") {
      const requestAnswered = answerFor(item.id);
      slots.push(slot("request", sig([item.status, requestAnswered]), () => requestStatus(item, requestAnswered)));
    }
    if (error) slots.push(slot("error", sig([error]), () => h("p", { class: "message error" }, error)));
    if (answered && item.answer) {
      slots.push(slot("answered", sig([item.answer?.answer ?? null]), () =>
        h("p", { class: "card-answer" }, icon("check", 14), ...tx("You answered: {answer}", { answer: item.answer.answer }))));
    }
    if (expired) slots.push(slot("expired", sig([true]), () => h("p", { class: "card-answer muted" }, t("This question expired."))));
    slots.push(slot("foot", sig([Boolean(item.decision_id), longBody, detailsOpen, openWhy.has(item.id), pending, Boolean(current), item.kind, item.status, submitting.has(item.id)]), () =>
      h(
        "div",
        { class: "card-foot" },
        item.decision_id &&
          h(
            "button",
            { class: "link-btn", type: "button", "aria-expanded": openWhy.has(item.id) ? "true" : "false",
              onclick: () => {
                if (openWhy.has(item.id)) openWhy.delete(item.id);
                else openWhy.add(item.id);
                render();
              } },
            t("Why?"),
          ),
        longBody && h("button", {
          class: "link-btn",
          type: "button",
          "aria-expanded": detailsOpen ? "true" : "false",
          "aria-describedby": detailsId(item.id),
          onclick: () => {
            if (openDetails.has(item.id)) openDetails.delete(item.id);
            else openDetails.add(item.id);
            render();
          },
        }, detailsOpen ? t("Show less") : t("Details")),
        item.kind === "question" && item.status === "pending" && !submitting.has(item.id) &&
          h("button", { class: "link-btn", type: "button", onclick: () => submitDismiss(item.id) }, t("Dismiss")),
        ["notification", "brief"].includes(item.kind) && item.status === "delivered" &&
          h("button", { class: "link-btn", type: "button", onclick: () => dismissShown(item.id) }, t("Dismiss")),
        // An app's confirmation can be put away without deciding (#1650): nothing is done.
        item.kind === "confirmation" && item.status === "pending" && !submitting.has(item.id) &&
          h("button", {
            class: "link-btn",
            type: "button",
            title: t("Put it away without deciding. Nothing is done."),
            onclick: () => submitConfirm(item, "dismiss", t("Dismiss")),
          }, t("Dismiss")),
      )));
    if (longBody) {
      slots.push(slot("sr", sig([detailsOpen]), () => h("span", { id: detailsId(item.id), class: "sr-only" },
        detailsOpen ? t("Full message is shown above.") : t("Opens the full message."))));
    }
    if (openWhy.has(item.id)) slots.push(slot("why", sig([true]), () => whyPanel(view, item)));
    return slots;
  };

  const patchCard = (view, item) => {
    view.item = item;
    if (!openWhy.has(item.id)) view.why = null;
    const projection = cardProjection(item, {
      pendingState: submitting.get(item.id)?.state ?? null,
      error: errors.get(item.id) ?? null,
      detailsOpen: openDetails.has(item.id),
      whyOpen: openWhy.has(item.id),
      requestAnswered: item.kind === "request" && answerFor(item.id),
    });
    if (projection !== view.projection) {
      view.projection = projection;
      view.node.className = cardClass(item, view);
      view.reply = null;
      syncSlots(view.node, view, cardSlots(view, item));
      if (view.reply) sizeReply(view.reply);
    }
    updateAgo(view, item);
  };

  const cardFor = (item) => {
    const known = cards.get(item.id);
    const view = known ?? createCard(item);
    // A card that appears after the first list is a new message: it enters once.
    if (!known && booted) markNew(view);
    patchCard(view, item);
    return view.node;
  };

  // An app's own confirmation (#1650): its buttons say what each does; the answer goes to the
  // app itself, and the Feed only ever shows what the app reported back.
  const confirmActions = (item) =>
    h(
      "div",
      { class: "card-actions" },
      (item.choices ?? []).map((choice) => {
        const action = Object.hasOwn(CONFIRM_ACTIONS, choice.label) ? CONFIRM_ACTIONS[choice.label] : null;
        return action && h(
          "button",
          {
            class: action === "allow" ? "btn btn-primary" : "btn",
            type: "button",
            title: choice.effect || undefined,
            onclick: () => submitConfirm(item, action, choice.label),
          },
          item.tool === "inbox.deliver_mission" ? t(action === "allow" ? "Publish draft PR" : "Cancel") : choice.label,
        );
      }),
    );

  const submitConfirm = async (item, action, label) => {
    const pending = beginPending(item.id, "sending", { answer: label });
    if (!pending) return;
    try {
      const done = await feed.confirm(item.id, action, item.digest);
      if (submitting.get(item.id) !== pending) return;
      clearSubmitting(item.id);
      if (!["executed", "modified", "rejected", "dismissed"].includes(done?.status)) {
        // The owner said yes and the app could not do it, or it ran out meanwhile: say so.
        rememberDetached(item.id);
        errors.set(item.id, done?.detail || tx("{app} did not do it: {status}", { app: item.app, status: done?.status ?? "" }));
      }
    } catch (error) {
      if (submitting.get(item.id) !== pending) return;
      clearSubmitting(item.id);
      rememberDetached(item.id);
      errors.set(item.id, t("Confirmation result unavailable: {error}", { error: error?.message ?? error }));
    }
    render();
    await refresh();
  };

  // The owner activates a publication the target withheld (#2211, #2223): one click calls the
  // target once through the owner route, and the committed record — not the click — says what the
  // card reads next, so a refusal stays retryable and a success becomes an ordinary notice.
  const activate = async (item) => {
    const pending = beginPending(item.id, "activating");
    if (!pending) return;
    try {
      await feed.activate(item.delivery_id);
      if (submitting.get(item.id) !== pending) return;
      pending.state = "activated";
      armPendingTimeout(item.id, pending, 30000);
    } catch (error) {
      if (submitting.get(item.id) !== pending) return;
      clearSubmitting(item.id);
      activationNoted.add(item.id); // the record, not this reply, says whether it happened
      errors.set(item.id, t("Not activated: {error}", { error: error?.message ?? error }));
    }
    render();
    await refresh();
  };

  // ------------------------------------------------------------------ rendering
  const applyWanted = () => {
    if (wanted === null) return;
    const view = cards.get(wanted);
    if (!view) return; // the read that lists it has not answered yet
    for (const other of cards.values()) {
      if (!other.focused) continue;
      other.focused = false;
      other.node.className = cardClass(other.item, other);
    }
    view.focused = true;
    view.node.className = cardClass(view.item, view);
    view.node.scrollIntoView?.({ block: "center", behavior: "smooth" });
    wanted = null;
  };

  const render = () => {
    if (disposed) return;
    if (!shell) mountShell();
    renderHead();
    renderStatus();
    renderRequest();
    renderBody();
    applyWanted();
  };

  // ------------------------------------------------------------------ answers and dismissal
  const clearSubmitting = (id) => {
    submitting.delete(id);
    if (answerTimers.has(id)) window.clearTimeout(answerTimers.get(id));
    answerTimers.delete(id);
  };

  // Preserve a failure when its card disappears from a later Feed read, without an unbounded
  // error cache. Visible cards render their own error; missing cards use a detached alert.
  const rememberDetached = (id) => {
    const previous = items.find((item) => item.id === id);
    detached.delete(id);
    detached.set(id, previous?.title ?? id);
    if (detached.size > 20) {
      const oldest = detached.keys().next().value;
      detached.delete(oldest);
      errors.delete(oldest);
      activationNoted.delete(oldest);
      drafts.delete(oldest);
    }
  };

  // Bound the HTTP send and the later outcome confirmation separately. A timed-out HTTP request
  // may still finish at the server: never retry automatically, and ignore late responses.
  const armPendingTimeout = (id, pending, milliseconds) => {
    if (answerTimers.has(id)) window.clearTimeout(answerTimers.get(id));
    const timer = window.setTimeout(() => {
      if (submitting.get(id) !== pending) return;
      clearSubmitting(id);
      // Keep the uncertainty warning if a still-visible card disappears in a later snapshot.
      // The detached notice is shown only after the card leaves the Feed (F17).
      rememberDetached(id);
      // A reinserted ghost card must not become actionable again once the wait expires.
      if (reinserted.delete(id)) {
        items = items.filter((item) => item.id !== id);
      }
      // An option click has an option_index, not a free-text draft (F12).
      if (pending.answer?.option_index == null && pending.answer) {
        drafts.set(id, pending.answer.answer);
      }
      const activating = pending.state === "activating" || pending.state === "activated";
      if (activating) activationNoted.add(id); // the record, not this line, decides what is true
      errors.set(id, pending.state === "dismissing" || pending.state === "dismissed"
        ? t("Could not confirm dismissal. Check before trying again.")
        : activating
          ? t("PPMA did not confirm the activation. Check the card before trying again.")
          : pending.state === "accepted"
            ? t("PPMA accepted your reply but has not confirmed it. Check before sending again.")
            : t("Reply status unknown. Check before sending again."));
      render();
    }, milliseconds);
    answerTimers.set(id, timer);
  };

  const beginPending = (id, state, answer = null) => {
    if (submitting.has(id) || confirmed.has(id)) return null;
    errors.delete(id);
    activationNoted.delete(id); // a deliberate new click supersedes the error of the last one
    detached.delete(id); // a deliberate new submission supersedes its earlier warning
    const pending = { answer, state };
    submitting.set(id, pending);
    armPendingTimeout(id, pending, 30000);
    render();
    return pending;
  };

  const submitAnswer = async (id, answer) => {
    const pending = beginPending(id, "sending", answer);
    if (!pending) return;
    try {
      await feed.answer(id, answer);
      if (submitting.get(id) !== pending) return; // timed out or a terminal frame arrived
      drafts.delete(id);
      pending.state = "accepted";
      armPendingTimeout(id, pending, 90000);
    } catch (error) {
      if (submitting.get(id) !== pending) return;
      clearSubmitting(id);
      rememberDetached(id); // the server may omit this question on the follow-up read (F14)
      reinserted.delete(id);
      errors.set(id, t("Not sent: {error}", { error: error?.message ?? error }));
    }
    render();
    await refresh();
  };

  const submitDismiss = async (id) => {
    const pending = beginPending(id, "dismissing");
    if (!pending) return;
    try {
      await feed.dismiss(id);
      if (submitting.get(id) !== pending) return;
      pending.state = "dismissed";
      armPendingTimeout(id, pending, 90000);
    } catch (error) {
      if (submitting.get(id) !== pending) return;
      clearSubmitting(id);
      rememberDetached(id); // the server may omit this question on the follow-up read (F14)
      reinserted.delete(id);
      errors.set(id, t("Not sent: {error}", { error: error?.message ?? error }));
    }
    render();
    await refresh();
  };

  // #647: a delivered notice or brief leaves the Feed at once. Its dismissal is the inbox's own UI
  // state (no event, no outcome), so a read that still lists it delivered must not put it back
  // (F07's rule, for a card that has no pending question of its own).
  const dismissShown = async (id) => {
    if (shownDismissed.has(id)) return;
    shownDismissed.add(id);
    errors.delete(id);
    activationNoted.delete(id);
    render();
    try {
      await feed.dismiss(id);
    } catch (error) {
      shownDismissed.delete(id);
      errors.set(id, t("Not dismissed: {error}", { error: error?.message ?? error }));
      render();
      return;
    }
    await refresh();
  };

  const sendRequest = async (text) => {
    asking.sending = true;
    asking.note = null;
    render();
    const wait = new AbortController();
    const timer = window.setTimeout(() => wait.abort(), SEND_WAIT_MS);
    try {
      const sent = await feed.ask(text, { signal: wait.signal });
      if (sent?.proposal) {
        proposedBudget = sent.proposal;
        asking.draft = "";
        asking.failed = false;
      } else if (sent?.preview) {
        asking.failed = true; // nothing left: keep the text, like a failed send
        asking.note = t("Preview: not sent. Open PPMA from its desktop app to ask it.");
      } else {
        asking.draft = "";
        asking.failed = false;
        asking.note = null; // the request's own card says it arrived
        if (sent?.id) showPosted(sent.id, sent.text ?? text);
      }
    } catch (error) {
      asking.failed = true;
      asking.note = error?.name === "AbortError"
        ? t("PPMA did not confirm this request in time. Your text is kept: check the feed before asking again.")
        : t("Not sent: {error}", { error: error?.message ?? error });
    }
    window.clearTimeout(timer);
    asking.sending = false;
    render(); // the request's card shows now, not after the next feed read
    await refresh();
  };

  // The request as PPMA took it in, shown until the feed lists it (or for a minute at most).
  const showPosted = (id, text) => {
    const item = {
      id, kind: "request", app: "inbox", decision_id: null, created_at: new Date().toISOString(),
      title: t("Received"), body: text, status: "working", severity: "info", options: null,
      allow_free_text: false, link: null, answer: null,
    };
    posted.set(id, { item, until: Date.now() + POSTED_KEPT_MS });
    if (!items.some((i) => i.id === id)) items = [...items, item];
  };

  // ------------------------------------------------------------------ snapshots
  const mergeDisplayed = (next) => {
    // A sent request shows until the feed lists it, for a minute at most: enforced on every
    // read, including one with no news (#965 review F1).
    const now = Date.now();
    for (const [id, kept] of posted) {
      if (next.some((item) => item.id === id) || kept.until < now) {
        posted.delete(id);
        items = items.filter((item) => item !== kept.item);
      }
    }
    // Any terminal question outranks an older pending frame, including a dismissed or expired one.
    // A temporarily missing item is not evidence that the submission failed.
    for (const item of next) {
      if (item.kind !== "question" || item.status === "pending") continue;
      confirmed.delete(item.id); // refresh order for bounded retention
      confirmed.set(item.id, item);
      // Feed retains ~200 cards. Bounded history protects recent stale frames without a leak.
      if (confirmed.size > 250) confirmed.delete(confirmed.keys().next().value);
      reinserted.delete(item.id);
      detached.delete(item.id);
      errors.delete(item.id);
      drafts.delete(item.id);
      clearSubmitting(item.id);
    }
    const displayed = next.map((item) =>
      item.status === "pending" && confirmed.has(item.id) ? confirmed.get(item.id) : item);
    // A publication stops waiting once the record says so, so the click that activated it settles
    // here — the same way a terminal question settles its own reply (#2223). Only that click's own
    // state is cleared: the same card's Dismiss can have failed, and its reason is not ours to drop.
    for (const item of next) {
      if (item.promotion === undefined || item.promotion === "pending") continue;
      const current = submitting.get(item.id);
      if (current?.state === "activating" || current?.state === "activated") clearSubmitting(item.id);
      if (activationNoted.delete(item.id)) errors.delete(item.id);
    }
    for (const kept of posted.values()) displayed.push(kept.item);
    for (const item of next) {
      reinserted.delete(item.id);
      // A still-visible card displays its own error; keep detached metadata until a
      // terminal state or deliberate retry, so a later missing frame can show a notice.
      if (!errors.has(item.id)) detached.delete(item.id);
    }
    for (const id of submitting.keys()) {
      if (!displayed.some((item) => item.id === id)) {
        const previous = items.find((item) => item.id === id);
        if (previous) {
          displayed.push(previous);
          reinserted.add(id);
        }
      }
    }
    // Close Why panels for items no longer rendered, including those removed by SSE.
    // Keep panels for temporarily retained in-flight submissions (F19).
    const visibleIds = new Set(displayed.map((item) => item.id));
    for (const id of openWhy) {
      if (!visibleIds.has(id)) openWhy.delete(id);
    }
    for (const id of openDetails) {
      if (!visibleIds.has(id)) openDetails.delete(id);
    }
    return displayed;
  };

  const update = (next) => {
    if (disposed || !Array.isArray(next)) return; // a malformed frame keeps the last picture
    frames += 1; // newer than any read already in flight
    const ids = new Set();
    for (const item of next) {
      if (!item || typeof item.id !== "string" || ids.has(item.id)) {
        readError = UNREADABLE();
        render();
        return;
      }
      ids.add(item.id);
    }
    readError = null;
    loaded = true;
    items = mergeDisplayed(next);
    // The inbox reports a dismissed notice on later reads; until then the click keeps it hidden,
    // and once the wire agrees the id leaves this set so it cannot grow without bound (#647).
    for (const id of shownDismissed) {
      const listed = next.find((item) => item.id === id);
      if (!listed || listed.status === "dismissed") shownDismissed.delete(id);
    }
    render();
    booted = true;
    if (wanted !== null && !cards.has(wanted)) wanted = null;
  };

  /**
   * Read the whole Feed once. A read that a newer frame (or a newer read) has overtaken is
   * dropped, so an old answer never rewrites what arrived after it (#1528 §8.6).
   */
  const refresh = async () => {
    if (disposed) return;
    const mine = ++refreshes;
    const seen = frames;
    try {
      const next = await feed.list();
      if (disposed || mine !== refreshes || frames !== seen) return;
      update(next);
    } catch {
      if (disposed || mine !== refreshes || frames !== seen) return;
      readError = KEEP_SHOWING();
      render();
    }
  };

  const setLinked = (count) => {
    if (linkedNow === count) return;
    linkedNow = count;
    render();
  };

  const focus = (id) => {
    if (disposed) return;
    wanted = id;
    render();
    refresh();
  };

  // ------------------------------------------------------------------ wiring
  render();
  const unsubscribe = feed.subscribe(
    (next) => {
      update(next);
      listed();
    },
    {
      // A failed read never empties the page and never falls back to preview samples: the last
      // real messages stay and one short line says why they are not moving (#1528 §8).
      onError: () => {
        if (disposed) return;
        readError = KEEP_SHOWING();
        render();
        listed();
      },
    },
  );
  const unsubscribeModel = onModelChange(render);
  const unsubscribeSource = onSourceChange(render);
  const tick = () => {
    for (const view of cards.values()) updateAgo(view, view.item);
  };
  const everyMinute = window.setInterval ?? setInterval;
  const agoTimer = everyMinute(tick, AGO_TICK_MS);
  agoTimer?.unref?.();
  const onVisible = () => {
    if (!document.hidden) tick();
  };
  document.addEventListener?.("visibilitychange", onVisible);

  const dispose = () => {
    disposed = true;
    unsubscribe();
    unsubscribeModel();
    unsubscribeSource();
    for (const id of [...answerTimers.keys()]) clearSubmitting(id);
    for (const view of cards.values()) releaseCard(view);
    (window.clearInterval ?? clearInterval)(agoTimer);
    document.removeEventListener?.("visibilitychange", onVisible);
  };
  return { redraw: render, setLinked, dispose, focus };
}

function labelFor(item) {
  if (item.kind === "question") return t("Question");
  if (item.kind === "confirmation") return tx("{app} asks first", { app: item.app });
  if (item.kind === "brief") return t("Brief");
  if (item.kind === "request") return t("You asked");
  if (item.kind === "answer") return t("Answer");
  return t("Notice");
}

/** Local artifact links in a body, in first-seen order: [shown name, path]. */
function artifactLinks(text) {
  // Model replies may escape Markdown punctuation, including the opening parenthesis and
  // `_local`. Normalize only for action discovery; keep the displayed body unchanged.
  const actionText = text.replace(/\\([\[\]()_])/g, "$1");
  const links = [...actionText.matchAll(/\[([^\]\n]{1,256})\]\((\/_local\/artifacts\/[^/\s)]+\/[0-9a-f]{64}(?:\?space=[^\s)]*)?)\)/g)];
  return [...new Map(links.map((match) => [match[2], [match[1], match[2]]])).values()];
}

/** De-duplicate only identical displayed evidence; never erase provenance or merge distinct refs. */
export function distinctBasis(basis = []) {
  const seen = new Set();
  return (basis ?? []).filter((entry) => {
    const key = JSON.stringify([entry.kind, entry.ref, entry.note]);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}
