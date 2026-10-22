// The owner's quiet hours and cap, beside the proactivity dial (ADR-0045).
import { interruptions } from "./client.js";
import { fill, h } from "./dom.js";
import { t } from "./i18n.js";

export function renderInterruptions(root) {
  let setting = null;
  let busy = false;
  let message = "";
  let failed = false;
  let draft = null;
  const save = async (value) => {
    if (busy) return;
    draft = value.pinned_quiet_hours ? value : null;
    busy = true;
    draw();
    try {
      setting = await interruptions.set(value);
      draft = null;
      message = t("Interruption settings saved.");
      failed = false;
    } catch (error) {
      message = String(error?.message ?? error);
      failed = true;
    }
    busy = false;
    draw();
  };
  const draw = () => {
    const start = h("input", { type: "time", class: "input", required: true, value: draft?.pinned_quiet_hours.start ?? setting?.quiet_hours.start ?? "22:00", disabled: busy });
    const end = h("input", { type: "time", class: "input", required: true, value: draft?.pinned_quiet_hours.end ?? setting?.quiet_hours.end ?? "07:00", disabled: busy });
    const cap = h("input", { type: "number", class: "input", min: "0", max: "1000", step: "1", required: true, value: String(draft?.pinned_cap ?? setting?.cap ?? 10), disabled: busy });
    fill(root,
      h("h3", { class: "slot-title" }, t("Interruptions")),
      h("p", { class: "fineprint" }, t("The feed always updates. Banners and question windows wait during quiet hours or after your daily limit.")),
      setting && h("p", { class: "fineprint" }, t("Timezone: {zone}. Reserved today: {used}. Quiet hours: {source}.", { zone: setting.zone, used: setting.used, source: t(setting.quiet_source) })),
      setting && h("form", { onsubmit: (event) => {
        event.preventDefault();
        save({ pinned_quiet_hours: { start: start.value, end: end.value }, pinned_cap: Number(cap.value) });
      } },
        h("label", {}, t("Quiet hours start"), start),
        h("label", {}, t("Quiet hours end"), end),
        h("label", {}, t("Daily interruption limit"), cap),
        h("p", { class: "fineprint" }, t("Equal start and end times turn quiet hours off. A limit of zero holds all interruptions.")),
        h("button", { type: "submit", class: "btn btn-primary", disabled: busy }, busy ? t("Saving…") : t("Save and pin")),
        h("button", { type: "button", class: "btn", disabled: busy, onclick: () => save({ pinned_quiet_hours: null, pinned_cap: setting.pinned_cap ?? null }) }, t("Use detected quiet hours")),
        h("button", { type: "button", class: "btn", disabled: busy, onclick: () => save({ pinned_quiet_hours: setting.pinned_quiet_hours ?? null, pinned_cap: null }) }, t("Use the dial's daily limit")),
      ),
      message && h("p", { class: failed ? "message error" : "message", role: "status" }, message),
    );
  };
  draw();
  interruptions.get().then((found) => { setting = found; draw(); }).catch((error) => {
    message = String(error?.message ?? error);
    failed = true;
    draw();
  });
}
