// Settings → Configure your model (#287). Two HyperAgent slots (#289): the main agent, and an
// optional System-1 model. Unchecked System-1 means HyperAgent sends fast typed questions to the
// main agent (today's behaviour). Field names follow EngineUpdate/EngineView (PR #325). The
// dispatch roster (#855) lists the agents PPMA can hand larger tasks to; the owner only checks
// them in, and PPMA picks the model and reasoning effort per task.

import { engines, localInstall, PpmaError, preference, sources } from "./client.js";
import { fill, h } from "./dom.js";
import { refreshProfiles, refreshRow, repaintDeferred, savedConnectionsRow } from "./engine-profiles.js";
import { t } from "./i18n.js";
import { localCard, updateLocalObservations } from "./local.js";
import { busyLabel, busyName, spinner, track } from "./pending.js";
import { installRunning, watchedInstall } from "./preference.js";
import {
  usageThreshold, setUsageThreshold, normalizeThreshold, WARNING_LEVELS,
  beginUsageSession, backendSettingsChanged,
} from "./usage.js";

export const MAIN_KINDS = [
  {
    kind: "claude-code",
    label: "Claude Code",
    hint: t("Uses the claude CLI you're logged in to on this computer. No key needed."),
    cli: "claude",
  },
  {
    kind: "codex",
    label: "Codex",
    hint: t("Uses the codex CLI you're logged in to on this computer. No key needed."),
    cli: "codex",
  },
  {
    kind: "opencode",
    label: "opencode",
    hint: t("Uses the opencode CLI and the providers you set up in it."),
    cli: "opencode",
  },
  {
    kind: "openai",
    label: "API",
    hint: t("Any OpenAI-compatible endpoint. The key goes to your system keychain, never to a file."),
    cli: null,
  },
  {
    kind: "jiuwenswarm-a2a",
    label: "JiuwenSwarm (A2A)",
    hint: t("A JiuwenSwarm gateway you run yourself, over its A2A channel. PPMA reads only the final answer: no tools, no reasoning traces."),
    cli: null,
    a2a: true,
  },
  {
    kind: null,
    label: t("Not configured (keep saved settings)"),
    hint: t("Press Save to stop using this model. PPMA keeps its settings and API key, so you can pick it again later without retyping."),
    cli: null,
  },
];

const isHttpUrl = (value) => typeof value === "string" && value.trim().toLowerCase().startsWith("http://");

const STATUS_TEXT = {
  not_configured: t("Not configured"),
  untested: t("Checking…"),
  works: t("Connected"),
  failing: t("Disconnected"),
};

const DISPATCH_KIND_LABELS = {
  "claude-code": "Claude Code",
  codex: "Codex",
  opencode: "opencode",
  "jiuwenswarm-a2a": "JiuwenSwarm (A2A)",
};

// How often an install's record is read while PPMA walks it (#773 §8.4). Once a second is slower
// than the runtime reports bytes and faster than a page needs: the download is minutes long, and a
// record read is a few hundred bytes of JSON.
const INSTALL_POLL_MS = 1000;

// How a sentence names each slot ("Test connection for the main agent").
const SLOT_NAME = { main: t("main agent"), system1: t("System-1 model") };

export function renderModel(root) {
  const state = {
    loaded: false, main: null, system1: null, s1Enabled: false, busy: null,
    message: null, dispatch: [], routing: null, diagnostics: null,
    purposes: [], advancedOpen: false, purposeAvailable: false, purposeMessage: null,
    candidates: null, install: null, installs: [], localSelection: null,
    // Deleting a model is permanent, so the first click only arms the second (§8.2). Kept outside
    // the view because it is the page's own transient state, not something PPMA answered.
    confirmDelete: false,
  };
  let loading = false;
  const purposeDrafts = {};
  const purposeLabels = {
    intake: t("Intake / gate"), extract: t("Extraction"),
    judging: t("Judging"), deciding: t("Deciding"),
    chat: t("Chat replies"), vision: t("Vision"),
  };
  let modelLookup = { kind: null, models: [], detail: null, loading: false };
  let modelRequest = 0;

  // The dispatch roster (#855) is a plain read: no probe, no model call. It is re-read whenever
  // an engine changes: the roster is derived from the configured slots, so a slot that stops
  // being an openai engine must not keep its checkbox (#934).
  // Reads are sequenced: a read applies only if no newer read has settled yet (applied, or failed
  // as the newest), so an older read that settles last never restores a stale roster. A
  // failed read keeps the last good roster (a blip is no evidence an agent left) and never
  // replaces another slot's message (a save's confirmation); a successful one clears a dispatch
  // error. Returns "ok", "failed", or "superseded" (a newer read owns the outcome).
  let dispatchRequest = 0;
  let dispatchApplied = 0;
  const loadDispatch = async () => {
    const id = ++dispatchRequest;
    try {
      const roster = await engines.dispatch.list();
      if (id < dispatchApplied) return "superseded";
      dispatchApplied = id;
      state.dispatch = roster;
      if (state.message?.slot === "dispatch") state.message = null;
      return "ok";
    } catch (error) {
      if (id !== dispatchRequest || dispatchApplied > id) return "superseded";
      // The newest read settles the outcome even when it fails: an older read that resolves
      // later may predate an engine change, so it must not reapply its roster.
      dispatchApplied = id;
      state.dispatch = state.dispatch ?? [];
      if (sources.engines.mode === "live" && (!state.message || state.message.slot === "dispatch")) {
        state.message = { slot: "dispatch", tone: "error", text: describe(error) };
      }
      return "failed";
    }
  };

  // The engine preference (#773) is a plain read of what the next reply will try first: no probe,
  // no model call. A PPMA that is not connected answers null, and the card then offers no control.
  const loadRouting = async () => {
    try {
      state.routing = await preference.read();
      // What routing actually did since this PPMA started (#773 §16): counts only, read beside the
      // view so the card can say a switch happened instead of only predicting that it might. A
      // PPMA that answers no counts leaves the card without a line rather than with zeroes it
      // cannot vouch for.
      state.diagnostics = await preference.diagnostics();
    } catch (error) {
      // Never replace another card's message: this read runs beside them.
      if (state.message === null) {
        state.message = { slot: "routing", tone: "error", text: describe(error) };
      }
    }
    // What this machine could install (#773 §8.2) and whether a download is already running: both
    // are reads, and neither is a reason to fail the card. A job PPMA is still walking is picked up
    // again here, so closing the page does not lose sight of a download that continues without it.
    state.candidates = await localInstall.candidates();
    const installs = await localInstall.recent();
    state.installs = Array.isArray(installs) ? installs : [];
    state.install = watchedInstall(state.installs) ?? state.install;
  };

  // Advanced model routing (#857): one model per purpose, on top of the main agent. A read like
  // the others: it never fails the card, and a PPMA that does not serve it leaves the main agent
  // usable and the advanced section closed.
  const loadPurposes = async () => {
    if (sources.engines.mode !== "live") {
      state.purposeAvailable = false;
      state.purposes = [];
      return;
    }
    try {
      state.purposes = await engines.purposes.list();
      state.purposeAvailable = true;
      state.purposeMessage = null;
    } catch (error) {
      // An older PPMA service may not expose advanced settings; the main agent stays usable.
      state.purposeAvailable = false;
      if (state.advancedOpen) state.purposeMessage = describe(error);
    }
  };

  const load = async () => {
    if (loading) return false;
    loading = true;
    const reload = root.querySelector?.('[data-engine-refresh]');
    if (reload) reload.disabled = true;
    try {
    let live = false;
    try {
      const views = await engines.list();
      live = sources.engines.mode === "live";
      if (live) {
        state.main = views.find((v) => v.slot === "main") ?? null;
        state.system1 = views.find((v) => v.slot === "system1") ?? null;
        state.s1Enabled = Boolean(state.system1?.kind);
        state.message = null;
      }
    } catch (error) {
      state.message = { slot: "main", tone: "error", text: describe(error) };
    }
    // The dispatch roster (#855) is a plain read: no probe, no model call.
    await loadDispatch();
    await loadRouting();
    await loadPurposes();
    // Re-authentication must not discard unsaved URL, model, key or kind.
    if (!kindTouched && live) {
      form.main.kind = state.main?.kind ?? "claude-code";
      if (!form.main.editedModel) form.main.model = state.main?.model ?? "";
    }
    else if (!state.loaded) form.main.kind = "claude-code";
    state.loaded = true;
    if (pollTimer !== null) window.clearInterval(pollTimer);
    pollTimer = null;
    draw();
    // A download PPMA was walking when the page closed continues in the backend; follow it again.
    watchInstall();
    // Refresh only the status light: never redraw or reset unsaved URL/key input.
    // Stop the timer as soon as the settings sheet is hidden or replaced.
    if (root.isConnected && !root.closest("[hidden]")) {
      let nextLocalProbe = Date.now() + 5000;
      const tick = async () => {
        if (!root.isConnected || root.closest("[hidden]")) {
          window.clearInterval(pollTimer);
          return;
        }
        if (state.busy !== null || polling) return;
        polling = true;
        try {
          const views = await engines.health();
          for (const slot of ["main", "system1"]) {
            const next = views.find((item) => item.slot === slot);
            if (!next) continue;
            const previous = state[slot];
            state[slot] = next;
            // A read-only summary reads back what is stored: keep it current in place (#818 F2).
            const summary = root.querySelector(`[data-engine-summary="${slot}"]`);
            if (summary && !editing[slot] && !next.kind) {
              // Removed elsewhere: no saved settings to read back, so the editor again (#818 F5).
              // Never redraw under the user's caret: wait until they leave the field (#838 F9).
              form[slot] = { kind: null };
              if (slot === "system1") state.s1Enabled = false;
              // Until then the card says what is stored now, like its status light (#818 F7).
              summary.replaceWith?.(modelSummary(slot, next, null));
              redrawWanted = true;
            } else if (summary && !editing[slot] && summaryKey(previous) !== summaryKey(next)) {
              form[slot] = { kind: next.kind ?? null };
              const meta = MAIN_KINDS.find((k) => k.kind === next.kind);
              summary.replaceWith?.(modelSummary(slot, next, meta));
            }
            const pill = root.querySelector(`[data-engine-status="${slot}"]`);
            const matchesDraft = !isDirty(slot);
            if (pill && matchesDraft) {
              pill.className = `status status-${next.status}`;
              paintPill(pill, STATUS_TEXT[next.status] ?? next.status);
            }
            // The saved-connections row reads this view too, and the poll replaces it in place:
            // repaint the row so it never shows a connection the slot already left (#1464 F23).
            // The row skips a repaint while the owner types in it, and lines this up with the
            // next tick that can draw.
            if (rowKey(previous) !== rowKey(next)) refreshRow(slot);
            // A slot that entered or left a saved connection other than through this page — the
            // other window saved its settings by hand, or activated a connection — moved the
            // registry's marker too, and the list is read only at mount and after this page's
            // own actions: re-read it so its marker stops naming the connection the slot left
            // (#1464 F43). Every step of this page's own actions refreshes it already, so a
            // disagreement found here is one it did not make.
            if (previous?.profile_id !== next?.profile_id) void refreshProfiles();
            if (matchesDraft && previous?.status !== next.status && state.message?.slot === slot && !state.message?.probe) {
              state.message = null;
              root.querySelector(`[data-engine-message="${slot}"]`)?.remove();
            }
            // Polls change detail independently of status. Keep the saved text current even
            // during an edit, so an edit-and-revert cannot resurrect an outdated diagnostic.
            const detail = root.querySelector(`[data-engine-detail="${slot}"]`);
            if (detail?.matches?.(`[data-engine-detail="${slot}"]`)) {
              detail.textContent = next.detail ?? "";
              detail.className = `detail status-${next.status}`;
              detail.hidden = !matchesDraft || !next.detail || (
                state.message?.slot === slot
                && String(state.message.text ?? "").trim() === String(next.detail).trim()
              );
            }
          }
          try {
            if (state.routing?.local?.model && Date.now() >= nextLocalProbe) {
              nextLocalProbe = Date.now() + 5000;
              // Lists local models only; no prompt, generation, download or service start.
              await localInstall.probeLocal();
            }
            const [routing, diagnostics] = await Promise.all([
              preference.read(), preference.diagnostics(),
            ]);
            state.routing = routing;
            state.diagnostics = diagnostics;
            updateLocalObservations(root, routing, diagnostics);
          } catch {
            // A local observation failure must not mark a healthy API engine disconnected.
            if (state.routing?.local) {
              state.routing = {...state.routing, local: {...state.routing.local, status: "failing"}};
              updateLocalObservations(root, state.routing, state.diagnostics);
            }
          }
          if (redrawWanted && !typing()) {
            redrawWanted = false;
            draw();
          }
        } catch {
          // The next tick may recover. Never claim an old success is still live.
          for (const slot of ["main", "system1"]) {
            if (!state[slot]?.kind) continue;
            state[slot] = { ...state[slot], status: "failing" };
            const pill = root.querySelector(`[data-engine-status="${slot}"]`);
            if (pill && !isDirty(slot)) {
              pill.className = "status status-failing";
              paintPill(pill, t("Disconnected"));
            }
            // The row's current line carries this status too (#1464 F23).
            refreshRow(slot);
          }
        } finally {
          // A row a poll had to leave alone while the owner was in it is painted now that it is
          // not, so a deferred repaint is delayed, never lost (#1464 F29).
          repaintDeferred();
          polling = false;
        }
      };
      pollTimer = window.setInterval(tick, 1000);
    }
    return live;
    } finally {
      loading = false;
      const reloadButton = root.querySelector?.('[data-engine-refresh]');
      if (reloadButton) reloadButton.disabled = state.busy !== null;
    }
  };

  let pollTimer = null;
  let disposed = false; // the panel closed: a test or save still running reports on the home screen
  let polling = false;
  // One install at a time (#773 §8.4), so one timer: the job record is the progress, and the poll
  // reads it while PPMA is walking the job.
  let installTimer = null;

  // Form values survive redraws: we read them back from the DOM before re-rendering.
  const form = { main: {}, system1: {} };
  // Unsaved edits per backend: switching the Backend away and back restores them (#904).
  const drafts = { main: {}, system1: {} };
  // What a backend's fields start from: the saved slot when it is that backend, else the
  // settings the slot remembers from the last time that backend was saved (#904).
  const savedFor = (slot, kind) => {
    const view = state[slot];
    if (!kind) return {};
    if (view?.kind === kind) return view;
    return view?.remembered?.[kind] ?? {};
  };
  let kindTouched = false;
  // A saved, untouched slot shows a read-only summary until the user presses Update.
  const editing = { main: false, system1: false };
  // Update opened the editor over saved settings: Cancel stays offered even if a poll then
  // reports the slot removed (#818 F8).
  const editingSaved = { main: false, system1: false };
  // A redraw a health poll wants waits while the user types in this sheet (#838 F9).
  let redrawWanted = false;
  const typing = () => {
    const active = globalThis.document?.activeElement;
    return Boolean(active && root.contains?.(active)
      && ["INPUT", "SELECT", "TEXTAREA"].includes(active.tagName));
  };

  const draw = () => {
    const main = state.main ?? { kind: null };
    if (!state.loaded) {
      fill(root, h("p", { class: "panel-intro" }, t("Reading your model settings…")));
      return;
    }
    fill(root,
      h("p", { class: "panel-intro" }, t("Choose the AI that PPMA thinks with. You can change it any time; PPMA picks it up without a restart.")),
      sources.engines.mode === "preview" && previewNote(),
      h("button", {
        class: "btn", type: "button", disabled: state.busy !== null || loading,
        "data-engine-refresh": "", onclick: () => load(),
      }, t("Refresh saved settings")),
      slotCard("main", t("Main agent"), t("Answers every question PPMA asks today."), main),
      localCard(state.routing, {
        diagnostics: state.diagnostics,
        candidates: state.candidates,
        installs: state.installs,
        selectedModel: state.localSelection,
        onSelectModel: model => {
          state.localSelection = model;
          draw();
          root.querySelector?.("[data-local-model-select]")?.focus?.();
        },
        job: state.install,
        // A download PPMA is walking already owns the machine's disk and the runtime's queue, so the
        // card offers no second candidate until it ends (§8.4: one job at a time). The walk is
        // passed as its own flag rather than added to ``busy``: a single "something is happening"
        // flag also disabled 「Stop the download」 in the one phase that offers it (F3 of #2009).
        busy: state.busy !== null,
        running: installRunning(state.install?.phase),
        onChange: saveRouting,
        onInstall: startInstall,
        onAttach: attachInstall,
        onCancel: cancelInstall,
        onResume: resumeInstall,
        onStart: startLocal,
        onProbe: probeLocal,
        confirmDelete: state.confirmDelete,
        onDeleteAsk: askDelete,
        onDelete: deleteModel,
        onDeleteKeep: keepModel,
        message: state.message?.slot === "routing"
          ? { tone: state.message.tone, text: state.message.text }
          : null,
      }),
      dispatchCard(),
      s1Card(),
      advancedCard(),
      usageSettings(),
    );
  };

  // #857: invisible until the owner opens Advanced. The default needs one main agent only.
  const advancedCard = () => h(
    "section", { class: "slot", "data-model-advanced": "" },
    h("button", {
      class: "btn", type: "button", "aria-expanded": String(state.advancedOpen),
      "data-model-advanced-toggle": "",
      onclick: () => { state.advancedOpen = !state.advancedOpen; draw(); },
    }, t("Advanced: a model per purpose")),
    state.advancedOpen && h("div", { "data-model-purpose-routes": "" },
      h("p", { class: "hint" },
        t("Optional. Each purpose uses the main agent unless you choose a configured slot. Dispatch agents are unchanged.")),
      !state.purposeAvailable
        ? h("p", { class: "hint" },
          t("Advanced routing requires a connected, up-to-date PPMA service."))
        : state.purposes.map(purposeRow),
      state.purposeMessage && h("p", { class: "message", role: "status" }, state.purposeMessage),
    ),
  );

  const editPurpose = (view, changes) => {
    purposeDrafts[view.purpose] = {
      slot: view.slot ?? null, effort: view.effort ?? null, thinking: view.thinking ?? null,
      ...purposeDrafts[view.purpose], ...changes,
    };
    state.purposeMessage = null;
    draw();
  };

  const savePurpose = async (view) => {
    if (state.busy !== null || !state.purposeAvailable) return;
    const change = purposeDrafts[view.purpose] ?? {
      slot: view.slot, effort: view.effort, thinking: view.thinking,
    };
    state.busy = `purpose-${view.purpose}`;
    state.purposeMessage = null;
    draw();
    try {
      const saved = await engines.purposes.set(view.purpose, change);
      state.purposes = state.purposes.map((entry) =>
        entry.purpose === saved.purpose ? saved : entry);
      delete purposeDrafts[view.purpose];
      state.purposeMessage = t("Advanced model route saved.");
    } catch (error) {
      state.purposeMessage = describe(error);
    } finally {
      state.busy = null;
      draw();
    }
  };

  const purposeRow = (view) => {
    const chosen = {
      slot: view.slot ?? null, effort: view.effort ?? null, thinking: view.thinking ?? null,
      ...purposeDrafts[view.purpose],
    };
    const kind = chosen.slot ? state[chosen.slot]?.kind : null;
    const thinkingSupported = kind === "openai";
    const busy = state.busy !== null || !state.purposeAvailable;
    const measures = view.asks
      ? t("{asks} asks · mean {ms} ms · {calls} calls · cost {cost}", {
        asks: view.asks, ms: view.mean_latency_ms ?? "—", calls: view.calls,
        cost: view.cost_usd === null ? t("unknown") : `${Number(view.cost_usd).toFixed(4)}`,
      })
      : t("No measured asks yet.");
    return h("div", { class: "dispatch-agent", "data-model-purpose": view.purpose },
      h("p", { class: "slot-title" }, purposeLabels[view.purpose] ?? view.purpose),
      h("label", { class: "field" },
        h("span", { class: "field-label" }, t("Engine")),
        h("select", {
          class: "input", disabled: busy, "data-purpose-slot": view.purpose,
          onchange: (event) => editPurpose(view, {
            slot: event.target.value === "default" ? null : event.target.value,
            effort: null, thinking: null,
          }),
        },
        h("option", { value: "default", selected: chosen.slot === null }, t("Default (main agent)")),
        h("option", { value: "main", selected: chosen.slot === "main", disabled: !state.main?.kind },
          t("Main agent")),
        h("option", { value: "system1", selected: chosen.slot === "system1", disabled: !state.system1?.kind },
          t("System-1 model")),
        ),
      ),
      h("label", { class: "field" },
        h("span", { class: "field-label" }, t("Reasoning effort")),
        h("select", {
          class: "input", disabled: busy || chosen.slot === null,
          "data-purpose-effort": view.purpose,
          onchange: (event) => editPurpose(view, {
            effort: event.target.value === "default" ? null : event.target.value,
          }),
        },
        ["default", "low", "medium", "high"].map((option) =>
          h("option", { value: option,
            selected: (chosen.effort ?? "default") === option }, t(option))),
        ),
      ),
      h("label", { class: "field" },
        h("span", { class: "field-label" }, t("Thinking mode (compatible APIs only)")),
        h("select", {
          class: "input", disabled: busy || !thinkingSupported,
          "data-purpose-thinking": view.purpose,
          onchange: (event) => editPurpose(view, {
            thinking: event.target.value === "default"
              ? null : event.target.value === "on",
          }),
        },
        ["default", "on", "off"].map((option) =>
          h("option", { value: option,
            selected: (chosen.thinking === null ? "default" : chosen.thinking ? "on" : "off") === option },
          t(option))),
        ),
      ),
      h("p", { class: "hint", "data-purpose-metrics": view.purpose }, measures),
      h("button", {
        class: "btn", type: "button", disabled: busy,
        "data-purpose-save": view.purpose, onclick: () => savePurpose(view),
      }, t("Save purpose route")),
    );
  };

  // The dispatch roster (#855): agents PPMA can hand a larger piece of work to. The owner only
  // checks them in; PPMA picks the model and the reasoning effort for each task.
  const dispatchCard = () => {
    const agents = Array.isArray(state.dispatch) ? state.dispatch : [];
    return h(
      "section",
      { class: "slot", "data-dispatch": "" },
      h(
        "div",
        { class: "slot-head" },
        h("div", {},
          h("h3", { class: "slot-title" }, t("Dispatch agents")),
          h("p", { class: "slot-sub" }, t("Agents PPMA can hand a larger piece of work to."))),
      ),
      h("p", { class: "hint" }, t("PPMA chooses the model and reasoning effort for each task.")),
      agents.every((agent) => !agent.checked_in)
        ? h("p", { class: "hint" },
            t("No dispatch agent checked in: tasks PPMA hands off get a text-only answer from the main agent."))
        : null,
      agents.map(dispatchRow),
      messageFor("dispatch"),
    );
  };

  const dispatchRow = (view) => {
    const label = view.kind === "openai"
      ? t("API engine ({id})", { id: view.id })
      : view.kind === "jiuwenswarm-a2a"
        ? t("JiuwenSwarm gateway ({id})", { id: view.id })
        : DISPATCH_KIND_LABELS[view.kind] ?? view.id;
    const sub = view.detail
      ?? (view.available
        ? (view.workspace ? t("Can edit files in the task's workspace.") : t("Answers in text; it cannot edit files."))
        : t("Not available"));
    return h(
      "div",
      { class: "dispatch-agent" },
      h("label", { class: "check" },
      h("input", {
        type: "checkbox",
        checked: Boolean(view.checked_in),
        // An agent that is checked in can always be checked out, even while unavailable.
        disabled: state.busy !== null || sources.engines.mode !== "live"
          || (!view.available && !view.checked_in),
        "data-dispatch-agent": view.id,
        onchange: (event) => setDispatch(view, event.target.checked),
      }),
      h(
        "span",
        {},
        h("span", { class: "slot-title" }, label),
        h("span", { class: "slot-sub block" }, sub),
      ),
      ),
      dispatchPermissions(view),
    );
  };

  const dispatchPermissions = (view) => {
    const labels = [
      ["personal", t("Personal data")],
      ["financial", t("Financial data")],
      ["health", t("Health data")],
    ];
    const allowed = new Set(view.cleared ?? []);
    const summary = allowed.size
      ? t("Authorized data: {labels}", {
          labels: labels.filter(([key]) => allowed.has(key)).map(([, name]) => name).join("、"),
        })
      : t("General data only; tasks requiring sensitive data cannot use this engine.");
    if (view.kind === "openai") return h("p", { class: "hint" }, summary);
    const modelInput = h("input", {
      class: "input", type: "text", value: view.model ?? "", maxlength: "256",
      "data-dispatch-model": view.id,
      disabled: state.busy !== null || sources.engines.mode !== "live",
    });
    const inputs = labels.map(([key, label]) => {
      const input = h("input", {
        type: "checkbox", checked: allowed.has(key),
        disabled: state.busy !== null || sources.engines.mode !== "live",
        "data-dispatch-clearance": key,
      });
      return { key, input, node: h("label", { class: "check" }, input, h("span", {}, label)) };
    });
    return h("details", { "data-dispatch-permissions": view.id },
      h("summary", {}, t("Data permissions"), ": ", summary),
      h("p", { class: "hint", role: "status" }, summary),
      h("p", { class: "hint" }, t("Only authorize data you allow this engine's provider to receive. Checking in an engine does not grant data permissions.")),
      inputs.map(({ node }) => node),
      h("label", { class: "field" },
        h("span", { class: "field-label" }, t("Mission model (optional)")), modelInput),
      h("p", { class: "hint" }, t("For custom gateways, enter an allowed model ID. Leaving this blank lets PPMA choose a model for each task.")),
      h("button", {
        class: "btn", type: "button", disabled: state.busy !== null || sources.engines.mode !== "live",
        "data-dispatch-save-permissions": view.id,
        onclick: () => setDispatch(view, Boolean(view.checked_in), {
          trust: view.trust ?? "cloud",
          cleared: inputs.filter(({ input }) => input.checked).map(({ key }) => key),
        }, modelInput.value.trim() || null),
      }, t("Save execution settings")),
    );
  };

  const setDispatch = async (view, checked_in, authorization, model) => {
    if (state.busy !== null) return;
    state.busy = "dispatch";
    state.message = null;
    draw();
    try {
      const updated = await engines.dispatch.set(view.id, {
        checked_in, ...(authorization ? { authorization } : {}),
        ...(model !== undefined ? { model } : {}),
      });
      state.dispatch = (state.dispatch ?? []).map((item) => (item.id === updated.id ? updated : item));
      if (authorization) state.message = { slot: "dispatch", tone: "ok", text: t("Data permissions saved.") };
    } catch (error) {
      state.message = { slot: "dispatch", tone: "error", text: describe(error, view.kind) };
      // The row outlived its engine (a raced or missed change): re-read the roster so the GUI
      // stops offering an id the backend has already stopped accepting (#934).
      if (error instanceof PpmaError && error.status === 422) {
        // Reload first, then say what happened: the message reflects whether it worked.
        const outcome = await loadDispatch();
        // Only a read that truly failed leaves the rejected row to drop by hand; a superseded
        // one hands the list to the newer read, which is refreshing it.
        if (outcome === "failed") state.dispatch = (state.dispatch ?? []).filter((item) => item.id !== view.id);
        state.message = {
          slot: "dispatch",
          tone: "error",
          text: outcome === "failed"
            ? t("That engine can no longer run tasks.")
            : t("That engine can no longer run tasks; the list was refreshed."),
        };
      }
    }
    state.busy = null;
    draw();
  };

  // Save the engine preference (#773). The PUT answers the view PPMA kept, so the thumb and the
  // switch always show what routing will actually do; a refused change leaves them where they were.
  const saveRouting = async (change) => {
    if (state.busy !== null) return;
    state.busy = "routing";
    state.message = null;
    draw();
    try {
      state.routing = await preference.save(change);
    } catch (error) {
      state.message = { slot: "routing", tone: "error", text: describe(error) };
    }
    state.busy = null;
    draw();
  };

  // Open one install (#773 §8.4) and then watch it. The POST is accepted, not awaited to the end:
  // the download outlives the request, so the answer is a job and the record is the progress. The
  // snapshot it was chosen against travels with it, so a machine that changed in between is refused
  // rather than quietly installed against a reading nobody saw (§8.5).
  const startInstall = async (catalogId) => {
    const snapshot = state.candidates?.snapshot?.snapshot_id;
    if (state.busy !== null || !snapshot || installRunning(state.install?.phase)) return;
    state.busy = "install";
    state.message = null;
    draw();
    try {
      state.install = await localInstall.start({
        catalog_id: catalogId,
        snapshot_id: snapshot,
        // One key per confirmation: a click that lands twice answers the same job instead of
        // starting a second multi-gigabyte download.
        idempotency_key: `${catalogId}:${snapshot}:${Date.now()}`,
      });
    } catch (error) {
      state.message = { slot: "routing", tone: "error", text: describe(error) };
    }
    state.busy = null;
    draw();
    watchInstall();
  };

  const cancelInstall = async () => {
    if (state.busy !== null || !state.install) return;
    state.busy = "install";
    draw();
    try {
      state.install = await localInstall.cancel(state.install.job_id);
    } catch (error) {
      state.message = { slot: "routing", tone: "error", text: describe(error) };
    }
    state.busy = null;
    draw();
  };

  // The flow's last step (#773 §8.5): bind the verified model and switch routing on in one save.
  // The answer is the routing view, so the card re-renders from what PPMA stored rather than from an
  // assumption that the step worked.
  const attachInstall = async (jobId) => {
    if (state.busy !== null) return;
    state.busy = "install";
    state.message = null;
    draw();
    try {
      state.routing = await localInstall.attach(jobId);
      state.localSelection = state.routing.local?.model ?? null;
    } catch (error) {
      state.message = { slot: "routing", tone: "error", text: describe(error) };
    }
    state.busy = null;
    draw();
  };

  const probeLocal = async () => {
    if (state.busy !== null) return;
    state.busy = "local";
    state.message = null;
    draw();
    try {
      const local = await localInstall.probeLocal();
      state.routing = { ...state.routing, local };
    } catch (error) {
      state.message = { slot: "routing", tone: "error", text: describe(error) };
    }
    state.busy = null;
    draw();
  };

  // §8.1: a runtime PPMA started can be started again from here, after the last try failed. The
  // start is followed by the probe because a process that answered is not a model that can: the
  // card then shows what this engine can do now instead of only that it is up.
  const startLocal = async () => {
    if (state.busy !== null) return;
    state.busy = "local";
    state.message = null;
    draw();
    try {
      const local = await localInstall.startLocal();
      state.routing = { ...state.routing, local };
      if (local.status !== "stopped") {
        try {
          state.routing = { ...state.routing, local: await localInstall.probeLocal() };
        } catch {
          // The start already answered: a probe that could not run leaves its state to the next
          // read rather than turning a started runtime into a failed one.
        }
      }
    } catch (error) {
      state.message = { slot: "routing", tone: "error", text: describe(error) };
    }
    state.busy = null;
    draw();
  };

  // Deleting a model the owner installed: two clicks, and the first one only asks (§8.2, D15).
  // The answer is the local engine alone, so the card updates without re-reading the preference;
  // PPMA has already switched routing to the API by the time it answers.
  const deleteModel = async () => {
    if (state.busy !== null) return;
    state.busy = "local";
    state.message = null;
    draw();
    // Which record is being deleted: the newest finished install, the one the confirm step named.
    // Read before the answer replaces the view, because the answer describes the machine after it.
    const deleted = state.routing?.local?.installed_model ?? null;
    try {
      const local = await localInstall.deleteModel();
      state.routing = { ...state.routing, local };
      state.install = null;
      // The chooser draws its rows from this list, so the record PPMA just deleted has to leave it
      // too: otherwise the model stays on offer as installed, with a button that would post to an
      // install that can no longer be attached (§8.2).
      state.installs = state.installs.filter(
        (item) => !(item.phase === "ready_unprofiled" && item.model === deleted));
      // A draft naming the deleted model would hold the chooser on a row that is gone; the card
      // falls back to what is bound or installable instead.
      if (state.localSelection === deleted) state.localSelection = null;
      state.message = { slot: "routing", tone: "ok", text: t("The model is gone. PPMA answers from the API engine.") };
    } catch (error) {
      state.message = { slot: "routing", tone: "error", text: describe(error) };
    }
    state.confirmDelete = false;
    state.busy = null;
    draw();
  };

  const askDelete = () => {
    state.confirmDelete = true;
    state.message = null;
    draw();
  };

  const keepModel = () => {
    state.confirmDelete = false;
    draw();
  };

  const resumeInstall = async () => {
    if (state.busy !== null || !state.install) return;
    state.busy = "install";
    draw();
    try {
      state.install = await localInstall.resume(state.install.job_id);
    } catch (error) {
      state.message = { slot: "routing", tone: "error", text: describe(error) };
    }
    state.busy = null;
    draw();
    watchInstall();
  };

  // Follow the job while PPMA is walking it. The timer stops with the phase that ends the walk, with
  // the page that is no longer shown, and with a record that stopped answering: a page that kept a
  // stale percentage would be a claim about a download nobody is watching.
  const watchInstall = () => {
    if (installTimer !== null) window.clearInterval(installTimer);
    installTimer = null;
    if (!state.install || !installRunning(state.install.phase)) return;
    if (!root.isConnected || root.closest("[hidden]")) return;
    const tick = async () => {
      if (!state.install || !root.isConnected || root.closest("[hidden]")) {
        window.clearInterval(installTimer);
        installTimer = null;
        return;
      }
      if (state.busy !== null) return;
      try {
        state.install = await localInstall.job(state.install.job_id);
      } catch (error) {
        window.clearInterval(installTimer);
        installTimer = null;
        state.message = { slot: "routing", tone: "error", text: describe(error) };
      }
      // Never redraw under the caret: the health poll draws once the field is left (#838 F9).
      if (typing()) redrawWanted = true;
      else draw();
      if (!installRunning(state.install?.phase)) {
        window.clearInterval(installTimer);
        installTimer = null;
      }
    };
    installTimer = window.setInterval(tick, INSTALL_POLL_MS);
  };

  const usageSettings = () => {
    const input = h("input", {
      class: "input",
      type: "number",
      min: "0",
      step: "1",
      inputmode: "numeric",
      "data-usage-threshold": "",
      value: String(usageThreshold()),
      onchange: (event) => {
        const applied = normalizeThreshold(event.target.value);
        if (applied === null) {
          event.target.value = String(usageThreshold());
          return;
        }
        event.target.value = String(applied);
        setUsageThreshold(applied);
      },
    });
    return h(
      "section",
      { class: "slot" },
      h("h3", { class: "slot-title" }, t("Usage warning")),
      h("p", { class: "slot-sub" },
        t("Warn on the home screen when this session's completed live model calls use this many billable tokens: uncached input plus output. Input read from the provider's prompt cache is excluded. A session starts when you save a change to the main Backend.")),
      h("label", { class: "field" },
        h("span", { class: "field-label" }, t("Billable tokens this session")),
        input,
      ),
      h("div", { class: "usage-presets" },
        WARNING_LEVELS.map(({ tokens, label }) =>
          h("button", {
            class: "btn", type: "button", "data-usage-preset": String(tokens),
            onclick: () => {
              setUsageThreshold(tokens);
              input.value = String(tokens);
            },
          }, label))),
      h("p", { class: "hint" },
        t("Enter any number of tokens; decimals are rounded. 0 turns the warning off.")),
      h("p", { class: "hint" },
        t("An advisory only: no model call limit, dollar estimate, or usage history. Failed calls may be missing; totals reset on PPMA restart. Cache use an engine does not report counts as uncached.")),
    );
  };

  const discoverCliModels = async (kind) => {
    if (!["claude-code", "codex", "opencode"].includes(kind) ||
        (modelLookup.kind === kind && modelLookup.loading)) return;
    const requestId = ++modelRequest;
    modelLookup = { kind, models: [], detail: null, loading: true };
    draw();
    try {
      const result = await engines.models(kind);
      if (requestId !== modelRequest || form.main.kind !== kind) return; // An old request cannot change a new provider's form.
      modelLookup = {
        kind, models: Array.isArray(result.models) ? result.models : [],
        detail: typeof result.detail === "string" ? result.detail : null, loading: false,
      };
    } catch {
      if (requestId !== modelRequest || form.main.kind !== kind) return;
      modelLookup = {
        kind, models: [], detail: t("Model listing unavailable; enter a model ID manually."),
        loading: false,
      };
    } finally {
      if (requestId === modelRequest) {
        modelLookup.loading = false;
        if (form.main.kind === kind) draw();
      }
    }
  };

  const cliModelDiscovery = (slot, kind) => {
    if (slot !== "main") return null;
    const current = modelLookup.kind === kind ? modelLookup : null;
    return h("div", {},
      h("button", {
        type: "button", class: "btn", "data-model-discovery": "",
        disabled: state.busy !== null || Boolean(current?.loading) || sources.engines.mode !== "live",
        onclick: () => discoverCliModels(kind),
      }, busyLabel(Boolean(current?.loading), t("Find available models"), t("Finding models…"))),
      current?.models.length
        ? h("label", { class: "field" },
          h("span", { class: "field-label" }, t("Select a CLI-reported model")),
          h("select", {
            class: "input", "data-detected-models": "",
            onchange: (event) => {
              const choice = event.target.value;
              if (!current.models.includes(choice)) return;
              form.main.model = choice;
              form.main.editedModel = true;
              draw();
            },
          }, h("option", { value: "" }, t("Choose from detected models…")),
          current.models.map((name) => h("option", { value: name }, name))))
        : null,
      current?.detail ? h("p", { class: "hint", role: "status" }, current.detail) : null,
      h("p", { class: "hint" },
        t("Listing uses the installed CLI without a model prompt. It does not confirm subscription access or price; manual model entry remains available.")),
    );
  };

  const previewNote = () =>
    h(
      "p",
      { class: "hint", role: "status" },
      t("PPMA is not ready to save model settings. Open or restart the PPMA desktop app, then retry Save."),
    );

  // A saved slot with no unsaved edits and no open editor is shown read-only until Update.
  const isReadOnly = (slot) =>
    Boolean(state[slot]?.kind) && !isDirty(slot) && !editing[slot];

  const summaryRow = (label, value) =>
    h(
      "div",
      { class: "summary-row" },
      h("span", { class: "summary-label" }, label),
      h("span", { class: "summary-value" }, value),
    );

  const summaryKey = (view) =>
    JSON.stringify([view?.kind, view?.base_url, view?.model, Boolean(view?.has_api_key),
      view?.session, Boolean(view?.a2a_attested)]);

  // What the saved-connections row draws from a view: the slot's connection and the registry's
  // marker (#1464 F23). A poll that moves any of it must move the row too.
  const rowKey = (view) =>
    JSON.stringify([view?.kind, view?.base_url, view?.model, Boolean(view?.has_api_key),
      view?.settings_revision, view?.status, view?.profile_id, view?.profile_name,
      view?.profile_revision, Boolean(view?.profile_outdated)]);

  const modelSummary = (slot, view, meta) => {
    const rows = [summaryRow(t("Backend"), meta?.label ?? t("Not configured"))];
    if (view.kind === "openai") {
      rows.push(summaryRow(t("Base URL"), view.base_url ?? ""));
      rows.push(summaryRow(t("Model"), view.model ?? ""));
      rows.push(summaryRow(t("API key"), view.has_api_key ? t("Saved in keychain") : t("Not set")));
    } else if (view.kind === "jiuwenswarm-a2a") {
      rows.push(summaryRow(t("A2A endpoint"), view.base_url ?? ""));
      rows.push(summaryRow(t("Model"), String(view.model ?? "").trim() || t("Chosen by the gateway")));
      rows.push(summaryRow(t("Bearer token"),
        view.has_api_key ? t("Saved in keychain") : t("Not set")));
      rows.push(summaryRow(t("Deployment"),
        view.a2a_attested ? t("Attested: tools off or read-only, reasoning hidden") : t("Not attested")));
    } else if (view.kind) {
      rows.push(summaryRow(t("Model"), String(view.model ?? "").trim() || t("CLI default")));
      if (view.kind === "codex") {
        rows.push(summaryRow(t("Sessions"),
          view.session === "fresh" ? t("A fresh session for every ask") : t("Same session per task")));
      }
    }
    return h("div", { class: "model-summary", "data-engine-summary": slot }, rows);
  };

  // The saved diagnostic, hidden while it is edited away or repeated by the operation message.
  const detailNode = (slot, view) =>
    h("p", {
      class: `detail status-${view.status}`,
      "data-engine-detail": slot,
      hidden: isDirty(slot) || !view.detail || (
        state.message?.slot === slot
        && String(state.message.text ?? "").trim() === String(view.detail).trim()
      ),
    }, view.detail ?? "");

  // The saved-connections row (#1464) sits above this slot's summary. It exists for an API slot,
  // and for a draft that is about to become one, so the owner can always save what they typed.
  const profilesRow = (slot, view) => {
    // Saved connections are live facts; preview's sample engines have none to show (#1464).
    if (sources.engines.mode !== "live") return null;
    if (view.kind !== "openai" && form[slot].kind !== "openai") return null;
    return savedConnectionsRow({
      slot,
      view,
      // Read when the row draws or a call it makes needs a revision, never the capture above: a
      // health poll republishes a slot's view without redrawing this card (#1464 F23).
      viewFor: () => state[slot] ?? view,
      statusText: STATUS_TEXT[view.status] ?? view.status,
      // Live, for the same reason as `viewFor`: the health poll owns the status (#1464 F23).
      statusTextFor: () =>
        STATUS_TEXT[state[slot]?.status ?? view.status] ?? state[slot]?.status ?? view.status,
      // Read when the save form opens, not when this card was drawn: the owner may have typed.
      draft: () => {
        // A slot only drafted as API has no saved view of its own, so its fields come from what
        // this backend remembers — the same fallback the editor above shows (#1464 F12).
        const remembered = savedFor(slot, "openai") ?? {};
        return {
          dirty: isDirty(slot),
          // The backend picker's own choice, so the row can offer to save a slot that is only
          // drafted as API and has never been saved (#1464 F2).
          kind: form[slot].kind ?? view.kind,
          base_url: form[slot].base_url ?? remembered.base_url ?? "",
          model: form[slot].model ?? remembered.model ?? "",
          api_key: form[slot].api_key ?? "",
          allow_insecure_http: Boolean(
            form[slot].allow_insecure_http ?? remembered.allow_insecure_http ?? false,
          ),
        };
      },
      onChanged: (changed) => reloadSlot(changed),
      // A saved connection changed: re-read this slot's view so the row and the summary agree,
      // leaving the editor and this form exactly as the owner left them (#1464 F9).
      onRefresh: (changed) => refreshView(changed),
      onSaved: (changed) => {
        // A key that is now stored in a saved connection leaves the form, and its input (#1464).
        form[changed].api_key = "";
        const key = root.querySelector(`[data-engine-key="${changed}"]`);
        if (key) key.value = "";
      },
    });
  };

  // A saved connection switched this slot: re-read it from the server, which is the only source
  // of truth for what runs. The editor returns to the saved summary, never to a pre-switch draft.
  const reloadSlot = async (slot) => {
    try {
      const views = await engines.list();
      if (sources.engines.mode !== "live") return;
      const next = views.find((item) => item.slot === slot);
      if (!next) return;
      state[slot] = next;
      if (slot === "system1") state.s1Enabled = Boolean(next.kind);
      form[slot] = { kind: next.kind ?? null, model: next.model ?? "", editedModel: false };
      if (slot === "main") kindTouched = false;
      drafts[slot] = {};
      editing[slot] = false;
      editingSaved[slot] = false;
      state.message = null;
    } catch (error) {
      state.message = { slot, tone: "error", text: describe(error) };
    }
    draw();
  };

  // A saved connection was renamed, updated or deleted: re-read only this slot's own view, so the
  // row's current line and the summary speak for the same state (#1464 F9). Nothing the owner has
  // typed is discarded, because a saved connection is not a change to this form.
  const refreshView = async (slot) => {
    try {
      const views = await engines.list();
      if (sources.engines.mode !== "live") return;
      const next = views.find((item) => item.slot === slot);
      if (!next) return;
      state[slot] = next;
      if (slot === "system1") state.s1Enabled = Boolean(next.kind);
    } catch {
      // Keep showing the last view this page read; the row's own read reports list failures.
      return;
    }
    draw();
  };

  const slotCard = (slot, title, subtitle, view) => {
    const values = form[slot];
    const kind = values.kind;
    const meta = MAIN_KINDS.find((k) => k.kind === kind)
      ?? MAIN_KINDS.find((k) => k.kind === "openai");
    const isApi = kind === "openai";
    const isA2A = kind === "jiuwenswarm-a2a";
    // The fields start from this backend's saved or remembered settings, not another's.
    const saved = savedFor(slot, kind);

    const select =
      slot === "main"
        ? h(
            "select",
            {
              class: "input",
              id: `${slot}-kind`,
              onchange: (event) => {
                const next = event.target.value || null;
                if (values.kind !== next) {
                  // Keep this backend's unsaved edits; the next one starts from its own (#904).
                  if (values.kind) drafts[slot][values.kind] = { ...values };
                  form[slot] = drafts[slot][next] ?? {
                    kind: next, model: savedFor(slot, next).model ?? "", editedModel: true,
                  };
                }
                form[slot].kind = next;
                kindTouched = true;
                state.message = null;
                draw();
              },
            },
            MAIN_KINDS.map((k) => h("option", {
              value: k.kind ?? "", selected: k.kind === kind,
            }, k.label)),
          )
        : null;

    // A plain-HTTP endpoint is an explicit choice; for A2A it can only ever be loopback.
    const httpToggle = (secret) =>
      h("label", { class: "check" },
        h("input", {
          type: "checkbox",
          checked: isHttpUrl(values.base_url ?? saved.base_url ?? "")
            && (values.allow_insecure_http ?? saved.allow_insecure_http ?? false),
          disabled: !isHttpUrl(values.base_url ?? saved.base_url ?? ""),
          "data-engine-http-toggle": slot,
          onchange: (event) => {
            values.allow_insecure_http = event.target.checked;
            refreshTestAvailability(slot);
          },
        }),
        h("span", {}, secret),
      );

    const fields = isApi
      ? [
          field(slot, "base_url", t("Base URL"), "url", "https://api.example.com/v1", saved.base_url),
          field(slot, "api_key", t("API key"), "password", keyHint(slot), ""),
          field(slot, "model", t("Model"), "text", t("model name"), saved.model),
          // #1861: the owner's own prices. Only an OpenAI-compatible slot reports tokens and no
          // money; an estimate is a diagnostic number and never settles anything.
          h("p", { class: "hint" },
            t("Optional: what a million tokens cost you. PPMA keeps it with this backend and only ever estimates with it — never a bill.")),
          field(slot, "price_input", t("Input price (USD per 1M tokens)"), "number", "1.25",
            saved.prices?.input_usd_per_million, { min: "0", step: "any" }),
          field(slot, "price_output", t("Output price (USD per 1M tokens)"), "number", "10",
            saved.prices?.output_usd_per_million, { min: "0", step: "any" }),
          field(slot, "price_cache_read", t("Cache-read price (USD per 1M tokens)"), "number", "0.125",
            saved.prices?.cache_read_usd_per_million, { min: "0", step: "any" }),
          httpToggle(t("Allow a remote HTTP endpoint (API key is sent without encryption)")),
        ]
      : isA2A
        ? [
            field(slot, "base_url", t("A2A endpoint"), "url",
              "http://127.0.0.1:19100/a2a", saved.base_url),
            field(slot, "api_key", t("Bearer token (optional)"), "password", keyHint(slot), ""),
            field(slot, "model", t("Model (optional)"), "text",
              t("Chosen by the gateway"), saved.model),
            h("label", { class: "check" },
              h("input", {
                type: "checkbox",
                checked: Boolean(values.a2a_attested ?? saved.a2a_attested ?? false),
                "data-engine-a2a-attest": slot,
                onchange: (event) => {
                  values.a2a_attested = event.target.checked;
                  state.message = null;
                  refreshTestAvailability(slot);
                },
              }),
              h("span", {},
                t("This gateway runs with tools disabled or read-only and does not expose reasoning to PPMA.")),
            ),
            httpToggle(t("Allow plain HTTP to a gateway on this computer")),
            h("p", { class: "hint" },
              t("PPMA sends one text request per task and reads back only the final answer: no tool traces, no reasoning, no files.")),
          ]
        : meta.cli
          ? [
              field(slot, "model", t("CLI model (optional)"), "text", t("Enter a model name"), saved.model),
              cliModelDiscovery(slot, kind),
              h("p", { class: "hint" },
                t("Choose an explicit model to control cost. Leaving this blank uses the CLI's default, which may be expensive.")),
              kind === "codex" && sessionField(slot, saved),
            ]
          : kind === null && Object.keys(view.remembered ?? {}).length > 0
            ? [
              // Erasing is its own explicit choice, confirmed on Save (#1344).
              h("label", { class: "check" },
                h("input", {
                  type: "checkbox",
                  checked: Boolean(values.forget),
                  "data-engine-forget": slot,
                  onchange: (event) => {
                    values.forget = event.target.checked;
                    state.message = null;
                  },
                }),
                h("span", {}, t("Also forget every saved model and its API key"))),
            ]
            : [];

    // System-1 sits nested under its checkbox: no heading of its own, just the status.
    const head = title
      ? h(
          "div",
          { class: "slot-head" },
          h("div", {}, h("h3", { class: "slot-title" }, title), h("p", { class: "slot-sub" }, subtitle)),
          statusPill(view, slot),
        )
      : h("div", { class: "slot-head nested-head" }, statusPill(view, slot));

    // A saved slot shows what is stored, read-only, with Update to reopen the fields.
    if (isReadOnly(slot)) {
      return h(
        "section",
        { class: title ? "slot" : "slot nested" },
        head,
        profilesRow(slot, view),
        modelSummary(slot, view, meta),
        detailNode(slot, view),
        messageFor(slot),
        h(
          "div",
          { class: "row" },
          h("button", {
            class: "btn btn-primary", type: "button",
            disabled: state.busy !== null,
            "data-engine-update": slot,
            "aria-label": t("Update the {slot}", { slot: SLOT_NAME[slot] }),
            onclick: () => {
              editing[slot] = true;
              editingSaved[slot] = true;
              state.message = null;
              draw();
            },
          }, t("Update")),
          h("button", {
            class: "btn", type: "button",
            disabled: state.busy !== null || !isTestable(slot),
            "data-engine-test": slot,
            ...busyName(state.busy === `test-${slot}`, t("Test connection for the {slot}", { slot: SLOT_NAME[slot] }), t("Testing connection for the {slot}…", { slot: SLOT_NAME[slot] })),
            onclick: () => test(slot),
          }, busyLabel(state.busy === `test-${slot}`, t("Test connection"), t("Testing…"))),
        ),
      );
    }

    return h(
      "section",
      { class: title ? "slot" : "slot nested" },
      head,
      profilesRow(slot, view),
      select && h("label", { class: "field" }, h("span", { class: "field-label" }, t("Backend")), select),
      select && h("p", { class: "hint" }, meta.hint),
      ...fields,
      !isApi && meta.cli && h("p", { class: "hint mono" }, t("$ {cli}  ·  login checked when you test", { cli: meta.cli })),
      // Keep the saved diagnostic in the DOM even when a test repeats it: typing edits the
      // existing nodes in place, so it must be possible to restore this detail on edit/revert.
      // Keep one dormant detail node for configured engines even before their first error:
      // health polls update the existing node in place without redrawing edited fields.
      view.kind && kind === view.kind && detailNode(slot, view),
      messageFor(slot),
      h(
        "div",
        { class: "row" },
        h("button", { class: "btn btn-primary", type: "button", ...busyName(state.busy === `save-${slot}`, t("Save the {slot}", { slot: SLOT_NAME[slot] }), t("Saving the {slot}…", { slot: SLOT_NAME[slot] })), disabled: state.busy !== null, onclick: () => save(slot) }, busyLabel(state.busy === `save-${slot}`, t("Save"), t("Saving…"))),
        // Update opened this editor over a saved slot: Cancel drops the edits and goes back to
        // the read-only summary without saving (#818 F1).
        editing[slot] && editingSaved[slot] && h("button", {
          class: "btn", type: "button",
          disabled: state.busy !== null,
          "data-engine-cancel": slot,
          "aria-label": t("Cancel editing the {slot}", { slot: SLOT_NAME[slot] }),
          onclick: () => {
            editing[slot] = false;
            editingSaved[slot] = false;
            // The live saved state: a poll may have changed it since this card was drawn (#818 F6).
            form[slot] = { kind: state[slot]?.kind ?? null };
            drafts[slot] = {};
            if (slot === "main") kindTouched = false;
            state.message = null;
            draw();
          },
        }, t("Cancel")),
        h("button", {
          class: "btn", type: "button",
          disabled: state.busy !== null || !isTestable(slot),
          "data-engine-test": slot,
          ...busyName(state.busy === `test-${slot}`, t("Test connection for the {slot}", { slot: SLOT_NAME[slot] }), t("Testing connection for the {slot}…", { slot: SLOT_NAME[slot] })),
          onclick: () => test(slot),
        }, busyLabel(state.busy === `test-${slot}`, t("Test connection"), t("Testing…"))),
      ),
      isDirty(slot) && isTestable(slot)
        ? h("p", { class: "hint" }, t("You can test these settings before saving them."))
        : null,
    );
  };

  const s1Card = () => {
    const view = state.system1 ?? { kind: null, status: "not_configured" };
    form.system1.kind = "openai";
    return h(
      "section",
      { class: "slot" },
      h(
        "label",
        { class: "check" },
        h("input", {
          type: "checkbox",
          checked: state.s1Enabled,
          disabled: state.busy !== null,
          onchange: (event) => {
            state.s1Enabled = event.target.checked;
            state.message = null;
            if (!state.s1Enabled && state.system1?.kind) disconnect("system1");
            else draw();
          },
        }),
        h(
          "span",
          {},
          h("span", { class: "slot-title" }, t("Include a System-1 model")),
          h(
            "span",
            { class: "slot-sub block" },
            t("A fast model for quick typed choices (triage, scoring). Off: the main agent answers them."),
          ),
        ),
      ),
      state.s1Enabled && slotCard("system1", null, null, view),
      // Turning it off hides the card: say here that it is on its way, then how it went.
      !state.s1Enabled && state.busy === "save-system1" &&
        h("p", { class: "message busy-line", "aria-busy": "true" }, spinner(), t("Turning System-1 off…")),
      !state.s1Enabled && state.busy === null && state.message?.slot === "system1" &&
        h("p", { class: `message ${state.message.tone}` }, state.message.text),
      // Off keeps System-1's saved settings and key (#1344); erasing them is its own
      // confirmed choice, as for the main agent (#1350).
      !state.s1Enabled && Object.keys(view.remembered ?? {}).length > 0 &&
        h("div", { class: "row" },
          h("button", {
            class: "btn", type: "button",
            disabled: state.busy !== null,
            "data-engine-forget": "system1",
            onclick: () => forgetSystem1(),
          }, t("Forget System-1's saved settings"))),
    );
  };

  // #1199: codex's session mode, kept per backend like its model (#904).
  const sessionField = (slot, saved) => {
    const current = form[slot].session ?? saved.session ?? "same";
    return h("div", {},
      h("label", { class: "field" },
        h("span", { class: "field-label" }, t("Sessions")),
        h("select", {
          class: "input",
          name: "session",
          "data-engine-session": slot,
          onchange: (event) => {
            form[slot].session = event.target.value;
            state.message = null;
            draw();
          },
        },
        h("option", { value: "same", selected: current === "same" },
          t("Same session per task (cached, much cheaper)")),
        h("option", { value: "fresh", selected: current === "fresh" },
          t("A fresh session for every ask")),
        ),
      ),
      h("p", { class: "hint" },
        t("Codex caches a prompt only within one session. With the same session, each ask sends only what changed; a new session starts when the surface is rebuilt or the session grows.")),
    );
  };

  const field = (slot, name, label, type, placeholder, value, extra = {}) => {
    const input = h("input", {
      class: "input",
      type,
      name,
      placeholder,
      ...extra,
      autocomplete: type === "password" ? "off" : null,
      spellcheck: "false",
      value: form[slot][name] ?? value ?? "",
      "data-engine-key": name === "api_key" ? slot : null,
      oninput: (event) => {
        form[slot][name] = event.target.value;
        if (name === "model") form[slot].editedModel = true;
        if (name === "base_url") {
          const http = isHttpUrl(event.target.value);
          const toggle = root.querySelector(`[data-engine-http-toggle="${slot}"]`);
          if (toggle) {
            toggle.disabled = !http;
            if (!http) toggle.checked = false;
          }
          if (!http) form[slot].allow_insecure_http = false;
          // The key is kept only for the URL it was saved with: say so as the URL changes.
          const key = root.querySelector(`[data-engine-key="${slot}"]`);
          if (key) key.placeholder = keyHint(slot);
        }
        // Editing invalidates any prior probe result. Update the pill and
        // message in-place rather than redrawing (which would lose focus).
        if (state.message?.slot === slot) {
          state.message = null;
          root.querySelector(`[data-engine-message="${slot}"]`)?.remove();
        }
        const pill = root.querySelector(`[data-engine-status="${slot}"]`);
        if (pill) {
          const draft = isDirty(slot);
          const status = draft ? "untested" : (state[slot]?.status ?? "not_configured");
          pill.className = `status status-${status}`;
          paintPill(pill, draft ? t("Not saved") : (STATUS_TEXT[status] ?? status));
        }
        refreshTestAvailability(slot);
      },
    });
    return h("label", { class: "field" }, h("span", { class: "field-label" }, label), input);
  };

  // Repaint a live pill in place: the visible label and the accessible name move together,
  // because a status role names from the author and every verdict change must rename it (#2302 F7).
  const paintPill = (pill, text) => {
    const label = pill.querySelector(".engine-status-label");
    if (label) label.textContent = text;
    pill.setAttribute("aria-label", text);
  };

  const statusPill = (view, slot) => {
    const draft = isDirty(slot);
    const status = draft ? "untested" : (view?.status ?? "not_configured");
    // role=status names the slot's live verdict for readers and the GUI journey (#2046); a
    // status's accessible name comes from the author, so it is labelled explicitly rather
    // than left for the content to provide.
    const label = draft ? t("Not saved") : (STATUS_TEXT[status] ?? status);
    return h("span", { class: `status status-${status}`, role: "status", "aria-label": label, "data-engine-status": slot }, h("span", { class: "light" }), h("span", { class: "engine-status-label" }, label));
  };

  const messageFor = (slot) =>
    state.message?.slot === slot ? h("p", { class: `message ${state.message.tone}`, "data-engine-message": slot }, state.message.text) : null;

  // The slot's key is kept for the URL it was saved with: a blank key field keeps it then.
  // Both URL-addressed backends store their credential this way (an API key, an A2A token).
  const hasSavedKey = (slot) => {
    const kind = form[slot].kind;
    if (kind !== "openai" && kind !== "jiuwenswarm-a2a") return false;
    const saved = savedFor(slot, kind);
    const url = (form[slot].base_url ?? saved.base_url ?? "").trim().replace(/\/+$/, "");
    return Boolean(saved.has_api_key) && url === (saved.base_url ?? "");
  };

  const keyHint = (slot) =>
    hasSavedKey(slot) ? t("Saved in keychain (leave blank to keep)") : "sk-…";

  // #1861: the three price boxes, in the order the form shows them, so a refusal names the one
  // that is wrong instead of pointing at all three. The labels match the fields above.
  const PRICE_FIELDS = [
    ["price_input", "Input price (USD per 1M tokens)"],
    ["price_output", "Output price (USD per 1M tokens)"],
    ["price_cache_read", "Cache-read price (USD per 1M tokens)"],
  ];

  // #1861: a blank price means "not priced"; a typed 0 is a real answer ("this endpoint is
  // free"), so the two never collapse into each other on the way to the server.
  const parsePrice = (raw) => {
    const text = String(raw ?? "").trim();
    if (text === "") return null;
    const value = Number(text);
    return Number.isFinite(value) && value >= 0 ? value : undefined;
  };

  const priceChange = (values) => {
    const parts = [
      ["input_usd_per_million", parsePrice(values.price_input)],
      ["output_usd_per_million", parsePrice(values.price_output)],
      ["cache_read_usd_per_million", parsePrice(values.price_cache_read)],
    ];
    if (parts.some(([, value]) => value === undefined)) return undefined;
    const prices = {};
    for (const [key, value] of parts) if (value !== null) prices[key] = value;
    return Object.keys(prices).length > 0 ? prices : null;
  };

  const priceSignature = (prices) => JSON.stringify([
    prices?.input_usd_per_million ?? null,
    prices?.output_usd_per_million ?? null,
    prices?.cache_read_usd_per_million ?? null,
  ]);

  const changeFor = (slot) => {
    const values = form[slot];
    const kind = values.kind;
    if (kind === null) return values.forget ? { kind: null, forget: true } : { kind: null };
    const saved = savedFor(slot, kind);
    if (kind !== "openai" && kind !== "jiuwenswarm-a2a") {
      const change = { kind, model: (values.model ?? saved.model ?? "").trim() || null };
      if (kind === "codex") change.session = values.session ?? saved.session ?? "same";
      return change;
    }
    const change = {
      kind,
      base_url: (values.base_url ?? saved.base_url ?? "").trim() || null,
      model: (values.model ?? saved.model ?? "").trim() || null,
      allow_insecure_http: isHttpUrl(values.base_url ?? saved.base_url ?? "")
        && (values.allow_insecure_http ?? saved.allow_insecure_http ?? false),
    };
    if (kind === "jiuwenswarm-a2a") {
      // The server refuses a JiuwenSwarm backend nobody attested (#807).
      change.a2a_attested = Boolean(values.a2a_attested ?? saved.a2a_attested ?? false);
      // A gateway form shows no price inputs, so it keeps whatever an API caller set (#1861).
      if (saved.prices) change.prices = saved.prices;
    } else {
      // A box this session never touched keeps the price the slot saved for this backend, so a
      // save that changes only the model does not erase what the owner typed before (#1861).
      const prices = priceChange({
        price_input: values.price_input ?? saved.prices?.input_usd_per_million,
        price_output: values.price_output ?? saved.prices?.output_usd_per_million,
        price_cache_read: values.price_cache_read ?? saved.prices?.cache_read_usd_per_million,
      }) ?? null;
      if (prices) change.prices = prices;
    }
    const key = (values.api_key ?? "").trim();
    if (key) change.api_key = key;
    return change;
  };

  const isDirty = (slot) => {
    const shown = changeFor(slot);
    const saved = state[slot] ?? { kind: null };
    if (shown.kind !== saved.kind) return true;
    if (shown.kind !== "openai" && shown.kind !== "jiuwenswarm-a2a") {
      return shown.kind !== null && (shown.model !== (saved.model ?? null)
        || (shown.kind === "codex" && shown.session !== (saved.session ?? "same")));
    }
    return shown.base_url !== (saved.base_url ?? null)
      || shown.model !== (saved.model ?? null)
      || shown.allow_insecure_http !== Boolean(saved.allow_insecure_http)
      || Boolean(shown.api_key)
      || priceSignature(shown.prices) !== priceSignature(saved.prices)
      || (shown.kind === "jiuwenswarm-a2a"
        && shown.a2a_attested !== Boolean(saved.a2a_attested));
  };

  const isTestable = (slot) => {
    const draft = changeFor(slot);
    if (!draft.kind) return false;
    if (draft.kind === "jiuwenswarm-a2a") return Boolean(draft.base_url && draft.a2a_attested);
    return draft.kind !== "openai" || Boolean(draft.base_url && draft.model);
  };

  const refreshTestAvailability = (slot) => {
    // Update in place: redrawing while typing would lose focus and the caret.
    const button = root.querySelector(`[data-engine-test="${slot}"]`);
    if (button) {
      button.disabled = state.busy !== null || !isTestable(slot);
      button.title = !isTestable(slot)
        ? (changeFor(slot).kind === "jiuwenswarm-a2a"
          ? t("Enter the gateway's A2A endpoint and confirm its deployment to test.")
          : t("Enter a model URL and model name to test."))
        : "";
    }
    const draft = isDirty(slot);
    const view = state[slot] ?? { kind: null, status: "not_configured" };
    const status = draft ? "untested" : view.status;
    const pill = root.querySelector(`[data-engine-status="${slot}"]`);
    if (pill) {
      pill.className = `status status-${status}`;
      paintPill(pill, draft ? t("Not saved") : (STATUS_TEXT[status] ?? status));
    }
    // The old saved engine's diagnostic must not be presented as draft health.
    const detail = root.querySelector(`[data-engine-detail="${slot}"]`);
    if (detail?.matches?.(`[data-engine-detail="${slot}"]`)) {
      detail.hidden = draft || !state[slot]?.detail;
    }
    // An earlier probe tested a *different* form; discard its result on input.
    if (state.message?.slot === slot) {
      state.message = null;
      const message = root.querySelector(`[data-engine-message="${slot}"]`);
      if (message?.matches?.(`[data-engine-message="${slot}"]`)) message.remove();
    }
  };

  // A test or save outlives the panel (#739): closed mid-way, its outcome shows on the home screen.
  const OPEN_MODEL = { label: t("Open"), run: () => { window.location.hash = "model"; } };
  const outlive = (key, text, done, failed, action) =>
    track(key, { text, done, failed, action: OPEN_MODEL, visible: () => !disposed }, action);

  const run = async (slot, busy, action, success) => {
    state.busy = `${busy}-${slot}`;
    state.message = null;
    draw();
    try {
      const view = await outlive(
        `engine-${busy}:${slot}`,
        busy === "test" ? t("Testing your {slot}…", { slot: SLOT_NAME[slot] }) : t("Saving your {slot}…", { slot: SLOT_NAME[slot] }),
        (result) => busy !== "test"
          ? t("Your {slot} is saved.", { slot: SLOT_NAME[slot] })
          : result?.status === "works"
            ? t("Your {slot} works.", { slot: SLOT_NAME[slot] })
            : { state: "failed", text: t("Your {slot} test failed", { slot: SLOT_NAME[slot] }), detail: result?.detail ?? null },
        busy === "test" ? t("Couldn't test your {slot}", { slot: SLOT_NAME[slot] }) : t("Couldn't save your {slot}", { slot: SLOT_NAME[slot] }),
        action,
      );
      const wasProfiled = Boolean(state[slot]?.profile_id);
      state[slot] = view;
      form[slot].api_key = "";
      form[slot].editedModel = false;
      // Saving a slot can change which saved connection it runs — or stop it running one by
      // switching backend — so the registry is re-read with it, and the row above never keeps an
      // older marker (#1464 F9). A save that cannot touch one skips that read.
      if (busy !== "test" && (wasProfiled || view.profile_id || view.kind === "openai")) {
        await refreshProfiles();
      }
      state.message = success(view);
    } catch (error) {
      state.message = { slot, tone: "error", text: describe(error, form[slot].kind) };
    }
    state.busy = null;
    draw();
  };

  const save = (slot) => {
    const change = changeFor(slot);
    // #1861: a price is a number of 0 or more, or blank for "not priced". Refused here, naming
    // the box, so the owner reads which one to fix instead of a server validation error.
    const wrongPrice = PRICE_FIELDS.find(([name]) => parsePrice(form[slot][name]) === undefined);
    if (form[slot].kind === "openai" && wrongPrice) {
      state.message = {
        slot, tone: "error",
        text: t("Enter a price of 0 or more for {field}, or leave it blank.",
          { field: t(wrongPrice[1]) }),
      };
      draw();
      return;
    }
    if (change.kind === "openai" && (!change.base_url || !change.model)) {
      state.message = { slot, tone: "error", text: t("Base URL and model are both needed.") };
      draw();
      return;
    }
    if (change.kind === "jiuwenswarm-a2a" && (!change.base_url || !change.a2a_attested)) {
      state.message = {
        slot, tone: "error",
        text: t("The A2A endpoint and the deployment attestation are both needed."),
      };
      draw();
      return;
    }
    if (change.forget && !window.confirm?.(
      t("Forget every saved model and its API key? You will have to type them again."))) return;
    const previous = state[slot] ?? { kind: null };
    return run(slot, "save", () => engines.update(slot, change), (view) => {
      editing[slot] = false;
      editingSaved[slot] = false;
      // A Forget is done once: the next Save must not erase or ask again (#1350).
      form[slot].forget = false;
      // Saved: the slot now remembers each backend's settings itself (#904).
      drafts[slot] = {};
      // #779: only a *saved* change of the main Backend starts a new usage session;
      // an unsaved edit and a save of the same settings leave the session alone.
      // A new key alone is a change too: both views only say a key is present (#838 review F2).
      if (slot === "main" && (Boolean(change.api_key) || backendSettingsChanged(previous, view))) {
        beginUsageSession();
      }
      // #789: another provider kept the previous one's privacy choice; say so, default kept.
      const text = view.trust_kept_from
        ? t("Saved. Test the connection to be sure it works. What it may see is kept from {previous}; review it under Privacy.", { previous: view.trust_kept_from })
        : t("Saved. Test the connection to be sure it works.");
      return { slot, tone: "ok", text };
    });
  };

  const test = async (slot) => {
    if (state.busy !== null || !isTestable(slot)) return;
    // A draft probe is deliberately read-only: do not replace the active
    // engine, write to keychain, or clear the user's unsaved API key.
    if (isDirty(slot)) {
      const change = changeFor(slot);
      state.busy = `test-${slot}`;
      state.message = null;
      draw();
      try {
        const result = await outlive(
          `engine-test:${slot}`,
          t("Testing your {slot}…", { slot: SLOT_NAME[slot] }),
          (probe) => probe?.status === "works"
            ? t("The new {slot} settings work. Open Configure your model to save them.", { slot: SLOT_NAME[slot] })
            : { state: "failed", text: t("The new {slot} settings failed", { slot: SLOT_NAME[slot] }), detail: probe?.detail ?? null },
          t("Couldn't test your {slot}", { slot: SLOT_NAME[slot] }),
          () => engines.probe(slot, change),
        );
        state.message = {
          slot, probe: true, tone: result.status === "works" ? "ok" : "error",
          text: result.status === "works"
            ? t("Connection works. Click Save to use these settings.")
            : t("{detail} Settings were not saved.", { detail: result.detail ?? t("Connection test failed.") }),
        };
      } catch (error) {
        state.message = { slot, probe: true, tone: "error", text: describe(error, change.kind) };
      } finally {
        state.busy = null;
        draw();
      }
      return;
    }
    return run(slot, "test", () => engines.test(slot), (view) =>
      view.status === "works"
        ? { slot, tone: "ok", text: t("Connected. PPMA can think with this model.") }
        : view.status === "failing"
          ? { slot, tone: "error", text: view.detail ?? t("The test failed.") }
          : null,
    );
  };

  const disconnect = async (slot) => {
    // System-1 checkbox off: clear only the optional slot; there is no Disconnect button.
    await run(slot, "save", () => engines.update(slot, { kind: null }), () => {
      // Nothing saved any more: an editor opened by Update has nothing to go back to (#818 F9).
      editing[slot] = false;
      editingSaved[slot] = false;
      return { slot, tone: "ok", text: t("System-1 disabled.") };
    });
    state.s1Enabled = Boolean(state.system1?.kind);
    draw();
  };

  const forgetSystem1 = async () => {
    if (!window.confirm?.(
      t("Forget every saved model and its API key? You will have to type them again."))) return;
    await run("system1", "save", () => engines.update("system1", { kind: null, forget: true }),
      () => ({ slot: "system1", tone: "ok", text: t("System-1's saved settings are forgotten.") }));
  };

  // A saved engine change re-derives the roster (#934): a slot that is no longer an openai
  // engine loses its checkbox, so the GUI never offers an id the backend would now reject.
  // Never redraw under the user's caret.
  const onEnginesChanged = async () => {
    if (!root.isConnected) return;
    await loadDispatch();
    // Under the caret the redraw waits for the next health tick, which honours redrawWanted.
    if (typing()) redrawWanted = true;
    else draw();
  };
  window.addEventListener?.("ppma:engines-changed", onEnginesChanged);

  draw();
  load();
  return () => {
    disposed = true;
    if (pollTimer !== null) window.clearInterval(pollTimer);
    window.removeEventListener?.("ppma:engines-changed", onEnginesChanged);
  };
}

function describe(error, kind) {
  if (error instanceof PpmaError) {
    if (error.status === 401 || error.status === 403) {
      return t("PPMA cannot access its model settings. Restart the PPMA desktop app and try again.");
    }
    if (error.status === 503 && error.message.includes("Unable to save engine settings or OS keychain")) {
      return t("PPMA couldn't save your model settings. Check your system credential store and retry.");
    }
    return error.message;
  }
  return String(error?.message ?? error);
}

