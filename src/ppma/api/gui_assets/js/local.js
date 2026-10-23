// Settings → Configure your model: the engine preference (#773). One card that says which engine
// PPMA tries first, whether it may switch to the other, and what the local model's technical state
// is right now. It reuses the proactivity page's dial (.dial, styles.css) so the two settings a
// thumb moves look and behave the same, keyboard included.
//
// The card renders; it never calls PPMA. model.js owns the state, the saves and the messages.

import { fill, h } from "./dom.js";
import { t } from "./i18n.js";
import { DIAL_MAX, DIAL_MIN, activityItems, dialPosition, preferredEngine } from "./preference.js";

/** The two named ends of the dial; the thumb may sit anywhere between them. */
const ENDS = [
  { position: DIAL_MIN, engine: "local", label: t("Local first") },
  { position: DIAL_MAX, engine: "api", label: t("API first") },
];

const END_LABEL = { local: t("Local first"), api: t("API first") };

// The fixed sentence every preference control carries (#773 §9): the dial decides the normal first
// pick, and it is not a permission. Never reword it per page: it is the same promise everywhere.
const SWITCH_NOTE = t(
  "If one engine fails or its answer isn't good enough, PPMA may switch to the other one. "
  + "What each engine may see is set separately.",
);

const LOCAL_STATUS = {
  not_installed: t("Not set up"),
  untested: t("Not checked yet"),
  works: t("Connected"),
  failing: t("Disconnected"),
  stopped: t("Stopped"),
};

const DEPLOYMENT = {
  managed: t("Installed by PPMA"),
  external: t("A service you run"),
};

/**
 * The preference card. `view` is the RoutingView PPMA answered, or null when PPMA is not connected
 * and nothing may be saved; `onChange` receives a RoutingUpdate to save.
 */
export function localCard(
  view,
  { busy = false, diagnostics = null, onChange = () => {}, message = null } = {},
) {
  const card = h("section", { class: "slot", "data-local-model": "" });
  const body = [
    h(
      "div",
      { class: "slot-head" },
      h(
        "div",
        {},
        h("h3", { class: "slot-title" }, t("Model preference")),
        h("p", { class: "slot-sub" }, t("Which engine PPMA tries first. The other one stays available.")),
      ),
    ),
  ];
  if (view === null) {
    body.push(h("p", { class: "hint" }, t("Connect PPMA to set which engine answers first.")));
    return fill(card, body);
  }

  const settings = view.settings ?? {};
  // A saved position the backend later refuses (a float, >100) shows at its nearest end here; the
  // save path still sends the owner's own integer, so the display never invents one.
  const position = dialPosition(settings.strictness) ?? DIAL_MAX;
  body.push(dialRow({ position, busy, onChange }));
  body.push(h("p", { class: "hint", "data-preference-note": "" }, SWITCH_NOTE));
  body.push(
    h(
      "label",
      { class: "check" },
      h("input", {
        type: "checkbox",
        checked: Boolean(settings.enabled),
        disabled: busy,
        "data-routing-enabled": "",
        onchange: (event) => onChange({ enabled: Boolean(event.target.checked) }),
      }),
      h(
        "span",
        {},
        h("span", { class: "slot-title" }, t("Also use the local model")),
        h("span", { class: "slot-sub block" }, t("Off: PPMA answers from the API engine only.")),
      ),
    ),
  );
  body.push(localStateRow(view.local));
  // What routing actually did, not what it is set to do (#773 §16). Absent when no routed reply has
  // happened yet or the counts were not readable: an empty line is better than a row of zeroes.
  const activity = activityItems(diagnostics);
  if (activity.length > 0) body.push(activityRow(activity));
  if (view.api_ready === false) {
    body.push(h("p", { class: "hint", "data-api-missing": "" },
      t("No API engine is configured, so PPMA cannot answer until you save one above.")));
  }
  if (view.migration_required) {
    body.push(
      h("div", { class: "note", "data-routing-migration": "" },
        h("strong", {}, t("Saved by an older PPMA. ")),
        t("The preference is shown in today's meaning. Save it to keep this setting.")),
      h("button", {
        class: "btn",
        type: "button",
        disabled: busy,
        "data-routing-save": "",
        onclick: () => onChange({}),
      }, t("Save this preference")),
    );
  }
  if (message) {
    body.push(h("p", { class: `message ${message.tone}`, "data-routing-message": "" }, message.text));
  }
  return fill(card, body);
}

/** The thumb, its two named ends and the sentence saying what the current position means. */
function dialRow({ position, busy, onChange }) {
  const thumb = h("input", {
    type: "range",
    id: "engine-preference",
    class: "dial-range",
    min: String(DIAL_MIN),
    max: String(DIAL_MAX),
    step: "1",
    value: String(position),
    "aria-label": t("Which engine PPMA tries first"),
    "aria-valuetext": ariaText(position),
    disabled: busy,
    // While the thumb moves only the shown end follows it: rebuilding the input mid-drag would
    // end the drag and lose the `change` that saves (the proactivity dial's rule, #820).
    oninput: (event) => followEnds(event.target.value, event.target),
    // A range input moves by arrow keys, Home and End as well as the pointer, so the dial keeps
    // whole numbers in 0-100 without a key handler of its own.
    onchange: (event) => {
      const saved = dialPosition(event.target.value);
      if (saved !== null) onChange({ strictness: saved });
    },
  });
  // Through the CSSOM: the page's CSP refuses inline style attributes.
  thumb.style.setProperty("--fill", `${position}%`);
  return h(
    "div",
    { class: "dial", "data-routing-dial": "" },
    thumb,
    h(
      "div",
      { class: "dial-stops is-pair" },
      ENDS.map((end) =>
        h("button", {
          type: "button",
          // The end the dial asks for is marked even from the middle: the summary beside it says
          // the same thing, and a thumb at 50 already reads as the API's (§10.3).
          class: `dial-stop${end.engine === preferredEngine(position) ? " is-current" : ""}`,
          "data-preference-end": String(end.position),
          "data-preference-engine": end.engine,
          disabled: busy,
          onclick: () => onChange({ strictness: end.position }),
        }, end.label)),
    ),
    h(
      "p",
      { class: "dial-summary", "data-preference-summary": "" },
      h("strong", {}, summaryEnd(position)),
      h("span", {}, summarySwitch(position)),
    ),
  );
}

/** Keep the fill, the marked end and the summary with the thumb, without a redraw. */
function followEnds(value, thumb) {
  const position = dialPosition(value);
  const scope = thumb?.closest?.(".dial");
  if (position === null || !scope) return;
  thumb.style.setProperty("--fill", `${position}%`);
  thumb.setAttribute("aria-valuetext", ariaText(position));
  scope.querySelectorAll?.("[data-preference-engine]").forEach((button) => {
    button.classList?.toggle("is-current", button.dataset.preferenceEngine === preferredEngine(position));
  });
  const end = scope.querySelector?.("[data-preference-summary] strong");
  if (end) end.textContent = summaryEnd(position);
  const rest = scope.querySelector?.("[data-preference-summary] span");
  if (rest) rest.textContent = summarySwitch(position);
}

/** The end the dial asks for, read aloud: "Local first", with no sentence punctuation. */
function ariaText(position) {
  const engine = preferredEngine(position);
  return engine === null ? String(position) : END_LABEL[engine];
}

/** "Local first." — the end the dial asks for, or the position when it has no engine. */
function summaryEnd(position) {
  const engine = preferredEngine(position);
  return engine === null ? "" : t("{end}. ", { end: END_LABEL[engine] });
}

/** Which engine answers when the preferred one fails. */
function summarySwitch(position) {
  return preferredEngine(position) === "local"
    ? t("If the local model fails, PPMA goes to the API engine.")
    : t("If the API engine fails, PPMA goes to the local model.");
}

/** The local model's state in the owner's words: a technical fact, never a verdict on quality. */
function localStateRow(local) {
  if (!local) return null;
  const status = LOCAL_STATUS[local.status] ?? local.status;
  const mode = DEPLOYMENT[local.deployment_mode];
  let sentence;
  if (!mode) sentence = t("No local model yet.");
  else if (local.model) sentence = t("{mode}: {status}, answering as {model}.", { mode, status, model: local.model });
  else sentence = t("{mode}: {status}.", { mode, status });
  return h(
    "div",
    { class: "field", "data-local-state": "" },
    h("span", { class: "field-label" }, t("Local model")),
    h("p", { class: "hint" }, sentence),
    local.detail ? h("p", { class: "hint", "data-local-detail": "" }, local.detail) : null,
  );
}

/** Counts of what routing did since PPMA started: how many answered, switched or failed, and why. */
function activityRow(items) {
  return h(
    "div",
    { class: "field", "data-routing-activity": "" },
    h("span", { class: "field-label" }, t("What PPMA did")),
    items.map((item) => h("p", { class: "hint" }, t(item.key, item.vars))),
  );
}
