// Settings → Import (#345, #354). Bring in what already exists: PDFs, JSON exports, photos, notes.
// PPMA keeps the files and reads them as one import session on the one ingestion path; this page
// only hands it the files and shows how each import went (it polls while one is being read).

import { imports, PpmaError, sources } from "./client.js";
import { ago, fill, h, icon } from "./dom.js";
import { busyLabel } from "./pending.js";

const STATUS = {
  queued: { label: "Queued", tone: "orange" },
  importing: { label: "Importing", tone: "orange" },
  done: { label: "Done", tone: "green" },
  failed: { label: "Failed", tone: "red" },
  not_imported: { label: "Not imported", tone: "gray" },
};

export function renderImport(root) {
  const state = { formats: [], jobs: [], busy: false, message: null, sensitivity: "" };
  const picker = h("input", { type: "file", multiple: true, hidden: true, onchange: (event) => send(event.target.files) });
  let polling = null;

  const watch = () => {
    const busy = state.jobs.some((job) => job.status === "queued" || job.status === "importing");
    if (busy && polling === null) {
      polling = setInterval(async () => {
        if (!root.isConnected) {
          clearInterval(polling);
          polling = null;
          return;
        }
        try {
          state.jobs = await imports.list();
        } catch {
          return;
        }
        draw();
        watch();
      }, 2000);
    } else if (!busy && polling !== null) {
      clearInterval(polling);
      polling = null;
    }
  };

  const load = async () => {
    try {
      [state.formats, state.jobs] = await Promise.all([imports.formats(), imports.list()]);
    } catch (error) {
      state.message = describe(error);
    }
    draw();
    watch();
  };

  const accept = () => state.formats.flatMap((f) => f.extensions).join(",");

  const draw = () => {
    picker.setAttribute("accept", accept());
    fill(
      root,
      h("p", { class: "panel-intro" }, "Bring in what you already have, so PPMA starts with your history. Imported facts go through the same door as everything your apps report."),
      sources.imports.mode === "preview" &&
        h("div", { class: "note" }, h("strong", {}, "Preview. "), "The importer isn't connected (", sources.imports.reason, "), so files stay in this window."),
      h("div", { class: "pick-group" },
        h("label", { for: "import-sensitivity", class: "section-title" }, "What do these files contain?"),
        h("select", { id: "import-sensitivity", disabled: state.busy, "aria-describedby": "import-sensitivity-help",
          onchange: (event) => { state.sensitivity = event.target.value; } },
          ...[["", "Not specified — treat as sensitive"], ["health", "Health"], ["financial", "Financial"],
              ["personal", "Personal"], ["general", "General / non-sensitive"]].map(([value, text]) =>
            h("option", { value, selected: value === state.sensitivity }, text))),
        h("p", { id: "import-sensitivity-help", class: "muted" }, "Applies to all files in this upload. For mixed or unknown categories, leave this unspecified or import each category separately. Only choose General if every file is non-sensitive.")),
      dropZone(),
      picker,
      state.message && h("p", { class: "message error" }, state.message),
      state.sent && h("p", { class: "message ok", role: "status" }, state.sent),
      state.formats.length > 0 &&
        h(
          "div",
          { class: "pick-group" },
          h("p", { class: "section-title" }, "PPMA can read"),
          h(
            "ul",
            { class: "formats" },
            state.formats.map((f) =>
              h("li", {}, h("span", { class: "format-name" }, f.label), h("span", { class: "format-ext" }, f.extensions.join(" ")), h("span", { class: "format-desc" }, f.description)),
            ),
          ),
        ),
      h(
        "div",
        { class: "pick-group" },
        h("p", { class: "section-title" }, "Your imports"),
        state.jobs.length === 0
          ? h("p", { class: "muted" }, "Nothing imported yet.")
          : h("ul", { class: "jobs" }, state.jobs.map(jobRow)),
      ),
    );
  };

  const dropZone = () =>
    h(
      "button",
      {
        class: "drop",
        type: "button",
        disabled: state.busy,
        onclick: () => picker.click(),
        // Toggle a class rather than redraw: rebuilding the target mid-drag makes it flicker.
        ondragover: (event) => {
          event.preventDefault();
          event.currentTarget.classList.add("dragging");
        },
        ondragleave: (event) => event.currentTarget.classList.remove("dragging"),
        ondrop: (event) => {
          event.preventDefault();
          event.currentTarget.classList.remove("dragging");
          send(event.dataTransfer?.files);
        },
      },
      icon("import", 30),
      h("span", { class: "drop-title busy-line" }, busyLabel(state.busy === "upload", "Drop files here, or choose some", "Sending…")),
      h("span", { class: "drop-sub" }, state.formats.length ? accept().replaceAll(",", "  ") : "Calendar, notes, spreadsheets, PPMA backups"),
    );

  const jobRow = (job) => {
    const status = STATUS[job.status] ?? { label: job.status, tone: "orange" };
    return h(
      "li",
      { class: `job tone-${status.tone}` },
      h("span", { class: "job-icon" }, icon("file", 18)),
      h(
        "span",
        { class: "job-text" },
        h("span", { class: "job-name" }, job.file_name),
        h(
          "span",
          { class: "job-meta" },
          job.events != null ? `${job.events} facts · ` : "",
          ago(job.finished_at ?? job.created_at),
          job.sensitivity ? ` · ${job.sensitivity}` : " · sensitivity not specified",
        ),
        job.detail && h("span", { class: "job-detail", title: (job.reasons ?? []).join("\n") }, job.detail),
        // #530: parts that couldn't be read (an engine refused them) can be read again.
        job.can_read_again &&
          h(
            "button",
            { class: "link-btn", type: "button", disabled: Boolean(state.busy), onclick: () => readAgain(job) },
            busyLabel(state.busy === job.import_id, "Read again", "Reading again…"),
          ),
      ),
      h("span", { class: "tile-status" }, h("span", { class: "light" }), status.label),
    );
  };

  const readAgain = async (job) => {
    state.busy = job.import_id;
    state.message = null;
    draw();
    try {
      await imports.again(job.import_id);
      state.jobs = await imports.list();
    } catch (error) {
      state.message = describe(error);
    }
    state.busy = false;
    draw();
    watch();
  };

  const send = async (files) => {
    const list = [...(files ?? [])];
    if (list.length === 0) return;
    const sensitivity = state.sensitivity || null;
    state.sensitivity = "";
    state.busy = "upload";
    state.message = null;
    state.sent = null;
    draw();
    try {
      await imports.upload(list, null, sensitivity);
      state.sent = `Sent ${list.length === 1 ? list[0].name : `${list.length} files`}. PPMA is reading ${list.length === 1 ? "it" : "them"}; progress shows below.`;
    } catch (error) {
      state.message = describe(error);
    }
    picker.value = "";
    try {
      state.jobs = await imports.list();
    } catch (error) {
      state.message = describe(error);
    }
    state.busy = false;
    draw();
    watch();
  };

  draw();
  load();
}

function describe(error) {
  return error instanceof PpmaError ? error.message : String(error?.message ?? error);
}
