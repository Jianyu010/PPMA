// The home screen: PPMA's feed (#286). Questions that need you on top, everything else below.

import { feed, sources } from "./client.js";
import { ago, h, icon } from "./dom.js";

const KIND_ICON = { notification: "bell", question: "ask", brief: "brief" };

export function renderFeed(root, { openApps }) {
  let items = [];
  const openWhy = new Set();
  const reasons = new Map(); // id -> Promise<Explanation>, so redraws don't refetch

  const draw = () => {
    root.replaceChildren(header(), body());
  };

  const header = () => {
    const today = new Date();
    const hour = today.getHours();
    const greeting = hour < 5 ? "Good night" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
    const pending = items.filter((i) => i.kind === "question" && i.status === "pending").length;
    return h(
      "header",
      { class: "feed-head" },
      h("p", { class: "eyebrow" }, today.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" })),
      h("h1", { class: "greeting" }, greeting + "."),
      h(
        "p",
        { class: "lede" },
        items.length === 0
          ? "Nothing new yet."
          : pending > 0
            ? `${pending === 1 ? "One thing needs" : `${pending} things need`} you.`
            : "You're all caught up.",
      ),
    );
  };

  const body = () => {
    const visible = items.filter((i) => i.status !== "dismissed").reverse();
    if (visible.length === 0) return emptyState();
    const needs = visible.filter((i) => i.kind === "question" && i.status === "pending");
    const rest = visible.filter((i) => !needs.includes(i));
    return h(
      "div",
      { class: "feed-body" },
      needs.length > 0 && section("Needs you", needs),
      rest.length > 0 && section(needs.length > 0 ? "Earlier" : "Latest", rest),
    );
  };

  const section = (title, list) =>
    h("section", { class: "feed-section" }, h("h2", { class: "section-title" }, title), list.map(card));

  const emptyState = () =>
    h(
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
      h("p", { class: "empty-title" }, "PPMA is listening."),
      h("p", { class: "empty-text" }, "Link an app and what PPMA notices, suggests and asks will show up here."),
      h("button", { class: "btn btn-primary", type: "button", onclick: openApps }, icon("link", 16), "Link your apps"),
      sources.feed.mode === "preview" &&
        h("p", { class: "fineprint" }, "Feed not connected yet: ", sources.feed.reason, "."),
    );

  const card = (item) => {
    const answered = item.status === "answered";
    const expired = item.status === "expired";
    return h(
      "article",
      {
        class: `card kind-${item.kind} sev-${item.severity}${answered || expired ? " is-done" : ""}`,
      },
      h(
        "div",
        { class: "card-top" },
        h("span", { class: "card-icon" }, icon(KIND_ICON[item.kind] ?? "bell", 16)),
        h("span", { class: "card-meta" }, labelFor(item), " · ", ago(item.created_at)),
        item.severity !== "info" && h("span", { class: `sev-pill sev-${item.severity}` }, item.severity),
      ),
      h("h3", { class: "card-title" }, item.title),
      item.body && h("p", { class: "card-body" }, item.body),
      item.kind === "question" && item.status === "pending" && questionActions(item),
      answered && item.answer && h("p", { class: "card-answer" }, icon("check", 14), "You answered: ", item.answer.answer),
      expired && h("p", { class: "card-answer muted" }, "This question expired."),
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
            "Why?",
          ),
        item.kind === "question" &&
          item.status === "pending" &&
          h("button", { class: "link-btn", type: "button", onclick: () => feed.dismiss(item.id).then(refresh) }, "Dismiss"),
      ),
      openWhy.has(item.id) && whyPanel(item),
    );
  };

  const questionActions = (item) => {
    const input = item.allow_free_text
      ? h("input", { class: "input", type: "text", placeholder: "Or answer in your own words", "aria-label": "Your answer" })
      : null;
    const send = (answer) => feed.answer(item.id, answer).then(refresh);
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
          h("button", { class: "btn", type: "submit" }, "Send"),
        ),
    );
  };

  const whyPanel = (item) => {
    const panel = h("div", { class: "why" }, h("p", { class: "muted" }, "Loading the reasons…"));
    if (!reasons.has(item.id)) reasons.set(item.id, feed.why(item.id));
    reasons
      .get(item.id)
      .then((explanation) => {
        panel.replaceChildren(
          h("p", { class: "why-rationale" }, explanation.rationale),
          explanation.basis?.length > 0 &&
            h(
              "ul",
              { class: "why-basis" },
              explanation.basis.map((b) => h("li", {}, h("span", { class: "basis-kind" }, b.kind), b.note ?? b.ref)),
            ),
        );
      })
      .catch((error) => {
        reasons.delete(item.id);
        panel.replaceChildren(h("p", { class: "error" }, String(error.message ?? error)));
      });
    return panel;
  };

  const refresh = () => feed.list().then(update);
  const update = (next) => {
    items = next;
    draw();
  };

  draw();
  return feed.subscribe(update);
}

function labelFor(item) {
  if (item.kind === "question") return "Question";
  if (item.kind === "brief") return "Brief";
  return "Notice";
}
