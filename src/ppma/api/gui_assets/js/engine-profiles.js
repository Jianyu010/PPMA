// Settings → Configure your model: saved connections (#1464).
//
// A saved connection is a named URL + model + key the owner stores once, so switching back to an
// endpoint never means retyping its key. Two rules shape this file:
//
//   * Saving is never using. The dropdown only picks a draft; only "Use this connection" changes
//     what a slot runs, and what a slot runs is always read back from the server (`EngineView`
//     `profile_*`), never inferred from the selection here.
//   * The page never holds a key it was not just given. A stored key reads back as
//     "Credential saved" / "No credential" / "Credential unreadable", never as characters, and the
//     password field is cleared as soon as a save succeeds.

import { actionKey, finishAction, PpmaError, profiles } from "./client.js";
import { fill, h } from "./dom.js";
import { t } from "./i18n.js";
import { busyLabel } from "./pending.js";

const CREDENTIAL_TEXT = {
  present: t("Credential saved"),
  absent: t("No credential"),
  unavailable: t("Credential unreadable"),
};

const SLOT_TEXT = { main: t("main agent"), system1: t("System-1 model") };

// A key is stored beside the URL it was saved for and is handed out only for that URL (#936).
const URL_BOUND =
  "A saved key only works for the URL it belongs to. Enter the key for this URL, or set it to no key.";

// The server stores a base URL trimmed and without its trailing slashes, so an endpoint typed
// with one is the same endpoint, and the guard above must not refuse it (#1464 F40). Nothing else
// is folded: a scheme or host case difference stays distinct here, because this page compares what
// the owner and the server wrote rather than parsing a URL.
function endpoint(value) {
  return String(value ?? "").trim().replace(/\/+$/, "");
}

function sameUrl(left, right) {
  return endpoint(left) === endpoint(right);
}

// A plain-HTTP endpoint is an explicit choice on the slot's own form too (#1464 F8): over it the
// key travels unencrypted, so a connection is never saved with one until the owner says yes.
const isHttpUrl = (value) =>
  typeof value === "string" && value.trim().toLowerCase().startsWith("http://");

const HTTP_CONSENT = "Allow a remote HTTP endpoint (API key is sent without encryption)";

/**
 * The consent an `http://` URL needs. The box comes back with the label so the URL field can keep
 * it in step in place: a redraw would take the caret with it.
 */
function httpConsent(values, attribute, owner) {
  const box = h("input", {
    type: "checkbox",
    [attribute]: owner,
    checked: isHttpUrl(values.base_url) && Boolean(values.allow_insecure_http),
    disabled: !isHttpUrl(values.base_url),
    onchange: (event) => { values.allow_insecure_http = event.target.checked; },
  });
  const label = h("label", { class: "check" }, box, h("span", {}, t(HTTP_CONSENT)));
  return { box, label };
}

/** Consent belongs to one URL: a URL that stops being plain HTTP withdraws it. */
function followUrl(values, box) {
  if (!box) return;
  const http = isHttpUrl(values.base_url);
  if (!http) values.allow_insecure_http = false;
  box.disabled = !http;
  box.checked = http && Boolean(values.allow_insecure_http);
}

// Everything this panel knows, kept outside the DOM so a redraw of the settings sheet (a health
// poll, another slot's save) never loses a half-typed name or an open panel.
const state = {
  list: null, // the last ProfileList, shared by both slots
  loading: false,
  owed: false, // a forced re-read asked for while one was already in flight
  error: null,
  draft: {}, // slot -> selected profile id, or null
  panel: {}, // slot -> "save" | "manage" | null
  busy: null, // "<action>-<slot|id>" while a call runs
  message: {}, // slot -> { tone, text }
  form: {}, // slot -> the save-as form's values, or null
  rename: null, // { id, name } while a name is being edited
  update: null, // the update form's values and its profile, or null
  confirm: null, // the profile id awaiting a second click to delete
};

// How many times the owner has changed a typed key in this panel. A request's identity must follow
// the form, but the key itself must never be remembered outside it (#1464 F25), so this number
// stands in for the key in the idempotency stamp: the same form retried replays, a different key is
// a different request.
let keyEdits = 0;

// One entry per mounted row: the settings sheet rebuilds its DOM on every draw, so rows come and
// go and each repaint drops the ones that are no longer attached.
const rows = new Map();
// Slots whose polled repaint was deferred because the owner's focus was in the row (#1464 F29).
const deferred = new Set();

/**
 * A 409 that names a revision means this panel holds an older one than the backend does, and the
 * message it shows tells the owner to reload: the panel then reloads for them instead of leaving a
 * row and a form that would fail again. The open form keeps what the owner typed and is rebased on
 * the revision that is now current, so the retry the message invites is a real retry (#1464 F30).
 */
async function afterConflict(error, slot, entryId) {
  if (!(error instanceof PpmaError) || error.status !== 409) return;
  await load(true);
  refreshSlot(slot);
  const fresh = (state.list?.items ?? []).find((item) => item.id === entryId);
  if (state.update?.id === entryId) {
    // Gone: there is nothing left for this form to save over. Its revision and the URL its key is
    // bound to are rebased; so is the name, which this form has no field for — sending the name it
    // captured would undo a rename another window made while it stood (#1464 F36).
    state.update = fresh
      ? {
        ...state.update,
        revision: fresh.revision,
        saved_url: fresh.base_url,
        name: fresh.name,
      }
      : null;
  }
  if (state.rename?.id === entryId && fresh) {
    state.rename = { ...state.rename, revision: fresh.revision };
  }
}

/** A readable, non-secret reason for a failed call. */
function reason(error) {
  if (error instanceof PpmaError) {
    if (error.status === 401 || error.status === 403) {
      return t("PPMA cannot access its saved connections. Restart the PPMA desktop app and try again.");
    }
    return error.message;
  }
  return String(error?.message ?? error);
}

async function load(force = false) {
  if (state.loading) {
    // A re-read asked for while one is already in flight is owed, not dropped: the answer on its
    // way was read before whatever asked for this one, so it may be the stale one (#1464 F43).
    if (force) state.owed = true;
    return;
  }
  if (state.list !== null && !force) return;
  state.loading = true;
  try {
    state.list = await profiles.list();
    state.error = null;
  } catch (error) {
    state.error = reason(error);
  } finally {
    state.loading = false;
    // A re-read the page starts on its own paints every row but the one the owner is inside: the
    // other rows have no dropdown to close and no caret to move, and leaving that one alone keeps
    // its paint owed the way a poll's repaint does (#1464 F45).
    paintAll(false, heldRow());
  }
  if (state.owed) {
    state.owed = false;
    await load(true);
  }
}

/** The mounted row that holds `node`, if any: what the owner's focus is inside here. */
function rowHolding(node) {
  for (const element of rows.keys()) if (element.contains?.(node)) return element;
  return null;
}

// The controls a repaint would interrupt: a text field loses the caret, an open dropdown closes. A
// button holds focus but has nothing open, and a repaint over one loses only that focus — which a
// poll must still be allowed to spend, or the row would stop following its slot after any click
// (#1464 F23).
const INTERRUPTED = ["INPUT", "TEXTAREA", "SELECT"];

// A repaint must not take the caret away from the owner mid-word (#1464 P16): while they type in
// this panel, the state keeps the new text and the next repaint shows it.
function typingInPanel() {
  const active = globalThis.document?.activeElement;
  if (!active || !["INPUT", "TEXTAREA"].includes(active.tagName)) return false;
  return rowHolding(active) !== null;
}

// The row that holds a control a repaint would interrupt, if the owner's focus is in one here.
function heldRow() {
  const active = globalThis.document?.activeElement;
  if (!active || !INTERRUPTED.includes(active.tagName)) return null;
  return rowHolding(active);
}

// A repaint from a poll must never close a dropdown or move a caret the owner is using: unlike a
// redraw they asked for, nothing the page starts on its own may interrupt them (#1464 F23).
function focusInPanel() {
  return heldRow() !== null;
}

// `skip` is the row the owner is in: a re-read the page starts on its own draws the rest and keeps
// that one's paint owed, so an open dropdown survives it (#1464 F45). A redraw the owner asked for
// passes no `skip` and paints every row.
function paintAll(force = false, skip = null) {
  if (!force && typingInPanel()) return;
  // Everything a poll deferred is drawn here, so nothing is owed after this pass.
  deferred.clear();
  for (const [element, props] of rows) {
    if (!element.isConnected) {
      rows.delete(element);
      continue;
    }
    if (element === skip) {
      deferred.add(props.slot);
      continue;
    }
    paint(element, props);
  }
}

function currentMarker(list, slot) {
  return list?.active?.[slot] ?? null;
}

/**
 * What the slot runs, as the freshest of the two server answers: its own view and the registry's
 * marker. Both carry the connection's revision, so a rename or an update made here — which
 * refreshes the list before the view is redrawn — never leaves the old name in the current line
 * (#1464 F9).
 *
 * A view that names no saved connection is the slot saying it runs hand-typed settings, and it
 * wins: the registry marker is read at mount and after this page's own actions, so another
 * window saving the slot by hand clears it on the server while this page still holds the old one,
 * and falling back to it would keep drawing a connection the slot no longer runs (#1464 F43).
 * The list is re-read whenever the two disagree, so the marker cannot stay stale (#1464 F43).
 */
function markerFor(view, list, slot) {
  const fromList = currentMarker(list, slot);
  const fromView = view.profile_id
    ? {
      id: view.profile_id,
      name: view.profile_name ?? "",
      revision: view.profile_revision ?? 0,
      outdated: Boolean(view.profile_outdated),
    }
    : null;
  if (!fromView) return null;
  if (!fromList || fromList.id !== fromView.id) return fromView;
  return Number(fromList.revision ?? 0) > Number(fromView.revision ?? 0) ? fromList : fromView;
}

/** The props of the painted row for `slot`, so a change here can ask the owner to re-read it. */
function propsFor(slot) {
  for (const props of rows.values()) if (props.slot === slot) return props;
  return null;
}

/**
 * The slot's view as the page holds it now. A row captured the view it was drawn with, and the
 * health poll republishes views without redrawing it, so reading the capture would let "Use this
 * connection" send a slot revision the server has already moved past (#1464 F23).
 */
function liveView(props) {
  return props.viewFor?.() ?? props.view;
}

// A saved connection changed, so the slot's own view is stale too: one re-read keeps the list and
// the view saying the same thing, without touching what the owner has typed (#1464 F9).
function refreshSlot(slot) {
  propsFor(slot)?.onRefresh?.(slot);
}

/**
 * Re-read every saved connection, for a slot change made outside this row: the registry's markers
 * are part of what a settings read refreshes (#1464 F9).
 */
export function refreshProfiles() {
  return load(true);
}

function paintRow(slot) {
  for (const [element, props] of rows) {
    if (props.slot === slot && element.isConnected) paint(element, props);
  }
}

/**
 * Repaint `slot`'s row from the view the page holds now, for a change made outside this panel (the
 * health poll republishes a slot's view in place): the row then reads the same connection the rest
 * of the page does (#1464 F23). The focus the owner has in the row wins, so a poll never closes
 * their dropdown or moves their caret — and the repaint it owed is kept, not dropped: the next tick
 * after that focus leaves paints it (#1464 F29).
 */
export function refreshRow(slot) {
  if (focusInPanel()) {
    deferred.add(slot);
    return;
  }
  deferred.delete(slot);
  paintRow(slot);
}

/** Paint the rows a poll had to leave alone, once none of them holds the owner's focus (#1464 F29). */
export function repaintDeferred() {
  if (deferred.size === 0 || focusInPanel()) return;
  const slots = [...deferred];
  deferred.clear();
  for (const slot of slots) paintRow(slot);
}

/** Which saved connection a row's selection names, if it still exists. */
function selectedItem(list, slot) {
  const id = state.draft[slot];
  return id ? list?.items?.find((item) => item.id === id) ?? null : null;
}

// ------------------------------------------------------------------ the row above the summary

/**
 * One saved-connections row for `slot`. `props.viewFor()` returns the `EngineView` the page holds
 * for that slot now — the settings sheet republishes views without redrawing rows — and
 * `props.view` is the fallback for a caller that has none.
 */
/**
 * Leaving a form ends its request and drops what was typed in it (#1464 F47).
 *
 * A key lives only in the open form, so opening the panel again is a new save — never a repaint of
 * one the owner closed, which would show a secret they believed they had let go of. Both the Save as
 * and the Manage button close whichever panel is open, so both call this before switching.
 */
function closeForms(slot) {
  if (state.form[slot] !== null) {
    state.form[slot] = null;
    finishAction(`create:${slot}`);
  }
  state.rename = null;
  state.update = null;
  state.confirm = null;
}

export function savedConnectionsRow(props) {
  // The settings sheet redraws on every change, and the row it replaces is detached: dropping such
  // a row here (rather than only when the next repaint walks the map) keeps one row per slot, so a
  // repaint never redraws a panel nobody can see (#1464 F24).
  for (const element of rows.keys()) if (!element.isConnected) rows.delete(element);
  const element = h("div", { class: "saved-connections", "data-profiles-for": props.slot });
  rows.set(element, props);
  deferred.delete(props.slot);
  paint(element, props);
  if (state.list === null) load();
  return element;
}

function paint(element, props) {
  const { slot } = props;
  const view = liveView(props);
  const list = state.list;
  const items = list?.items ?? [];
  const item = selectedItem(list, slot);
  // What this slot runs comes from the slot's own view, which the settings read refreshes with
  // it; the registry's marker is the fallback, never the selection above (#1464 §4). Whichever of
  // the two the server answered last wins, so a change made here is not drawn twice (#1464 F9).
  const marker = markerFor(view, list, slot);
  const busy = state.busy;

  const options = [
    h("option", { value: "", selected: !item },
      items.length ? t("Choose a saved connection") : placeholderText(list)),
    ...items.map((entry) => h("option", { value: entry.id, selected: entry.id === item?.id },
      label(entry, marker))),
  ];

  const bar = h("div", { class: "profiles-bar" },
    h("label", { class: "field profiles-pick" },
      h("span", { class: "field-label" }, t("Saved connections")),
      h("select", {
        class: "input",
        id: `saved-connection-${slot}`,
        "data-profile-select": slot,
        disabled: items.length === 0,
        onchange: (event) => {
          // A selection is a draft: it never saves, never activates, never touches the keychain.
          state.draft[slot] = event.target.value || null;
          state.message[slot] = null;
          paintAll();
        },
      }, options),
    ),
    h("button", {
      class: "btn", type: "button",
      "data-profile-use": slot,
      disabled: busy !== null || !item,
      "aria-label": t("Use this saved connection for the {slot}", { slot: SLOT_TEXT[slot] }),
      onclick: () => use(slot, props),
    }, busyLabel(busy === `use-${slot}`, t("Use this connection"), t("Switching…"))),
  );

  const isApiDraft = view.kind === "openai" || props.draft?.().kind === "openai";
  const actions = h("div", { class: "row profiles-actions" },
    h("button", {
      class: "btn", type: "button",
      "data-profile-manage": slot,
      disabled: busy !== null || state.list === null,
      onclick: () => {
        closeForms(slot);
        state.panel[slot] = state.panel[slot] === "manage" ? null : "manage";
        state.message[slot] = null;
        paintAll();
      },
    }, state.panel[slot] === "manage" ? t("Close connections") : t("Manage connections")),
    h("button", {
      class: "btn", type: "button",
      "data-profile-save": slot,
      // A slot the owner has only drafted as API has no saved view yet, and saving a connection
      // must still be possible before the slot itself is saved (#1464 F2).
      disabled: busy !== null || !isApiDraft,
      title: isApiDraft ? null : t("Choose the API backend first."),
      onclick: () => {
        closeForms(slot);
        state.panel[slot] = state.panel[slot] === "save" ? null : "save";
        if (state.panel[slot] === "save") state.form[slot] = formFor(slot, props);
        state.message[slot] = null;
        paintAll();
      },
    }, t("Save as new connection")),
  );

  fill(element,
    bar,
    h("p", { class: "profiles-current", "data-profile-current": slot }, currentLine(view, marker, props)),
    actions,
    state.panel[slot] === "save" ? saveForm(slot, props) : null,
    state.panel[slot] === "manage" ? managePanel(slot, props) : null,
    state.error ? loadError() : null,
    messageFor(slot),
  );
}

// A failed read leaves every row blank; say so once, in words, with the one useful action, rather
// than showing an empty list as if nothing were saved (#1464 §10).
function loadError() {
  return h(
    "div",
    { class: "profiles-inline", "data-profile-error": "" },
    h("p", { class: "message error", role: "alert" }, state.error),
    h("button", {
      class: "btn",
      type: "button",
      disabled: state.loading,
      onclick: () => load(true),
    }, busyLabel(state.loading, t("Retry"), t("Retrying…"))),
  );
}

// An unreadable list is not an empty one: the placeholder says which, so an owner with a locked
// vault never reads "nothing saved" (#1464 §10).
function placeholderText(list) {
  return list === null && state.error
    ? t("Connections unavailable")
    : t("No saved connections yet");
}

function label(entry, marker) {
  const parts = [entry.name, entry.model];
  if (marker?.id === entry.id) parts.push(marker.outdated ? t("(update available)") : t("(current)"));
  return parts.filter(Boolean).join(" · ");
}

/** What the slot runs now, in the server's words: never the row's selection. */
function currentLine(view, marker, props) {
  // The status light is polled separately from the view, so read it live as well: a slot that
  // starts failing must not keep a row saying it is ready (#1464 F23).
  const status = (props.statusTextFor?.() ?? props.statusText) ?? "";
  if (marker) {
    const parts = [marker.name, view.model, status].filter(Boolean);
    return [
      h("span", { class: "profiles-now" },
        t("Current: {connection}", { connection: parts.join(" · ") })),
      marker.outdated
        ? h("span", { class: "profiles-stale" },
          t("This saved connection was changed after it started; use it again to apply that."))
        : null,
    ];
  }
  return h("span", { class: "profiles-now" }, t("Current connection (not saved)"));
}

function messageFor(slot) {
  const message = state.message[slot];
  if (!message) return null;
  return h("p", {
    class: `message ${message.tone}`,
    role: message.tone === "error" ? "alert" : "status",
    "data-profile-message": slot,
  }, message.text);
}

// ------------------------------------------------------------------ save as a new connection

function formFor(slot, props) {
  const view = liveView(props);
  const draft = props.draft?.() ?? {};
  // A draft for a backend that is not API-shaped has no URL or model a saved connection could keep,
  // and the fields it does hold belong to that backend: the form then offers what the slot actually
  // runs, so "Save as" never pre-fills a connection the owner did not type (#1464 F32). A draft with
  // no kind at all is API-shaped, which is what a row without the backend picker means.
  const draftIsApi = (draft.kind ?? "openai") === "openai";
  const typed = String(draftIsApi ? draft.api_key ?? "" : "");
  return {
    name: "",
    // Per field, never all-or-nothing: a draft that touched only the key must not blank the
    // URL and model the owner can already see (#1464 F6).
    base_url: (draftIsApi && draft.base_url) || view.base_url || "",
    model: (draftIsApi && draft.model) || view.model || "",
    // The draft's consent covers it only while that draft is the API one; a draft that leaves it
    // alone still takes the saved slot's answer rather than dropping a consent (#1464 F6).
    allow_insecure_http: draftIsApi
      ? Boolean(draft.allow_insecure_http ?? view.allow_insecure_http)
      : Boolean(view.allow_insecure_http),
    key: typed,
    credential: typed ? "provided" : view.has_api_key ? "slot" : "none",
  };
}

function saveForm(slot, props) {
  const values = state.form[slot] ?? (state.form[slot] = formFor(slot, props));
  const view = liveView(props);
  const busy = state.busy === `save-${slot}`;
  const typed = values.credential === "provided";
  const consent = httpConsent(values, "data-profile-http", slot);

  const credential = h("label", { class: "field" },
    h("span", { class: "field-label" }, t("Credential")),
    h("select", {
      class: "input",
      "data-profile-credential": slot,
      onchange: (event) => {
        values.credential = event.target.value;
        state.message[slot] = null;
        paintAll();
      },
    },
    h("option", {
      value: "slot",
      selected: values.credential === "slot",
      // Only for the URL that key was saved with: another URL needs its own key (#936).
      disabled: !view.has_api_key || !sameUrl(values.base_url, view.base_url),
    },
      t("Use the key saved for this slot")),
    h("option", { value: "provided", selected: typed }, t("Enter a key for this connection")),
    h("option", { value: "none", selected: values.credential === "none" }, t("No key needed")),
    ),
    view.has_api_key
      ? null
      : h("p", { class: "hint" },
        t("This slot has no saved key, so the new connection needs its own.")),
  );

  return h("div", { class: "profiles-panel", "data-profile-form": slot },
    h("p", { class: "hint" },
      t("Saves a copy of these settings under a name. It does not switch anything: use it afterwards to run it.")),
    h("label", { class: "field" },
      h("span", { class: "field-label" }, t("Connection name")),
      h("input", {
        class: "input", type: "text", maxlength: "64", value: values.name,
        placeholder: t("For example: Work API"),
        "data-profile-name": slot,
        oninput: (event) => { values.name = event.target.value; },
      }),
    ),
    h("label", { class: "field" },
      h("span", { class: "field-label" }, t("Base URL")),
      h("input", {
        class: "input", type: "url", value: values.base_url,
        placeholder: "https://api.example.com/v1",
        "data-profile-base-url": slot,
        oninput: (event) => {
          values.base_url = event.target.value;
          followUrl(values, consent.box);
        },
      }),
    ),
    consent.label,
    h("label", { class: "field" },
      h("span", { class: "field-label" }, t("Model")),
      h("input", {
        class: "input", type: "text", value: values.model,
        placeholder: t("model name"),
        "data-profile-model": slot,
        oninput: (event) => { values.model = event.target.value; },
      }),
    ),
    credential,
    typed
      ? h("label", { class: "field" },
        h("span", { class: "field-label" }, t("API key")),
        h("input", {
          class: "input", type: "password", value: values.key, autocomplete: "off",
          "data-profile-key": slot,
          oninput: (event) => {
            if (values.key !== event.target.value) keyEdits += 1;
            values.key = event.target.value;
          },
        }),
      )
      : null,
    h("div", { class: "row" },
      h("button", {
        class: "btn btn-primary", type: "button",
        "data-profile-create": slot,
        disabled: state.busy !== null,
        onclick: () => create(slot, props),
      }, busyLabel(busy, t("Save connection"), t("Saving…"))),
      h("button", {
        class: "btn", type: "button",
        disabled: state.busy !== null,
        "data-profile-cancel": slot,
        onclick: () => {
          state.panel[slot] = null;
          state.form[slot] = null; // the key leaves memory with the form
          state.message[slot] = null;
          // A cancelled form is over: the next save is a new request, whatever it contains.
          finishAction(`create:${slot}`);
          paintAll();
        },
      }, t("Cancel")),
    ),
  );
}

async function create(slot, props) {
  const values = state.form[slot];
  if (!values) return;
  const view = liveView(props);
  // A key only works for the URL it was saved with (#936); say so here instead of a round trip
  // whose 409 the owner would have to translate into "type the key again".
  if (values.credential === "slot" && !sameUrl(values.base_url, view.base_url)) {
    state.message[slot] = { tone: "error", text: t(URL_BOUND) };
    paintAll();
    return;
  }
  const credential = credentialFor(values, slot, view);
  if (credential === null) {
    state.message[slot] = { tone: "error", text: t("Enter the key for this connection first.") };
    paintAll();
    return;
  }
  state.busy = `save-${slot}`;
  state.message[slot] = null;
  paintAll();
  const action = `create:${slot}`;
  const change = {
    name: values.name,
    base_url: values.base_url,
    model: values.model,
    // Consent is only meaningful for a plain-HTTP URL; the server refuses the pair otherwise.
    allow_insecure_http: isHttpUrl(values.base_url) && Boolean(values.allow_insecure_http),
    credential,
  };
  // What names this request for the idempotency map: the key itself is in the body, and that map
  // outlives the form, so a typed key is named by the count of the owner's edits instead (#1464
  // F25). The same form retried still replays, and a different key is a different request (#1464
  // F10).
  const stamp = JSON.stringify({
    ...change,
    credential: credential.kind === "provided"
      ? { kind: "provided", edits: keyEdits }
      : credential,
  });
  try {
    await profiles.create(change, actionKey(action, change, stamp));
    finishAction(action);
    const name = values.name.trim();
    state.form[slot] = null; // the key is gone as soon as it is stored
    state.panel[slot] = null;
    state.draft[slot] = null;
    state.message[slot] = {
      tone: "ok",
      text: t("Saved “{name}”. It is not in use yet: choose it and press Use this connection.",
        { name }),
    };
    props.onSaved?.(slot);
    await load(true);
    refreshSlot(slot);
  } catch (error) {
    // The name, URL and model stay so the owner can correct them; so does an unsaved key.
    state.message[slot] = { tone: "error", text: reason(error) };
    await afterConflict(error, slot, null);
  } finally {
    state.busy = null;
    paintAll();
  }
}

/** The request's credential, or null when the typed one is still missing. */
function credentialFor(values, slot, view) {
  if (values.credential === "slot") {
    return { kind: "slot", slot, expected_slot_revision: Number(view.settings_revision ?? 0) };
  }
  if (values.credential === "provided") {
    return values.key ? { kind: "provided", api_key: values.key } : null;
  }
  return { kind: "none" };
}

// ------------------------------------------------------------------ using a saved connection

async function use(slot, props) {
  const item = selectedItem(state.list, slot);
  if (!item) return;
  state.busy = `use-${slot}`;
  state.message[slot] = null;
  paintAll();
  const action = `use:${slot}:${item.id}`;
  const slotRevision = Number(liveView(props).settings_revision ?? 0);
  try {
    // Same connection and same slot revision: a retried activation replays instead of queueing a
    // second one (#1464 F10).
    await profiles.activate(slot, item.id, item.revision, slotRevision,
      actionKey(action, { slot, id: item.id, revision: item.revision, slotRevision }));
    finishAction(action);
    state.message[slot] = { tone: "ok", text: t("Now using “{name}”.", { name: item.name }) };
    // The row now reads the slot back from the server, which is the only source of truth.
    props.onChanged?.(slot);
  } catch (error) {
    state.message[slot] = { tone: "error", text: reason(error) };
  } finally {
    state.busy = null;
    await load(true);
  }
}

// ------------------------------------------------------------------ managing saved connections

function managePanel(slot, props) {
  const list = state.list;
  const items = list?.items ?? [];
  const pending = list?.pending_cleanup ?? [];
  const problems = list?.problems ?? [];
  return h("div", { class: "profiles-panel", "data-profile-manage-panel": slot },
    items.length === 0
      ? h("p", { class: "hint" }, t("No saved connections yet."))
      : h("ul", { class: "profiles-list" }, items.map((entry) => manageRow(entry, slot, props))),
    pending.length > 0
      ? h("p", { class: "message ok" },
        t("Deleted. Its key is still in the system keychain; PPMA removes it the next time it starts."))
      : null,
    problems.length > 0
      ? h("div", { class: "message error" },
        h("p", {}, t("These saved entries could not be read and were left untouched:")),
        h("ul", {}, problems.map((problem) => h("li", {}, problem))))
      : null,
  );
}

function manageRow(entry, slot, props) {
  const busy = state.busy;
  const confirm = state.confirm === entry.id;
  const used = entry.used_by ?? [];
  return h("li", { class: "profile-row", "data-profile-id": entry.id },
    h("div", { class: "profile-head" },
      h("span", { class: "profile-name" }, entry.name),
      h("span", {
        class: `profile-credential credential-${entry.credential_state}`,
        "data-profile-credential-state": entry.id,
      }, CREDENTIAL_TEXT[entry.credential_state] ?? entry.credential_state),
    ),
    h("p", { class: "profile-detail mono" }, `${entry.model} · ${entry.base_url}`),
    used.length > 0
      ? h("p", { class: "profile-used", "data-profile-used": entry.id },
        t("In use by the {slots}.", { slots: used.map((name) => SLOT_TEXT[name] ?? name).join(", ") }))
      : null,
    state.rename?.id === entry.id ? renameForm(entry, slot) : null,
    state.update?.id === entry.id ? updateForm(entry, slot, props) : null,
    h("div", { class: "row profile-actions" },
      h("button", {
        class: "btn", type: "button", disabled: busy !== null,
        "data-profile-rename-open": entry.id,
        onclick: () => {
          // The revision this form was opened on, like the update form: a list reload repaints
          // this panel from a fresh entry, and a rename based on that would save this older name
          // over another window's rename (#1464 F34).
          state.rename = state.rename?.id === entry.id
            ? null
            : { id: entry.id, name: entry.name, revision: entry.revision };
          state.update = null;
          state.confirm = null;
          paintAll();
        },
      }, t("Rename")),
      h("button", {
        class: "btn", type: "button", disabled: busy !== null,
        "data-profile-update-open": entry.id,
        onclick: () => {
          state.update = state.update?.id === entry.id ? null : updateFor(entry);
          state.rename = null;
          state.confirm = null;
          paintAll();
        },
      }, t("Update")),
      h("button", {
        class: "btn", type: "button", disabled: busy !== null,
        "data-profile-delete": entry.id,
        "aria-label": confirm
          ? t("Confirm deleting {name}", { name: entry.name })
          : t("Delete {name}", { name: entry.name }),
        onclick: () => {
          if (!confirm) {
            // A delete is not undoable, so it always takes a second, explicit click.
            state.confirm = entry.id;
            state.rename = null;
            state.update = null;
            state.message[slot] = null;
            paintAll();
            return;
          }
          remove(entry, slot);
        },
      }, busyLabel(busy === `delete-${entry.id}`,
        confirm ? t("Delete for good") : t("Delete"), t("Deleting…"))),
      confirm
        ? h("button", {
          class: "btn", type: "button", disabled: busy !== null,
          "data-profile-delete-cancel": entry.id,
          onclick: () => { state.confirm = null; paintAll(); },
        }, t("Keep it"))
        : null,
    ),
  );
}

function renameForm(entry, slot) {
  const values = state.rename;
  return h("div", { class: "profiles-inline", "data-profile-rename": entry.id },
    h("label", { class: "field" },
      h("span", { class: "field-label" }, t("New name")),
      h("input", {
        class: "input", type: "text", maxlength: "64", value: values.name,
        "data-profile-rename-name": entry.id,
        oninput: (event) => { values.name = event.target.value; },
      }),
    ),
    h("div", { class: "row" },
      h("button", {
        class: "btn btn-primary", type: "button", "data-profile-rename-save": entry.id,
        disabled: state.busy !== null,
        onclick: () => rename(entry, slot),
      }, busyLabel(state.busy === `rename-${entry.id}`, t("Save name"), t("Saving…"))),
      h("button", {
        class: "btn", type: "button", disabled: state.busy !== null,
        onclick: () => { state.rename = null; paintAll(); },
      }, t("Cancel")),
    ),
  );
}

async function rename(entry, slot) {
  const values = state.rename;
  if (!values) return;
  state.busy = `rename-${entry.id}`;
  paintAll();
  try {
    await profiles.rename(entry.id, values.name, values.revision);
    state.rename = null;
    state.message[slot] = { tone: "ok", text: t("Renamed to “{name}”.", { name: values.name }) };
    await load(true);
    refreshSlot(slot);
  } catch (error) {
    state.message[slot] = { tone: "error", text: reason(error) };
    await afterConflict(error, slot, entry.id);
  } finally {
    state.busy = null;
    paintAll();
  }
}

function updateFor(entry) {
  return {
    id: entry.id,
    // The revision this form was opened on: every list reload repaints the panel from a fresh
    // fetch, so the rendered entry may be newer than what the owner is looking at. Basing the
    // write on it would save these older fields over another window's change (#1464 F26).
    revision: entry.revision,
    name: entry.name,
    base_url: entry.base_url,
    // The URL the existing key is bound to (#936), as it stood when this form opened.
    saved_url: entry.base_url,
    model: entry.model,
    allow_insecure_http: Boolean(entry.allow_insecure_http),
    key: "",
    credential: entry.credential_state === "absent" ? "none" : "keep",
  };
}

function updateForm(entry, slot, props) {
  const values = state.update;
  // A key is bound to the URL it was saved for (#936), so keeping it only works while the URL stays.
  const keepsKey = sameUrl(values.base_url, values.saved_url);
  const typed = values.credential === "provided";
  const consent = httpConsent(values, "data-profile-update-http", entry.id);
  return h("div", { class: "profiles-inline", "data-profile-update": entry.id },
    h("p", { class: "hint" },
      t("Saves a new revision of this connection. A slot already running it keeps its copy until you use it again.")),
    h("label", { class: "field" },
      h("span", { class: "field-label" }, t("Base URL")),
      h("input", {
        class: "input", type: "url", value: values.base_url,
        "data-profile-update-base-url": entry.id,
        oninput: (event) => {
          values.base_url = event.target.value;
          followUrl(values, consent.box);
        },
      }),
    ),
    consent.label,
    h("label", { class: "field" },
      h("span", { class: "field-label" }, t("Model")),
      h("input", {
        class: "input", type: "text", value: values.model,
        "data-profile-update-model": entry.id,
        oninput: (event) => { values.model = event.target.value; },
      }),
    ),
    h("label", { class: "field" },
      h("span", { class: "field-label" }, t("Credential")),
      h("select", {
        class: "input",
        "data-profile-update-credential": entry.id,
        onchange: (event) => { values.credential = event.target.value; paintAll(); },
      },
      h("option", { value: "keep", selected: values.credential === "keep", disabled: !keepsKey },
        keepsKey ? t("Keep this key") : t("Keep this key (only while the URL stays the same)")),
      h("option", { value: "provided", selected: typed }, t("Enter a new key")),
      h("option", { value: "none", selected: values.credential === "none" }, t("No key needed")),
      ),
    ),
    typed
      ? h("label", { class: "field" },
        h("span", { class: "field-label" }, t("API key")),
        h("input", {
          class: "input", type: "password", value: values.key, autocomplete: "off",
          "data-profile-update-key": entry.id,
          oninput: (event) => { values.key = event.target.value; },
        }),
      )
      : null,
    h("div", { class: "row" },
      h("button", {
        class: "btn btn-primary", type: "button", "data-profile-update-save": entry.id,
        disabled: state.busy !== null,
        onclick: () => update(entry, slot),
      }, busyLabel(state.busy === `update-${entry.id}`, t("Save changes"), t("Saving…"))),
      h("button", {
        class: "btn", type: "button", disabled: state.busy !== null,
        onclick: () => { state.update = null; paintAll(); },
      }, t("Cancel")),
    ),
  );
}

async function update(entry, slot) {
  const values = state.update;
  if (!values) return;
  const keepsKey = values.credential === "keep" && sameUrl(values.base_url, values.saved_url);
  // Keeping the key needs the URL it was saved with (#936); another URL needs its own key.
  if (values.credential === "keep" && !keepsKey) {
    state.message[slot] = { tone: "error", text: t(URL_BOUND) };
    paintAll();
    return;
  }
  // Both revisions are the form's own: a list reload while this form was open moves the rendered
  // entry, and a write based on that would silently overwrite whatever moved it (#1464 F26).
  const credential = keepsKey
    ? { kind: "profile", profile_id: entry.id, expected_profile_revision: values.revision }
    : values.credential === "provided"
      ? (values.key ? { kind: "provided", api_key: values.key } : null)
      : { kind: "none" };
  if (credential === null) {
    state.message[slot] = { tone: "error", text: t("Enter the key for this connection first.") };
    paintAll();
    return;
  }
  state.busy = `update-${entry.id}`;
  paintAll();
  try {
    await profiles.update(entry.id, {
      name: values.name,
      base_url: values.base_url,
      model: values.model,
      // Consent is only meaningful for a plain-HTTP URL; the server refuses the pair otherwise.
      allow_insecure_http: isHttpUrl(values.base_url) && Boolean(values.allow_insecure_http),
      credential,
      expected_revision: values.revision,
    });
    state.update = null;
    state.message[slot] = {
      tone: "ok",
      text: t("Saved “{name}” again. A slot running it keeps the old copy until you use it again.",
        { name: values.name }),
    };
    await load(true);
    refreshSlot(slot);
  } catch (error) {
    state.message[slot] = { tone: "error", text: reason(error) };
    await afterConflict(error, slot, entry.id);
  } finally {
    state.busy = null;
    paintAll();
  }
}

async function remove(entry, slot) {
  state.busy = `delete-${entry.id}`;
  state.message[slot] = null;
  paintAll();
  try {
    const outcome = await profiles.remove(entry.id, entry.revision);
    state.confirm = null;
    state.message[slot] = {
      tone: "ok",
      text: outcome?.status === 202
        ? t("Deleted “{name}”. PPMA removes its key from the system keychain the next time it starts.",
          { name: entry.name })
        : t("Deleted “{name}”.", { name: entry.name }),
    };
    await load(true);
    refreshSlot(slot);
  } catch (error) {
    state.confirm = null;
    state.message[slot] = { tone: "error", text: reason(error) };
    await afterConflict(error, slot, entry.id);
  } finally {
    state.busy = null;
    paintAll();
  }
}
