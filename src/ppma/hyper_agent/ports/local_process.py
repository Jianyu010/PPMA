"""Starting a local runtime this PPMA owns, and proving it is still the one it started (#773 §8.4).

The install flow has three ways to reach a service, and only one of them gives PPMA a process:

* the owner already runs a compatible daemon — the flow reuses it and starts nothing (D11);
* the owner attached a service they started — PPMA only ever reads from it (D12);
* nothing answers on the endpoint PPMA is configured for — the flow may start a copy it manages,
  and then, and only then, may it stop one.

Ownership is not a flag this module keeps; it is a claim the host can check. A pid alone is not
identity — the operating system reuses them — so a handle also carries what PPMA launched: the argv
and the moment it started. :meth:`LocalProcessHost.running` answers "is the process with this pid
still *that* launch", and a name is not enough, because the owner's own ``ollama serve`` has the
same one. A host that cannot confirm it must answer ``False``: refusing to stop is always safe,
stopping the owner's own daemon is not (D11, D12).
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, Field


class ProcessHandle(BaseModel):
    """One runtime process PPMA started, with what is needed to recognise it later.

    ``command`` is the launch command's basename and ``argv`` the whole command line as launched:
    the argv is what the ownership check compares, because a bare name cannot tell PPMA's runtime
    from the owner's. ``started_at`` dates the launch, the second half of that proof — a reused
    pid running the same command from the same path is only PPMA's if it also started then.
    """

    pid: int = Field(gt=0)
    endpoint: str = Field(min_length=1)
    """The loopback address the process was told to serve, as the owner's PPMA will call it."""
    command: str = Field(min_length=1)
    argv: tuple[str, ...] = ()
    """The argv PPMA launched, verbatim; empty on a record that never wrote one down."""
    started_at: datetime


class LocalProcessHost(Protocol):
    """The platform half of the launcher: find a runtime, start one, recognise it, stop it.

    Implementations are injected by ``bootstrap`` (§8.5), so the install walk never learns which
    operating system it is on. Every method may block; the caller runs it in a worker thread.
    """

    def available(self) -> str | None:
        """The runtime executable this machine already has, or ``None`` when there is none.

        "Available" is not "installed by PPMA": this build launches a runtime the machine has
        rather than downloading and verifying a distribution of its own (§8.4 names the download
        as work this build does not do yet).
        """
        ...

    def start(self, endpoint: str, *, context_tokens: int | None = None) -> ProcessHandle:
        """Launch a managed runtime serving ``endpoint``, and return how to recognise it.

        The endpoint must be loopback: a local engine never binds a routable address (§8.4). An
        implementation raises ``ValueError`` for anything else, and a launch failure raises
        ``OSError`` rather than returning a handle nobody can use.

        ``context_tokens`` is the window this runtime should serve, when the caller knows it. It is
        not cosmetic: a runtime left on its own default reads less than PPMA believes it read, and
        an answer produced from a silently truncated prompt is indistinguishable from a good one
        (§20 R13). ``None`` means the caller does not own the window — an external service, or a
        runtime PPMA did not start — and the platform default stands.
        """
        ...

    def running(self, handle: ProcessHandle) -> bool:
        """Whether that process is still alive *and* still the command PPMA launched."""
        ...

    def stop(self, handle: ProcessHandle) -> bool:
        """Ask the process to exit; ``True`` when it did, ``False`` when it was not PPMA's to stop.

        A ``False`` is not an error: it is the answer for a process that already exited, and for
        one whose pid now belongs to something else. Implementations never force-kill (§8.4).
        """
        ...
