// Owner-approved code mission settings for a sidecar this desktop starts (#1878).
"use strict";

const path = require("node:path");
const PART = "[A-Za-z0-9._-]*[A-Za-z0-9_-][A-Za-z0-9._-]*";
const REPOSITORY = new RegExp(`^${PART}/${PART}$`);

function missionEnv(config, env) {
  const result = { ...env };
  // Copying process.env drops Windows' case-insensitive property lookup.
  const inherited = (key) => env[key] !== undefined || (
    process.platform === "win32" && Object.keys(env).some(
      (name) => name.toUpperCase() === key && env[name] !== undefined
    )
  );
  if (!inherited("PPMA_MISSION_CODE") && Object.hasOwn(config, "mission_code")) {
    if (typeof config.mission_code !== "boolean") {
      throw new Error("desktop.json mission_code must be a boolean");
    }
    result.PPMA_MISSION_CODE = config.mission_code ? "on" : "off";
  }
  if (!inherited("PPMA_MISSION_SECONDS") && Object.hasOwn(config, "mission_seconds")) {
    // #2239: the mission wall clock, in seconds; the backend validates it again.
    const seconds = config.mission_seconds;
    if (!Number.isInteger(seconds) || seconds <= 0) {
      throw new Error(
        "desktop.json mission_seconds must be a positive whole number of seconds"
      );
    }
    result.PPMA_MISSION_SECONDS = String(seconds);
  }
  if (!inherited("PPMA_MISSION_REPOS") && Object.hasOwn(config, "mission_repos")) {
    const repos = config.mission_repos;
    if (repos === null || typeof repos !== "object" || Array.isArray(repos)) {
      throw new Error("desktop.json mission_repos must be a repository-to-absolute-path object");
    }
    for (const [repository, directory] of Object.entries(repos)) {
      if (!REPOSITORY.test(repository) || typeof directory !== "string" || !path.isAbsolute(directory)) {
        throw new Error("desktop.json mission_repos requires owner/repo names and absolute paths");
      }
    }
    result.PPMA_MISSION_REPOS = JSON.stringify(repos);
  }
  return result;
}

module.exports = { missionEnv };
