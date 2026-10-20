// Settings → Backup and export (#464, ADR-0035). Export: the space as a zip the owner keeps
// (`/_local/export`, plaintext). Backup: when PPMA last copied its data and where the copy is (the
// `backup` field of `/_local/status`). In the desktop app the backup can move to another disk: the
// shell (desktop/backup.js) shows a folder picker, writes desktop.json and restarts PPMA.

import { backup, PpmaError, sources } from "./client.js";
import { ago, fill, h, inZone } from "./dom.js";
import { busyLabel } from "./pending.js";

export function renderBackup(root) {
  const shell = window.ppmaShell;
  const state = {
    loaded: false,
    status: null, // BackupStatus, or null when this PPMA runs no backup
    disk: null, // the shell's { same_disk, movable, reason }, desktop only
    busy: null, // "export" | "move"
    message: null,
  };

  const load = async () => {
    try {
      state.status = await backup.status();
    } catch (error) {
      state.status = null;
      state.message = { area: "backup", tone: "error", text: describe(error) };
    }
    state.disk = null;
    if (shell?.backupDisk && state.status?.location) {
      state.disk = await shell.backupDisk(state.status.location).catch(() => null);
    }
    state.loaded = true;
    draw();
  };

  const draw = () => {
    if (!state.loaded) {
      fill(root, h("p", { class: "panel-intro" }, "Reading your backup…"));
      return;
    }
    fill(
      root,
      h("p", { class: "panel-intro" }, "Everything PPMA learns stays on this computer. Take a copy with you, and keep a backup that survives a lost disk."),
      sources.backup.mode === "preview" &&
        h("div", { class: "note" }, h("strong", {}, "Preview. "), "PPMA isn't connected (", sources.backup.reason, "), so there is no backup to show and nothing to export."),
      exportSection(),
      backupSection(),
    );
  };

  const messageFor = (area) =>
    state.message?.area === area ? h("p", { class: `message ${state.message.tone}` }, state.message.text) : null;

  // --------------------------------------------------------------- export

  const exportSection = () =>
    h(
      "section",
      { class: "slot", "data-backup": "export" },
      h("h3", { class: "slot-title" }, "Export"),
      h("p", { class: "slot-sub" }, "A zip of what PPMA holds about you: what it knows, how it decided, what it asked your apps to do, and the files you imported, as readable JSON."),
      h(
        "div",
        { class: "note", "data-unencrypted": "" },
        h("strong", {}, "Not encrypted. "),
        "Anyone who gets the zip can read all of it, including health, financial and personal details. Keep it somewhere private and delete it when you are done.",
      ),
      h(
        "div",
        { class: "row" },
        h(
          "button",
          { class: "btn btn-primary", type: "button", disabled: state.busy !== null || sources.backup.mode !== "live", onclick: runExport },
          busyLabel(state.busy === "export", "Export as zip", "Exporting…"),
        ),
      ),
      messageFor("export"),
    );

  const runExport = async () => {
    state.busy = "export";
    state.message = null;
    draw();
    try {
      const { blob, name } = await backup.export();
      save(blob, name);
      state.message = { area: "export", tone: "ok", text: `Saved ${name} (${size(blob.size)}). It is not encrypted.` };
    } catch (error) {
      state.message = { area: "export", tone: "error", text: describe(error) };
    }
    state.busy = null;
    draw();
  };

  // --------------------------------------------------------------- backup

  const backupSection = () => {
    const status = state.status;
    return h(
      "section",
      { class: "slot", "data-backup": "status" },
      h("h3", { class: "slot-title" }, "Automatic backup"),
      sources.backup.mode !== "live"
        ? h("p", { class: "slot-sub" }, "Shown when PPMA is connected.")
        : status === null
          ? h("p", { class: "slot-sub" }, "Automatic backup is off on this PPMA (it runs with --backup-dir none, or keeps nothing on disk).")
          : [
              h("p", { class: "slot-sub" }, `PPMA copies its data about every ${minutes(status.interval_s)} when something changed, and keeps one copy.`),
              lastRun(status),
              h("p", { class: "field-label" }, "Location"),
              h("p", { class: "hint mono", "data-backup-location": "" }, status.location ?? "unknown"),
              diskNote(),
            ],
      messageFor("backup"),
      messageFor("move"),
      h("p", { class: "hint" }, "To restore, quit PPMA and run ", h("span", { class: "mono" }, "ppma restore <backup folder>"), " (it fills an empty data directory)."),
    );
  };

  const lastRun = (status) => {
    const last = status.last;
    if (!last) return h("p", { class: "message", "data-backup-last": "none" }, "No backup yet. The first one runs within a few minutes of PPMA starting.");
    if (last.outcome === "ok") {
      return h("p", { class: "message ok", "data-backup-last": "ok" }, `Last backup: ${when(last.at)}. It worked.`);
    }
    return h(
      "p",
      { class: "message error", "data-backup-last": "failed" },
      `Last backup failed ${when(last.at)}: ${last.error ?? "no reason given"}. `,
      status.last_ok_at ? `The copy from ${when(status.last_ok_at)} stands.` : "There is no good copy yet.",
    );
  };

  const diskNote = () => {
    const disk = state.disk;
    // In the desktop app: the move button, or why there is none.
    const move = disk?.movable
      ? h(
          "div",
          { class: "row" },
          h("button", { class: "btn", type: "button", disabled: state.busy !== null, onclick: runMove }, busyLabel(state.busy === "move", "Move to another disk…", "Moving… PPMA restarts")),
        )
      : disk?.reason && h("p", { class: "hint", "data-unmovable": "" }, disk.reason);
    if (disk?.same_disk === true) {
      return [
        h("div", { class: "note", "data-same-disk": "" }, h("strong", {}, "Same disk. "), "This backup is on the disk that holds PPMA's data. If that disk fails or is lost, the backup goes with it. Move it to another disk, such as an external drive."),
        move,
      ];
    }
    if (disk?.same_disk === false) {
      return [h("p", { class: "hint", "data-same-disk": "no" }, "On another disk than PPMA's data, so it survives that disk."), move];
    }
    // Unknown disk. Name the desktop app's move only where it is offered (a browser, or a shell
    // that can move this backup); otherwise the shell's reason says why it can't.
    const offer = disk === null || disk?.movable ? "the desktop app can move it, or " : "";
    return [
      h("p", { class: "hint" }, `A backup on the same disk as PPMA's data does not survive that disk. Keep it on another one: ${offer}start PPMA with `, h("span", { class: "mono" }, "--backup-dir"), "."),
      move,
    ];
  };

  const runMove = async () => {
    state.busy = "move";
    state.message = null;
    draw();
    let result = null;
    try {
      result = await shell.moveBackup();
    } catch (error) {
      result = { ok: false, reason: describe(error) };
    }
    state.busy = null;
    if (result?.ok) {
      state.message = { area: "move", tone: "ok", text: `PPMA restarted and now backs up to ${result.backup_dir}. The old copy stays where it was; delete it when the new one has run.` };
    } else if (result && !result.cancelled) {
      state.message = { area: "move", tone: "error", text: result.reason ?? "The backup didn't move." };
    }
    const message = state.message;
    await load();
    state.message = message;
    draw();
  };

  draw();
  load();
}

/** Hand the zip to the browser (or the desktop shell's save dialog) as a download. */
function save(blob, name) {
  const url = URL.createObjectURL(blob);
  const link = h("a", { href: url, download: name, hidden: true });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

function when(iso) {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return String(iso);
  return `${date.toLocaleString(undefined, inZone({ dateStyle: "medium", timeStyle: "short" }))} (${ago(iso)})`;
}

function minutes(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return "few minutes";
  return value < 120 ? `${Math.round(value)} s` : `${Math.round(value / 60)} min`;
}

function size(bytes) {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function describe(error) {
  if (error instanceof PpmaError) return error.message;
  return String(error?.message ?? error);
}
