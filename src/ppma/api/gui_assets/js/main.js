// App frame: the feed fills the window; a gear in the bottom-left corner opens the settings menu,
// and each item opens a settings sheet. On a wide window the sheet docks on the left and the home
// moves to its right (#885); on a narrow one it slides over a dimmed home.

import { connection, memory, onSourceChange, setSetupToken, sources } from "./client.js";
import { renderAbout } from "./about.js";
import { renderApps } from "./apps.js";
import { renderBlocks } from "./blocks.js";
import { renderBackup } from "./backup.js";
import { fill, h, icon } from "./dom.js";
import { renderFeed } from "./feed.js";
import { renderGeneral, settingsItem } from "./general.js";
import { renderImport } from "./imports.js";
import { language, languagePinned, locale, t } from "./i18n.js";
import { renderKnows } from "./knows.js";
import { renderLanguage } from "./language.js";
import { renderModel } from "./model.js";
import { renderNotifications, renderNotifyCard } from "./notifications.js";
import { renderOrbit } from "./orbit.js";
import { renderPrivacy } from "./privacy.js";
import { renderProactivity } from "./proactivity.js";
import { renderProfiling } from "./profiling.js";
import { renderTimezone, reportZone } from "./timezone.js";
import { renderUsage } from "./usage.js";
import { renderActivity } from "./pending.js";
import { modelState, onModelChange, watchModel } from "./readiness.js";

const FIRST_LIST_WAIT_MS = 3000;
const ZONE_WAIT_MS = 1500;
const DOCKED = window.matchMedia("(min-width: 820px)"); // styles.css: the sheet docks beside the home

// A page with a `parent` opens from that page's list (Settings → General, #1314) and goes back to it.
const PAGES = {
  knows: { title: t("What PPMA knows"), eyebrow: t("About you"), render: renderKnows },
  model: { title: t("Configure your model"), render: renderModel },
  apps: { title: t("Configure app"), render: renderApps },
  import: { title: t("Import"), render: renderImport },
  backup: { title: t("Backup and export"), render: renderBackup },
  proactivity: { title: t("Proactivity"), render: renderProactivity },
  general: { title: t("General"), render: renderGeneral },
  timezone: { title: t("Timezone"), render: renderTimezone, parent: "general" },
  language: { title: t("Language"), render: renderLanguage, parent: "general" },
  privacy: { title: t("Privacy"), render: renderPrivacy, parent: "general" },
  profiling: { title: t("Performance profiling"), render: renderProfiling, parent: "general" },
  notifications: { title: t("Notifications"), render: renderNotifications, shellOnly: true, parent: "general" },
  about: { title: t("About PPMA"), render: renderAbout, parent: "general" },
};

async function boot() {
  document.documentElement.lang = locale() ?? language();
  // The desktop shell (desktop/preload.js) hands over the local setup token; never in a URL query.
  // A browser during development may pass it in the fragment (#token=…), which never leaves the page.
  const shell = window.ppmaShell;
  if (shell) {
    document.body.classList.add("in-shell", `os-${shell.platform}`);
    setSetupToken(await shell.setupToken().catch(() => null));
    // The shell speaks the language picked here (#1042); an older shell has no setLanguage.
    shell.setLanguage?.(languagePinned() ? language() : null)?.catch?.(() => {});
  } else {
    const fragment = new URLSearchParams(window.location.hash.slice(1));
    if (fragment.has("token")) {
      setSetupToken(fragment.get("token"));
      history.replaceState(null, "", window.location.pathname + window.location.search);
    }
  }

  // Tell PPMA the zone this computer is in (#668): it follows the user when they travel. Wait
  // briefly, so the first paint already shows a pinned zone; never longer than a moment.
  await Promise.race([reportZone(), new Promise((resolve) => setTimeout(resolve, ZONE_WAIT_MS))]);

  const app = document.getElementById("app");
  const feedRoot = h("main", { class: "feed", id: "feed" });
  const orbitRoot = h("aside", { class: "orbit-side" });
  const blocksRoot = h("div", { class: "blocks", role: "status" });
  const notifyRoot = h("div", { class: "blocks", role: "status" }); // can PPMA reach you? (#908)
  const activityRoot = h("div", { class: "activities", role: "status" }); // work a click started (#739)
  const home = h("div", { class: "home" }, feedRoot, orbitRoot);
  // #870: keep the dismissible warning with the session/total counts in the bottom-right dock.
  const usageDisplay = h("div", { class: "usage-display", "data-usage-display": "", role: "status" });
  const usageWarning = h("div", { class: "usage-warning-slot", "data-usage-warning-slot": "" });
  const usageDock = h("div", { class: "usage-dock" }, usageWarning, usageDisplay);
  const status = h("div", { class: "conn", role: "status" });
  const menu = h("div", { class: "menu", role: "menu", hidden: true });
  const gear = h("button", { class: "gear", type: "button", "aria-label": t("Settings"), "aria-haspopup": "menu", "aria-expanded": "false" }, icon("gear", 20));
  const scrim = h("div", { class: "scrim", hidden: true });
  const knowsButton = h(
    "button",
    { class: "knows-btn", type: "button", "aria-label": t("What PPMA knows"), title: t("What PPMA knows"), onclick: () => openSheet("knows") },
    icon("menu", 20),
  );
  const sheet = h("aside", { class: "sheet", role: "dialog", "aria-modal": "true", "aria-labelledby": "sheet-title", hidden: true });

  fill(app, 
    h("div", { class: "titlebar" }, knowsButton, h("span", { class: "wordmark" }, "PPMA"), status),
    home,
    usageDock,
    gear,
    menu,
    scrim,
    sheet,
  );

  const toggleMenu = (open) => {
    menu.hidden = !open;
    gear.setAttribute("aria-expanded", String(open));
    gear.classList.toggle("open", open);
    if (open) menu.querySelector("button")?.focus();
  };

  menu.append(
    menuItem("cpu", t("Configure your model"), t("Main agent and System-1"), () => openSheet("model")),
    menuItem("link", t("Configure app"), t("Connect apps through the bridge"), () => openSheet("apps")),
    menuItem("import", t("Import"), t("Bring in what you already have"), () => openSheet("import")),
    menuItem("archive", t("Backup and export"), t("Keep a copy, take your data out"), () => openSheet("backup")),
    menuItem("gauge", t("Proactivity"), t("How readily PPMA acts on its own"), () => openSheet("proactivity")),
    menuItem("sliders", t("General"), t("Timezone, language, privacy"), () => openSheet("general")),
  );

  function menuItem(iconName, label, sub, onclick) {
    return settingsItem(
      iconName,
      label,
      sub,
      () => {
        toggleMenu(false);
        onclick();
      },
      "menuitem",
    );
  }

  let lastFocus = null;
  let disposePage = null;
  function openSheet(page) {
    disposePage?.();
    disposePage = null;
    // Moving between General and its pages keeps where focus returns when the sheet closes.
    if (sheet.hidden) lastFocus = document.activeElement;
    const body = h("div", { class: "sheet-body" });
    const parent = PAGES[page].parent;
    fill(sheet, 
      h(
        "header",
        { class: "sheet-head" },
        parent && h("button", { class: "icon-btn back-btn", type: "button", "aria-label": t("Back to {page}", { page: PAGES[parent].title }), onclick: () => openSheet(parent) }, icon("back", 18)),
        h("div", { class: "sheet-titles" }, h("p", { class: "eyebrow" }, PAGES[page].eyebrow ?? (parent ? PAGES[parent].title : t("Settings"))), h("h2", { id: "sheet-title" }, PAGES[page].title)),
        h("button", { class: "icon-btn", type: "button", "aria-label": t("Close settings"), onclick: closeSheet }, icon("close", 18)),
      ),
      body,
    );
    sheet.dataset.page = page;
    document.body.classList.toggle("sheet-push", page === "knows"); // #1342: only knows moves the home
    sheet.hidden = false;
    dock();
    scrim.hidden = false;
    requestAnimationFrame(() => document.body.classList.add("sheet-open"));
    disposePage = PAGES[page].render(body, { open: openSheet, notifications: Boolean(shell?.notifyCheck) }) ?? null;
    sheet.querySelector(".icon-btn")?.focus();
    location.hash = page;
  }

  function closeSheet() {
    if (sheet.dataset.page === "notifications") notifyCard.refresh();
    disposePage?.();
    disposePage = null;
    document.body.classList.remove("sheet-open", "sheet-push");
    delete sheet.dataset.page;
    sheet.hidden = true;
    dock();
    scrim.hidden = true;
    if (location.hash) history.replaceState(null, "", window.location.pathname + window.location.search);
    lastFocus?.focus?.();
  }

  gear.addEventListener("click", (event) => {
    event.stopPropagation();
    toggleMenu(menu.hidden);
  });
  document.addEventListener("click", (event) => {
    if (!menu.hidden && !menu.contains(event.target)) toggleMenu(false);
  });
  scrim.addEventListener("click", closeSheet);
  // Docked, the home beside the sheet stays usable, so the sheet is no modal (#885). A settings
  // sheet docks over the feed without moving it (#1342), so the covered feed is inert until the
  // sheet closes, turns to knows or the window narrows; the orbit beside it stays live (#1346).
  // The gear in the bottom-left corner is under every open sheet, and so is its menu: a sheet
  // opened without a click on it (a hash change, the shell's tray callback) closes it (#1352).
  const dock = () => {
    sheet.setAttribute("aria-modal", String(!DOCKED.matches));
    feedRoot.inert = DOCKED.matches && !sheet.hidden && sheet.dataset.page !== "knows";
    gear.inert = !sheet.hidden;
    if (!sheet.hidden) toggleMenu(false);
  };
  // Narrowing makes an open sheet modal again; take focus off the dimmed home (#1203).
  const onDockChange = () => { dock(); if (!DOCKED.matches && !sheet.hidden && !sheet.contains(document.activeElement)) sheet.querySelector(".icon-btn")?.focus(); };
  DOCKED.addEventListener("change", onDockChange);
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!menu.hidden) toggleMenu(false);
    else if (!sheet.hidden) closeSheet();
  });

  const drawStatus = () => {
    const { all, label } = connection(sources);
    fill(
      status,
      h("span", { class: `light ${modelState() === "waiting" ? "orange" : all && modelState() === "ready" ? "green" : "gray"}` }),
      modelState() === "waiting"
        ? t("{status} · Model disconnected", { status: label })
        : modelState() === "unknown"
          ? t("{status} · Model status unavailable", { status: label })
          : label,
    );
    status.title = Object.entries(sources)
      .map(([area, s]) => `${area}: ${s.mode}${s.reason ? ` (${s.reason})` : ""}`)
      .join("\n");
  };
  onSourceChange(drawStatus);
  onModelChange(drawStatus);
  drawStatus();
  watchModel();
  // Probe the two areas only the ☰ panel reads, so the light can say Connected without opening it.
  memory.aboutMe().catch(() => {});
  memory.dispatches().catch(() => {});

  renderUsage({ display: usageDisplay, warning: usageWarning });

  // With an app linked, the home screen splits: the feed left, the orbit of linked apps right.
  let linked = null; // unknown until the orbit's first app list

  // The desktop shell keeps its startup screen up until the first paint settles (#1146): the feed
  // and the app list have both answered (or stopped being waited for), so nothing jumps after it.
  let feedListed = false;
  let settled = false;
  const settle = () => {
    if (settled || !feedListed || linked === null || !shell?.pageReady) return;
    settled = true;
    shell.pageReady(); // no animation frame: the window is hidden until this arrives (#1150 F1)
  };
  const feedView = renderFeed(feedRoot, {
    openApps: () => openSheet("apps"), linked: () => linked, notice: h("div", {}, activityRoot, notifyRoot, blocksRoot),
    onFirstList: () => {
      feedListed = true;
      settle();
    },
  });
  const notifyCard = renderNotifyCard(notifyRoot);
  renderActivity(activityRoot);
  // What PPMA set aside (#530): its button opens Privacy and scrolls to the engines.
  renderBlocks(blocksRoot, {
    openPrivacy: () => {
      openSheet("privacy");
      let tries = 0;
      const seek = () => {
        const target = sheet.querySelector('[data-privacy="engines"]');
        if (target) target.scrollIntoView({ block: "start" });
        else if (++tries < 20) setTimeout(seek, 100);
      };
      seek();
    },
  });

  // If the first app list never answers, stop waiting after a moment: show the usual empty state.
  setTimeout(() => {
    if (linked === null) {
      linked = 0;
      feedView.setLinked(0);
      settle();
    }
  }, FIRST_LIST_WAIT_MS);
  renderOrbit(orbitRoot, {
    openApps: () => openSheet("apps"),
    onCount: (count) => {
      // The count arrives again for every app-list poll; only a real change is worth a redraw
      // (#1528 §5.1). The Feed patches one card at a time, so this is cheap either way — but a
      // repeat must not touch the page at all.
      if (linked === count) return;
      linked = count;
      home.classList.toggle("linked", count > 0);
      feedView.setLinked(count);
      settle();
    },
  });
  // A click on a desktop notification of a feed item (#629): the shell sends its id. A card above
  // the feed (#919, blocks.js) comes as `blocks:<card>`: the page shows that card.
  const openItem = (id) => {
    if (!sheet.hidden) closeSheet();
    if (id.startsWith("blocks:")) {
      const card = blocksRoot.querySelector(`[data-blocks="${CSS.escape(id.slice(7))}"]`) ?? blocksRoot;
      card.scrollIntoView({ block: "center" });
      return;
    }
    feedView.focus(id);
  };
  shell?.onOpenItem?.(openItem);
  // The tray's "Check that PPMA can notify you…" (#908).
  shell?.onOpenNotifyCheck?.(() => openSheet("notifications"));
  const followHash = () => {
    const page = location.hash.slice(1);
    if (PAGES[page] && !(PAGES[page].shellOnly && !shell?.notifyCheck) && sheet.dataset.page !== page) openSheet(page);
  };
  window.addEventListener("hashchange", followHash);
  followHash();
}

boot();
