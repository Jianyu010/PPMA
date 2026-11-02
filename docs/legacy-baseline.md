# Legacy PPMA extraction baseline

This Linkie branch contains no legacy runtime or Core implementation. Use the existing PPMA
branches and immutable source references to inspect behavior, port useful code and compare
performance. Do not interpret paths named in design documents as executable files in this tree.

Initial source commit: `064dca110677708de19ce113b95e8ff54818c286`, the local main checkpoint
used when this transition branch was created. Later source changes require an explicit update
and paired comparison, not an unrecorded moving baseline.

| Source reference | Purpose |
|---|---|
| [Architecture](https://github.com/Jianyu010/PPMA/blob/064dca110677708de19ce113b95e8ff54818c286/ARCHITECTURE.md) | Existing components and behavior |
| [Agent guide and invariants](https://github.com/Jianyu010/PPMA/blob/064dca110677708de19ce113b95e8ff54818c286/AGENTS.md) | Constraints to reconcile during extraction |
| [ADR index](https://github.com/Jianyu010/PPMA/blob/064dca110677708de19ce113b95e8ff54818c286/docs/adr/README.md) | Legacy decision history |
| [North contract](https://github.com/Jianyu010/PPMA/blob/064dca110677708de19ce113b95e8ff54818c286/docs/contract.md) | Existing app compatibility |
| [Source code](https://github.com/Jianyu010/PPMA/tree/064dca110677708de19ce113b95e8ff54818c286/src/ppma) | Implementation inputs, including Core |
| [Makefile](https://github.com/Jianyu010/PPMA/blob/064dca110677708de19ce113b95e8ff54818c286/Makefile) | Existing implementation's gate, run in its own checkout |
| [Performance standard](https://github.com/Jianyu010/PPMA/blob/064dca110677708de19ce113b95e8ff54818c286/docs/specs/regression-scenarios.md#173-performance-reference-and-budget) | Historical-reference and no-regression evidence |

The first transition commit, `89d5d2f6c`, mistakenly retained that runtime alongside new docs.
The owner clarified that the branch must be documentation/structure only. The subsequent
cleanup removes the inherited implementation from this tree while retaining it in history.
The interrupted full legacy check is not a passing Linkie check. Earlier architecture/layout
results tested the retained legacy code and do not establish a new package's correctness.

Future performance claims require the [roadmap's comparison protocol](linkie-roadmap.md#4-preserve-performance-and-behavior)
and actual package implementations. Design acceptance alone supplies no runtime evidence.
