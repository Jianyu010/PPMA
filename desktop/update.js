// What is installed and how to update it within its channel (ADR-0021 Amendment 4 point 6).
// Plain node, no Electron: tested by tests/api/test_install_channels.py.
//
// scripts/install.sh records desktop.json "install" = { channel, ref, commit, version, source,
// installed_at } and copies itself next to this file. Updating re-runs that copy for the same
// channel: `stable` (the newest ppma-vX.Y.0 tag), `nightly` (the newest ppma-vX.Y.Z tag, a build
// that passed the full nightly; ADR-0021 Amendment 14), `main` (the rolling version), `ref` (the pinned
// branch or tag again) or `source` (the same local checkout). An install made before channels
// fetched `main`, so it keeps updating from `main`. The copy fetches the new version and hands
// over to that version's own installer (#659), so new install steps apply on this update.

// Its words go through the shell's language (#1042); channel names, refs and commits stay as they are.

"use strict";

const { t } = require("./i18n");

const CHANNELS = new Set(["stable", "nightly", "main", "ref", "source"]);

/** The recorded install, or the one an install before channels implies (`main`, unknown commit). */
function installInfo(config) {
  const recorded = config && typeof config.install === "object" && config.install !== null ? config.install : null;
  if (!recorded || !CHANNELS.has(recorded.channel)) {
    return { channel: "main", ref: "main", commit: null, version: null, source: null, recorded: false };
  }
  const text = (value) => (typeof value === "string" && value ? value : null);
  return {
    channel: recorded.channel,
    ref: text(recorded.ref),
    commit: text(recorded.commit),
    version: text(recorded.version),
    source: text(recorded.source),
    recorded: true,
  };
}

/** One line for the tray: the version, and the channel with the commit for anything not stable. */
function versionLabel(info) {
  const commit = info.commit ? info.commit.slice(0, 7) : null;
  const version = info.version ? `PPMA ${info.version}` : "PPMA";
  switch (info.channel) {
    case "stable":
      if (info.ref !== "main") return t("{version} · stable", { version });
      return commit
        ? t("{version} · stable (no release yet: main @ {commit})", { version, commit })
        : t("{version} · stable (no release yet: main)", { version });
    case "nightly":
      if (info.ref !== "main") return `${version} · nightly`;
      return `${version} · nightly · main${commit ? ` @ ${commit}` : ""}`;
    case "main":
      return `${version} · main${commit ? ` @ ${commit}` : ""}`;
    case "ref":
      return `${version} · ${info.ref ?? t("pinned")}${commit ? ` @ ${commit}` : ""}`;
    default:
      return commit
        ? t("{version} · local checkout @ {commit}", { version, commit })
        : t("{version} · local checkout", { version });
  }
}

/** The installer's environment for an update within the channel, on top of `env`. */
function updateEnv(info, env) {
  const next = { ...env };
  // The installer's hand-over state (#659) belongs to one run; an app opened by it must not pass it on.
  const internal = ["PPMA_HANDED_OVER", "PPMA_HANDOVER_SRC", "PPMA_HANDOVER_CHANNEL", "PPMA_HANDOVER_REF"];
  for (const name of ["PPMA_CHANNEL", "PPMA_REF", "PPMA_SOURCE", "PPMA_NO_OPEN", ...internal]) delete next[name];
  if (info.channel === "ref" && info.ref) next.PPMA_REF = info.ref;
  else if (info.channel === "source" && info.source) next.PPMA_SOURCE = info.source;
  else next.PPMA_CHANNEL = info.channel === "stable" || info.channel === "nightly" ? info.channel : "main";
  return next;
}

/** What the update menu item says it will do. */
function updateLabel(info) {
  switch (info.channel) {
    case "stable":
      return t("Update to the newest stable version…");
    case "nightly":
      return t("Update to the newest nightly build…");
    case "main":
      return t("Update to the newest main…");
    case "ref":
      return info.ref ? t("Reinstall {ref}…", { ref: info.ref }) : t("Reinstall the pinned version…");
    default:
      return t("Reinstall from the local checkout…");
  }
}

module.exports = { installInfo, updateEnv, updateLabel, versionLabel };
