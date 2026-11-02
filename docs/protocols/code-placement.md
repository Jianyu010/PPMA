# Where new code goes

**Status: proposed architecture, not accepted or implemented.** No migration or implementation is authorized by this document.

| New responsibility | Location |
|---|---|
| Memory interpretation, contradiction/correction or trimming | `ppma/memory/backend/engine/` |
| Memory commit rules, evidence, search, views or change feed | `ppma/memory/backend/data/` |
| Decision framing, context and wake handling | `ppma/proactivity/backend/engine/` |
| Act lifecycle, plans or completion checks | `ppma/proactivity/backend/acts/` |
| Mission lifecycle/mailbox or execution/recovery | `ppma/missions/backend/{task_management,execution}/` |
| Admission, grants, routing, delivery or cross-capability read views | `ppma/backend/{policy,runtime,views}/` |
| PPMA-to-memory event translation or other host integration | `ppma/backend/integrations/` |
| Model/harness provider integration | `hyperagent/backend/adapters/` |
| App provider API integration and app-specific calculations | `connector/providers/<provider>/src/` |
| Reusable app execution/sensing mechanics | `connector/sdk/src/` |
| Product frontend / native shell | `desktop/{frontend,shell}/` |
| CI collection and read-only reporting | `dashboard/` |
| Executable repository automation / deployment configuration | `scripts/` / `deployment/` |
| Reusable developer tooling / explanatory documents | `tools/` / `docs/` |

Prompts and answer schemas live with the capability asking the question.
HyperAgent handles engine mechanics, not memory or proactivity policy. Provider
SDKs are confined to the appropriate model, storage or connector adapters.
Package-scoped scripts stay beside their package; root scripts orchestrate
packages without implementing their business rules. Dashboard may execute local
read-only collectors but cannot become a production control plane.
