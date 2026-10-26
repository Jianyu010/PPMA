// Settings → Proactivity (#820). How readily PPMA acts on its own: five stops from Off (PPMA only
// answers what you ask) to Eager (it moves every open matter forward). The counts under the dial
// say what PPMA did in the last week, so you can see what the dial changes.

import { PpmaError, proactivity, sources } from "./client.js";
import { fill, h } from "./dom.js";
import { renderInterruptions } from "./interruptions.js";
import { t, tn, tx } from "./i18n.js";

const NAMES = { off: t("Off"), quiet: t("Quiet"), balanced: t("Balanced"), active: t("Active"), eager: t("Eager") };

const COUNTS = ["asks", "notifications", "actions", "missions", "held"];

/** The label under a count: one at 1, many otherwise. */
function countLabel(key, n) {
  if (key === "asks") return tn(n, "question", "questions");
  if (key === "notifications") return tn(n, "note", "notes");
  if (key === "actions") return tn(n, "action in apps", "actions in apps");
  if (key === "missions") return tn(n, "mission", "missions");
  return tn(n, "held by the dial", "held by the dial");
}

export function renderProactivity(root) {
  const budgetRoot = h("section", { class: "slot", "data-interruptions": "" });
  const state = { setting: null, index: 2, busy: false, message: null };

  const levels = () => state.setting?.levels ?? [];
  const indexOf = (value) => {
    const found = levels().findIndex((stop) => stop.value === value);
    return found < 0 ? 2 : found;
  };

  const load = async () => {
    try {
      state.setting = await proactivity.get();
      state.index = indexOf(state.setting.value);
    } catch (error) {
      state.message = { tone: "error", text: describe(error) };
    }
    draw();
  };

  const save = async (index) => {
    const stop = levels()[index];
    if (!stop || stop.value === state.setting?.value) return;
    state.busy = true;
    state.message = null;
    draw();
    try {
      state.setting = await proactivity.set(stop.value);
      state.index = indexOf(state.setting.value);
      state.message = { tone: "ok", text: t("Proactivity is now {level}.", { level: NAMES[state.setting.level] ?? state.setting.level }) };
    } catch (error) {
      state.index = indexOf(state.setting?.value);
      state.message = { tone: "error", text: describe(error) };
    }
    state.busy = false;
    draw();
  };

  const draw = () => {
    if (!state.setting && !state.message) {
      fill(root, h("p", { class: "panel-intro" }, t("Reading how proactive PPMA is…")));
      return;
    }
    const setting = state.setting;
    const live = sources.proactivity.mode === "live";
    fill(
      root,
      h("p", { class: "panel-intro" }, t("How readily PPMA acts on its own. PPMA always answers what you ask, at every setting.")),
      !live &&
        h("div", { class: "note" }, ...tx("{label}PPMA isn't connected ({reason}), so nothing is saved.", { label: h("strong", {}, t("Preview. ")), reason: sources.proactivity.reason })),
      setting &&
        h(
          "section",
          { class: "slot", "data-proactivity": "setting" },
          h("h3", { class: "slot-title" }, t("Proactivity")),
          h(
            "div",
            { class: "dial" },
            h("input", {
              type: "range",
              id: "proactivity-dial",
              class: "dial-range",
              min: "0",
              max: String(levels().length - 1),
              step: "1",
              value: String(state.index),
              "aria-label": t("How proactive PPMA is"),
              disabled: state.busy || !live,
              // While the thumb moves, only the shown stop follows it: rebuilding the input
              // mid-drag would end the drag and lose the `change` that saves.
              oninput: (event) => {
                state.index = Number(event.target.value);
                follow();
              },
              onchange: (event) => save(Number(event.target.value)),
            }),
            h(
              "div",
              { class: "dial-stops" },
              levels().map((stop, index) =>
                h(
                  "button",
                  {
                    type: "button",
                    class: `dial-stop${index === state.index ? " is-current" : ""}`,
                    "data-level": stop.level,
                    disabled: state.busy || !live,
                    onclick: () => {
                      state.index = index;
                      save(index);
                    },
                  },
                  NAMES[stop.level] ?? stop.level,
                ),
              ),
            ),
          ),
          h("p", { class: "dial-summary", "data-proactivity-summary": "" }, h("strong", { "data-summary-name": "" }), h("span", { "data-summary-text": "" })),
          h("h4", { class: "dial-counts-title" }, t("In the last {n} days", { n: setting.window_days })),
          h(
            "div",
            { class: "dial-counts", "data-proactivity-counts": "" },
            COUNTS.map((key) => {
              const count = setting.counts?.[key] ?? 0;
              return h(
                "div",
                { class: `dial-count${key === "held" ? " is-held" : ""}`, "data-count": key },
                h("span", { class: "dial-count-value" }, String(count)),
                h("span", { class: "dial-count-label" }, countLabel(key, count)),
              );
            }),
          ),
        ),
      budgetRoot,
      state.message && h("p", { class: `message ${state.message.tone}`, "data-proactivity-message": "" }, state.message.text),
    );
    follow();
  };

  /** Show the stop at `state.index` without rebuilding anything: the track's fill, the stop
   * names, the summary and the value read aloud. */
  const follow = () => {
    const shown = levels()[state.index];
    const name = shown ? (NAMES[shown.level] ?? shown.level) : "";
    const input = root.querySelector("#proactivity-dial");
    if (input) {
      // Through the CSSOM: the page's CSP refuses inline style attributes.
      const fillTo = (state.index / Math.max(1, levels().length - 1)) * 100;
      input.style.setProperty("--fill", `${fillTo}%`);
      input.setAttribute("aria-valuetext", name);
    }
    root.querySelectorAll(".dial-stop").forEach((button, index) => {
      button.classList.toggle("is-current", index === state.index);
    });
    const label = root.querySelector("[data-summary-name]");
    if (label) label.textContent = shown ? t("{level}. ", { level: name }) : "";
    const text = root.querySelector("[data-summary-text]");
    // PPMA's five summaries are the fixed sentences client.js lists, so the catalog has them.
    if (text) text.textContent = shown?.summary ? t(shown.summary) : "";
  };

  draw();
  load();
  renderInterruptions(budgetRoot);
}

function describe(error) {
  if (error instanceof PpmaError) return error.message;
  return String(error?.message ?? error);
}
