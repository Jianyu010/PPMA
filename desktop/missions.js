// Owner-approved code mission settings for a sidecar this desktop starts (#1878).
"use strict";

const path = require("node:path");
const PART = "[A-Za-z0-9._-]*[A-Za-z0-9_-][A-Za-z0-9._-]*";
const REPOSITORY = new RegExp(`^${PART}/${PART}$`);

function missionEnv(config, env) {
  const result = { ...env };
  const MISSION_KEYS = ["PPMA_MISSION_CODE", "PPMA_MISSION_SECONDS", "PPMA_MISSION_REPOS"];
  // Windows finds any spelling of a variable name; elsewhere only the exact one.
  const spells = (name, key) =>
    name === key || (process.platform === "win32" && name.toUpperCase() === key);
  // Copying process.env drops that lookup, so every spelling in the copy is one the child gets.
  const spellings = (key) => Object.keys(result).filter((name) => spells(name, key));
  // #2239: a blank variable is unset, the way the backend reads these settings, and it is
  // dropped here whatever its spelling and whether or not `config` saves a value: the backend
  // refuses a blank `PPMA_MISSION_CODE` and reads a blank `PPMA_MISSION_REPOS` as no approvals.
  for (const key of MISSION_KEYS) {
    const names = spellings(key);
    if (names.some((name) => String(result[name]).trim() !== "")) continue;
    for (const name of names) delete result[name];
  }
  const inherited = (key) => spellings(key).length > 0;
  if (!inherited("PPMA_MISSION_CODE") && Object.hasOwn(config, "mission_code")) {
    if (typeof config.mission_code !== "boolean") {
      throw new Error("desktop.json mission_code must be a boolean");
    }
    result.PPMA_MISSION_CODE = config.mission_code ? "on" : "off";
  }
  if (Object.hasOwn(config, "mission_seconds")) {
    // #2239: the mission wall clock, in seconds; the backend validates it again.
    if (!inherited("PPMA_MISSION_SECONDS")) {
      const seconds = config.mission_seconds;
      if (!Number.isInteger(seconds) || seconds <= 0) {
        throw new Error(
          "desktop.json mission_seconds must be a positive whole number of seconds"
        );
      }
      result.PPMA_MISSION_SECONDS = String(seconds);
    }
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
