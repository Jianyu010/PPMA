// In-memory stand-ins used while a backend area is missing (see client.js). They mimic the live
// semantics closely enough to design against, but never claim success they can't know: a preview
// "test connection" stays untested, and a preview link is local to this window.
//
// Open the GUI with `?sample=1` to start with sample feed cards and app tiles (design review).

const sample = new URLSearchParams(window.location.search).has("sample");
const clone = (value) => structuredClone(value);
const now = () => new Date().toISOString();
const minutesAgo = (m) => new Date(Date.now() - m * 60_000).toISOString();

// ------------------------------------------------------------------ engines

const engineState = {
  main: sample
    ? { slot: "main", kind: "claude-code", base_url: null, model: null, has_api_key: false }
    : { slot: "main", kind: null, base_url: null, model: null, has_api_key: false },
  system1: { slot: "system1", kind: null, base_url: null, model: null, has_api_key: false },
};

function engineView(slot) {
  const state = engineState[slot];
  return {
    ...state,
    status: state.kind === null ? "not_configured" : "untested",
    detail: state.kind === null ? null : "Preview: saved in this window only. HyperAgent isn't connected, so nothing was tested.",
    trust: "cloud",
    cleared: [],
    trust_source: "default",
  };
}

export const engines = {
  list: async () => [engineView("main"), engineView("system1")],
  update: async (slot, change) => {
    const state = engineState[slot];
    state.kind = change.kind;
    state.base_url = change.kind === "openai" ? change.base_url ?? null : null;
    state.model = change.model ?? null;
    if (change.kind === null || change.clear_api_key) state.has_api_key = false;
    else if (change.api_key) state.has_api_key = true;
    return engineView(slot);
  },
  test: async (slot) => engineView(slot),
  purposes: async () => ["intake", "extract", "judging", "deciding", "chat", "vision"].map(
    (purpose) => ({ purpose, slot: null, effort: null, thinking: null, asks: 0, calls: 0,
      mean_latency_ms: null, cost_usd: null }),
  ),
  // The dispatch roster (#855): a stand-in list for the sample view, never sent anywhere.
  dispatch: async () =>
    sample
      ? [{ id: "claude-code", kind: "claude-code", available: true, checked_in: false, detail: null, workspace: true }]
      : [],
};

// ------------------------------------------------------------------ about (#1314)

export const about = async () =>
  sample
    ? {
        version: "0.2.0",
        commit: "4f2c9e1a7b3d5e6f8091a2b3c4d5e6f708192a3b",
        install: { channel: "stable", ref: "ppma-v0.2.0", version: "0.2.0", commit: "4f2c9e1a7b3d5e6f8091a2b3c4d5e6f708192a3b" },
        contracts: "0.4.0",
        os: { name: "macOS", version: "15.1" },
        arch: "arm64",
        python: "3.12.13",
      }
    : null;

// ------------------------------------------------------------------ apps

const CANDIDATES = [
  {
    candidate_id: "bridge:gcal",
    name: "Google Calendar",
    kind: "connector",
    source: "bridge",
    description: "Events and free time, through the bridge's connector.",
    contract_version: "0.3",
    compatible: true,
    reason: null,
  },
  {
    candidate_id: "bridge:gmail",
    name: "Gmail",
    kind: "connector",
    source: "bridge",
    description: "Mail that needs you, through the bridge's connector.",
    contract_version: "0.3",
    compatible: true,
    reason: null,
  },
  {
    candidate_id: "local:diet",
    name: "Diet",
    kind: "native",
    source: "this_machine",
    description: "Meals and calorie targets (health suite).",
    contract_version: "0.3",
    compatible: true,
    reason: null,
  },
  {
    candidate_id: "local:workout",
    name: "Workout",
    kind: "native",
    source: "this_machine",
    description: "Training plan and sessions (health suite).",
    contract_version: "0.3",
    compatible: true,
    reason: null,
  },
  {
    candidate_id: "local:legacy-notes",
    name: "Notes (old build)",
    kind: "native",
    source: "this_machine",
    description: "Found on this machine.",
    contract_version: "0.1",
    compatible: false,
    reason: "Speaks contract 0.1; PPMA accepts 0.3 or later.",
  },
];

const SHARES = {
  "bridge:gcal": ["events", "free time"],
  "bridge:gmail": ["mail that needs you"],
  "local:diet": ["meals", "targets"],
  "local:workout": ["sessions", "plan"],
};

const links = [];

/** The app id a candidate links as: everything after its `kind:` prefix, not the prefix itself.
 *  Address links are `address:https://…`, so splitting on every colon would keep only "https". */
const appIdOf = (candidateId) => candidateId.slice(candidateId.indexOf(":") + 1);

function linkFrom(candidate, status = "connected", detail = null) {
  return {
    app_id: appIdOf(candidate.candidate_id),
    name: candidate.name,
    kind: candidate.kind,
    shares: SHARES[candidate.candidate_id] ?? [],
    status: candidate.compatible ? status : "not_supported",
    status_detail: candidate.compatible ? detail : candidate.reason,
    contract_version: candidate.contract_version,
    linked_at: now(),
    last_seen_at: candidate.compatible && status === "connected" ? now() : null,
  };
}

if (sample) {
  links.push(linkFrom(CANDIDATES[0]));
  links.push(linkFrom(CANDIDATES[1]));
  links.push(linkFrom(CANDIDATES[2], "disconnected", "Not heard from in 3 days."));
  links.push(linkFrom(CANDIDATES[3]));
  links.push(linkFrom(CANDIDATES[4]));
}

export const apps = {
  list: async () => clone(links),
  available: async () =>
    clone(
      CANDIDATES.filter(
        (c) => !links.some((l) => l.app_id === appIdOf(c.candidate_id)) && connectorAdded(c),
      ),
    ),
  link: async (request) => {
    let candidate = CANDIDATES.find((c) => c.candidate_id === request.candidate_id);
    if (!candidate) {
      const address = String(request.address ?? "").trim();
      candidate = {
        candidate_id: `address:${address}`,
        name: address.replace(/^https?:\/\//, ""),
        kind: "native",
        source: "network",
        description: "",
        contract_version: null,
        compatible: true,
        reason: null,
      };
      const link = linkFrom(candidate, "disconnected", "Preview: nothing is listening at this address yet.");
      links.push(link);
      return clone(link);
    }
    const link = linkFrom(candidate);
    links.push(link);
    return clone(link);
  },
  unlink: async (appId) => {
    const index = links.findIndex((l) => l.app_id === appId);
    if (index >= 0) links.splice(index, 1);
    return null;
  },
};

// ------------------------------------------------------------------ connectors (#543)

// A bridge candidate appears once its connector is added (the sample has both added and linked).
const OFFERS = [
  { app: "gcal", distribution: "ppma-gcal", version: "0.1.0", description: "Independent Google Calendar connector for PPMA.", installed: sample, installed_version: sample ? "0.1.0" : null, compatible: true, reason: null },
  { app: "gmail", distribution: "ppma-gmail", version: "0.1.0", description: "Independent read-only Gmail connector for PPMA.", installed: sample, installed_version: sample ? "0.1.0" : null, compatible: true, reason: null },
];
const CONNECTOR_OF = { "bridge:gcal": "gcal", "bridge:gmail": "gmail" };

// The account each added connector is signed in to; a candidate appears once it is connected.
const ACCOUNTS = Object.fromEntries(
  OFFERS.map((o) => [o.app, sample ? { state: "connected", account: "personal" } : { state: "none", account: null }]),
);
let previewClient = sample;

function connectorAdded(candidate) {
  const app = CONNECTOR_OF[candidate.candidate_id];
  return app === undefined || OFFERS.some((o) => o.app === app && o.installed && ACCOUNTS[app].state === "connected");
}

const accountStatus = (app) => ({
  app,
  ...ACCOUNTS[app],
  has_client: previewClient,
  url: ACCOUNTS[app].state === "waiting" ? "https://accounts.google.com/o/oauth2/v2/auth?preview=1" : null,
  detail: ACCOUNTS[app].detail ?? null,
});

export const connectors = {
  list: async () => clone(OFFERS),
  downloads: async () => ({ state: "rolling", release: null }),
  add: async (app) => {
    const offer = OFFERS.find((o) => o.app === app);
    offer.installed = true;
    offer.installed_version = offer.version;
    return clone(offer);
  },
  remove: async (app) => {
    const offer = OFFERS.find((o) => o.app === app);
    offer.installed = false;
    offer.installed_version = null;
    return null;
  },
  account: async (app) => clone(accountStatus(app)),
  // The preview has no browser to send anyone to: the sign-in "finishes" a few seconds later.
  connect: async (app, request) => {
    if (!request.client && !previewClient) throw new Error("Choose the OAuth client file Google offers for a Desktop app (a .json file).");
    if (request.client) previewClient = true;
    const waiting = { state: "waiting", account: request.account };
    ACCOUNTS[app] = waiting;
    setTimeout(() => {
      // A cancelled sign-in stays cancelled.
      if (ACCOUNTS[app] === waiting) ACCOUNTS[app] = { state: "connected", account: request.account };
    }, 3000);
    return clone(accountStatus(app));
  },
  cancel: async (app) => {
    if (ACCOUNTS[app].state === "waiting") ACCOUNTS[app] = { state: "none", account: null };
    return clone(accountStatus(app));
  },
};

// ------------------------------------------------------------------ feed

const items = sample
  ? [
      {
        id: "s-brief",
        kind: "brief",
        title: "Your week at a glance",
        body: "Three runs planned, two done. Dinner logging dropped off since Tuesday.",
        status: "delivered",
        severity: "info",
        decision_id: "d-brief",
        created_at: minutesAgo(600),
        options: null,
        allow_free_text: false,
        link: null,
        answer: null,
      },
      {
        id: "s-notice",
        kind: "notification",
        title: "Moved Friday's long run to 7:00",
        body: "Your 9:00 meeting overlapped it. Calendar accepted the change on its own.",
        status: "delivered",
        severity: "info",
        decision_id: "d-notice",
        created_at: minutesAgo(95),
        options: null,
        allow_free_text: false,
        link: null,
        answer: null,
      },
      {
        id: "s-request",
        kind: "request",
        title: "Received",
        body: "Find a slot for a long run this weekend",
        status: "working",
        severity: "info",
        decision_id: null,
        created_at: minutesAgo(1),
        options: null,
        allow_free_text: false,
        link: null,
        answer: null,
      },
      {
        id: "s-warning",
        kind: "notification",
        title: "Resting heart rate is up 8 bpm",
        body: "Three mornings in a row. Consider an easy day before Saturday's race.",
        status: "delivered",
        severity: "warning",
        decision_id: "d-warning",
        created_at: minutesAgo(40),
        options: null,
        allow_free_text: false,
        link: null,
        answer: null,
      },
      {
        id: "s-question",
        kind: "question",
        title: "Skip tonight's interval session?",
        body: "You slept 5 h 10 m and your heart rate is up. I can swap it for a 30-minute easy run.",
        status: "pending",
        severity: "info",
        decision_id: "d-question",
        created_at: minutesAgo(12),
        options: ["Swap for an easy run", "Keep the intervals"],
        allow_free_text: true,
        link: null,
        answer: null,
      },
    ]
  : [];

let watcher = null;
const emit = () => watcher?.(clone(items));

export const feed = {
  list: async () => clone(items),
  watch: (listener) => {
    watcher = listener;
  },
  answer: async (id, answer) => {
    const item = items.find((i) => i.id === id);
    if (item) {
      item.status = "answered";
      item.answer = answer;
    }
    emit();
    return clone(item);
  },
  dismiss: async (id) => {
    const item = items.find((i) => i.id === id);
    if (item) item.status = "dismissed";
    emit();
    return clone(item);
  },
  confirm: async (id, action) => {
    const index = items.findIndex((i) => i.id === id);
    const [item] = index >= 0 ? items.splice(index, 1) : [];
    emit();
    const status = { allow: "executed", dont_allow: "rejected", dismiss: "dismissed" }[action];
    return item && { ...clone(item), status };
  },
  ask: async (text) => ({ id: null, text, preview: true }),
  activate: async (delivery) => {
    const item = items.find((i) => i.delivery_id === delivery);
    if (item) {
      item.status = "delivered";
      item.promotion = "promoted";
    }
    emit();
    return clone(item);
  },
  why: async (id) => ({
    decision_id: items.find((i) => i.id === id)?.decision_id ?? id,
    rationale:
      "Sample reasoning. In the live feed this is PPMA's own explanation for the decision behind this card.",
    basis: [
      { kind: "event", ref: "health.sleep_logged", note: "5 h 10 m last night" },
      { kind: "memory", ref: "goal: race on Saturday", note: "from the apps" },
    ],
  }),
};

// ------------------------------------------------------------------ imports
//
// Preview never reads or sends the file: it records the name and says nothing was imported.

const FORMATS = [
  { format_id: "ics", label: "Calendar", extensions: [".ics"], description: "Events from any calendar's export." },
  { format_id: "csv", label: "Spreadsheet", extensions: [".csv"], description: "Rows of dated facts: meals, runs, readings." },
  { format_id: "text", label: "Notes", extensions: [".md", ".txt"], description: "Markdown or plain-text notes." },
  { format_id: "ppma", label: "PPMA backup", extensions: [".ppma", ".json"], description: "A backup exported from another PPMA." },
];

const jobs = sample
  ? [
      {
        import_id: "s-import",
        file_name: "calendar-2026.ics",
        format_id: "ics",
        status: "done",
        detail: null,
        events: 312,
        created_at: minutesAgo(60 * 26),
        finished_at: minutesAgo(60 * 26 - 1),
      },
    ]
  : [];

export const imports = {
  formats: async () => clone(FORMATS),
  list: async () => clone(jobs).reverse(),
  upload: async (files, formatId) => {
    const job = {
      import_id: `preview-${jobs.length + 1}`,
      file_name: files.map((file) => file.name).join(", "),
      format_id: formatId ?? null,
      status: "not_imported",
      detail: "Preview: not imported. The bridge isn't connected, so the file stayed in this window.",
      events: null,
      created_at: now(),
      finished_at: null,
    };
    jobs.push(job);
    return clone(job);
  },
  again: async () => {
    throw new Error("Preview: nothing to read again; the bridge isn't connected.");
  },
};

/** ?sample=1: two refusals, as a live install with an uncleared cloud engine has them (#530). */
export const refusals = async () =>
  sample
    ? [
        { at: minutesAgo(40), task: "ingest.batch_extract", engine: "claude_code", level: "cloud", missing: ["financial", "health", "personal"] },
        { at: minutesAgo(6), task: "ingest.gate", engine: "claude_code", level: "cloud", missing: ["personal"] },
      ]
    : [];

// ------------------------------------------------------------------ flow policy (read-only)
//
// Privacy settings are never "saved" in preview (client.js refuses writes); these only show the
// page's shape with ?sample=1.

const FLOW = sample
  ? {
      space: "me",
      clearances: [{ label: "health", target: "workout", level: "full", set_at: minutesAgo(600) }],
      labels: [],
      pending: [
        { label: "health", target: "calendar", first_held_at: minutesAgo(90), last_held_at: minutesAgo(12), held: 2, example: "calendar.add_block" },
      ],
    }
  : { space: "me", clearances: [], labels: [], pending: [] };

// Shaped like today's health suite: Calendar and Mail declare no sensitivity (#480).
const EVENT_TYPES = sample
  ? [
      { app: "calendar", app_name: "Calendar", type: "calendar.event_added", description: "A block or meeting was added to the calendar.", declared: null },
      { app: "calendar", app_name: "Calendar", type: "calendar.event_removed", description: "A block or meeting was removed.", declared: null },
      { app: "diet", app_name: "Diet", type: "diet.meal_logged", description: "A meal was logged.", declared: "health" },
      { app: "mail", app_name: "Mail", type: "mail.received", description: "A mail arrived.", declared: null },
      { app: "workout", app_name: "Workout", type: "workout.session_recorded", description: "A workout was recorded.", declared: "health" },
      { app: "workout", app_name: "Workout", type: "workout.plan_set", description: "A training plan was set.", declared: "general" },
    ]
  : [];

export const flow = {
  get: async () => clone(FLOW),
  eventTypes: async () => clone(EVENT_TYPES),
};

// ------------------------------------------------------------------ who holds the work (read-only)
//
// Like privacy, a take_open choice is never "saved" in preview (client.js refuses the write).

const HOLDING = {
  space: "me",
  default_take_open: true,
  apps: sample
    ? [
        { app: "gcal", take_open: true, pinned: false, set_at: null, acts_as: "user" },
        { app: "gmail", take_open: false, pinned: true, set_at: minutesAgo(1440), acts_as: "user" },
        { app: "diet", take_open: true, pinned: false, set_at: null, acts_as: "own_account" },
      ]
    : [],
};

export const holding = {
  get: async () => clone(HOLDING),
};

const WRITE_SCOPE = {
  space: "me",
  apps: sample
    ? [
        {
          app: "eventkit",
          targets: [
            { id: "c1", title: "Xiaohuolong008", group: "Gmail", allowed: false, pinned: false, set_at: null },
            { id: "c2", title: "LZ_Meetings", group: "Gmail", allowed: false, pinned: false, set_at: null },
            { id: "c3", title: "Home", group: "iCloud", allowed: true, pinned: true, set_at: minutesAgo(600) },
          ],
        },
      ]
    : [],
};

export const writeScope = {
  get: async () => clone(WRITE_SCOPE),
};

// ------------------------------------------------------------------ what PPMA knows (read-only)

const ABOUT_ME = sample
  ? [
      { id: "s1", text: "Prefers to train in the morning, before 9:00.", confidence: 1, origin: "user", editable: false, updated_at: minutesAgo(4000) },
      { id: "s2", text: "Vegetarian.", confidence: 1, origin: "user", editable: false, updated_at: minutesAgo(9000) },
      { id: "s3", text: "Half-marathon on Saturday 24 October.", confidence: 0.97, origin: "app", editable: false, updated_at: minutesAgo(2000) },
      { id: "s4", text: "Daily target of 2,100 kcal.", confidence: 0.95, origin: "app", editable: false, updated_at: minutesAgo(3000) },
      { id: "s5", text: "Sleeps badly on nights after late meetings.", confidence: 0.72, origin: "inferred", editable: false, updated_at: minutesAgo(300) },
      { id: "s6", text: "Usually skips logging dinner on weekdays.", confidence: 0.64, origin: "inferred", editable: false, updated_at: minutesAgo(800) },
    ]
  : [];

const DISPATCHES = sample
  ? [
      { dispatch_id: "01J0000000000000000000000A", status: "running", title: "Find a 30-minute slot for an easy run before Saturday", created_at: minutesAgo(20), updated_at: minutesAgo(3), progress: 0.4, summary: null },
      { dispatch_id: "01J0000000000000000000000B", status: "completed", title: "Draft a taper week for the race", created_at: minutesAgo(1500), updated_at: minutesAgo(1400), progress: 1, summary: "Three easy runs and one short tempo; sent to Workout." },
    ]
  : [];

const PLANS = sample
  ? [
      { id: "p-morning", version: 2, status: "active", title: "Race on Saturday", about: ["Half-marathon on Saturday 24 October."], ends: null, next_step: { at: new Date(Date.now() + 20 * 3600_000).toISOString(), what: "Did the easy run land?" }, steps: 3, updated_at: minutesAgo(120) },
      { id: "p-taper", version: 1, status: "ended", title: "Daily target of 2,100 kcal", about: ["Daily target of 2,100 kcal."], ends: minutesAgo(60), next_step: null, steps: 7, updated_at: minutesAgo(90) },
    ]
  : [];

const HELD = sample
  ? [
      { decision_id: "01J0000000000000000000000C", title: "Book the pool for Saturday", about: ["Half-marathon on Saturday 24 October."], waiting_on: [{ id: "01J0000000000000000000000D", what: "Run on Saturday or Sunday?", answerable: true }], created_at: minutesAgo(12) },
    ]
  : [];

export const memory = {
  views: async () => ({ views: ABOUT_ME.length ? [{ view: "about_me", version: 1, title: "About me" }] : [] }),
  aboutMe: async () => clone({ view: "about_me", version: 1, statements: ABOUT_ME, updated_at: now() }),
  dispatches: async () => clone({ dispatches: DISPATCHES }),
  plans: async () => clone({ items: PLANS }),
  heldMissions: async () => clone({ items: HELD }),
};
