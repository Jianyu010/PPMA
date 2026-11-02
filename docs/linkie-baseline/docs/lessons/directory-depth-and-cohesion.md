# An exhaustive scaffold is not a finished architecture

**Context:** Linkie showcase work, 2026-10-30 to 2026-10-31.

**Attempt:** expanded the requested directory-only sketch to roughly a thousand
folders, including modules, submodules, tests and documentation areas.

**Outcome:** the scaffold covers many intended responsibilities but contains no
implementation and proves no interface quality. It also creates navigation cost
and can look more settled than the underlying contracts actually are.

**Lesson:** use it as a discussion map. Do not create one class/service per empty
folder. Prefer cohesive modules and remove unnecessary levels when implementation
is authorized. Keep documentation topics flat until actual content merits categories.

**Evidence:** the Linkie showcase and [the boundary review](../architecture/ppma-boundary-review.md).
The navigation-cost assessment is an architectural judgment, not a usability measurement.
