# Allowed dependencies: deny unlisted project edges

**Status: proposed architecture, not accepted or implemented.** No migration or implementation is authorized by this document.

The table permits **public APIs only**, never private implementations or tables.
Public means explicitly documented exports, types and factory functions, not
“anything under a directory named apis”. Third-party dependencies must be declared
by the package that uses them. No package may rely on the workspace root's imports.

| Consumer | Allowed project dependencies |
|---|---|
| Contract definitions | `contracts/common` only; common depends on no Linkie capability |
| Contract clients | Their definitions, common values and declared transport libraries |
| HyperAgent | Common wire values if needed; no PPMA, Bridge, UI or product task registry |
| Memory | Memory definitions; HyperAgent public ports/factory via local composition |
| Proactivity | Proactivity and memory definitions, memory client, HyperAgent public ports/factory |
| Missions | Missions and app definitions, SDK public interfaces as needed, HyperAgent public ports/factory |
| Backend | Relevant definitions/clients; proactivity, missions and HyperAgent public ports/factories |
| Bridge host | App definitions and SDK; discovered connector factories through the plugin contract |
| Connector SDK | App definitions/client; no Bridge host implementation |
| Provider connector | SDK and app definitions/client; no sibling provider or PPMA package |
| Desktop | Backend's documented product API bindings and platform shell APIs; no backend implementation |
| Dashboard | Documented read-only APIs and versioned CI artifact schemas; no product internals |

Backend communicates with memory through the public client; it does not import
the memory engine or data implementation. Proactivity does not import Missions;
its execution intents go through host routing. Missions reports through its
injected host/event interface, never a backend implementation import. Replies and
events do not create reverse source dependencies. Protocol payloads carry IDs,
scopes and results, not another package's objects, callbacks or database handles.

Host-facing ports belong to the consuming package (dependency inversion); shared
wire contracts belong to the protocol package. Use the published HyperAgent
ports rather than cloning its request types. Do not create a universal `common`
package containing policies, orchestration or everybody's domain models.
