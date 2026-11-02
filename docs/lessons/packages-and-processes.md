# Separate package design from process deployment

**Context:** architecture discussion on 2026-10-30.

**Attempt:** the first deployment drawing placed six packages in six processes.
The owner challenged the need for a HyperAgent daemon.

**Outcome:** the discussion changed to three default persistent processes:
Linkie host, memory service and Bridge. HyperAgent is a library instantiated by
its callers; sandboxed agents and model servers may still run separately.

**Lesson:** independent release/versioning is not by itself a reason for IPC.
Choose a process boundary for a concrete lifetime, deployment or isolation need.
Keep package hierarchy and deployment in separate diagram views.

**Evidence:** this conversation and [the current package proposal](../protocols/packages-and-processes.md).
This is a design decision from discussion, not measured performance or a deployed success.
