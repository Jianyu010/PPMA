# Names, packages and processes

**Status: proposed architecture, not accepted or implemented.** No migration or implementation is authorized by this document.

**Linkie** is the product and repository. **PPMA** is the family of backend,
memory, proactivity and mission capabilities. HyperAgent and connector
infrastructure are reusable peers. A directory, import namespace, distributable
package and process are different things; do not infer one from another.

| Area | Intended independently distributable unit / responsibility |
|---|---|
| `ppma/backend/` | Product host: assembly, ingress, routing, admission policy, delivery and combined views |
| `ppma/memory/` | Memory service: reasoning engine plus validated memory persistence and retrieval |
| `ppma/proactivity/` | Proactivity engine plus act management |
| `ppma/missions/` | Scoped task management and execution supervision |
| `hyperagent/` | Inference and harness library; provider integration, not product reasoning |
| `connector/backend/` | Bridge host implementation; release metadata belongs at `connector/` |
| `connector/sdk/` | Independent app/connector SDK |
| `connector/providers/<provider>/` | One independently packaged connector per provider |
| `contracts/external/apps/` | App-facing protocol definitions; separately consumable client bindings |
| `contracts/ppma/{memory,proactivity,missions}/` | Capability protocol definitions; separately consumable client bindings |
| `contracts/common/` | Only small domain-neutral wire values shared by those contracts |
| `desktop/`, `dashboard/` | Product UI and developer/CI dashboard, respectively |

`ppma/`, `contracts/` and `connector/providers/` are organizational groupings,
not omnibus runtime dependencies. `contracts/ppma/memory/` is public to DM;
“ppma” does not mean private. Distribution names and import names must be
recorded explicitly before packaging; directory spelling is not that decision.

Default deployment: (1) Linkie host with backend, proactivity, missions and
HyperAgent; (2) memory service with memory and HyperAgent; (3) Bridge host.
HyperAgent is imported, with explicit instances and isolated session state.
Sandboxed agents, standalone connectors and model servers may add processes.
DM needs only the memory service, its client/contracts and configured inference.
