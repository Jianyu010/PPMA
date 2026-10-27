// The home screen: PPMA's feed (#286). Questions that need you on top, everything else below.

import { downloadArtifact, feed, sources, interruptions } from "./client.js";
import { ago, fill, h, icon, inZone } from "./dom.js";
import { locale, t, tn, tx } from "./i18n.js";
import { busyLabel, busyProps, spinner } from "./pending.js";
import { modelCopy, onModelChange } from "./readiness.js";

const KIND_ICON = { notification: "bell", question: "ask", confirmation: "ask", brief: "brief", request: "check", answer: "brief" };
// What the owner answers to an app's own confirmation (#1650), by the choice's own label: a
// question may offer only some of them (Obsidian's "cannot show you" offers no Allow, #1660 F2).
const CONFIRM_ACTIONS = { Allow: "allow", "Don't allow": "dont_allow" };
/** Waits for the owner: an open question PPMA asked, or an app asking before it acts (#1650). */
const waiting = (i) => (i.kind === "question" || i.kind === "confirmation") && i.status === "pending";
const BODY_PREVIEW_LIMIT = 240;
// The request box waits this long for PPMA to take a request in (a local write, normally a few
// milliseconds) before it says it could not confirm the send (#739).
const SEND_WAIT_MS = 15000;
// A sent request shows at once; it stays shown this long while the feed has not listed it yet.
const POSTED_KEPT_MS = 60000;


// The pill on a warning or critical card; an unknown severity shows as it came.
const SEVERITY_TEXT = { warning: t("warning"), critical: t("critical") };
export function renderFeed(root, { openApps, linked = () => 0, notice = null, onFirstList = () => {} }) {
  // linked() is null until the app list first answers: the feed then shows no empty state yet,
  // so a returning user never sees "Configure app" flash before their apps are known.
  let items = [];
  const openWhy = new Set();
  const openDetails = new Set();
  const reasons = new Map(); // id -> Promise<Explanation>, so redraws don't refetch
  const drafts = new Map(); // id -> free-text answer being typed, so redraws don't lose it
  const submitting = new Map(); // id -> { answer, state }, held until the outcome reaches the feed
  const confirmed = new Map(); // bounded terminal states; older snapshots cannot reopen them
  const reinserted = new Set(); // cards absent on wire, briefly retained during submission
  const answerTimers = new Map(); // id -> bounded wait for the asynchronous command outcome
  const errors = new Map(); // id -> why the last answer/dismiss failed
  const detached = new Map(); // id -> title for a timed-out card omitted from the server Feed
  let shown = null; // the item list last drawn, as JSON
  let wanted = null; // the item a desktop notification's click asked to see (#629)
  const asking = { draft: "", sending: false, note: null, failed: false }; // the request box (#653)
  let proposedBudget = null;
  const posted = new Map(); // request id -> its card, shown before the feed lists it (#739)

  const draw = () => {
    // Keep the caret in a free-text answer across a redraw.
    const active = document.activeElement;
    const focused = active?.dataset?.draft ?? null;
    const selection = typeof active?.selectionStart === "number"
      ? [active.selectionStart, active.selectionEnd] : null;
    fill(root, header(), requestBox(), notice, body()); // notice: what PPMA set aside (#530), kept across redraws
    for (const field of root.querySelectorAll(".free-text textarea")) sizeReply(field);
    if (focused) {
      const input = root.querySelector(`[data-draft="${CSS.escape(focused)}"]`);
      input?.focus();
      if (input && selection) input.setSelectionRange(...selection);
    }
    if (wanted !== null) {
      const target = root.querySelector(`[data-item="${CSS.escape(wanted)}"]`);
      if (target) {
        target.classList.add("is-focused");
        target.scrollIntoView({ block: "center", behavior: "smooth" });
      }
      if (target || shown !== null) wanted = null; // listed, or not in the feed any more
    }
  };

  const header = () => {
    const today = new Date();
    const hour = Number(new Intl.DateTimeFormat("en-US", inZone({ hour: "numeric", hourCycle: "h23" })).format(today));
    const greeting = hour < 5 ? t("Good night.") : hour < 12 ? t("Good morning.") : hour < 18 ? t("Good afternoon.") : t("Good evening.");
    const pending = items.filter(waiting).length;
    return h(
      "header",
      { class: "feed-head" },
      h("p", { class: "eyebrow" }, today.toLocaleDateString(locale(), inZone({ weekday: "long", month: "long", day: "numeric" }))),
      h("h1", { class: "greeting" }, greeting),
      h(
        "p",
        { class: "lede" },
        items.length === 0
          ? t("Nothing new yet.")
          : pending > 0
            ? tn(pending, "One thing needs you.", "{n} things need you.")
            : t("You're all caught up."),
      ),
    );
  };

  // The owner asks PPMA (#653): the text goes in as a user.request from the PPMA app. The feed
  // shows the request at once as a "request" card (#695), working until PPMA has decided on it.
  // An "answer" card from what PPMA holds follows within one model call (ADR-0040, #662); what
  // PPMA does about the request comes back as cards of their own.
  const requestBox = () => {
    const input = h("input", {
      class: "input",
      type: "text",
      placeholder: t("Ask PPMA to do something…"),
      "aria-label": t("Ask PPMA"),
      value: asking.draft,
      disabled: asking.sending,
      dataset: { draft: "__request" },
      oninput: (event) => {
        asking.draft = event.target.value;
      },
    });
    return h(
      "form",
      {
        class: "request-box",
        onsubmit: (event) => {
          event.preventDefault();
          const text = asking.draft.trim();
          if (text && !asking.sending) sendRequest(text);
        },
      },
      h("div", { class: "request-row" }, input,
        h("button", { class: "btn btn-primary", type: "submit", ...busyProps(asking.sending) }, busyLabel(asking.sending, t("Ask"), t("Sending…")))),
      proposedBudget && h("div", { class: "note", role: "status" },
        h("p", {}, t("Pin quiet hours from {start} to {end}?", proposedBudget.pinned_quiet_hours)),
        h("button", { type: "button", class: "btn btn-primary", disabled: asking.sending, onclick: async () => {
          asking.sending = true;
          draw();
          try {
            // Preserve a cap pin changed in another window since the proposal was shown.
            const current = await interruptions.get();
            await interruptions.set({ ...proposedBudget, pinned_cap: current.pinned_cap ?? null });
            proposedBudget = null;
            asking.note = t("Interruption settings saved.");
            asking.failed = false;
          } catch (error) { asking.note = String(error?.message ?? error); asking.failed = true; }
          asking.sending = false;
          draw();
        } }, t("Confirm quiet hours")),
        h("button", { type: "button", class: "btn", disabled: asking.sending, onclick: () => { proposedBudget = null; draw(); } }, t("Cancel")),
      ),
      asking.note && h("p", { class: asking.failed ? "message error" : "fineprint" }, asking.note),
    );
  };

  const sendRequest = async (text) => {
    asking.sending = true;
    asking.note = null;
    draw();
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
    draw(); // the request's card shows now, not after the next feed read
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

  const body = () => {
    const visible = items.filter((i) => i.status !== "dismissed").reverse();
    // A timed-out, re-inserted card must not become actionable again, but its error must
    // remain visible even when the server has stopped listing the question (F11).
    const notices = [...detached].filter(([id]) =>
      errors.has(id) && !items.some((item) => item.id === id)).map(([id, title]) =>
      h("p", { class: "message error", role: "alert" }, `${title}: ${errors.get(id)}`));
    if (visible.length === 0) return notices.length
      ? h("div", { class: "feed-body" }, notices, emptyState()) : emptyState();
    const needs = visible.filter(waiting);
    const rest = visible.filter((i) => !needs.includes(i));
    return h(
      "div",
      { class: "feed-body" },
      notices,
      needs.length > 0 && section(t("Needs you"), needs),
      rest.length > 0 && section(needs.length > 0 ? t("Earlier") : t("Latest"), rest),
    );
  };

  const section = (title, list) =>
    h("section", { class: "feed-section" }, h("h2", { class: "section-title" }, title), list.map(card));

  const emptyState = () =>
    linked() === null
      ? h("div", { class: "empty quiet", "aria-busy": "true" })
      : linked() > 0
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

  const artifactActions = (item, text) => {
    // Only the local artifact route becomes interactive; arbitrary model Markdown stays text.
    // Model replies may escape Markdown punctuation, including the opening parenthesis and
    // `_local`. Normalize only for action discovery; keep the displayed body unchanged.
    const actionText = text.replace(/\\([\[\]()_])/g, "$1");
    const links = [...actionText.matchAll(/\[([^\]\n]{1,256})\]\((\/_local\/artifacts\/[^/\s)]+\/[0-9a-f]{64}(?:\?space=[^\s)]*)?)\)/g)];
    const unique = [...new Map(links.map((match) => [match[2], match])).values()];
    return unique.length ? h("div", { class: "card-actions" }, unique.map(([, name, path]) =>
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
          draw();
        }
      } }, t("Download {name}", { name })))) : null;
  };

  const card = (item) => {
    const answered = item.status === "answered";
    const expired = item.status === "expired";
    const fullBody = typeof item.body === "string" ? item.body : "";
    const longBody = fullBody.length > BODY_PREVIEW_LIMIT;
    const detailsId = `feed-details-${item.id}`;
    return h(
      "article",
      {
        class: `card kind-${item.kind} sev-${item.severity}${answered || expired ? " is-done" : ""}`,
        dataset: { item: item.id },
      },
      h(
        "div",
        { class: "card-top" },
        h("span", { class: "card-icon" }, icon(KIND_ICON[item.kind] ?? "bell", 16)),
        h("span", { class: "card-meta" }, labelFor(item), " · ", ago(item.created_at)),
        item.severity !== "info" && h("span", { class: `sev-pill sev-${item.severity}` }, SEVERITY_TEXT[item.severity] ?? item.severity),
      ),
      h("h3", { class: "card-title" }, item.title),
      fullBody && h("p", { class: `card-body${item.kind === "confirmation" ? " card-body-exact" : ""}${longBody && !openDetails.has(item.id) ? " card-body-preview" : ""}` },
        longBody && !openDetails.has(item.id) ? `${fullBody.slice(0, BODY_PREVIEW_LIMIT).trimEnd()}…` : fullBody),
      artifactActions(item, fullBody),
      item.kind === "question" && item.status === "pending" &&
        (submitting.has(item.id)
          ? h(
              "p",
              { class: "card-answer muted", "aria-live": "polite",
                "aria-busy": ["sending", "dismissing"].includes(submitting.get(item.id).state) ? "true" : "false" },
              spinner(),
              " ",
              submitting.get(item.id).state === "dismissing"
                ? t("Dismissing this question…")
                : submitting.get(item.id).state === "dismissed"
                  ? t("Dismissed. Waiting for PPMA to close it…")
                  : submitting.get(item.id).state === "sending"
                    ? tx("Sending your reply… {answer}", { answer: submitting.get(item.id).answer?.answer ?? "" })
                    : tx("Received. PPMA is acting on your reply: {answer}", { answer: submitting.get(item.id).answer?.answer ?? "" }),
            )
          : questionActions(item)),
      item.kind === "confirmation" && item.status === "pending" &&
        (submitting.has(item.id)
          ? h("p", { class: "card-answer muted", "aria-live": "polite", "aria-busy": "true" }, spinner(), " ",
              tx("Telling {app}: {answer}", { app: item.app, answer: submitting.get(item.id).answer?.answer ?? "" }))
          : confirmActions(item)),
      item.kind === "request" && requestStatus(item),
      errors.has(item.id) && h("p", { class: "message error" }, errors.get(item.id)),
      answered && item.answer && h("p", { class: "card-answer" }, icon("check", 14), ...tx("You answered: {answer}", { answer: item.answer.answer })),
      expired && h("p", { class: "card-answer muted" }, t("This question expired.")),
      h(
        "div",
        { class: "card-foot" },
        item.decision_id &&
          h(
            "button",
            {
              class: "link-btn",
              type: "button",
              "aria-expanded": openWhy.has(item.id) ? "true" : "false",
              onclick: () => {
                if (openWhy.has(item.id)) openWhy.delete(item.id);
                else openWhy.add(item.id);
                draw();
              },
            },
            t("Why?"),
          ),
        longBody && h("button", {
          class: "link-btn",
          type: "button",
          "aria-expanded": openDetails.has(item.id) ? "true" : "false",
          "aria-describedby": detailsId,
          onclick: () => {
            if (openDetails.has(item.id)) openDetails.delete(item.id);
            else openDetails.add(item.id);
            draw();
          },
        }, openDetails.has(item.id) ? t("Show less") : t("Details")),
        item.kind === "question" &&
          item.status === "pending" && !submitting.has(item.id) &&
          h("button", { class: "link-btn", type: "button", onclick: () => submitDismiss(item.id) }, t("Dismiss")),
        ["notification", "brief"].includes(item.kind) && item.status === "delivered" &&
          h("button", { class: "link-btn", type: "button", onclick: () => dismissShown(item.id) }, t("Dismiss")),
        item.kind === "confirmation" &&
          item.status === "pending" && !submitting.has(item.id) &&
          h("button", {
            class: "link-btn",
            type: "button",
            title: t("Put it away without deciding. Nothing is done."),
            onclick: () => submitConfirm(item, "dismiss", t("Dismiss")),
          }, t("Dismiss")),
      ),
      longBody && h("span", { id: detailsId, class: "sr-only" },
        openDetails.has(item.id) ? t("Full message is shown above.") : t("Opens the full message.")),
      openWhy.has(item.id) && whyPanel(item),
    );
  };

  // How far PPMA is with an owner's request (#739): received at once, then answered, then decided.
  const requestStatus = (item) => {
    const working = item.status === "working";
    const answered = items.some((other) => other.kind === "answer" && other.request_id === item.id);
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

  const questionActions = (item) => {
    const input = item.allow_free_text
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
        }, drafts.get(item.id) ?? "")
      : null;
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
      input &&
        h(
          "form",
          {
            class: "free-text",
            onsubmit: (event) => {
              event.preventDefault();
              const text = input.value.trim();
              if (text) send({ answer: text, option_index: null });
            },
          },
          input,
          h("button", { class: "btn", type: "submit" }, t("Send")),
        ),
    );
  };

  // An app's own confirmation (#1650): its buttons say what each does; the answer goes to the app.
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
          choice.label,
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
        errors.set(item.id, tx("{app} did not do it: {status}", { app: item.app, status: done?.status ?? "" }));
      }
    } catch (error) {
      if (submitting.get(item.id) !== pending) return;
      clearSubmitting(item.id);
      rememberDetached(item.id);
      errors.set(item.id, t("Not sent: {error}", { error: error?.message ?? error }));
    }
    draw();
    await refresh();
  };

  const sizeReply = (field) => {
    field.style.height = "auto";
    field.style.height = `${Math.min(field.scrollHeight, 180)}px`;
  };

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
      errors.set(id, pending.state === "dismissing" || pending.state === "dismissed"
        ? t("Could not confirm dismissal. Check before trying again.")
        : pending.state === "accepted"
          ? t("PPMA accepted your reply but has not confirmed it. Check before sending again.")
          : t("Reply status unknown. Check before sending again."));
      draw();
    }, milliseconds);
    answerTimers.set(id, timer);
  };

  const beginPending = (id, state, answer = null) => {
    if (submitting.has(id) || confirmed.has(id)) return null;
    errors.delete(id);
    detached.delete(id); // a deliberate new submission supersedes its earlier warning
    const pending = { answer, state };
    submitting.set(id, pending);
    armPendingTimeout(id, pending, 30000);
    draw();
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
    draw();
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
    draw();
    await refresh();
  };

  // #647: a delivered notice or brief leaves the feed at once; the inbox keeps the dismissal.
  const dismissShown = async (id) => {
    const before = items;
    items = items.map((i) => (i.id === id ? { ...i, status: "dismissed" } : i));
    errors.delete(id);
    draw();
    try {
      await feed.dismiss(id);
    } catch (error) {
      items = before;
      errors.set(id, t("Not dismissed: {error}", { error: error?.message ?? error }));
      draw();
    }
    await refresh();
  };

  const whyPanel = (item) => {
    const panel = h("div", { class: "why" }, h("p", { class: "muted busy-line", "aria-busy": "true" }, spinner(), t("Loading the reasons…")));
    if (!reasons.has(item.id)) {
      reasons.set(item.id, feed.why(item.id));
      // A long-lived desktop session may inspect thousands of items: bound the cache (F18).
      if (reasons.size > 250) reasons.delete(reasons.keys().next().value);
    }
    const promise = reasons.get(item.id);
    promise
      .then((explanation) => {
        const basis = distinctBasis(explanation.basis);
        // Preserve distinct provenance: rows with matching visible notes must show their refs.
        const count = new Map();
        for (const b of basis) {
          const key = JSON.stringify([b.kind, b.note ?? b.ref]);
          count.set(key, (count.get(key) ?? 0) + 1);
        }
        fill(panel,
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
        fill(panel, h("p", { class: "error" }, String(error.message ?? error)));
      });
    return panel;
  };

  const refresh = () => feed.list().then(update, () => draw());
  const update = (next, force = true) => {
    const json = JSON.stringify(next);
    // A sent request shows until the feed lists it, for a minute at most: enforced on every
    // read, including one with no news (#965 review F1).
    const now = Date.now();
    let expired = false;
    for (const [id, kept] of posted) {
      if (next.some((item) => item.id === id) || kept.until < now) {
        posted.delete(id);
        items = items.filter((item) => item !== kept.item);
        expired = true;
      }
    }
    if (!force && !expired && json === shown) return; // a poll with no news: leave the page alone
    shown = json;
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
    items = displayed;
    draw();
  };

  draw();
  let first = true;
  const unsubscribe = feed.subscribe((next) => {
    update(next, false);
    if (first) onFirstList();
    first = false;
  });
  const unsubscribeModel = onModelChange(draw);
  /** Scroll to one item and mark it, once the feed lists it (a notification was clicked). */
  const focus = (id) => {
    wanted = id;
    shown = null; // the next read draws, even with no news
    refresh();
  };
  const dispose = () => {
    unsubscribe();
    unsubscribeModel();
    for (const id of answerTimers.keys()) clearSubmitting(id);
  };
  return { redraw: draw, dispose, focus };
}

function labelFor(item) {
  if (item.kind === "question") return t("Question");
  if (item.kind === "confirmation") return tx("{app} asks first", { app: item.app });
  if (item.kind === "brief") return t("Brief");
  if (item.kind === "request") return t("You asked");
  if (item.kind === "answer") return t("Answer");
  return t("Notice");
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
