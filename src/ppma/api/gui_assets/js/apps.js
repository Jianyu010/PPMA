// Settings → Link your apps (#288). A dashed + tile; each linked app becomes a tile with a light:
// green connected, orange disconnected, red not supported. Linking and liveness are the bridge's
// job (#290); this page only shows them.

import { apps, connectors, PpmaError, sources } from "./client.js";
import { ago, fill, h, icon } from "./dom.js";

const STATUS = {
  connected: { label: "Connected", tone: "green" },
  disconnected: { label: "Disconnected", tone: "orange" },
  not_supported: { label: "Not supported", tone: "red" },
};

// Display names for the connectors PPMA ships; another one shows its app id.
const CONNECTOR_NAMES = { gcal: "Google Calendar", gmail: "Gmail" };

// Why connectors can't be downloaded from this version's release (#543), in the owner's words.
const DOWNLOAD_NOTE = {
  rolling: "This is the rolling version: only the connectors that came with it can be added.",
  no_release: "This version's release has no connectors to download.",
  no_access: "Downloading connectors is unavailable: PPMA's releases are private, so sign in with \"gh auth login\" first.",
  offline: "Downloading connectors is unavailable right now: GitHub can't be reached.",
  unverified: "Downloads are turned away: this release's connector list did not verify.",
};

const SOURCE_LABEL = { this_machine: "On this computer", network: "On your network", bridge: "Bridge connector" };

const stableLinks = (links) =>
  JSON.stringify(
    links.map(({ app_id, name, kind, shares, status, status_detail, contract_version, linked_at }) => ({
      app_id,
      name,
      kind,
      shares,
      status,
      status_detail,
      contract_version,
      linked_at,
    })),
  );

export function renderApps(root) {
  const state = { links: [], view: "grid", candidates: null, offers: [], downloads: null, selected: null, message: null, busy: false };
  let disposed = false;
  let pollBusy = false;
  let mutationRevision = 0;

  const syncLinks = (links, { forceDraw = false } = {}) => {
    let shouldDraw = forceDraw || stableLinks(links) !== stableLinks(state.links);
    state.links = links;
    if (state.selected) {
      const selected = links.find((link) => link.app_id === state.selected.app_id);
      if (selected) state.selected = selected;
      else if (state.view === "detail") {
        state.selected = null;
        state.view = "grid";
        shouldDraw = true;
      }
    }
    if (shouldDraw) {
      draw();
      return;
    }
    if (state.view === "detail" && state.selected) {
      const lastSeen = root.querySelector("[data-app-last-seen]");
      if (lastSeen) lastSeen.textContent = state.selected.last_seen_at ? ago(state.selected.last_seen_at) : "never";
    }
  };

  const load = async () => {
    const startRevision = mutationRevision;
    pollBusy = true;
    try {
      const links = await apps.list();
      if (!disposed && mutationRevision === startRevision) syncLinks(links, { forceDraw: true });
    } catch (error) {
      if (!disposed && mutationRevision === startRevision) {
        state.message = describe(error);
        draw();
      }
    } finally {
      pollBusy = false;
    }
  };

  const draw = () => {
    if (disposed) return;
    const content =
      state.view === "pick" ? picker() : state.view === "detail" ? detail() : grid();
    fill(root, 
      sources.apps.mode === "preview" &&
        h("div", { class: "note" }, h("strong", {}, "Preview. "), "The bridge isn't connected (", sources.apps.reason, "), so links stay in this window."),
      content,
    );
  };

  // ---------------------------------------------------------------- grid

  const grid = () =>
    h(
      "div",
      {},
      h("p", { class: "panel-intro" }, "Link the apps PPMA should listen to and act through. Each one keeps working on its own; PPMA just joins the dots."),
      state.message && h("p", { class: "message error" }, state.message),
      h(
        "div",
        { class: "tiles" },
        state.links.map((link) =>
          h(
            "button",
            {
              class: `tile linked tone-${STATUS[link.status]?.tone ?? "orange"}`,
              type: "button",
              onclick: () => {
                state.selected = link;
                state.view = "detail";
                draw();
              },
            },
            h("span", { class: "tile-mark", "aria-hidden": "true" }, initials(link.name)),
            h("span", { class: "tile-name" }, link.name),
            h("span", { class: "tile-status" }, h("span", { class: "light" }), STATUS[link.status]?.label ?? link.status),
          ),
        ),
        h(
          "button",
          { class: "tile add", type: "button", "aria-label": "Link an app", onclick: openPicker },
          icon("plus", 34),
        ),
      ),
      state.links.length === 0 && h("p", { class: "hint center" }, "No apps linked yet. Click + to link one."),
    );

  // ---------------------------------------------------------------- picker

  const openPicker = async () => {
    state.view = "pick";
    state.candidates = null;
    state.candidatesFailed = false;
    state.message = null;
    draw();
    try {
      state.candidates = await apps.available();
    } catch (error) {
      state.candidates = [];
      state.candidatesFailed = true;
      state.message = describe(error);
    }
    [state.offers, state.downloads] = await Promise.all([loadOffers(), loadDownloads()]);
    draw();
  };

  // A PPMA whose bridge predates connector installs (#543) lists none; the picker still works.
  const loadOffers = () => connectors.list().catch(() => []);
  const loadDownloads = () => connectors.downloads().catch(() => null);

  const picker = () => {
    const address = h("input", { class: "input", type: "url", placeholder: "http://127.0.0.1:8801", spellcheck: "false", "aria-label": "App address" });
    const groups = {};
    for (const candidate of state.candidates ?? []) (groups[candidate.source] ??= []).push(candidate);
    return h(
      "div",
      {},
      backLink(),
      h("h3", { class: "sub-title" }, "Compatible apps"),
      state.candidates === null && h("p", { class: "muted" }, "Looking for apps…"),
      state.candidates?.length === 0 &&
        !state.candidatesFailed &&
        h(
          "p",
          { class: "muted" },
          (state.links ?? []).length > 0
            ? "Every app PPMA found on this computer is already linked."
            : "No apps found yet. Open an app you want PPMA to know about; it shows up here while it runs.",
        ),
      Object.entries(groups).map(([source, list]) =>
        h(
          "div",
          { class: "pick-group" },
          h("p", { class: "section-title" }, SOURCE_LABEL[source] ?? source),
          list.map((candidate) =>
            h(
              "button",
              {
                class: `pick${candidate.compatible ? "" : " incompatible"}`,
                type: "button",
                disabled: state.busy || !candidate.compatible,
                onclick: () => link({ candidate_id: candidate.candidate_id }),
              },
              h("span", { class: "tile-mark small", "aria-hidden": "true" }, initials(candidate.name)),
              h(
                "span",
                { class: "pick-text" },
                h("span", { class: "pick-name" }, candidate.name),
                h("span", { class: "pick-desc" }, candidate.compatible ? plainDescription(candidate.description) : candidate.reason),
              ),
              candidate.compatible ? icon("plus", 18) : h("span", { class: "status-chip red" }, "Not supported"),
            ),
          ),
        ),
      ),
      offerList(),
      // Linking by address is for app developers (#478): a daily user picks an app by name above.
      h(
        "details",
        { class: "pick-group by-address" },
        h("summary", {}, "Can't find your app? Link it by address (for developers)"),
        h(
          "form",
          {
            onsubmit: (event) => {
              event.preventDefault();
              const value = address.value.trim();
              if (value) link({ address: value });
            },
          },
          h("p", { class: "hint" }, "The address an app in development prints when it starts."),
          h("div", { class: "row tight" }, address, h("button", { class: "btn", type: "submit", disabled: state.busy }, "Link")),
        ),
      ),
      state.message && h("p", { class: "message error" }, state.message),
    );
  };

  // Connectors this install ships, or its own release offers as a signed download (#543): Add
  // installs one in the bridge. It appears among the apps above once its account is connected;
  // until then it can be removed again.
  const offerList = () => {
    const linked = new Set(state.links.map((l) => l.app_id));
    // The bridge's candidate id is the app id; the preview's carries a source prefix.
    const listed = new Set((state.candidates ?? []).map((c) => c.candidate_id.split(":").pop()));
    const toAdd = state.offers.filter((o) => !o.installed);
    const waiting = state.offers.filter((o) => o.installed && !linked.has(o.app) && !listed.has(o.app));
    const note = DOWNLOAD_NOTE[state.downloads?.state] ?? null;
    if (toAdd.length === 0 && waiting.length === 0 && note === null) return null;
    return h(
      "div",
      { class: "pick-group" },
      h("p", { class: "section-title" }, "Add a connector"),
      note === null ? null : h("p", { class: "hint", "data-downloads": state.downloads.state }, note),
      toAdd.map((offer) =>
        h(
          "button",
          {
            class: `pick${offer.compatible ? "" : " incompatible"}`,
            type: "button",
            disabled: state.busy || !offer.compatible,
            onclick: () => changeOffer(() => connectors.add(offer.app)),
          },
          h("span", { class: "tile-mark small", "aria-hidden": "true" }, initials(offerName(offer))),
          h(
            "span",
            { class: "pick-text" },
            h("span", { class: "pick-name" }, offerName(offer)),
            h("span", { class: "pick-desc" }, offer.compatible ? offer.description : offer.reason),
            offer.source === "download"
              ? h("span", { class: "pick-desc" }, `Downloaded from ${state.downloads?.release ?? "this version's release"} and checked against its signature.`)
              : null,
          ),
          offer.compatible ? icon(offer.source === "download" ? "import" : "plus", 18) : h("span", { class: "status-chip red" }, "Not supported"),
        ),
      ),
      waiting.map((offer) =>
        h(
          "div",
          { class: "pick added", "data-connector": offer.app },
          h("span", { class: "tile-mark small", "aria-hidden": "true" }, initials(offerName(offer))),
          h(
            "span",
            { class: "pick-text" },
            h("span", { class: "pick-name" }, `${offerName(offer)} added`),
            h(
              "span",
              { class: "pick-desc" },
              "Signing in from here comes next; for now its account is connected with ",
              h("code", {}, `ppma-bridge connect ${offer.app}`),
              ". Then it shows up above to link.",
            ),
          ),
          h(
            "button",
            {
              class: "link-btn",
              type: "button",
              disabled: state.busy,
              onclick: () => changeOffer(() => connectors.remove(offer.app)),
            },
            "Remove",
          ),
        ),
      ),
    );
  };

  const changeOffer = async (change) => {
    state.busy = true;
    state.message = null;
    draw();
    try {
      await change();
    } catch (error) {
      state.message = describe(error);
    }
    [state.offers, state.downloads] = await Promise.all([loadOffers(), loadDownloads()]);
    try {
      state.candidates = await apps.available();
    } catch {
      // The picker keeps the candidates it had.
    }
    state.busy = false;
    draw();
  };

  const link = async (request) => {
    mutationRevision += 1;
    state.busy = true;
    state.message = null;
    draw();
    try {
      const linked = await apps.link(request);
      state.links = await apps.list();
      state.view = "grid";
      if (linked?.status === "not_supported") state.message = `${linked.name} isn't supported: ${linked.status_detail ?? "incompatible contract"}.`;
    } catch (error) {
      state.message = describe(error);
    } finally {
      state.busy = false;
      draw();
    }
  };

  // ---------------------------------------------------------------- detail

  const detail = () => {
    const link = state.selected;
    const status = STATUS[link.status] ?? { label: link.status, tone: "orange" };
    return h(
      "div",
      {},
      backLink(),
      h(
        "div",
        { class: `detail-head tone-${status.tone}` },
        h("span", { class: "tile-mark", "aria-hidden": "true" }, initials(link.name)),
        h("div", {}, h("h3", { class: "sub-title" }, link.name), h("span", { class: "tile-status" }, h("span", { class: "light" }), status.label)),
      ),
      link.status_detail && h("p", { class: "detail-line" }, link.status_detail),
      h(
        "dl",
        { class: "facts" },
        fact("Type", link.kind === "connector" ? "Bridge connector" : "PPMA app"),
        fact("Shares", link.shares?.length ? link.shares.join(", ") : "—"),
        fact("Contract", link.contract_version ?? "unknown"),
        fact("Last heard from", link.last_seen_at ? ago(link.last_seen_at) : "never", { dataset: { appLastSeen: "" } }),
        fact("Linked", link.linked_at ? ago(link.linked_at) : "—"),
      ),
      state.message && h("p", { class: "message error" }, state.message),
      h(
        "div",
        { class: "row" },
        h(
          "button",
          {
            class: "btn danger",
            type: "button",
            disabled: state.busy,
            onclick: async () => {
              mutationRevision += 1;
              state.busy = true;
              state.message = null;
              draw();
              try {
                await apps.unlink(link.app_id);
                state.links = await apps.list();
                state.selected = null;
                state.view = "grid";
              } catch (error) {
                state.message = describe(error);
              } finally {
                state.busy = false;
                draw();
              }
            },
          },
          "Unlink",
        ),
      ),
    );
  };

  const fact = (term, value, props = {}) => [h("dt", {}, term), h("dd", props, value)];

  const backLink = () =>
    h(
      "button",
      {
        class: "link-btn back",
        type: "button",
        onclick: () => {
          state.view = "grid";
          state.message = null;
          draw();
        },
      },
      icon("back", 16),
      "All apps",
    );

  draw();
  load();
  const timer = setInterval(async () => {
    if (disposed || state.busy || pollBusy || state.view === "pick") return;
    const startRevision = mutationRevision;
    pollBusy = true;
    try {
      const links = await apps.list();
      if (
        disposed ||
        state.busy ||
        state.view === "pick" ||
        mutationRevision !== startRevision
      ) return;
      syncLinks(links);
    } catch (error) {
      if (!disposed && !state.busy && mutationRevision === startRevision) {
        state.message = describe(error);
        draw();
      }
    } finally {
      pollBusy = false;
    }
  }, 3000);
  return () => { disposed = true; clearInterval(timer); };
}

function offerName(offer) {
  return CONNECTOR_NAMES[offer.app] ?? offer.app;
}

function initials(name) {
  return String(name)
    .split(/\s+/)
    .filter((word) => /^[\p{L}\p{N}]/u.test(word))
    .slice(0, 2)
    .map((word) => word[0].toUpperCase())
    .join("");
}

function describe(error) {
  return error instanceof PpmaError ? error.message : String(error?.message ?? error);
}

/** A description that is only a list of event types ("calendar.event_added, …") reads as words. */
export function plainDescription(text) {
  const parts = String(text ?? "").split(/,\s*/).filter(Boolean);
  if (parts.length === 0 || !parts.every((part) => /^[a-z0-9_-]+\.[a-z0-9_.]+$/.test(part))) return text;
  const words = parts.map((part) => part.slice(part.indexOf(".") + 1).replaceAll(/[._]/g, " "));
  return `Tells PPMA when: ${words.join(", ")}.`;
}
