// Settings → Link your apps (#288). A dashed + tile; each linked app becomes a tile with a light:
// green connected, orange disconnected, red not supported. Linking and liveness are the bridge's
// job (#290); this page only shows them.

import { apps, PpmaError, sources } from "./client.js";
import { ago, fill, h, icon } from "./dom.js";

const STATUS = {
  connected: { label: "Connected", tone: "green" },
  disconnected: { label: "Disconnected", tone: "orange" },
  not_supported: { label: "Not supported", tone: "red" },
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
  const state = { links: [], view: "grid", candidates: null, selected: null, message: null, busy: false };
  let disposed = false;
  let pollBusy = false;

  const load = async () => {
    pollBusy = true;
    try {
      state.links = await apps.list();
    } catch (error) {
      state.message = describe(error);
    } finally {
      pollBusy = false;
    }
    draw();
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
    state.message = null;
    draw();
    try {
      state.candidates = await apps.available();
    } catch (error) {
      state.candidates = [];
      state.message = describe(error);
    }
    draw();
  };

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
      state.candidates?.length === 0 && h("p", { class: "muted" }, "No apps found. Add one by its address below."),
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
                h("span", { class: "pick-desc" }, candidate.compatible ? candidate.description : candidate.reason),
              ),
              candidate.compatible ? icon("plus", 18) : h("span", { class: "status-chip red" }, "Not supported"),
            ),
          ),
        ),
      ),
      h(
        "form",
        {
          class: "pick-group",
          onsubmit: (event) => {
            event.preventDefault();
            const value = address.value.trim();
            if (value) link({ address: value });
          },
        },
        h("p", { class: "section-title" }, "Add by address"),
        h("div", { class: "row tight" }, address, h("button", { class: "btn", type: "submit", disabled: state.busy }, "Link")),
      ),
      state.message && h("p", { class: "message error" }, state.message),
    );
  };

  const link = async (request) => {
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
    }
    state.busy = false;
    draw();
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
        fact("Last heard from", link.last_seen_at ? ago(link.last_seen_at) : "never"),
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
              state.busy = true;
              try {
                await apps.unlink(link.app_id);
                state.links = await apps.list();
                state.view = "grid";
              } catch (error) {
                state.message = describe(error);
              }
              state.busy = false;
              draw();
            },
          },
          "Unlink",
        ),
      ),
    );
  };

  const fact = (term, value) => [h("dt", {}, term), h("dd", {}, value)];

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
    pollBusy = true;
    try {
      const links = await apps.list();
      if (disposed || state.busy || state.view === "pick" || stableLinks(links) === stableLinks(state.links)) return;
      state.links = links;
      if (state.selected) state.selected = links.find((link) => link.app_id === state.selected.app_id) ?? state.selected;
      draw();
    } catch (error) {
      if (!disposed) {
        state.message = describe(error);
        draw();
      }
    } finally {
      pollBusy = false;
    }
  }, 3000);
  return () => { disposed = true; clearInterval(timer); };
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
