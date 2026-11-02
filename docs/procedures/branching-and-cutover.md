# Branching, convergence and final cutover

**Owner decision, 2026-11-02.** Linkie is built from a code-free starting tree on
`codex/linkie-transition` while existing PPMA development continues on `main`.
This is the shared integration branch for the refactor, not a short-lived documentation PR
that should merge into main now.

## Two development lines

| Work | Feature branch starts from | Pull request targets |
|---|---|---|
| Existing PPMA features, fixes and maintenance | Current `main` | `main` |
| Linkie package extraction, contracts, menu/detail surfaces and Commander work | Current `codex/linkie-transition` | `codex/linkie-transition` |
| Porting a main development into Linkie | Current `codex/linkie-transition` | `codex/linkie-transition` |
| Final product replacement | Verified, converged Linkie candidate | `main`, only at the final cutover |

Use isolated worktrees for concurrent work. Build the six packages in their intended locations;
merge reviewed contract/implementation slices into the integration branch. Starting from zero
means no inherited runtime tree, not discarding proven behavior or forbidding deliberate reuse
of suitable code. Reused code must acquire its proper owner, interfaces and tests.

Memory extraction, menu/exact-ID surface work and independent Commander development run in
parallel against jointly accepted interfaces. A package need not wait for every other package
if it can use a conforming fake. Cross-package integration must eventually exercise real
implementations; mocks alone do not establish completion.

Linkie currently has documentation checks only. Add actual package and integration gates with
the first implementation slices. Until then, legacy PPMA test results are baseline evidence,
not a passing Linkie check. Do not claim existing main-only gate/release automation applies to
this branch; configure and verify the intended branch checks before relying on them.

## Preserve main's continuing developments

Maintain the [main convergence ledger](../migration/main-convergence.md) from the pinned source
baseline. Capture every first-parent main change, including changes that look like tooling or
maintenance, so scope is assessed rather than silently lost. Recording a change does not port it.

For each change, identify the behavior/guarantee, relevant follow-up fixes, target Linkie owner,
required contract impact, tests and performance evidence. At convergence, give it one disposition:

- **Ported:** behavior adapted into Linkie's package structure with a linked implementation and
  verification result.
- **Already equivalent:** Linkie already supplies the behavior; link concrete coverage/evidence.
- **Not applicable or superseded:** record the reason and reviewer/owner decision. No user-visible
  capability may be dropped by labelling it obsolete without an explicit decision.
- **Pending:** unresolved; this blocks claiming complete convergence for that cutoff.

All new developments must be accounted for. The main porting phase follows completion of the
refactor as the owner requested; inventory and contract-impact assessment happen throughout so
it does not become a surprise at the end. An urgent fix may be adapted earlier when explicitly
scheduled, with the same ledger entry and evidence.

Do not routinely merge main into the integration branch: that would restore old Core/private
coupling or old build assumptions. Port behavior and tests into the new owners. Cherry-pick only
when the patch already fits the new boundaries; otherwise implement the equivalent change with
source attribution. Never change the architecture merely to reduce merge conflicts.

## Convergence and replacement sequence

1. **Complete the refactor:** six package boundaries, required contracts, usable Linkie product,
   Memory-only consumer path and applicable behavior/recovery/performance gates are demonstrated.
2. **Choose a main cutoff SHA:** refresh the ledger through that exact commit, then adapt every
   pending development into Linkie. Main can continue receiving normal development meanwhile.
3. **Close the tail:** record developments after the cutoff, port/verify them, and select the
   final cutoff and final Linkie candidate. Use a brief coordinated landing window or another
   explicit queue policy so new main changes cannot disappear between audit and replacement.
4. **Prove equivalence and migration:** compare against both the inherited baseline and the
   final main cutoff; preserve the best verified performance bounds, not just a favorable old
   version. Exercise current settings/data, app/connector compatibility, upgrades, useful work
   after upgrade and usable rollback. Resolve every pending ledger item or owner decision.
5. **Replace main's product tree:** promote the verified Linkie candidate so main becomes the
   new architecture and normal development thereafter targets it. Prepare a concrete reviewed
   integration commit/PR whose resulting tree is the verified Linkie tree, with any explicitly
   approved repository/release metadata. A naïve merge that restores deleted legacy paths is
   not the intended result.
6. **Verify and retain recovery:** check the actual main commit, install/release path and rollback
   checkpoint after promotion. Retain history and a clearly identified legacy recovery point.

The exact final Git operation and landing policy are chosen from the actual repository state
at cutover. This decision does not request a force-push, history deletion, or replacing main now.
The current branch may be pushed and used for collaboration without opening a replacement PR.
