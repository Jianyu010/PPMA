// Settings → Privacy (#433): what may reach each app, how sensitive each event is, and what each
// engine may see (ADR-0033). Until the ask-once inbox (#286) exists, the pending flows are asked
// here. Clearances and labels are the owner's routes of the north contract; engine trust is
// HyperAgent's local settings (/_local/engines/{slot}/trust). The page is the owner (ADR-0030).

import { engines, flow, PpmaError, sources } from "./client.js";
import { ago, fill, h } from "./dom.js";

export const LABELS = ["health", "financial", "personal"];
const ALL_LABELS = [...LABELS, "general"];

const LABEL_TEXT = {
  health: "health details",
  financial: "financial details",
  personal: "personal details",
  general: "general information",
};

// A label this page does not know yet (enums are extensible, ADR-0024) shows as its value.
const labelText = (label) => LABEL_TEXT[label] ?? String(label);

const LEVEL_TEXT = { full: "Allowed", deny: "Never", ask: "Ask me" };

const TRUST_TEXT = {
  local: "Local: runs on this computer, nothing leaves it",
  "approved-cloud": "Approved cloud: a vendor with a no-retention agreement",
  cloud: "Cloud: any other vendor",
};

const SLOT_TEXT = { main: "Main agent", system1: "System-1 model" };

/** "Allow health details in Calendar?" — the ask-once question of one pending flow. */
export function question(pending, appName) {
  return `Allow ${labelText(pending.label)} in ${appName(pending.target)}?`;
}

export function renderPrivacy(root) {
  const state = {
    loaded: false,
    policy: { clearances: [], labels: [], pending: [] },
    types: [],
    engines: [],
    busy: null,
    message: null,
    draft: { label: "health", target: "", level: "full" },
    trust: {},
  };

  const appNames = () => {
    const names = new Map();
    for (const row of state.types) names.set(row.app, row.app_name);
    return names;
  };
  const appName = (app) => appNames().get(app) ?? app;

  const load = async () => {
    try {
      // The policy read is the area's probe: only after it is the area live or preview.
      state.policy = await flow.get();
      state.types = await flow.eventTypes().catch(() => []);
    } catch (error) {
      state.message = { area: "flow", tone: "error", text: describe(error) };
    }
    try {
      state.engines = (await engines.list()).filter((view) => view.kind);
    } catch {
      state.engines = [];
    }
    state.loaded = true;
    draw();
  };

  const draw = () => {
    if (!state.loaded) {
      fill(root, h("p", { class: "panel-intro" }, "Reading your privacy settings…"));
      return;
    }
    fill(
      root,
      h(
        "p",
        { class: "panel-intro" },
        "PPMA learns from every app you link. What it passes on is up to you: no app gets your health, financial or personal details until you allow it.",
      ),
      messageFor("flow"),
      sources.flow.mode === "preview" &&
        h("div", { class: "note" }, h("strong", {}, "Preview. "), "PPMA isn't connected (", sources.flow.reason, "), so nothing here can be changed."),
      pendingSection(),
      clearancesSection(),
      labelsSection(),
      enginesSection(),
    );
  };

  const messageFor = (area) =>
    state.message?.area === area ? h("p", { class: `message ${state.message.tone}` }, state.message.text) : null;

  // --------------------------------------------------------------- pending flows (ask once)

  const pendingSection = () => {
    const pending = state.policy.pending;
    return h(
      "section",
      { class: "slot", "data-privacy": "pending" },
      h("h3", { class: "slot-title" }, "Questions for you"),
      pending.length === 0
        ? h("p", { class: "slot-sub" }, "Nothing is waiting. When PPMA holds something back because you haven't decided, it asks here.")
        : h("p", { class: "slot-sub" }, "PPMA held these back until you decide. Your answer applies from now on."),
      pending.map((item) =>
        h(
          "div",
          { class: "ask-row", "data-pending": `${item.label}/${item.target}` },
          h("p", { class: "ask-title" }, question(item, appName)),
          h(
            "p",
            { class: "hint" },
            `${item.held} ${item.held === 1 ? "action" : "actions"} held (latest: ${item.example}, ${ago(item.last_held_at)}).`,
          ),
          h(
            "div",
            { class: "row" },
            h("button", { class: "btn btn-primary", type: "button", disabled: state.busy !== null, onclick: () => answer(item, "full") }, "Allow fully"),
            h("button", { class: "btn", type: "button", disabled: state.busy !== null, onclick: () => answer(item, "deny") }, "Never"),
          ),
        ),
      ),
      messageFor("pending"),
    );
  };

  const answer = (item, level) =>
    run("pending", () => flow.setClearance(item.label, item.target, level), () =>
      level === "full"
        ? `${appName(item.target)} may now receive ${labelText(item.label)}.`
        : `${appName(item.target)} will never receive ${labelText(item.label)}.`,
    );

  // --------------------------------------------------------------- clearances

  const targets = () => {
    const ids = new Set([...appNames().keys()]);
    for (const row of state.policy.clearances) ids.add(row.target);
    for (const row of state.policy.pending) ids.add(row.target);
    return [...ids].sort();
  };

  const levelSelect = (current, onchange, label) =>
    h(
      "select",
      { class: "input compact", "aria-label": label, disabled: state.busy !== null, onchange: (event) => onchange(event.target.value) },
      ["full", "deny", "ask"].map((level) => h("option", { value: level, selected: level === current }, LEVEL_TEXT[level])),
    );

  const clearancesSection = () => {
    const rows = state.policy.clearances;
    const draft = state.draft;
    const choices = targets();
    if (!draft.target && choices.length) draft.target = choices[0];
    return h(
      "section",
      { class: "slot", "data-privacy": "clearances" },
      h("h3", { class: "slot-title" }, "What each app may receive"),
      h("p", { class: "slot-sub" }, "General information goes to every app, and what came from an app may always go back to it."),
      rows.length === 0
        ? h("p", { class: "hint" }, "No choices yet.")
        : h(
            "div",
            { class: "rule-list" },
            rows.map((row) =>
              h(
                "div",
                { class: "rule", "data-clearance": `${row.label}/${row.target}` },
                h("span", {}, capital(labelText(row.label)), " → ", h("strong", {}, appName(row.target))),
                levelSelect(row.level, (level) => setClearance(row.label, row.target, level), `${row.label} to ${row.target}`),
              ),
            ),
          ),
      choices.length > 0 &&
        h(
          "div",
          { class: "rule add-rule" },
          h(
            "select",
            { class: "input compact", "aria-label": "Information", onchange: (event) => { draft.label = event.target.value; } },
            LABELS.map((label) => h("option", { value: label, selected: label === draft.label }, capital(labelText(label)))),
          ),
          h(
            "select",
            { class: "input compact", "aria-label": "App", onchange: (event) => { draft.target = event.target.value; } },
            choices.map((app) => h("option", { value: app, selected: app === draft.target }, appName(app))),
          ),
          h(
            "select",
            { class: "input compact", "aria-label": "Choice", onchange: (event) => { draft.level = event.target.value; } },
            ["full", "deny"].map((level) => h("option", { value: level, selected: level === draft.level }, LEVEL_TEXT[level])),
          ),
          h("button", { class: "btn", type: "button", disabled: state.busy !== null, onclick: () => setClearance(draft.label, draft.target, draft.level) }, "Add"),
        ),
      messageFor("clearances"),
    );
  };

  const setClearance = (label, target, level) =>
    run("clearances", () => flow.setClearance(label, target, level), () =>
      level === "ask"
        ? `PPMA will ask before ${labelText(label)} reach ${appName(target)}.`
        : level === "full"
          ? `${appName(target)} may receive ${labelText(label)}.`
          : `${appName(target)} will never receive ${labelText(label)}.`,
    );

  // --------------------------------------------------------------- event-type labels

  const labelsSection = () => {
    const owner = new Map(state.policy.labels.map((row) => [row.type, row.sensitivity]));
    return h(
      "section",
      { class: "slot", "data-privacy": "labels" },
      h("h3", { class: "slot-title" }, "How sensitive each event is"),
      h("p", { class: "slot-sub" }, "Each app says how sensitive its events are. Change one if you see it differently; an unlabelled event counts as health, financial and personal at once."),
      state.types.length === 0
        ? h("p", { class: "hint" }, "No linked app has declared its events yet.")
        : h(
            "div",
            { class: "rule-list" },
            state.types.map((row) => {
              const current = owner.get(row.type) ?? row.declared;
              return h(
                "div",
                { class: "rule", "data-label": row.type },
                h(
                  "span",
                  {},
                  h("strong", {}, row.app_name),
                  " · ",
                  h("span", { class: "mono" }, row.type),
                  h("span", { class: "rule-sub" }, row.description, owner.has(row.type) ? " (your choice)" : row.declared ? " (as the app says)" : " (unlabelled)"),
                ),
                h(
                  "select",
                  {
                    class: "input compact",
                    "aria-label": `Sensitivity of ${row.type}`,
                    disabled: state.busy !== null,
                    onchange: (event) => setLabel(row.type, event.target.value),
                  },
                  current === null && h("option", { value: "", selected: true, disabled: true }, "Unlabelled"),
                  ALL_LABELS.map((label) => h("option", { value: label, selected: label === current }, capital(label))),
                ),
              );
            }),
          ),
      messageFor("labels"),
    );
  };

  const setLabel = (type, sensitivity) =>
    run("labels", () => flow.setLabel(type, sensitivity), () => `${type} now counts as ${sensitivity}.`);

  // --------------------------------------------------------------- engine trust

  const enginesSection = () =>
    h(
      "section",
      { class: "slot", "data-privacy": "engines" },
      h("h3", { class: "slot-title" }, "What your AI engines may see"),
      h(
        "p",
        { class: "slot-sub" },
        "PPMA never sends an engine what it isn't cleared for. A new engine counts as cloud and sees only general information. Only you can say an engine is local: PPMA never guesses it from an address.",
      ),
      state.engines.length === 0
        ? h("p", { class: "hint" }, sources.engines.mode === "live" ? "No engine is configured yet (Configure your model)." : "HyperAgent isn't connected, so engine trust can't be shown.")
        : state.engines.map(engineCard),
      messageFor("engines"),
    );

  const engineCard = (view) => {
    const draft = (state.trust[view.slot] ??= {
      trust: view.trust_source === "owner" ? view.trust : "",
      cleared: new Set(view.cleared),
    });
    const level = draft.trust || null;
    return h(
      "div",
      { class: "engine-trust", "data-engine-trust": view.slot },
      h("p", { class: "ask-title" }, SLOT_TEXT[view.slot] ?? view.slot, h("span", { class: "rule-sub" }, `${view.kind}${view.model ? ` · ${view.model}` : ""}`)),
      h(
        "label",
        { class: "field" },
        h("span", { class: "field-label" }, "Trust"),
        h(
          "select",
          {
            class: "input",
            disabled: state.busy !== null,
            onchange: (event) => {
              draft.trust = event.target.value;
              draft.cleared = new Set(defaultsFor(draft.trust, view));
              draw();
            },
          },
          h("option", { value: "", selected: !level }, view.trust_source === "default" ? `PPMA's default (${view.trust})` : "PPMA's default"),
          Object.entries(TRUST_TEXT).map(([value, text]) => h("option", { value, selected: value === level }, text)),
        ),
      ),
      h(
        "div",
        { class: "label-checks" },
        LABELS.map((label) =>
          h(
            "label",
            { class: "check" },
            h("input", {
              type: "checkbox",
              checked: draft.cleared.has(label),
              disabled: state.busy !== null || !level,
              onchange: (event) => {
                if (event.target.checked) draft.cleared.add(label);
                else draft.cleared.delete(label);
              },
            }),
            h("span", {}, `May see ${labelText(label)}`),
          ),
        ),
      ),
      h(
        "div",
        { class: "row" },
        h("button", { class: "btn btn-primary", type: "button", disabled: state.busy !== null, onclick: () => saveTrust(view.slot) }, state.busy === `engines` ? "Saving…" : "Save"),
      ),
    );
  };

  const saveTrust = (slot) => {
    const draft = state.trust[slot];
    const change = draft.trust ? { trust: draft.trust, cleared: [...draft.cleared].sort() } : { trust: null };
    return run(
      "engines",
      async () => {
        const view = await engines.setTrust(slot, change);
        state.engines = state.engines.map((item) => (item.slot === slot ? view : item));
        delete state.trust[slot];
        return view;
      },
      (view) =>
        `${SLOT_TEXT[slot]}: ${view.trust}${view.cleared.length ? `, may see ${view.cleared.join(", ")}` : ", general information only"}.`,
      { reload: false },
    );
  };

  // --------------------------------------------------------------- shared

  const run = async (area, action, success, { reload = true } = {}) => {
    state.busy = area;
    state.message = null;
    draw();
    try {
      const result = await action();
      if (reload) state.policy = await flow.get();
      state.message = { area, tone: "ok", text: success(result) };
    } catch (error) {
      state.message = { area, tone: "error", text: describe(error) };
    }
    state.busy = null;
    draw();
  };

  draw();
  load();
}

/** The cleared labels a trust level starts with (ports.trust.DEFAULT_CLEARED). */
function defaultsFor(level, view) {
  if (level === "local") return LABELS;
  if (level === "approved-cloud") return ["personal"];
  if (level === "cloud") return [];
  return view.trust_source === "default" ? view.cleared : [];
}

function capital(text) {
  text = String(text ?? "");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function describe(error) {
  if (error instanceof PpmaError) return error.message;
  return String(error?.message ?? error);
}
