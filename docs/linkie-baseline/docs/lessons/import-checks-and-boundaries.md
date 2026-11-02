# A green import check proves only the encoded boundaries

**Observed:** 2026-10-31, PPMA commit `29c39f742eefe21dcbe0ba451b3b49f4d03add21`.

**Attempt:** ran `uv run lint-imports` and inspected the configured contracts
and Ingestor imports before drafting package-extraction rules.

**Outcome:** all 16 import contracts passed. The existing configuration protects
several real boundaries, including contract independence and connector isolation.
It still permits Ingestor to import Commander work because both are inside Core.

**Lesson:** retain successful checks, but test whether their scope matches the
new isolation claim. Ports and green lint do not prove independent packaging or
runtime authorization. Add package-install and behavioral boundary tests when
implementation begins; those Linkie tests do not exist yet.

**Evidence and limits:** [the scoped PPMA review](../architecture/ppma-boundary-review.md).
This is not a claim that the existing checks are broken or a full test-suite result.
