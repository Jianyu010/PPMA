// Settings → General → About PPMA (#1314): the version, install channel, north contract, platform
// and configured engines, read-only, with one button that copies it all for a bug report. Engines
// show by kind and model only; no key, token, address or path is ever read here.

import { about, engines, sources } from "./client.js";
import { fill, h, icon } from "./dom.js";
import { t } from "./i18n.js";

const short = (commit) => (commit ? commit.slice(0, 7) : null);
/** The parts that are there, space-joined; null (shown as unknown) when none is (#1324). */
const joined = (...parts) => parts.filter(Boolean).join(" ") || null;

/** A value in words: the page shows it in the page's language, the copy in English (#1324). */
const phrase = (copy, shown) => ({ copy, shown });

/** "stable (ppma-v0.2.0) @ 4f2c9e1": the ref whenever it says more than the channel's name. */
function install(record) {
  if (!record) return null;
  const ref = record.ref && record.ref !== record.channel ? record.ref : null;
  return joined(record.channel, ref && `(${ref})`, record.commit && `@ ${short(record.commit)}`);
}

/** "kind · model"; "Not configured" only for a slot PPMA listed with no kind, else unknown. */
function engine(view) {
  if (!view) return null;
  if (!view.kind) return phrase("Not configured", t("Not configured"));
  return view.model ? `${view.kind} · ${view.model}` : view.kind;
}

/** Copy `text`: the async clipboard first, else a selected textarea (a pane without the permission). */
async function toClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = h("textarea", { readonly: true, style: "position:fixed;opacity:0;pointer-events:none" });
    area.value = text;
    document.body.append(area);
    area.select();
    try {
      return document.execCommand("copy");
    } catch {
      return false;
    } finally {
      area.remove();
    }
  }
}

export function renderAbout(root) {
  const state = { loaded: false, about: null, engines: null, message: null };
  let gone = false;

  const load = async () => {
    const [info, views] = await Promise.allSettled([about.get(), engines.list()]);
    if (gone) return;
    state.about = info.status === "fulfilled" ? info.value : null;
    state.engines = views.status === "fulfilled" ? views.value : null;
    state.loaded = true;
    draw();
  };

  /** [English label, value]: the copy stays in English, so any maintainer can read a report. */
  const rows = () => {
    const a = state.about;
    // In preview the list is a stand-in: an empty slot there is unknown, not "Not configured".
    const slot = (name) => {
      const view = state.engines?.find((v) => v.slot === name);
      return view?.kind || sources.engines.mode === "live" ? engine(view) : null;
    };
    return [
      ["PPMA version", a && joined(a.version, a.commit && `(${short(a.commit)})`)],
      ["Install", a && (install(a.install) ?? phrase("Not installed (runs from a checkout)", t("Not installed (runs from a checkout)")))],
      ["North contract", a?.contracts],
      ["Operating system", a && joined(a.os?.name, a.os?.version)],
      ["CPU", a?.arch],
      ["Python", a?.python],
      ["Main agent", slot("main")],
      ["System-1", slot("system1")],
    ];
  };

  const copy = async () => {
    const text = rows().map(([label, value]) => `${label}: ${value?.copy ?? value ?? "unknown"}`).join("\n");
    state.message = (await toClipboard(text))
      ? { tone: "ok", text: t("Copied. Paste it into your bug report.") }
      : { tone: "error", text: t("This window can't reach the clipboard. Select the lines and copy them.") };
    draw();
    root.querySelector(".about .btn")?.focus(); // the redraw replaced the button that had focus
  };

  const draw = () => {
    if (!state.loaded) {
      fill(root, h("p", { class: "panel-intro" }, t("Reading PPMA's version…")));
      return;
    }
    fill(
      root,
      h("p", { class: "panel-intro" }, t("What to include when you report a problem. It names versions only: no keys, tokens or personal data.")),
      !state.about && h("p", { class: "message error" }, t("PPMA is not connected, so its version is unknown. Open PPMA from its desktop app and retry.")),
      h(
        "section",
        { class: "slot about" },
        h(
          "dl",
          { class: "facts", "data-about": "" },
          rows().flatMap(([label, value]) => [h("dt", {}, t(label)), h("dd", {}, value?.shown ?? value ?? t("unknown"))]),
        ),
        h("button", { class: "btn", type: "button", onclick: copy }, icon("copy", 16), t("Copy for a bug report")),
        state.message && h("p", { class: `message ${state.message.tone}`, role: "status" }, state.message.text),
      ),
    );
  };

  draw();
  load();
  return () => {
    gone = true;
  };
}
