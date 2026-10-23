// Settings → Configure app (#288). A dashed + tile; each linked app becomes a tile with a light:
// green connected, orange disconnected, red not supported. Linking and liveness are the bridge's
// job (#290); this page only shows them. Below the tiles, and in each app's details, what PPMA
// holds back from it (intake filters, #1149, filters.js).

import { apps, connectors, holding, PpmaError, sources } from "./client.js";
import { ago, fill, h, icon } from "./dom.js";
import { renderFilters } from "./filters.js";
import { t, tx } from "./i18n.js";
import { activity, busyLabel, clearActivity, setActivity, spinner, track } from "./pending.js";

const STATUS = {
  connected: { label: t("Connected"), tone: "green" },
  disconnected: { label: t("Disconnected"), tone: "orange" },
  not_supported: { label: t("Not supported"), tone: "red" },
};

// Display names for the connectors PPMA ships; another one shows its app id.
const CONNECTOR_NAMES = { gcal: "Google Calendar", gmail: "Gmail" };

// The Google API each connector reads, to enable in the owner's Cloud project (#658).
const CONNECTOR_APIS = { gcal: "Google Calendar API", gmail: "Gmail API" };

// Google refuses any account a Testing app does not list (Error 403: access_denied) and never
// sends the browser back to PPMA, so this is said where the owner sees it, not only in a hint.
const TEST_USER_NOTE =
  t("Google lets only listed test users sign in to your OAuth client. If Google says \"Error 403: access_denied\", add the Google address you sign in with under Test users (Google Auth Platform → Audience), then connect again.");

// Why connectors can't be downloaded from this version's release (#543), in the owner's words.
const DOWNLOAD_NOTE = {
  rolling: t("This is the rolling version: only the connectors that came with it can be added."),
  no_release: t("This version's release has no connectors to download."),
  no_access: t("Downloading connectors is unavailable: PPMA's releases are private, so sign in with \"gh auth login\" first."),
  offline: t("Downloading connectors is unavailable right now: GitHub can't be reached."),
  unverified: t("Downloads are turned away: this release's connector list did not verify."),
};

// How PPMA's writes appear in an app (its manifest's acts_as, ADR-0039 point 7).
const ACTS_AS = {
  user: { label: t("PPMA acts as you"), hint: t("What PPMA does there shows under your name.") },
  own_account: { label: t("PPMA acts as its own account"), hint: t("What PPMA does there shows under PPMA's own account, not yours.") },
};

// Whether PPMA may take work nobody holds in an app (take_open, ADR-0039 point 7).
const TAKE_OPEN = [
  { value: true, label: t("Take open work"), hint: t("Like a teammate: PPMA may pick up work nobody holds yet."), saved: (name) => t("PPMA may now take open work in {name}.", { name }) },
  { value: false, label: t("Only what I hand over"), hint: t("Like a delegate: PPMA works only on what you hand over to it."), saved: (name) => t("PPMA now works only on what you hand over in {name}.", { name }) },
];

const SOURCE_LABEL = { this_machine: t("On this computer"), network: t("On your network"), bridge: t("Bridge connector") };

// The home screen's way back to this panel: main.js opens the sheet named by the URL fragment.
const OPEN_APPS = { label: t("Open"), run: () => { window.location.hash = "apps"; } };
let pickNext = false; // the next Configure app opens on the app picker
const openPickerFrom = (key) => ({
  label: t("Link it"),
  run: () => {
    clearActivity(key);
    pickNext = true;
    window.location.hash = "apps";
  },
});

const SIGN_IN_POLL_MS = 1500;
const STARTING_WAIT_MS = 60000;
// A sign-in left unfinished in the browser stops spinning after this long (#965 review F2).
const SIGN_IN_WAIT_MS = 10 * 60 * 1000;
const following = new Set(); // connectors whose sign-in is followed (one follower each)

/**
 * Follow a Google sign-in until it ends, whether or not the panel that started it is open
 * (#739): the home screen spins "Signing in to Gmail…" until the account is connected and the
 * connector shows up to link, then offers to open Configure app; a failure stays until closed.
 */
export function followSignIn(app, status) {
  if (following.has(app) || !signingIn(status)) return;
  following.add(app);
  const key = `signin:${app}`;
  const name = CONNECTOR_NAMES[app] ?? app;
  let watch = { status, missingSince: null };
  let connectedAt = null;
  const startedAt = Date.now();
  const stop = (entry) => {
    following.delete(app);
    clearInterval(timer);
    if (entry) setActivity(key, entry);
    else clearActivity(key);
  };
  const waiting = () =>
    setActivity(key, { state: "working", text: t("Signing in to {name}…", { name }), detail: t("Finish in your browser. PPMA keeps waiting."), action: OPEN_APPS });
  waiting();
  let busy = false;
  const timer = setInterval(async () => {
    if (busy) return;
    // Closed from the strip, or cancelled in the panel: stop following.
    if (activity(key) === null) return stop(null);
    busy = true;
    try {
      if (connectedAt === null) {
        const started = Date.now();
        const read = await connectors.account(app).catch(() => null);
        if (activity(key) === null) return stop(null); // closed while the read ran (#965 F5)
        watch = afterRead(watch, read, started, Date.now());
        const state = watch.status?.state;
        if (state === "connected") {
          connectedAt = Date.now();
          setActivity(key, { state: "working", text: t("{name} signed in. Starting it…", { name }), detail: watch.status.account ? t("As {account}.", { account: watch.status.account }) : null });
        } else if (state === "failed") {
          stop({ state: "failed", text: t("Couldn't sign in to {name}", { name }), detail: watch.status.detail ?? t("Signing in failed; try again."), action: OPEN_APPS });
        } else if (state === "unreachable") {
          stop({ state: "failed", text: t("PPMA can't tell how the {name} sign-in is going", { name }), detail: t("It may still finish. Open Configure app to check again."), action: OPEN_APPS });
        } else if (state !== "waiting") {
          stop(null); // cancelled
        } else if (Date.now() - startedAt > SIGN_IN_WAIT_MS) {
          stop({ state: "failed", text: t("The {name} sign-in hasn't finished", { name }), detail: t("Finish it in your browser, or cancel it in Configure app."), action: OPEN_APPS });
        }
      } else {
        const listed = await apps.available().catch(() => null);
        if (activity(key) === null) return stop(null);
        if (listed?.some((c) => c.candidate_id.split(":").pop() === app)) {
          stop({ state: "done", text: t("{name} is ready to link.", { name }), action: openPickerFrom(key) });
        } else if (Date.now() - connectedAt > STARTING_WAIT_MS) {
          stop({ state: "failed", text: t("{name} signed in but hasn't started yet", { name }), detail: t("Open Configure app to see it."), action: OPEN_APPS });
        }
      }
    } finally {
      busy = false;
    }
  }, SIGN_IN_POLL_MS);
}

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
  const state = {
    links: [],
    view: "grid",
    candidates: null,
    offers: [],
    downloads: null,
    // Per added connector: its account status from the bridge, and the connect form's values.
    accounts: {},
    drafts: {},
    selected: null,
    message: null,
    busy: false,
    // Which control's work is on its way (#739): it spins; the others are only disabled.
    working: null,
    // The selected app's watched folders (#663): { label, folders } or null when it has none.
    folders: null,
    folderDraft: "",
    folderMessage: null,
    // Who may take open work (ADR-0039): the space's HoldingPolicy, and the last save's message.
    holding: null,
    holdingMessage: null,
    // The pin on its way, { app, take_open }, shown checked until the Core answers.
    holdingPending: null,
    // What PPMA holds back (#1149): every app's filters under the tiles, the selected app's in
    // its details. Each section keeps its own state; a draw only places it.
    filtersAll: null,
    filtersApp: null,
  };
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
      if (lastSeen) lastSeen.textContent = state.selected.last_seen_at ? ago(state.selected.last_seen_at) : t("never");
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

  // The view the last draw showed: coming back to the grid by any way (back, unlink, an app that
  // went away) reads the filters again, so a lift made in an app's details shows there (#1156 F2).
  let shownView = null;

  const draw = () => {
    if (disposed) return;
    if (state.view === "grid" && shownView !== "grid") state.filtersAll?.reload();
    shownView = state.view;
    const content =
      state.view === "pick" ? picker() : state.view === "detail" ? detail() : grid();
    fill(root, 
      sources.apps.mode === "preview" &&
        h("div", { class: "note" }, h("strong", {}, t("Preview. ")), ...tx("The bridge isn't connected ({reason}), so links stay in this window.", { reason: sources.apps.reason })),
      content,
    );
  };

  // ---------------------------------------------------------------- grid

  const grid = () =>
    h(
      "div",
      {},
      h("p", { class: "panel-intro" }, t("Link the apps PPMA should listen to and act through. Each one keeps working on its own; PPMA just joins the dots.")),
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
                state.folders = null;
                state.folderMessage = null;
                state.folderDraft = "";
                state.holdingMessage = null;
                state.filtersApp = null; // read the app's filters afresh
                draw();
                loadFolders(link.app_id);
                loadHolding(link.app_id);
              },
            },
            h("span", { class: "tile-mark", "aria-hidden": "true" }, initials(link.name)),
            h("span", { class: "tile-name" }, link.name),
            h("span", { class: "tile-status" }, h("span", { class: "light" }), STATUS[link.status]?.label ?? link.status),
          ),
        ),
        h(
          "button",
          { class: "tile add", type: "button", "aria-label": t("Link an app"), onclick: openPicker },
          icon("plus", 34),
        ),
      ),
      state.links.length === 0 && h("p", { class: "hint center" }, t("No apps linked yet. Click + to link one.")),
      allFilters(),
    );

  const linkName = (appId) => state.links.find((link) => link.app_id === appId)?.name ?? appId;

  const allFilters = () => {
    if (!state.filtersAll) {
      const section = h("section", { class: "slot", "data-apps": "filters" });
      state.filtersAll = { section, ...renderFilters(section, { appName: linkName }) };
    } else {
      state.filtersAll.redraw(); // the app names may have changed
    }
    return state.filtersAll.section;
  };

  const appFilters = (link) => {
    if (state.filtersApp?.app !== link.app_id) {
      const section = h("section", { class: "slot", "data-apps": "app-filters" });
      const shown = renderFilters(section, { app: link.app_id, appName: () => link.name });
      state.filtersApp = { app: link.app_id, section, ...shown };
    }
    return state.filtersApp.section;
  };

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
  const loadOffers = async () => {
    const offers = await connectors.list().catch(() => []);
    await loadAccounts(offers);
    return offers;
  };
  const loadDownloads = () => connectors.downloads().catch(() => null);

  const loadAccounts = async (offers) => {
    const linked = new Set(state.links.map((l) => l.app_id));
    const added = offers.filter((o) => o.installed && !linked.has(o.app));
    const started = Date.now();
    const read = await Promise.all(added.map((o) => connectors.account(o.app).catch(() => null)));
    const now = Date.now();
    const kept = new Set(added.map((o) => o.app));
    for (const app of Object.keys(state.accounts)) if (!kept.has(app)) delete state.accounts[app];
    for (const app of Object.keys(missingSince)) if (!kept.has(app)) delete missingSince[app];
    added.forEach((o, i) => applyRead(o.app, read[i], started, now));
    for (const o of added) followSignIn(o.app, state.accounts[o.app]);
    watchAccounts();
  };

  // A read that failed keeps the status it had, so a sign-in under way keeps its row and link,
  // until reads have failed for long enough to show it as unreachable (afterRead).
  const missingSince = {};
  const applyRead = (app, read, started, now) => {
    const next = afterRead({ status: state.accounts[app], missingSince: missingSince[app] ?? null }, read, started, now);
    if (next.status) state.accounts[app] = next.status;
    if (next.missingSince === null) delete missingSince[app];
    else missingSince[app] = next.missingSince;
  };

  // While a sign-in is under way, or a connected account's connector is still starting, read the
  // statuses and the candidates again until the connector shows up among the apps to link.
  let accountTimer = null;
  let accountRounds = 0;
  let accountBusy = false;
  const watchAccounts = () => {
    if (accountTimer !== null) return;
    accountRounds = 0;
    accountTimer = setInterval(async () => {
      const pending = stillWatched(Object.values(state.accounts), listedApps());
      accountRounds += 1;
      // A connected connector that never starts stops being watched after a minute.
      const signingIn = pending.some((a) => a.state === "waiting");
      if (disposed || state.view !== "pick" || pending.length === 0 || (!signingIn && accountRounds > 40)) {
        clearInterval(accountTimer);
        accountTimer = null;
        return;
      }
      // A round still reading (a slow bridge) is not overlapped by the next one.
      if (state.busy || accountBusy) return;
      accountBusy = true;
      try {
        await accountRound(pending);
      } finally {
        accountBusy = false;
      }
    }, 1500);
  };

  const accountRound = async (pending) => {
    const started = Date.now();
    const read = await Promise.all(pending.map((a) => connectors.account(a.app).catch(() => null)));
    const now = Date.now();
    pending.forEach((a, i) => applyRead(a.app, read[i], started, now));
    if (pending.some((a) => state.accounts[a.app]?.state === "connected")) {
      try {
        state.candidates = await apps.available();
      } catch {
        // The picker keeps the candidates it had.
      }
    }
    if (!disposed && state.view === "pick" && !state.busy) draw();
  };

  // The bridge's candidate id is the app id; the preview's carries a source prefix.
  const listedApps = () => new Set((state.candidates ?? []).map((c) => c.candidate_id.split(":").pop()));

  const picker = () => {
    const address = h("input", { class: "input", type: "url", placeholder: "http://127.0.0.1:8801", spellcheck: "false", "aria-label": t("App address") });
    const groups = {};
    for (const candidate of state.candidates ?? []) (groups[candidate.source] ??= []).push(candidate);
    return h(
      "div",
      {},
      backLink(),
      h("h3", { class: "sub-title" }, t("Compatible apps")),
      state.candidates === null && h("p", { class: "muted" }, t("Looking for apps…")),
      state.candidates?.length === 0 &&
        !state.candidatesFailed &&
        h(
          "p",
          { class: "muted" },
          (state.links ?? []).length > 0
            ? t("Every app PPMA found on this computer is already linked.")
            : t("No apps found yet. Open an app you want PPMA to know about; it shows up here while it runs."),
        ),
      // The code connector is an independent local process, not a GitHub OAuth entry in this
      // picker. Explain the supported Windows bootstrap when it has not advertised itself.
      typeof navigator !== "undefined" &&
        /Windows/i.test(navigator.userAgent ?? "") &&
        state.candidates !== null &&
        !state.candidatesFailed &&
        !state.links.some((linked) => linked.app_id === "code") &&
        !state.candidates.some((found) => found.candidate_id.split(":").pop() === "code") &&
        h(
          "p",
          { class: "hint", "data-apps": "github-setup-help" },
          t(
            "Git & GitHub needs its local connector before it can appear here. " +
              "In a PPMA checkout, run scripts/setup-github.ps1 in PowerShell with -Repository " +
              "pointing to your Git folder. The script checks your GitHub account, starts " +
              "the connector, and links it to PPMA. Then reopen Configure app.",
          ),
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
                "aria-busy": state.working === candidate.candidate_id ? "true" : null,
                onclick: () => link({ candidate_id: candidate.candidate_id }, candidate.candidate_id, candidate.name),
              },
              h("span", { class: "tile-mark small", "aria-hidden": "true" }, initials(candidate.name)),
              h(
                "span",
                { class: "pick-text" },
                h("span", { class: "pick-name" }, candidate.name),
                h("span", { class: "pick-desc" }, candidate.compatible ? plainDescription(candidate.description) : candidate.reason),
              ),
              state.working === candidate.candidate_id
                ? h("span", { class: "busy-line muted" }, spinner(), t("Linking…"))
                : candidate.compatible ? icon("plus", 18) : h("span", { class: "status-chip red" }, t("Not supported")),
            ),
          ),
        ),
      ),
      offerList(),
      // Linking by address is for app developers (#478): a daily user picks an app by name above.
      h(
        "details",
        { class: "pick-group by-address" },
        h("summary", {}, t("Can't find your app? Link it by address (for developers)")),
        h(
          "form",
          {
            onsubmit: (event) => {
              event.preventDefault();
              const value = address.value.trim();
              if (value) link({ address: value }, "address", value);
            },
          },
          h("p", { class: "hint" }, t("Only PPMA-compatible apps registered in Bridge mode can link here. Start the app with PPMA_LINK_MODE=bridge and enter the local address it prints.")),
          h("div", { class: "row tight" }, address, h("button", { class: "btn", type: "submit", disabled: state.busy }, busyLabel(state.working === "address", t("Link"), t("Linking…")))),
        ),
      ),
      state.message && h("p", { class: "message error" }, state.message),
    );
  };

  // Connectors this install ships, or its own release offers as a signed download (#543): Add
  // installs one in the bridge, Connect account signs it in. It appears among the apps above once
  // its account is connected; until then it can be removed again.
  const offerList = () => {
    const linked = new Set(state.links.map((l) => l.app_id));
    const listed = listedApps();
    const toAdd = state.offers.filter((o) => !o.installed);
    const waiting = state.offers.filter((o) => o.installed && !linked.has(o.app) && !listed.has(o.app));
    const note = DOWNLOAD_NOTE[state.downloads?.state] ?? null;
    if (toAdd.length === 0 && waiting.length === 0 && note === null) return null;
    return h(
      "div",
      { class: "pick-group" },
      h("p", { class: "section-title" }, t("Add a connector")),
      note === null ? null : h("p", { class: "hint", "data-downloads": state.downloads.state }, note),
      toAdd.map((offer) =>
        h(
          "button",
          {
            class: `pick${offer.compatible ? "" : " incompatible"}`,
            type: "button",
            disabled: state.busy || !offer.compatible,
            "aria-busy": state.working === `add:${offer.app}` ? "true" : null,
            onclick: () => changeOffer(`add:${offer.app}`, () => track(`add:${offer.app}`, {
              text: t("Adding {name}…", { name: offerName(offer) }),
              done: t("{name} added. Connect its account in Configure app.", { name: offerName(offer) }),
              failed: t("Couldn't add {name}", { name: offerName(offer) }),
              action: OPEN_APPS,
              visible: () => !disposed,
            }, () => connectors.add(offer.app))),
          },
          h("span", { class: "tile-mark small", "aria-hidden": "true" }, initials(offerName(offer))),
          h(
            "span",
            { class: "pick-text" },
            h("span", { class: "pick-name" }, offerName(offer)),
            h("span", { class: "pick-desc" }, offer.compatible ? offer.description : offer.reason),
            offer.source === "download"
              ? h("span", { class: "pick-desc" }, t("Downloaded from {release} and checked against its signature.", { release: state.downloads?.release ?? t("this version's release") }))
              : null,
          ),
          state.working === `add:${offer.app}`
            ? h("span", { class: "busy-line muted" }, spinner(), offer.source === "download" ? t("Downloading…") : t("Adding…"))
            : offer.compatible ? icon(offer.source === "download" ? "import" : "plus", 18) : h("span", { class: "status-chip red" }, t("Not supported")),
        ),
      ),
      waiting.map((offer) => addedRow(offer)),
    );
  };

  // An added connector whose account isn't connected yet: the Connect account step (#543). The
  // owner chooses the Google Desktop OAuth client file (kept by the bridge for the next connect),
  // names the account and declares it a test account; the bridge opens Google's sign-in.
  const addedRow = (offer) => {
    const account = state.accounts[offer.app] ?? { state: "none", has_client: false };
    const draft = (state.drafts[offer.app] ??= { open: false, account: "personal", file: null, client: null, test: false });
    const name = offerName(offer);
    const remove = h(
      "button",
      {
        class: "link-btn",
        type: "button",
        disabled: state.busy,
        title: signingIn(account) ? t("Cancels the sign-in, then removes the connector") : null,
        onclick: () => changeOffer(`remove:${offer.app}`, async () => {
          await removeConnector(connectors, offer.app, account);
          clearActivity(`signin:${offer.app}`); // the sign-in went with it: stop following (#965 F4)
        }),
      },
      busyLabel(state.working === `remove:${offer.app}`, t("Remove"), t("Removing…")),
    );
    const head = (desc, action) =>
      h(
        "div",
        { class: "pick added", "data-connector": offer.app },
        h("span", { class: "tile-mark small", "aria-hidden": "true" }, initials(name)),
        h("span", { class: "pick-text" }, h("span", { class: "pick-name" }, t("{name} added", { name })), h("span", { class: "pick-desc" }, desc)),
        action,
        remove,
      );

    if (account.state === "waiting") {
      return h(
        "div",
        { class: "connect-step", "data-account-state": "waiting" },
        head(
          [
            h("span", { class: "busy-line" }, spinner(), t("Signing in…")),
            t(" Finish in your browser with the Google address you added as a test user. You can close this panel: PPMA keeps waiting. "),
            account.url && h("a", { href: account.url, target: "_blank", rel: "noopener noreferrer" }, t("Open the sign-in page")),
          ],
          h("button", { class: "btn", type: "button", disabled: state.busy, onclick: () => cancelSignIn(offer.app) },
            busyLabel(state.working === `cancel:${offer.app}`, t("Cancel sign-in"), t("Cancelling…"))),
        ),
        h("p", { class: "test-user" }, TEST_USER_NOTE),
      );
    }
    if (account.state === "unreachable") {
      // Not a failed sign-in: its status couldn't be read, so the sign-in may still be running.
      return h(
        "div",
        { class: "connect-step", "data-account-state": "unreachable" },
        head(
          t("PPMA couldn't read how the sign-in as {account} is going.", { account: account.account }),
          h(
            "button",
            {
              class: "btn",
              type: "button",
              disabled: state.busy,
              onclick: async () => {
                state.busy = true;
                draw();
                const started = Date.now();
                const read = await connectors.account(offer.app).catch(() => null);
                applyRead(offer.app, read, started, Date.now());
                state.busy = false;
                draw();
                watchAccounts();
              },
            },
            t("Check again"),
          ),
        ),
      );
    }
    if (account.state === "connected") {
      return h(
        "div",
        { class: "connect-step", "data-account-state": "connected" },
        head([h("span", { class: "busy-line" }, spinner(), t("Signed in as {account}.", { account: account.account })), t(" Starting {name}; it shows up above to link in a moment.", { name })], null),
      );
    }
    const failed = account.state === "failed" && h("p", { class: "message error" }, account.detail ?? t("Signing in failed; try again."));
    if (!draft.open) {
      return h(
        "div",
        { class: "connect-step", "data-account-state": account.state },
        head(
          t("Connect its Google account, then it shows up above to link."),
          h(
            "button",
            {
              class: "btn",
              type: "button",
              disabled: state.busy,
              onclick: () => {
                draft.open = true;
                draw();
              },
            },
            t("Connect account"),
          ),
        ),
        failed,
      );
    }

    const needsFile = !account.has_client || draft.client !== null || draft.replace;
    const file = h("input", {
      class: "input file",
      type: "file",
      accept: "application/json,.json",
      "aria-label": t("Google OAuth client file"),
      onchange: async (event) => {
        const chosen = event.target.files?.[0];
        draft.file = chosen?.name ?? null;
        draft.client = null;
        draft.fileError = null;
        if (chosen) {
          try {
            draft.client = JSON.parse(await chosen.text());
          } catch {
            draft.fileError = t("That file isn't JSON. Choose the .json file Google offers to download.");
          }
        }
        draw();
      },
    });
    const ready = /^[a-z][a-z0-9_-]{0,47}$/.test(draft.account) && draft.test && (!needsFile || draft.client !== null);
    return h(
      "div",
      { class: "connect-step open", "data-account-state": account.state },
      head(t("Connect its Google account, then it shows up above to link."), null),
      h(
        "form",
        {
          class: "connect-form",
          onsubmit: (event) => {
            event.preventDefault();
            if (ready) connect(offer.app, draft, needsFile);
          },
        },
        h(
          "label",
          { class: "field" },
          h("span", { class: "field-label" }, t("Account name")),
          h("input", {
            class: "input",
            value: draft.account,
            spellcheck: "false",
            autocomplete: "off",
            "aria-label": t("Account name"),
            oninput: (event) => {
              draft.account = event.target.value;
              const button = event.target.form?.querySelector("button[type=submit]");
              if (button) button.disabled = state.busy || !(/^[a-z][a-z0-9_-]{0,47}$/.test(draft.account) && draft.test && (!needsFile || draft.client !== null));
            },
          }),
        ),
        h("p", { class: "hint" }, t("A short name for this account on this computer: lowercase letters, numbers, - or _.")),
        needsFile
          ? [
              h("label", { class: "field" }, h("span", { class: "field-label" }, t("Google OAuth client file")), file),
              h("p", { class: "hint" }, draft.file
                ? t("Chosen: {file}. In Google Cloud Console, in one project:", { file: draft.file })
                : t("In Google Cloud Console, in one project:")),
              h("ol", { class: "setup-steps" }, setupSteps(offer.app).map((step) => h("li", {}, step))),
              draft.fileError && h("p", { class: "message error" }, draft.fileError),
            ]
          : h(
              "p",
              { class: "hint" },
              ...tx("Uses the OAuth client file you chose before. {link}", {
                link: h(
                  "button",
                  {
                    class: "link-btn",
                    type: "button",
                    onclick: () => {
                      draft.replace = true;
                      draw();
                    },
                  },
                  t("Use a different file"),
                ),
              }),
            ),
        h("p", { class: "test-user" }, TEST_USER_NOTE),
        h(
          "label",
          { class: "check" },
          h("input", {
            type: "checkbox",
            checked: draft.test,
            onchange: (event) => {
              draft.test = event.target.checked;
              draw();
            },
          }),
          h(
            "span",
            {},
            h("span", { class: "menu-label" }, t("This is a test account")),
            h("span", { class: "muted" }, t("The Google address you sign in with is listed under Test users of your OAuth client.")),
          ),
        ),
        failed,
        h(
          "div",
          { class: "row" },
          h("button", { class: "btn btn-primary", type: "submit", disabled: state.busy || !ready },
            busyLabel(state.working === `connect:${offer.app}`, t("Connect"), t("Connecting…"))),
          h(
            "button",
            {
              class: "link-btn",
              type: "button",
              onclick: () => {
                draft.open = false;
                draw();
              },
            },
            t("Cancel"),
          ),
        ),
      ),
    );
  };

  // Connect spins until the sign-in comes through (#739). The sign-in is followed outside this
  // panel (followSignIn), so closing the panel or clicking elsewhere never stops it.
  const connect = async (app, draft, withFile) => {
    state.busy = true;
    state.working = `connect:${app}`;
    state.message = null;
    draw();
    const name = CONNECTOR_NAMES[app] ?? app;
    try {
      // Its own key: the sign-in's follower owns `signin:{app}` (#965 review F3).
      state.accounts[app] = await track(`connect:${app}`, {
        text: t("Connecting {name}…", { name }),
        detail: t("Opening Google's sign-in."),
        done: t("{name} connected.", { name }),
        failed: t("Couldn't connect {name}", { name }),
        action: OPEN_APPS,
        visible: () => !disposed,
      }, () => connectors.connect(app, {
        account: draft.account,
        test_account: true,
        client: withFile ? draft.client : null,
      }));
      followSignIn(app, state.accounts[app]);
      // A new sign-in starts with no failed reads behind it.
      delete missingSince[app];
      draft.open = false;
      draft.client = null;
      draft.file = null;
      draft.replace = false;
    } catch (error) {
      state.message = describe(error);
    }
    state.busy = false;
    state.working = null;
    draw();
    watchAccounts();
  };

  const cancelSignIn = async (app) => {
    state.busy = true;
    state.working = `cancel:${app}`;
    state.message = null;
    draw();
    try {
      state.accounts[app] = await connectors.cancel(app);
      delete missingSince[app];
      clearActivity(`signin:${app}`);
    } catch (error) {
      state.message = describe(error);
    }
    state.busy = false;
    state.working = null;
    draw();
  };

  const changeOffer = async (key, change) => {
    state.busy = true;
    state.working = key;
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
    state.working = null;
    draw();
  };

  const link = async (request, key, name) => {
    mutationRevision += 1;
    state.busy = true;
    state.working = key;
    state.message = null;
    draw();
    try {
      const linked = await track(`link:${key}`, {
        text: t("Linking {name}…", { name }),
        done: (result) => t("{name} linked.", { name: result?.name ?? name }),
        failed: t("Couldn't link {name}", { name }),
        action: OPEN_APPS,
        visible: () => !disposed,
      }, () => apps.link(request));
      state.links = await apps.list();
      state.view = "grid";
      if (linked?.status === "not_supported") state.message = t("{name} isn't supported: {detail}.", { name: linked.name, detail: linked.status_detail ?? t("incompatible contract") });
    } catch (error) {
      state.message = describe(error);
    } finally {
      state.busy = false;
      state.working = null;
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
        fact(t("Type"), link.kind === "connector" ? t("Bridge connector") : t("PPMA app")),
        fact(t("Shares"), link.shares?.length ? link.shares.join(", ") : "—"),
        fact(t("Contract"), link.contract_version ?? t("unknown")),
        fact(t("Last heard from"), link.last_seen_at ? ago(link.last_seen_at) : t("never"), { dataset: { appLastSeen: "" } }),
        fact(t("Linked"), link.linked_at ? ago(link.linked_at) : "—"),
      ),
      holdingSection(link),
      appFilters(link),
      folderSection(link),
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
              state.working = "unlink";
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
                state.working = null;
                draw();
              }
            },
          },
          busyLabel(state.working === "unlink", t("Unlink"), t("Unlinking…")),
        ),
      ),
    );
  };

  // ---------------------------------------------------------------- who holds the work (#735)

  const loadHolding = async (appId) => {
    let policy = null;
    let message = null;
    try {
      policy = await holding.get();
    } catch (error) {
      message = { tone: "error", text: describe(error) };
    }
    if (!stillSelected(appId)) return;
    state.holding = policy;
    if (message) state.holdingMessage = message;
    draw();
  };

  // An app the Core has no manifest for yet takes the space's default and says nothing of acts_as.
  const holdingOf = (appId) =>
    state.holding?.apps?.find((row) => row.app === appId) ?? {
      app: appId,
      take_open: state.holding?.default_take_open ?? true,
      pinned: false,
      set_at: null,
      acts_as: null,
    };

  // While a pin is on its way, the radios show the owner's pick, not the value it replaces. Once
  // the Core accepts it, the row becomes that pick, pinned: only `set_at` is taken from the answer
  // (when it has one), so an answer of another shape never reads as a failed save. A refused pin
  // leaves the row as it was.
  const setTakeOpen = async (link, takeOpen) => {
    state.busy = true;
    state.holdingPending = { app: link.app_id, take_open: takeOpen };
    state.holdingMessage = null;
    draw();
    let message;
    try {
      const answer = await holding.setTakeOpen(link.app_id, takeOpen);
      const setAt = typeof answer?.set_at === "string" ? answer.set_at : new Date().toISOString();
      const row = { ...holdingOf(link.app_id), take_open: takeOpen, pinned: true, set_at: setAt };
      const policy = state.holding ?? { space: "me", default_take_open: true, apps: [] };
      const others = (policy.apps ?? []).filter((item) => item.app !== link.app_id);
      state.holding = { ...policy, apps: [...others, row] };
      const chosen = TAKE_OPEN.find((option) => option.value === takeOpen);
      message = { tone: "ok", text: chosen.saved(link.name) };
    } catch (error) {
      message = { tone: "error", text: describe(error) };
    }
    state.busy = false;
    state.holdingPending = null;
    if (stillSelected(link.app_id)) state.holdingMessage = message;
    draw();
  };

  const holdingSection = (link) => {
    if (!state.holding && !state.holdingMessage) return null;
    const row = holdingOf(link.app_id);
    const pending = state.holdingPending?.app === link.app_id ? state.holdingPending.take_open : null;
    const shown = pending ?? row.take_open;
    const acts = ACTS_AS[row.acts_as];
    const live = sources.holding.mode === "live";
    return h(
      "section",
      { class: "holding", "data-holding": link.app_id },
      h("h4", { class: "sub-title" }, t("Work in this app")),
      acts && h("p", { class: "detail-line", "data-acts-as": row.acts_as }, ...tx("{label}. {hint}", { label: h("strong", {}, acts.label), hint: acts.hint })),
      state.holding &&
        TAKE_OPEN.map((option) =>
          h(
            "label",
            { class: "choice", "data-take-open": String(option.value) },
            h("input", {
              type: "radio",
              name: `take-open-${link.app_id}`,
              value: String(option.value),
              checked: shown === option.value,
              disabled: state.busy || !live,
              onchange: () => setTakeOpen(link, option.value),
            }),
            h("span", {}, h("span", { class: "choice-label" }, option.label), h("span", { class: "hint" }, option.hint)),
          ),
        ),
      state.holding &&
        h(
          "p",
          { class: "hint", "data-take-open-source": row.pinned ? "pinned" : "default" },
          row.pinned
            ? row.set_at
              ? t("Your choice, set {when}. PPMA never changes it on its own.", { when: ago(row.set_at) })
              : t("Your choice. PPMA never changes it on its own.")
            : t("PPMA's default. Pick one to make it your choice."),
        ),
      state.holding &&
        !live &&
        h("p", { class: "note" }, h("strong", {}, t("Preview. ")), ...tx("PPMA isn't connected ({reason}), so this can't be changed.", { reason: sources.holding.reason })),
      state.holdingMessage && h("p", { class: `message ${state.holdingMessage.tone}`, "data-holding-message": "" }, state.holdingMessage.text),
    );
  };

  // ---------------------------------------------------------------- folders (#663)

  // A load or an edit that answers after the owner opened another app is dropped.
  const stillSelected = (appId) => !disposed && state.view === "detail" && state.selected?.app_id === appId;

  const loadFolders = async (appId) => {
    let folders = null;
    try {
      folders = await apps.folders(appId);
    } catch {
      // No folders to show: the app has none PPMA can change (404), or it can't be reached now
      // (stopped, crashed, slow), which an app that never had folders cannot be told apart
      // from. Either way the section stays away; only a failed edit says why.
    }
    if (!stillSelected(appId)) return;
    state.folders = folders;
    state.folderMessage = null;
    draw();
  };

  const editFolders = async (appId, change) => {
    state.busy = true;
    state.folderMessage = null;
    draw();
    let folders = null;
    let message = null;
    try {
      folders = await change();
    } catch (error) {
      message = describe(error);
    }
    state.busy = false;
    if (stillSelected(appId)) {
      if (folders) state.folders = folders;
      if (!message) state.folderDraft = "";
      state.folderMessage = message;
    }
    draw();
  };

  const folderSection = (link) => {
    if (!state.folders && !state.folderMessage) return null;
    const shell = window.ppmaShell;
    const add = async () => {
      const path = await chooseFolder(shell, state.folderDraft);
      if (path) await editFolders(link.app_id, () => apps.addFolder(link.app_id, path));
    };
    const folders = state.folders?.folders ?? [];
    return h(
      "section",
      { class: "folders" },
      h("h4", { class: "sub-title" }, state.folders?.label ?? t("Folders")),
      folders.length > 0 &&
        h(
          "ul",
          { class: "folder-list" },
          folders.map((path) =>
            h(
              "li",
              { class: "row" },
              h("code", {}, path),
              h(
                "button",
                {
                  class: "link-btn",
                  type: "button",
                  disabled: state.busy || folders.length < 2,
                  title: folders.length < 2 ? t("Keep at least one; unlink the app to stop watching.") : null,
                  onclick: () => editFolders(link.app_id, () => apps.removeFolder(link.app_id, path)),
                },
                t("Remove"),
              ),
            ),
          ),
        ),
      state.folderMessage && h("p", { class: "message error" }, state.folderMessage),
      state.folders &&
        h(
          "div",
          { class: "row" },
          shell?.pickFolder
            ? null
            : h("input", {
                class: "input",
                type: "text",
                spellcheck: "false",
                placeholder: "/full/path/to/a/git/repository",
                "aria-label": t("Folder to add"),
                value: state.folderDraft,
                oninput: (event) => {
                  state.folderDraft = event.target.value;
                },
              }),
          h(
            "button",
            { class: "btn", type: "button", disabled: state.busy, onclick: add },
            shell?.pickFolder ? t("Add a folder…") : t("Add"),
          ),
        ),
      state.folders && h("p", { class: "hint" }, t("A new one is watched from now on; its past is not imported.")),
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
      t("All apps"),
    );

  draw();
  load();
  if (pickNext) {
    pickNext = false;
    openPicker();
  }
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
      // A filter PPMA installs or lifts meanwhile shows without reopening the sheet.
      (state.view === "detail" ? state.filtersApp : state.filtersAll)?.reload();
    } catch (error) {
      if (!disposed && !state.busy && mutationRevision === startRevision) {
        state.message = describe(error);
        draw();
      }
    } finally {
      pollBusy = false;
    }
  }, 3000);
  return () => {
    disposed = true;
    clearInterval(timer);
    if (accountTimer !== null) clearInterval(accountTimer);
  };
}

/** How long the status of a sign-in under way may go unread before it shows as unreachable. */
export const LOST_AFTER_MS = 12000;

/**
 * One read of a watched account's status (#543). `watch` is { status, missingSince }; `read` is
 * the bridge's AccountStatus, or null when the read failed; `started` and `now` are when the read
 * began and ended (ms). A read that answers replaces the status. Only a sign-in under way is
 * bounded: its failed reads keep the status until they have failed for LOST_AFTER_MS of wall time
 * from the start of the first one (a hung bridge's slow reads count by time, not by number), then
 * it is "unreachable". Any other status (connected and starting, failed, none) is kept as it is.
 */
export function afterRead(watch, read, started, now, lostAfter = LOST_AFTER_MS) {
  if (read) return { status: read, missingSince: null };
  if (watch.status?.state !== "waiting") return watch;
  const since = watch.missingSince ?? started;
  if (now - since < lostAfter) return { status: watch.status, missingSince: since };
  return { status: { ...watch.status, state: "unreachable", url: null }, missingSince: since };
}

/**
 * The accounts the picker keeps reading: a sign-in under way, and a connected account whose
 * connector isn't among the apps to link yet. With none left the watch stops; an unreachable
 * sign-in is not read again until the owner asks to check again.
 */
export function stillWatched(accounts, listed) {
  return accounts.filter((a) => a.state === "waiting" || (a.state === "connected" && !listed.has(a.app)));
}

/** Whether a sign-in may still be running: under way, or under way when its status was lost. */
export function signingIn(status) {
  return status?.state === "waiting" || status?.state === "unreachable";
}

/**
 * Remove an added connector (#658). A sign-in Google refused never calls back, so one that may
 * still run is cancelled first rather than waited out. A failed cancel still tries the removal:
 * the bridge refuses it (423) while a sign-in runs, and says so.
 */
export async function removeConnector(connectors, app, status) {
  if (signingIn(status)) {
    try {
      await connectors.cancel(app);
    } catch {
      // The removal below names why, if the sign-in still runs.
    }
  }
  return connectors.remove(app);
}

/** The Cloud Console steps for a connector's Desktop OAuth client, in order (#658). */
export function setupSteps(app) {
  const api = CONNECTOR_APIS[app] ?? t("the connector's Google API");
  return [
    t("APIs & Services → Library: enable the {api}.", { api }),
    t("Google Auth Platform → Audience: keep the publishing status Testing, and under Test users add the Google address you will sign in with."),
    t("Google Auth Platform → Clients (or APIs & Services → Credentials): create an OAuth client ID of type Desktop app, then download its JSON. PPMA keeps it for the next account."),
  ];
}

/**
 * The folder to add (#663): the desktop shell's folder picker when there is one (null when
 * cancelled), else the path typed into the field.
 */
export async function chooseFolder(shell, typed) {
  if (shell?.pickFolder) {
    const picked = await shell.pickFolder();
    return typeof picked === "string" && picked ? picked : null;
  }
  const path = String(typed ?? "").trim();
  return path || null;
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
  return t("Tells PPMA when: {words}.", { words: words.join(t(", ")) });
}
