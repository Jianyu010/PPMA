// Settings → Privacy (#433): what may reach each app, how sensitive each event is, and what each
// engine may see (ADR-0033). Until the ask-once inbox (#286) exists, the pending flows are asked
// here. Clearances and labels are the owner's routes of the north contract; engine trust is
// HyperAgent's local settings (/_local/engines/{slot}/trust). The page is the owner (ADR-0030).

import { engines, flow, PpmaError, sources, writeScope } from "./client.js";
import { ago, fill, h } from "./dom.js";
import { listOf, t, tn, tx } from "./i18n.js";
import { renderFilters } from "./filters.js";
import { busyLabel, spinner } from "./pending.js";

export const LABELS = ["health", "financial", "personal"];
const ALL_LABELS = [...LABELS, "general"];

const LABEL_TEXT = {
  health: t("health details"),
  financial: t("financial details"),
  personal: t("personal details"),
  general: t("general information"),
};

// A label this page does not know yet (enums are extensible, ADR-0024) shows as its value.
const labelText = (label) => LABEL_TEXT[label] ?? String(label);

const LEVEL_TEXT = { full: t("Allowed"), deny: t("Never"), ask: t("Ask me") };

// The options of an event's kind: what PPMA learns from it is this kind of detail.
const KIND_TEXT = {
  health: t("Health details"),
  financial: t("Financial details"),
  personal: t("Personal details"),
  general: t("Nothing sensitive"),
};

const TRUST_TEXT = {
  local: t("Local: runs on this computer, nothing leaves it"),
  "approved-cloud": t("Approved cloud: a vendor with a no-retention agreement"),
  cloud: t("Cloud: any other vendor"),
};

// A trust level in a sentence ("PPMA's default (cloud)"); an unknown one shows as it came.
const TRUST_NAME = { local: t("local"), "approved-cloud": t("approved-cloud"), cloud: t("cloud") };
const trustName = (trust) => TRUST_NAME[trust] ?? trust;

const SLOT_TEXT = { main: t("Main agent"), system1: t("System-1 model") };

// The kind of information, as the sentence "your … information" reads it.
const INFO_TEXT = { health: t("health"), financial: t("financial"), personal: t("personal"), general: t("general") };
const infoText = (label) => INFO_TEXT[label] ?? String(label);

/** The pending flows of one target app, in the label order of the page. */
export function groupPending(pending) {
  const order = (label) => (ALL_LABELS.includes(label) ? ALL_LABELS.indexOf(label) : ALL_LABELS.length);
  const byTarget = new Map();
  for (const item of pending) {
    if (!byTarget.has(item.target)) byTarget.set(item.target, []);
    byTarget.get(item.target).push(item);
  }
  return [...byTarget].map(([target, items]) => ({ target, items: items.sort((a, b) => order(a.label) - order(b.label)) }));
}

/** "Let PPMA use your health and financial information when acting in Calendar?" — the direction is
 * PPMA's own information going into commands for the app, not the app reading it. */
export function question(labels, app) {
  return t("Let PPMA use your {what} information when acting in {app}?", {
    what: listOf(labels.map(infoText), "and"),
    app,
  });
}

export function renderPrivacy(root) {
  const state = {
    loaded: false,
    policy: { clearances: [], labels: [], pending: [] },
    types: [],
    engines: [],
    scope: { apps: [] },
    busy: null,
    // The choice on its way (#739): its select shows it, with a spinner, until the save answers.
    choosing: null,
    message: null,
    draft: { label: "health", target: "", level: "full" },
    trust: {},
  };
  // What PPMA holds back (#1149) keeps its own state; each draw only places it.
  const filters = h("section", { class: "slot", "data-privacy": "filters" });
  renderFilters(filters);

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
    state.scope = (await writeScope.get().catch(() => null)) ?? { apps: [] };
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
      fill(root, h("p", { class: "panel-intro" }, t("Reading your privacy settings…")));
      return;
    }
    fill(
      root,
      h(
        "p",
        { class: "panel-intro" },
        t("PPMA learns from every app you link. What it learns from an event is a kind of detail: health, financial or personal. No other app, and no AI engine, gets those details until you allow it."),
      ),
      messageFor("flow"),
      sources.flow.mode === "preview" &&
        h("div", { class: "note" }, ...tx("{label}PPMA isn't connected ({reason}), so nothing here can be changed.", { label: h("strong", {}, t("Preview. ")), reason: sources.flow.reason })),
      warningsSection(),
      pendingSection(),
      clearancesSection(),
      changesSection(),
      labelsSection(),
      filters,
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
      h("h3", { class: "slot-title" }, t("Questions for you")),
      pending.length === 0
        ? h("p", { class: "slot-sub" }, t("Nothing is waiting. When PPMA holds something back because you haven't decided, it asks here."))
        : h("p", { class: "slot-sub" }, t("PPMA held these back until you decide. Your answer applies from now on.")),
      groupPending(pending).map((group) => {
        const name = appName(group.target);
        const several = group.items.length > 1;
        const held = group.items.reduce((sum, item) => sum + item.held, 0);
        const latest = group.items.reduce((a, b) => (a.last_held_at >= b.last_held_at ? a : b));
        const types = [...new Set(group.items.map((item) => item.example))].sort();
        const busy = state.busy !== null;
        const all = listOf(group.items.map((item) => infoText(item.label)), "and");
        return h(
          "div",
          { class: "ask-row", "data-pending": group.target },
          h("p", { class: "ask-title" }, question(group.items.map((item) => item.label), name)),
          h(
            "p",
            { class: "hint" },
            tn(
              held,
              "{name} doesn't read your data and nothing is sent to it now. PPMA held back commands for {name} {n} time (latest: {types}, {when}) because they would draw on this information.",
              "{name} doesn't read your data and nothing is sent to it now. PPMA held back commands for {name} {n} times (latest: {types}, {when}) because they would draw on this information.",
              { name, types: listOf(types, "and"), when: ago(latest.last_held_at) },
            ),
          ),
          several &&
            group.items.map((item) =>
              h(
                "div",
                { class: "row", "data-pending": `${item.label}/${item.target}` },
                h("span", {}, t("Your {what} information", { what: infoText(item.label) })),
                h("button", { class: "btn", type: "button", "aria-label": t("Allow PPMA to use your {what} information in {app}", { what: infoText(item.label), app: name }), disabled: busy, onclick: () => answer([item], "full") }, t("Allow")),
                h("button", { class: "btn", type: "button", "aria-label": t("Never let PPMA use your {what} information in {app}", { what: infoText(item.label), app: name }), disabled: busy, onclick: () => answer([item], "deny") }, t("Never")),
              ),
            ),
          h(
            "div",
            { class: "row" },
            h("button", { class: "btn btn-primary", type: "button", "aria-label": t("Allow PPMA to use your {what} information in {app}", { what: all, app: name }), disabled: busy, onclick: () => answer(group.items, "full") }, several ? t("Allow all") : t("Allow")),
            h("button", { class: "btn", type: "button", "aria-label": t("Never let PPMA use your {what} information in {app}", { what: all, app: name }), disabled: busy, onclick: () => answer(group.items, "deny") }, several ? t("Never for all") : t("Never")),
          ),
        );
      }),
      messageFor("pending"),
    );
  };

  const answer = (items, level) => {
    const name = appName(items[0].target);
    const what = listOf(items.map((item) => infoText(item.label)), "and");
    return run(
      "pending",
      async () => {
        try {
          for (const item of items) await flow.setClearance(item.label, item.target, level);
        } finally {
          // A failure partway leaves the earlier labels set: show the card as it now stands.
          state.policy = await flow.get().catch(() => state.policy);
        }
      },
      () =>
        level === "full"
          ? t("PPMA may now use your {what} information when acting in {app}.", { what, app: name })
          : t("PPMA will never use your {what} information when acting in {app}.", { what, app: name }),
      { reload: false },
    );
  };

  // --------------------------------------------------------------- warnings

  // What the linked apps' events carry: an event type's owner label, else the app's, else every
  // sensitive label (ADR-0033 decision 1). general carries nothing.
  const carried = () => {
    const owner = new Map(state.policy.labels.map((row) => [row.type, row.sensitivity]));
    const byLabel = new Map();
    for (const row of state.types) {
      const label = owner.get(row.type) ?? row.declared;
      for (const each of label === null || label === undefined ? LABELS : label === "general" ? [] : [label]) {
        if (!byLabel.has(each)) byLabel.set(each, new Set());
        byLabel.get(each).add(row.app_name);
      }
    }
    return byLabel;
  };

  const warningsSection = () => {
    const byLabel = carried();
    const lines = [];
    for (const view of state.engines) {
      const blocked = [...byLabel.keys()].filter((label) => !view.cleared.includes(label));
      if (blocked.length === 0) continue;
      const apps = new Set(blocked.flatMap((label) => [...byLabel.get(label)]));
      const engine = SLOT_TEXT[view.slot] ?? view.slot;
      const sees = view.cleared.length === 0
        ? t("{engine} may see only general information, ", { engine })
        : t("{engine} may not see {labels}, ", { engine, labels: listOf(blocked.map(labelText), "or") });
      lines.push(
        h(
          "p",
          {},
          h("strong", {}, sees),
          t("so PPMA can't think about what {apps} {verb} it. Allow more under What your AI engines may see, or mark those events as nothing sensitive.", {
            apps: listOf([...apps].sort(), "and"),
            verb: tn(apps.size, "tells", "tell"),
          }),
        ),
      );
    }
    // An event type is unsaid when neither its app nor the owner labelled it. An app is named as
    // a whole only when none of its types is labelled; otherwise "some events of" it.
    const owned = new Set(state.policy.labels.map((l) => l.type));
    const byApp = new Map();
    for (const row of state.types) {
      const tally = byApp.get(row.app_name) ?? { all: 0, unsaid: 0 };
      tally.all += 1;
      if (!row.declared && !owned.has(row.type)) tally.unsaid += 1;
      byApp.set(row.app_name, tally);
    }
    const whole = [...byApp].filter(([, tally]) => tally.unsaid > 0 && tally.unsaid === tally.all).map(([name]) => name).sort();
    const partly = [...byApp].filter(([, tally]) => tally.unsaid > 0 && tally.unsaid < tally.all).map(([name]) => t("some events of {app}", { app: name })).sort();
    const named = [...whole, ...partly];
    const singular = named.length === 1 && partly.length === 0;
    const sentence = singular
      ? t("{names} doesn't say how sensitive its events are, so PPMA treats those events as health, financial and personal details at once.", { names: listOf(named, "and") })
      : t("{names} don't say how sensitive they are, so PPMA treats those events as health, financial and personal details at once.", { names: listOf(named, "and") });
    if (named.length > 0)
      lines.push(
        h(
          "p",
          {},
          capital(sentence),
        ),
      );
    return lines.length === 0 ? null : h("div", { class: "note warning", "data-privacy": "warnings" }, lines);
  };

  // --------------------------------------------------------------- clearances (the app grid)

  const targets = () => {
    const ids = new Set([...appNames().keys()]);
    for (const row of state.policy.clearances) ids.add(row.target);
    for (const row of state.policy.pending) ids.add(row.target);
    return [...ids].sort((a, b) => appName(a).localeCompare(appName(b)));
  };

  // The grid's columns: the three sensitive labels, plus any this page does not know yet.
  const columns = () => {
    const seen = new Set(LABELS);
    for (const row of [...state.policy.clearances, ...state.policy.pending]) if (row.label !== "general") seen.add(row.label);
    return [...seen];
  };

  const levelSelect = (current, onchange, label, key) => {
    const shown = state.choosing?.key === key ? state.choosing.value : current;
    return [
      h(
        "select",
        { class: `input compact level-${shown}`, "aria-label": label, disabled: state.busy !== null, onchange: (event) => onchange(event.target.value) },
        ["ask", "full", "deny"].map((level) => h("option", { value: level, selected: level === shown }, LEVEL_TEXT[level])),
      ),
      state.choosing?.key === key && spinner(),
    ];
  };

  const clearancesSection = () => {
    const level = new Map(state.policy.clearances.map((row) => [`${row.label}/${row.target}`, row.level]));
    const held = new Map(state.policy.pending.map((row) => [`${row.label}/${row.target}`, row.held]));
    const apps = targets();
    const labels = columns();
    return h(
      "section",
      { class: "slot", "data-privacy": "clearances" },
      h("h3", { class: "slot-title" }, t("What PPMA may use in each app")),
      h(
        "p",
        { class: "slot-sub" },
        t("May PPMA use this kind of information when acting in this app? General information, and anything an app told PPMA itself, always go back to that app."),
      ),
      apps.length === 0
        ? h("p", { class: "hint grid-empty" }, t("No app is linked yet."))
        : grid(
            labels.length,
            h("span", { class: "grid-head" }),
            labels.map((label) => h("span", { class: "grid-head" }, capital(LABEL_TEXT[label] ? infoText(label) : labelText(label)))),
            apps.map((app) => [
              h("strong", { class: "grid-app" }, appName(app)),
              labels.map((label) => {
                const key = `${label}/${app}`;
                return h(
                  "span",
                  { class: "grid-cell", "data-clearance": key },
                  levelSelect(level.get(key) ?? "ask", (next) => setClearance(label, app, next), t("PPMA using your {what} information in {app}", { what: infoText(label), app: appName(app) }), `clearance:${key}`),
                  held.has(key) && h("span", { class: "held" }, t("{n} held", { n: held.get(key) })),
                );
              }),
            ]),
          ),
      messageFor("clearances"),
    );
  };

  const setClearance = (label, target, level) =>
    run("clearances", () => flow.setClearance(label, target, level), () =>
      level === "ask"
        ? t("PPMA will ask before using your {what} information in {app}.", { what: infoText(label), app: appName(target) })
        : level === "full"
          ? t("PPMA may use your {what} information when acting in {app}.", { what: infoText(label), app: appName(target) })
          : t("PPMA will never use your {what} information when acting in {app}.", { what: infoText(label), app: appName(target) }),
    { choosing: { key: `clearance:${label}/${target}`, value: level } });

  // --------------------------------------------------------------- what PPMA may change (ADR-0037 A2)

  // The targets an app reports (a calendar app: each calendar), grouped by what they belong to
  // (the account). Every one is off until the owner switches it on; PPMA's own is always on.
  const changesSection = () => {
    const apps = (state.scope.apps ?? []).filter((row) => row.targets.length > 0);
    return h(
      "section",
      { class: "slot", "data-privacy": "changes" },
      h("h3", { class: "slot-title" }, t("What PPMA may change")),
      h(
        "p",
        { class: "slot-sub" },
        t("PPMA can always change what it made itself, such as its own calendar. Switch a calendar on and PPMA may also move and add events there; deleting one still asks you first. Everything is off until you switch it on."),
      ),
      apps.length === 0
        ? h("p", { class: "hint" }, t("No linked app has anything PPMA could be allowed to change yet."))
        : apps.map((row) => {
            const groups = new Map();
            for (const target of row.targets) {
              const key = target.group || "";
              if (!groups.has(key)) groups.set(key, []);
              groups.get(key).push(target);
            }
            return h(
              "div",
              { class: "rule-group", "data-changes": row.app },
              h("h4", { class: "rule-group-title" }, appName(row.app)),
              [...groups].map(([group, targets]) =>
                h(
                  "div",
                  { class: "rule-group", "data-changes-group": group },
                  h("p", { class: "rule-sub" }, group || t("Other")),
                  targets.map((target) => changeRow(row.app, target)),
                ),
              ),
            );
          }),
      messageFor("changes"),
    );
  };

  const changeRow = (app, target) => {
    const key = `change:${app}/${target.id}`;
    const choosing = state.choosing?.key === key;
    const on = choosing ? state.choosing.value : target.allowed;
    return h(
      "label",
      { class: "check rule", "data-change": target.id },
      h("input", {
        type: "checkbox",
        checked: on,
        disabled: state.busy !== null,
        "aria-label": t("Let PPMA change events in {calendar}", { calendar: target.title }),
        onchange: (event) => setChange(app, target, event.target.checked),
      }),
      h("span", {}, target.title, h("span", { class: "rule-sub" }, on ? t("PPMA may change events here") : t("PPMA only looks"))),
      choosing && spinner(),
    );
  };

  const setChange = (app, target, allowed) =>
    run(
      "changes",
      async () => {
        try {
          await writeScope.set(app, target.id, allowed);
        } finally {
          state.scope = (await writeScope.get().catch(() => null)) ?? state.scope;
        }
      },
      () =>
        allowed
          ? t("PPMA may now change events in {calendar}.", { calendar: target.title })
          : t("PPMA will only look at {calendar}.", { calendar: target.title }),
      { reload: false, choosing: { key: `change:${app}/${target.id}`, value: allowed } },
    );

  // --------------------------------------------------------------- event-type labels

  const labelsSection = () => {
    const owner = new Map(state.policy.labels.map((row) => [row.type, row.sensitivity]));
    const byApp = new Map();
    for (const row of state.types) {
      if (!byApp.has(row.app_name)) byApp.set(row.app_name, []);
      byApp.get(row.app_name).push(row);
    }
    return h(
      "section",
      { class: "slot", "data-privacy": "labels" },
      h("h3", { class: "slot-title" }, t("What kind of information each event is")),
      h(
        "p",
        { class: "slot-sub" },
        t("What PPMA learns from an event is that kind of detail, wherever it goes next. Each app says what its events are; change one if you see it differently."),
      ),
      state.types.length === 0
        ? h("p", { class: "hint" }, t("No linked app has declared its events yet."))
        : [...byApp].map(([name, rows]) =>
            h(
              "div",
              { class: "rule-group" },
              h("h4", { class: "rule-group-title" }, name),
              rows.map((row) => {
                const choosing = state.choosing?.key === `label:${row.type}`;
                const current = choosing ? state.choosing.value : owner.get(row.type) ?? row.declared;
                const why = owner.has(row.type) ? t("your choice") : row.declared ? t("as {app} says", { app: name }) : t("{app} didn't say, so PPMA is careful", { app: name });
                return h(
                  "div",
                  { class: "rule", "data-label": row.type },
                  h("span", {}, row.description, h("span", { class: "rule-sub" }, h("span", { class: "mono" }, row.type), ` · ${why}`)),
                  h(
                    "select",
                    {
                      class: "input compact",
                      "aria-label": t("Sensitivity of {type}", { type: row.type }),
                      disabled: state.busy !== null,
                      onchange: (event) => setLabel(row.type, event.target.value),
                    },
                    current === null && h("option", { value: "", selected: true, disabled: true }, t("Not said: all three")),
                    ALL_LABELS.map((label) => h("option", { value: label, selected: label === current }, KIND_TEXT[label])),
                  ),
                  choosing && spinner(),
                );
              }),
            ),
          ),
      messageFor("labels"),
    );
  };

  const setLabel = (type, sensitivity) =>
    run("labels", () => flow.setLabel(type, sensitivity), () =>
      t("PPMA now treats {type} as {kind}.", { type, kind: sensitivity === "general" ? t("nothing sensitive") : labelText(sensitivity) }),
    { choosing: { key: `label:${type}`, value: sensitivity } });

  // --------------------------------------------------------------- engine trust

  const enginesSection = () =>
    h(
      "section",
      { class: "slot", "data-privacy": "engines" },
      h("h3", { class: "slot-title" }, t("What your AI engines may see")),
      h(
        "p",
        { class: "slot-sub" },
        t("PPMA never sends an engine what it isn't cleared for. A new engine counts as cloud and sees only general information. Only you can say an engine is local: PPMA never guesses it from an address. What you choose stays when you change the model, and each backend keeps its own when you switch back."),
      ),
      state.engines.length === 0
        ? h("p", { class: "hint" }, sources.engines.mode === "live" ? t("No engine is configured yet (Configure your model).") : t("HyperAgent isn't connected, so engine trust can't be shown."))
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
      view.trust_kept_from ? keptNotice(view) : null,
      h(
        "label",
        { class: "field" },
        h("span", { class: "field-label" }, t("Trust")),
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
          h("option", { value: "", selected: !level }, view.trust_source === "default" ? t("PPMA's default ({trust})", { trust: trustName(view.trust) }) : t("PPMA's default")),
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
            h("span", {}, t("May see {what}", { what: labelText(label) })),
          ),
        ),
      ),
      h(
        "div",
        { class: "row" },
        h("button", { class: "btn btn-primary", type: "button", disabled: state.busy !== null, onclick: () => saveTrust(view.slot) }, busyLabel(state.busy === "engines", t("Save"), t("Saving…"))),
      ),
    );
  };

  // #789: a switch to another provider kept the previous one's choice; keep it or change it.
  const keptNotice = (view) =>
    h(
      "div",
      { class: "note", "data-trust-kept": view.slot },
      h("strong", {}, t("Still as before. ")),
      t("You switched from {from}, and PPMA kept what it could see for this engine: {sees}. Keep that, or change it below and Save.", { from: view.trust_kept_from, sees: seesText(view) }),
      h(
        "div",
        { class: "row" },
        h("button", { class: "btn", type: "button", disabled: state.busy !== null, onclick: () => keepTrust(view) }, t("Keep")),
      ),
    );

  const keepTrust = (view) => {
    state.trust[view.slot] = { trust: view.trust, cleared: new Set(view.cleared) };
    return saveTrust(view.slot);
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
      (view) => t("{slot}: {sees}.", { slot: SLOT_TEXT[slot], sees: seesText(view) }),
      { reload: false },
    );
  };

  // --------------------------------------------------------------- shared

  const run = async (area, action, success, { reload = true, choosing = null } = {}) => {
    state.busy = area;
    state.choosing = choosing;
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
    state.choosing = null;
    draw();
  };

  draw();
  load();
}

/** "local, may see financial, health, personal". */
function seesText(view) {
  return view.cleared.length
    ? t("{trust}, may see {labels}", { trust: trustName(view.trust), labels: view.cleared.map(infoText).join(t(", ")) })
    : t("{trust}, general information only", { trust: trustName(view.trust) });
}

/** The cleared labels a trust level starts with (ports.trust.DEFAULT_CLEARED). */
function defaultsFor(level, view) {
  if (level === "local") return LABELS;
  if (level === "approved-cloud") return ["personal"];
  if (level === "cloud") return [];
  return view.trust_source === "default" ? view.cleared : [];
}

/** The app grid; its columns go through the CSSOM, since the page's CSP refuses style attributes. */
function grid(count, ...children) {
  const element = h("div", { class: "grid" }, ...children);
  if (element.style) element.style.gridTemplateColumns = `minmax(0, 1fr) repeat(${count}, auto)`;
  return element;
}


function capital(text) {
  text = String(text ?? "");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function describe(error) {
  if (error instanceof PpmaError) return error.message;
  return String(error?.message ?? error);
}
