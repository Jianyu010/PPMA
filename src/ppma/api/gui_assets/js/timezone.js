// Settings → Timezone (#668). PPMA writes every time for you in your zone: by default the one this
// computer is in (reported on every load, so it follows you when you travel), or one you pin.

import { PpmaError, sources, timezone } from "./client.js";
import { browserZone, fill, h, setDisplayZone } from "./dom.js";
import { locale, t, tx } from "./i18n.js";
import { busyLabel, busyName } from "./pending.js";

/** Every IANA zone this browser knows, or just the given ones when it can't list them. */
function allZones(...known) {
  let zones = [];
  try {
    zones = Intl.supportedValuesOf("timeZone");
  } catch {
    zones = [];
  }
  return [...new Set([...zones, ...known.filter(Boolean)])].sort();
}

/** "19:56, UTC+08:00" now in `zone`, or "" when the browser doesn't know it. */
function nowIn(zone) {
  try {
    return new Intl.DateTimeFormat(locale(), { timeZone: zone, hour: "2-digit", minute: "2-digit", timeZoneName: "shortOffset" }).format(new Date());
  } catch {
    return "";
  }
}

/** What the page shows times in: the pinned zone, else the browser's own. */
export function applyZone(setting) {
  setDisplayZone(setting?.source === "pinned" ? setting.zone : null);
}

/** Report the browser's zone at load; quietly does nothing when PPMA can't take it. */
export async function reportZone() {
  const zone = browserZone();
  try {
    applyZone(zone ? await timezone.detected(zone) : await timezone.get());
  } catch {
    // An unknown zone (a 422) or a PPMA without the route: times stay as the browser shows them.
  }
}

export function renderTimezone(root) {
  const detected = browserZone();
  const state = { setting: null, choice: "auto", pinned: null, busy: false, message: null };

  const load = async () => {
    try {
      state.setting = await timezone.get();
      state.choice = state.setting.source === "pinned" ? "pin" : "auto";
      state.pinned = state.setting.pinned ?? detected ?? state.setting.zone;
    } catch (error) {
      state.message = { tone: "error", text: describe(error) };
    }
    draw();
  };

  const save = async () => {
    state.busy = true;
    state.message = null;
    draw();
    try {
      state.setting = await timezone.pin(state.choice === "pin" ? state.pinned : null);
      applyZone(state.setting);
      state.message = { tone: "ok", text: t("PPMA now writes times in {zone}.", { zone: state.setting.zone }) };
    } catch (error) {
      state.message = { tone: "error", text: describe(error) };
    }
    state.busy = false;
    draw();
  };

  const option = (value, label, sub) =>
    h(
      "label",
      { class: "choice", "data-zone-choice": value },
      h("input", {
        type: "radio",
        name: "zone-choice",
        value,
        checked: state.choice === value,
        disabled: state.busy,
        onchange: () => {
          state.choice = value;
          draw();
        },
      }),
      h("span", {}, h("span", { class: "choice-label" }, label), h("span", { class: "hint" }, sub)),
    );

  const draw = () => {
    if (!state.setting && !state.message) {
      fill(root, h("p", { class: "panel-intro" }, t("Reading your timezone…")));
      return;
    }
    const setting = state.setting;
    const automatic = setting?.detected ?? detected;
    fill(
      root,
      h("p", { class: "panel-intro" }, t("PPMA writes the times in its notes, briefs and questions in your timezone.")),
      sources.timezone.mode === "preview" &&
        h("div", { class: "note" }, ...tx("{label}PPMA isn't connected ({reason}), so nothing is saved.", { label: h("strong", {}, t("Preview. ")), reason: sources.timezone.reason })),
      setting &&
        h(
          "section",
          { class: "slot", "data-timezone": "setting" },
          h("h3", { class: "slot-title" }, t("Timezone")),
          h("p", { class: "slot-sub", "data-zone-current": "" }, nowIn(setting.zone) ? t("Now: {zone} ({time}).", { zone: setting.zone, time: nowIn(setting.zone) }) : t("Now: {zone}.", { zone: setting.zone })),
          option(
            "auto",
            automatic ? t("Automatic (detected: {zone})", { zone: automatic }) : t("Automatic"),
            t("Follows this computer's timezone, so PPMA moves with you when you travel."),
          ),
          option("pin", t("Always use one timezone"), t("PPMA keeps it, wherever this computer is.")),
          state.choice === "pin" &&
            h(
              "select",
              {
                id: "zone-pin",
                "aria-label": t("Timezone to use"),
                disabled: state.busy,
                onchange: (event) => {
                  state.pinned = event.target.value;
                },
              },
              allZones(state.pinned).map((zone) => h("option", { value: zone, selected: zone === state.pinned }, zone)),
            ),
          h(
            "div",
            { class: "row" },
            h("button", { class: "btn btn-primary", type: "button", ...busyName(state.busy, t("Save timezone"), t("Saving timezone…")), disabled: state.busy || sources.timezone.mode !== "live", onclick: save }, busyLabel(state.busy, t("Save"), t("Saving…"))),
          ),
        ),
      state.message && h("p", { class: `message ${state.message.tone}`, "data-zone-message": "" }, state.message.text),
    );
  };

  draw();
  load();
}

function describe(error) {
  if (error instanceof PpmaError) return error.message;
  return String(error?.message ?? error);
}
