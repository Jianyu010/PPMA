// Owner-approved code mission settings for a sidecar this desktop starts (#1878).
"use strict";

const path = require("node:path");
const PART = "[A-Za-z0-9._-]*[A-Za-z0-9_-][A-Za-z0-9._-]*";
const REPOSITORY = new RegExp(`^${PART}/${PART}$`);

function missionEnv(config, env) {
  const result = { ...env };
  if (env.PPMA_MISSION_CODE === undefined && Object.hasOwn(config, "mission_code")) {
    if (typeof config.mission_code !== "boolean") {
      throw new Error("desktop.json mission_code must be a boolean");
    }
    result.PPMA_MISSION_CODE = config.mission_code ? "on" : "off";
  }
  if (env.PPMA_MISSION_REPOS === undefined && Object.hasOwn(config, "mission_repos")) {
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
