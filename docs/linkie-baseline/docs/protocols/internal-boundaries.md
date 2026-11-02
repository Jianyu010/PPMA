# Dependencies inside a package

**Status: proposed architecture, not accepted or implemented.** No migration or implementation is authorized by this document.

- Domain values and deterministic rules depend on neither I/O nor orchestration.
- Use-case orchestration depends on domain rules and narrow typed ports.
- HTTP, CLI and event handlers translate inputs and call use cases. They do not
  implement business policy, run SQL or call vendor models directly.
- Adapters implement ports and depend inward. Ports never import implementations.
- Each package has a composition root. It may construct its own adapters and
  expose a documented factory. The host calls factories; it does not reach into
  another package's bootstrap internals. Importing modules performs no startup I/O.
- Components interact through explicit interfaces. Internal module dependencies
  must form a directed acyclic graph; no back-imports into coordinators.
  Do not force every helper through a giant facade merely to obtain a star shape.
- Domain rules have one implementation. Repeated boundary validation is allowed
  for defense in depth, but must not create competing policy definitions.

Inside memory, engine → memory-data operations is allowed; memory-data does not
import the engine. Reads bypass reasoning. Only memory-data's commit boundary
accepts mutations. Retrieval and projection code cannot secretly mutate or ingest.
Pure entry rules may be shared within memory without going through its HTTP API.
