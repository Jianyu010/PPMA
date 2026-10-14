# P0: GitHub CI enforcement runbook (PPMA #163)

The CI workflows are not sufficient until GitHub **runs** them and **blocks merges**
when checks are missing or failing. A code-write GitHub connector cannot modify
organization Actions policy, repository secrets, or rulesets.

## Activate (organization / repository administrator only)

1. Enable GitHub Actions for **both** ThinkFlowLab/PPMA and
   ThinkFlowLab/ppma-health-suite in the organization policy, then confirm
   Settings > Actions > General for each repo. Enable workflows CI, PR hygiene,
   Gate and Nightly.
2. Provide PPMA's SUITE_DEPLOY_KEY Actions secret as a read-only deploy key for
   ppma-health-suite. The suite also needs PPMA_DEPLOY_KEY. Never put credentials
   in source control, issues, PR logs or rule configuration.
3. Keep PPMA's existing active "no force push" ruleset. Create the additional
   active main-branch ruleset described by ci/main-ruleset.json. In repository
   Settings > Rules > Rulesets, require pull requests, at least one review and
   the up-to-date checks "check", "hygiene" and "merge-gate", without bypass
   actors. Alternatively, from an admin shell:

       gh api --method POST repos/ThinkFlowLab/PPMA/rulesets \
         --input ci/main-ruleset.json

   Before POST, check Settings for an equivalent existing rule to avoid
   duplicates. Do not replace the independent no-force-push rule.
4. Configure the same checks and branch requirements for the suite repository,
   using its own admin settings; the JSON in PPMA applies **only** to PPMA.
5. Review/accept ADR-0021, which is still recorded as Proposed.

## Verify effective settings

Use a repository-admin token that can read Actions permissions, workflow states,
Actions secret **metadata** and branch rulesets. The audit never reads token values
or alters settings:

    GH_TOKEN="$(gh auth token)" make ci-audit

Expected: PASS: main's CI enforcement settings are present.

Run outside CI. Do not inject an administrator token into a pull_request runner
or weaken the audit on 403/404. A passed settings audit is not proof of execution.

## Prove merge blocking before closing #163

1. Create/update a non-draft PR and observe check and hygiene succeeding at its
   **current head SHA**. On a reviewed green PR, a maintainer adds the ready
   label; observe S1+S2 scenario success and merge-gate success at that SHA.
2. Open a disposable PR with a deliberately failing test. Verify check fails
   and GitHub visibly **blocks Merge**. Do not merge it.
3. On an otherwise green PR, remove ready: Merge must remain blocked. Re-add
   only after maintainer review and tier 1 passing.
4. After merge-gate passes, push a new commit. Verify ready is cleared and
   the new head cannot merge without renewed review and passing gate.
5. Manually run Nightly in both repositories, retain run URLs, and add green
   and red verification links and exact SHAs to PPMA #163.

If a check is skipped or never appears, investigate Actions organization
permission, required secret, draft status, workflow trigger and failing
actions logs. Do not remove required checks to unblock a PR. If all workflows
pass but an unapproved PR can merge, fix the **Ruleset**, not the YAML.

Rollback only a misconfigured rule using repository-admin settings; never
remove all protections or force-push main as a shortcut.
