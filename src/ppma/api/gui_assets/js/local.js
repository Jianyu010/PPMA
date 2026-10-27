// Settings → Configure your model: the engine preference (#773). One card that says which engine
// PPMA tries first, whether it may switch to the other, what the local model's technical state is
// right now, and — when there is none — what this machine could install. It reuses the proactivity
// page's dial (.dial, styles.css) so the two settings a thumb moves look and behave the same,
// keyboard included.
//
// The card renders; it never calls PPMA. model.js owns the state, the saves and the messages.

import { fill, h } from "./dom.js";
import { localModelChoices, selectedLocalModel } from "./local-model-choice.js";
import { t } from "./i18n.js";
import {
  DIAL_MAX,
  DIAL_MIN,
  activityItems,
  dialPosition,
  installPercent,
  installResumable,
  installRunning,
  installSize,
  preferredEngine,
} from "./preference.js";

/** The two named ends of the dial; the thumb may sit anywhere between them. */
const ENDS = [
  { position: DIAL_MIN, engine: "local", label: t("Local first") },
  { position: DIAL_MAX, engine: "api", label: t("API only") },
];

const END_LABEL = { local: t("Local first"), api: t("API first") };

// The fixed sentence every preference control carries (#773 §9): the dial decides the normal first
// pick, and it is not a permission. Never reword it per page: it is the same promise everywhere.
const SWITCH_NOTE = t(
  "If one engine fails or its answer isn't good enough, PPMA may switch to the other one. What each engine may see is set separately.",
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

// The chooser's three sizes (§8.2). The catalog sends a name this build knows; anything else is
// shown as PPMA received it, because a name the page cannot translate is still better than none.
const CANDIDATE_LABEL = {
  lightweight: t("Lightweight"),
  balanced: t("Balanced"),
  stronger: t("Stronger"),
};

// Where an install job is (§8.4), in the owner's words. None of these is a verdict on quality: the
// last one says the model answered a test question, not that PPMA will send it a real one.
const INSTALL_PHASE = {
  preparing_runtime: t("Preparing the local runtime"),
  downloading: t("Downloading the model"),
  verifying: t("Checking what was downloaded"),
  starting: t("Starting the local service"),
  benchmarking: t("Asking it a few test questions"),
  ready_unprofiled: t("Downloaded and checked"),
  paused: t("Paused"),
  cancelled: t("Stopped"),
  failed: t("Did not finish"),
};

// Why a job stopped, in the owner's words (§8.4: one bounded reason, never a stack trace).
const INSTALL_ERROR = {
  "digest-unresolved": t("This build has no pinned download for that model."),
  "snapshot-stale": t("This machine changed since it was checked."),
  "disk-space": t("There is not enough free disk space."),
  "download-failed": t("The download failed."),
  "verify-failed": t("What was downloaded does not match the manifest."),
  "runtime-missing": t("The local runtime is missing or too old."),
  "start-failed": t("The local service did not answer."),
  "benchmark-failed": t("The test on this machine failed."),
  "unsupported-platform": t("This platform is not supported yet."),
  cancelled: t("You stopped it."),
  interrupted: t("PPMA stopped while this was running."),
};

/**
 * What the install's own test concluded (§8.4, D13), in the owner's words.
 *
 * A verdict is not a quality score: it says whether this machine can serve a reply from the model,
 * and it is only ever a recommendation. Buying or downloading another model is the owner's
 * decision, so every sentence that suggests a lighter one also says PPMA will not fetch it alone.
 */
const BENCHMARK_VERDICT = {
  ready: t("It works on this machine."),
  slow: t("It works, but a warm answer is slow here."),
  limited: t("It works, but not for every question."),
  unsuitable: t("It cannot do what an install has to prove."),
};

const BENCHMARK_HINT = {
  slow: t("A lighter model would answer sooner. PPMA downloads another one only if you choose it."),
  limited: t("Another model may suit this machine better. PPMA downloads one only if you choose it."),
  unsuitable: t(
    "Try a lighter or different model. PPMA downloads another one only if you choose it.",
  ),
};

/**
 * Why a check did not pass, said about that check rather than in general.
 *
 * "Unproven" is its own answer: a service that never says whether an answer was cut off has not
 * been seen to obey the cap, and this card may not report that as a pass (§8.4).
 */
const CHECK_NOTE = {
  text: {
    refused: t("It did not answer a one-word question."),
    unproven: t("This service does not say whether it answered."),
  },
  json: {
    refused: t("It did not return a JSON object."),
    unproven: t("This service does not say whether it returned a JSON object."),
  },
  truncation: {
    refused: t("It did not stop at the answer-length cap."),
    unproven: t("This service does not say whether an answer was cut off."),
  },
  window: {
    refused: t("It did not answer a long input."),
    unproven: t("This service does not say whether it read the long input."),
  },
};

/**
 * The preference card. `view` is the RoutingView PPMA answered, or null when PPMA is not connected
 * and nothing may be saved; `onChange` receives a RoutingUpdate to save. `candidates` is the
 * CandidateList PPMA offered this machine (null when it could not be read), and `job` the one
 * install being watched.
 */
export function localCard(
  view,
  {
    busy = false,
    diagnostics = null,
    candidates = null,
    installs = [],
    selectedModel = null,
    onSelectModel = () => {},
    job = null,
    onChange = () => {},
    onInstall = () => {},
    onAttach = () => {},
    onCancel = () => {},
    onResume = () => {},
    onStart = () => {},
    onProbe = () => {},
    confirmDelete = false,
    onDeleteAsk = () => {},
    onDelete = () => {},
    onDeleteKeep = () => {},
    message = null,
  } = {},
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
        h("p", { class: "slot-sub" }, t("Replies, event filtering and extraction.")),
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
  body.push(h("p", { class: "hint", "data-preference-note": "" },
    position === DIAL_MAX ? t("API only: no local inference, fallback or comparison.") : SWITCH_NOTE));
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
  body.push(localStateRow(view.local, { busy, onStart, onProbe }));
  // What PPMA put on disk, and the one way to get that space back. Shown only when an install
  // record says a model is there: an empty row would be a nag for an owner who never installed.
  body.push(removeModelRow(view.local, { busy, confirming: confirmDelete, onAsk: onDeleteAsk, onDelete, onKeep: onDeleteKeep }));
  // The optional half: this machine could take a model PPMA downloads itself, and a job that is
  // already running is shown here rather than being lost when the page is reopened (§8.4).
  body.push(installBlock({ view, candidates, installs, selectedModel, onSelectModel,
    job, busy, onInstall, onAttach, onCancel, onResume }));
  // What routing actually did, not what it is set to do (#773 §16). Absent when no routed reply has
  // happened yet or the counts were not readable: an empty line is better than a row of zeroes.
  const activity = activityItems(diagnostics);
  body.push(h("div", { "data-local-observations": "" },
    activity.length > 0 ? activityRow(activity) : null));
  if (view.api_ready === false) {
    body.push(h("p", { class: "hint", "data-api-missing": "" },
      t("No API engine is configured, so PPMA cannot answer until you save one above.")));
  }
  // Two slots pointing at one engine are one target, not a main and a backup (§7, #773 E05). It is
  // a note, not a refusal: the owner may have meant exactly that while trying a model out.
  if (view.shared_engine === true) {
    body.push(h("p", { class: "hint", "data-routing-same-engine": "" },
      t("The local model and the API engine are the same endpoint and model, so neither backs the other up. Point them at different engines to get a real fallback.")));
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
    // The value says which end the thumb asks for; the sentence beside it says what happens when
    // that engine fails, which is the half a reader cannot get from the value. Named rather than
    // announced as a live region: `role="status"` would read the whole sentence again on every
    // arrow key, while a description is read once when the control takes focus.
    "aria-describedby": "engine-preference-help",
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
      // What the thumb's description points at. The end's own name stays out of it, because
      // `aria-valuetext` already speaks that: the description carries only the consequence.
      h("span", { id: "engine-preference-help" }, summarySwitch(position)),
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
  if (position === DIAL_MAX) return t("API only");
  const engine = preferredEngine(position);
  return engine === null ? String(position) : END_LABEL[engine];
}

/** "Local first." — the end the dial asks for, or the position when it has no engine. */
function summaryEnd(position) {
  const engine = preferredEngine(position);
  return engine === null ? "" : t("{end}. ", { end: ariaText(position) });
}

/** Which engine answers when the preferred one fails. */
function summarySwitch(position) {
  if (position === DIAL_MAX) return t("The local model is not used, even if the API fails.");
  return preferredEngine(position) === "local"
    ? t("If the local model fails, PPMA goes to the API engine.")
    : t("If the API engine fails, PPMA goes to the local model.");
}

/** The local model's state in the owner's words: a technical fact, never a verdict on quality. */
function localSentence(local) {
  const status = LOCAL_STATUS[local.status] ?? local.status;
  const mode = DEPLOYMENT[local.deployment_mode];
  let sentence;
  if (!mode) sentence = t("No local model yet.");
  else if (local.model) sentence = t("{mode}: {status}, answering as {model}.", { mode, status, model: local.model });
  else sentence = t("{mode}: {status}.", { mode, status });
  return sentence;
}

/** Update observations only: the dial, chooser, credentials and unsaved edits stay in place. */
export function updateLocalObservations(root, view, diagnostics) {
  const summary = root.querySelector?.("[data-local-summary]");
  if (summary && view?.local) summary.textContent = localSentence(view.local);
  const detail = root.querySelector?.("[data-local-detail]");
  if (detail) {
    detail.textContent = view?.local?.detail ?? "";
    detail.hidden = !view?.local?.detail;
  }
  const observation = root.querySelector?.("[data-local-observations]");
  if (observation) {
    const items = activityItems(diagnostics);
    fill(observation, items.length ? activityRow(items) : null);
  }
}

function localStateRow(local, { busy = false, onStart = () => {}, onProbe = () => {} } = {}) {
  if (!local) return null;
  // The one state a button can leave: PPMA started this runtime before and could not start it
  // again on the last try (§8.1). An engine the owner runs gets no button, because PPMA never
  // starts it — a click there would change nothing and leave the same sentence on screen.
  const restart = local.status === "stopped" && local.deployment_mode === "managed"
    ? h("button", {
      class: "btn",
      type: "button",
      disabled: busy,
      "data-local-start": "",
      onclick: () => onStart(),
    }, t("Start it again"))
    : null;
  return h(
    "div",
    { class: "field", "data-local-state": "" },
    h("span", { class: "field-label" }, t("Current local model")),
    h("p", { class: "hint", "data-local-summary": "" }, localSentence(local)),
    h("p", { class: "hint", "data-local-detail": "", hidden: !local.detail }, local.detail ?? ""),
    restart,
    local.model && local.deployment_mode !== "none" ? h("button", {
      class: "btn", type: "button", disabled: busy, "data-local-probe": "",
      onclick: () => onProbe(),
    }, t("Refresh status")) : null,
  );
}

/**
 * The model PPMA installed, and the one way to give the space back (§8.2, D15).
 *
 * Deleting is permanent, so it takes two clicks and the second one says what it does. A model
 * PPMA cannot remove gets no block: the current-model selector already identifies it (D12).
 */
function removeModelRow(local, { busy = false, confirming = false, onAsk = () => {}, onDelete = () => {}, onKeep = () => {} } = {}) {
  if (!local?.installed_model || !local.removable) return null;
  const size = installSize(local.reclaimable_bytes);
  const what = size === null
    ? t("PPMA installed {model}.", { model: local.installed_model })
    : t("PPMA installed {model}, using {size}.", { model: local.installed_model, size });
  const controls = local.removable
    ? (confirming
      ? [
        h("button", {
          class: "btn danger",
          type: "button",
          disabled: busy,
          "data-local-delete-confirm": "",
          onclick: () => onDelete(),
        }, t("Delete it for good")),
        h("button", {
          class: "btn",
          type: "button",
          disabled: busy,
          "data-local-delete-keep": "",
          onclick: () => onKeep(),
        }, t("Keep it")),
      ]
      : [
        h("button", {
          class: "btn",
          type: "button",
          disabled: busy,
          "data-local-delete": "",
          onclick: () => onAsk(),
        }, size === null ? t("Delete the model") : t("Delete the model ({size})", { size })),
      ])
    : [];
  return h(
    "div",
    { class: "field", "data-local-removable": "" },
    h("span", { class: "field-label" }, t("The model on this machine")),
    h("p", { class: "hint" }, what),
    local.removable
      ? (confirming
        ? h("p", { class: "hint" }, t("Deleting removes the files. PPMA keeps your API settings and answers from the API engine."))
        : h("p", { class: "hint" }, t("Deleting frees the space and leaves you on the API engine.")))
      : h("p", { class: "hint", "data-local-foreign": "" },
        t("PPMA did not download this model, or cannot tell, so it will not delete it. Remove it with the runtime you use.")),
    controls,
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

// ------------------------------------------------------------ the optional install (#773 §8.2, §8.4)
//
// A skippable part of the product: PPMA can download and check a local model for the owner, and the
// API engine alone keeps working whether or not they ever do. So the block never nags — an empty
// offer says the machine has no room and stops there — and a candidate is a name with its cost, not
// a recommendation: this build has measured nothing on this hardware (§8.2).

/** The install block: the candidates this machine can take, and the one job PPMA is running. */
function installBlock({ view, candidates, installs, selectedModel, onSelectModel,
  job, busy, onInstall, onAttach, onCancel, onResume }) {
  const offered = candidates?.candidates ?? [];
  const choices = localModelChoices(view, candidates, job ? [job, ...installs] : installs);
  const selected = selectedLocalModel(choices, selectedModel);
  const body = [
    h("span", { class: "field-label" }, t("Choose a local model")),
  ];
  if (choices.length > 0) {
    const chooser = h("select", {
      class: "input", "aria-label": t("Local model"), "data-local-model-select": "",
      disabled: busy, onchange: event => onSelectModel(event.target.value),
    }, choices.map(choice => h("option", {
      value: choice.model, selected: choice.model === selected?.model,
    }, `${choice.model} · ${choice.current ? t("Current") : choice.job ? t("Installed") : t("Not installed")}`)));
    chooser.value = selected.model;
    body.push(chooser);
    if (selected.current) {
      body.push(h("button", {
        class: "btn", type: "button", disabled: true, "data-local-switch": "",
      }, t("Current model")));
    } else if (selected.job) {
      body.push(h("button", {
        class: "btn", type: "button", disabled: busy,
        "data-local-switch": selected.job.job_id,
        "data-install-attach": selected.job.job_id,
        onclick: () => onAttach(selected.job.job_id),
      }, t("Use this model")));
    } else if (selected.candidate) {
      body.push(candidateRow(selected.candidate, { busy, onInstall }));
    }
  } else if (candidates === null) {
    body.push(h("p", { class: "hint", "data-install-unknown": "" },
      t("PPMA has not read what this machine could run.")));
  } else if (offered.length === 0) {
    body.push(h("p", { class: "hint", "data-install-none": "" },
      t("No model PPMA reviewed fits this machine, so the API engine answers alone.")));
  }
  // A finished job is only "not attached" while the local binding is something else. Once it is
  // this model, the row says so and offers no second attempt at the same step (§8.5).
  const local = view?.local ?? null;
  // A job stopped mid-download is unfinished work: it is drawn whoever is current, so the one press
  // that goes on with it cannot be lost by reopening the page or switching to another model (§8.5).
  const shownJob = job && (installRunning(job.phase) || installResumable(job.phase)
    || job.model === selected?.model) ? job : selected?.job ?? null;
  const progress = shownJob === null
    ? null
    : installJobRow(shownJob, {
        attached: shownJob.model === local?.model && local?.deployment_mode !== "none",
        offerAttach: selected?.job?.job_id !== shownJob.job_id,
        busy, onAttach, onCancel, onResume,
      });
  if (progress) body.push(progress);
  return h("div", { class: "field", "data-local-install": "" }, body);
}

/** One candidate: what it is called, what it would cost, and the one action that starts it. */
function candidateRow(candidate, { busy, onInstall }) {
  const size = installSize(candidate.download_bytes);
  const memory = installSize(candidate.memory_bytes);
  // What the model would actually hold, when PPMA can price it: the weights plus the cache the
  // window it would run at needs (D05). A file size is not a footprint, so the peak wins and the
  // publisher's figure is the fallback for an entry whose attention shape PPMA does not know.
  const peak = candidate.trial_peak ? installSize(candidate.trial_peak.total_bytes) : null;
  // A digest this build has not pinned is refused by PPMA, so the button says so instead of
  // offering a click that would fail: a tag can be re-pointed, a digest cannot (§8.4).
  const pinned = typeof candidate.digest === "string" && candidate.digest !== "";
  const facts = [];
  if (size) facts.push(t("About {size} to download.", { size }));
  if (peak) {
    facts.push(t("Needs about {peak} of memory at {context} tokens.", {
      peak,
      context: candidate.trial_peak.context_tokens,
    }));
  } else if (memory) {
    facts.push(t("The publisher suggests {memory} of memory.", { memory }));
  }
  if (candidate.evidence !== "measured") facts.push(t("Not tried on this machine yet."));
  return h(
    "div",
    { class: "choice", "data-install-candidate": candidate.catalog_id },
    h(
      "div",
      { class: "choice-label" },
      h("span", { class: "slot-title" },
        `${CANDIDATE_LABEL[candidate.tier] ?? candidate.label} · ${candidate.model}`),
      h("span", { class: "slot-sub block" }, facts.join(" ")),
      pinned
        ? null
        : h("span", { class: "slot-sub block", "data-install-unpinned": "" },
          t("This build has not pinned that download, so PPMA cannot install it yet.")),
      h("button", {
        class: "btn",
        type: "button",
        "data-install-start": candidate.catalog_id,
        disabled: busy || !pinned,
        onclick: () => onInstall(candidate.catalog_id),
      }, t("Download and check")),
    ),
  );
}

/**
 * The job in flight: its phase, its bytes and the one action that belongs to it.
 *
 * "100% downloaded" is never shown as ready (§8.4): the percentage belongs to the download line,
 * and the phase says whether anything has verified, started or answered yet.
 */
function installJobRow(job, { attached, busy, onAttach, onCancel, onResume, offerAttach = true }) {
  const running = installRunning(job.phase);
  const resumable = installResumable(job.phase);
  const percent = installPercent(job);
  const done = installSize(job.completed_bytes);
  const total = installSize(job.total_bytes);
  const lines = [];
  if (job.phase === "downloading") {
    if (done && total && percent !== null) {
      lines.push(t("{done} of {total} downloaded ({percent}%).", { done, total, percent }));
    } else if (done) {
      // No total in the manifest: say what landed rather than draw a bar of nothing (§8.5).
      lines.push(t("{done} downloaded so far.", { done }));
    }
  }
  if (typeof job.probe_seconds === "number") {
    lines.push(t("It answered the test question in {seconds} s.", {
      seconds: tenths(job.probe_seconds),
    }));
  }
  for (const line of profileLines(job)) lines.push(line);
  if (job.error) {
    lines.push(INSTALL_ERROR[job.error] ?? t("It did not finish."));
  }
  if (job.phase === "ready_unprofiled") {
    // The one lie this block could tell: that a downloaded model is in use. Before the last step it
    // is not, and the row says so; afterwards it says what it is and offers nothing more (§8.5).
    lines.push(
      attached
        ? t("This is your local engine.")
        : t("It is not attached to routing yet, so answers still come from your saved preference."),
    );
  }
  const actions = [];
  if (running) {
    actions.push(h("button", {
      class: "btn",
      type: "button",
      "data-install-cancel": "",
      disabled: busy,
      onclick: () => onCancel(),
    }, t("Stop the download")));
  }
  if (resumable) {
    actions.push(h("button", {
      class: "btn",
      type: "button",
      "data-install-resume": "",
      disabled: busy,
      onclick: () => onResume(),
    }, t("Continue")));
  }
  // §8.5's final wizard action: one press binds the verified model *and* switches routing on. It is
  // only offered while the model is not already the local engine, so the button cannot be a no-op.
  if (job.phase === "ready_unprofiled" && !attached && offerAttach) {
    actions.push(h("button", {
      class: "btn",
      type: "button",
      "data-install-attach": job.job_id,
      disabled: busy,
      onclick: () => onAttach(job.job_id),
    }, t("Install and enable")));
  }
  return h(
    "div",
    { class: "install-job", "data-install-job": "" },
    h("span", { class: "slot-title" }, `${job.model} · ${INSTALL_PHASE[job.phase] ?? job.phase}`),
    percent !== null && job.phase === "downloading"
      ? progressBar(percent)
      : null,
    lines.map((line) => h("span", { class: "slot-sub block", "data-install-line": "" }, line)),
    job.error_detail ? h("span", { class: "slot-sub block", "data-install-detail": "" }, job.error_detail) : null,
    actions.length > 0 ? h("div", { class: "install-actions" }, actions) : null,
  );
}

/**
 * What the install's test measured, as lines under the job (§8.4).
 *
 * Three things only: the warm timing, which is the number that decides whether a reply can afford
 * this model; how much the long-input check actually read, which is the only evidence of the usable
 * window this build has; and, for a check that did not pass, why. A check that answered adds no
 * line — the row's phase already says the model worked.
 */
function profileLines(job) {
  const profile = job.profile;
  if (!profile) return [];
  const lines = [];
  if (typeof profile.warm_seconds === "number") {
    lines.push(t("A second answer, with the model already loaded, took {seconds} s.", {
      seconds: tenths(profile.warm_seconds),
    }));
  }
  const read = windowTokens(profile);
  if (read !== null) {
    const advertised = job.advertised_context_tokens;
    lines.push(
      typeof advertised === "number" && advertised > 0
        ? t("The long-input test read about {tokens} tokens; the publisher advertises {window}.", {
          tokens: read,
          window: advertised,
        })
        : t("The long-input test read about {tokens} tokens.", { tokens: read }),
    );
  }
  for (const check of ["text", "json", "truncation", "window"]) {
    const outcome = worstOutcome(profile, check);
    const note = CHECK_NOTE[check];
    if (outcome && outcome !== "answered" && note && note[outcome]) lines.push(note[outcome]);
  }
  // A job that failed says why in INSTALL_ERROR; a verdict on top of that would be a second opinion
  // about a run that never finished, so the two never appear together.
  if (!job.error && profile.verdict) {
    lines.push(BENCHMARK_VERDICT[profile.verdict] ?? t("It was tested on this machine."));
    const hint = BENCHMARK_HINT[profile.verdict];
    if (hint) lines.push(hint);
  }
  return lines;
}

/** The worst outcome among the checks of one kind: the two short answers can disagree. */
function worstOutcome(profile, check) {
  const rank = { answered: 0, unproven: 1, refused: 2, failed: 3 };
  let worst = null;
  for (const result of profile.checks ?? []) {
    if (result.check !== check) continue;
    const value = rank[result.outcome] ?? 0;
    if (worst === null || value > rank[worst]) worst = result.outcome;
  }
  return worst;
}

/** How many tokens the long-input check actually read, or null when the service did not say. */
function windowTokens(profile) {
  for (const result of profile.checks ?? []) {
    if (result.check === "window" && typeof result.prompt_tokens === "number") {
      return result.prompt_tokens;
    }
  }
  return null;
}

function tenths(seconds) {
  return Math.round(seconds * 10) / 10;
}

/** A read-only bar for the download's own progress: the dial's look, without a thumb to move. */
function progressBar(percent) {
  const bar = h("div", {
    class: "install-progress",
    role: "progressbar",
    "aria-valuemin": "0",
    "aria-valuemax": "100",
    "aria-valuenow": String(percent),
    "data-install-progress": String(percent),
  });
  // Through the CSSOM: the page's CSP refuses inline style attributes (the dial's rule).
  bar.style.setProperty("--fill", `${percent}%`);
  return bar;
}
