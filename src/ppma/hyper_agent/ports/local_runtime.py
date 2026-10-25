"""What a local model runtime must offer to be installable and usable (#773 §8.3, §8.4).

A local model does not arrive as one file: a runtime owns a model store, resolves a tag to a
manifest digest, pulls blobs and answers inference on loopback. This port is the management side of
that — version, list, pull with progress, remove — so the install flow can prepare a runtime,
download, verify what actually landed and clean up, without knowing which runtime it is.

Two rules follow from what a local runtime *is*, and both are the adapter's job to keep:

* It is reachable on loopback only. Inference, health and management calls never go through an
  environment proxy (§12), because a proxy would sit between the owner and their own machine.
* A tag is not a digest. What was pulled has to be compared with the digest the owner's choice
  pinned, so "the pull said success" is never mistaken for "the bytes are the reviewed ones".

The numbers in a pull are the runtime's own account of its progress, not a promise that a 100%
figure means the model can answer: only a synthetic call afterwards proves that (§8.4). Those calls
are ``measure``, which runs one :class:`~ppma.hyper_agent.ports.local_benchmark.SyntheticAsk` and
reports what it took; the questions, the caps and what each answer has to show are the install
flow's, so a runtime adapter moves bytes and times calls without deciding anything.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from pydantic import BaseModel, Field

from ppma.hyper_agent.ports.local_benchmark import Measurement, SyntheticAsk

PROBE_PROMPT = "Reply with the single word: ready"
"""The synthetic question an install asks. It carries nothing the owner wrote (§8.4)."""


class PulledModel(BaseModel):
    """A model the runtime holds, with the manifest digest it actually resolved the tag to."""

    model: str = Field(min_length=1)
    digest: str = Field(min_length=1)
    size_bytes: int = Field(ge=0)


class PullProgress(BaseModel):
    """One step of a pull, as the runtime reports it; bytes are ``None`` when it does not say."""

    status: str = ""
    completed_bytes: int | None = Field(default=None, ge=0)
    total_bytes: int | None = Field(default=None, ge=0)


class LocalRuntimeError(RuntimeError):
    """The runtime could not do what was asked: gone, refused, or answered something unusable.

    ``transient`` says whether trying again could help — a dropped connection can, a malformed
    answer cannot — so the install record can tell a retryable download failure from a broken one.
    ``unreachable`` separates the one case the *connection* failed from every case the runtime
    answered and said no: a service that stops answering mid-benchmark is how a model process killed
    for memory looks from outside, while an HTTP 500 is the runtime reporting its own trouble.
    """

    def __init__(self, message: str, *, transient: bool = False, unreachable: bool = False) -> None:
        super().__init__(message)
        self.transient = transient
        self.unreachable = unreachable


class LocalRuntime(Protocol):
    """The management side of a local runtime, all of it on loopback."""

    @property
    def provider(self) -> str:
        """The provider name a local binding records for this runtime (§8.1).

        A binding is a provider, an endpoint and a model, so attaching a runtime PPMA installed a
        model into has to name the provider that endpoint speaks rather than assume one.
        """
        ...

    @property
    def base_url(self) -> str:
        """The loopback endpoint this client speaks to, spelled as a binding records it.

        A finished install is attached at the endpoint it was verified on, never at a default the
        caller hoped for: the model is proved present there and nowhere else.
        """
        ...

    def version(self) -> str:
        """The runtime's own version, so a minimum can be enforced before a pull is attempted."""
        ...

    def models(self) -> tuple[PulledModel, ...]:
        """What the runtime already holds; the source of truth for "is this model here"."""
        ...

    def pull(
        self, model: str, *, on_progress: Callable[[PullProgress], None] = lambda _: None
    ) -> PulledModel:
        """Download a tag and answer what it resolved to, reporting progress as it goes.

        The answer's ``digest`` is the manifest digest, which the caller compares with the pinned
        one: a pull that reported success but resolved a different manifest is a verification
        failure, not an install.

        An ``on_progress`` that raises aborts the transfer: the exception travels out of ``pull``
        and the stream is closed, which is how a cancel stops a multi-gigabyte download. Nothing
        is left half-open, and what already landed stays on disk for the next attempt.
        """
        ...

    def read_media(self, model: str) -> tuple[str, ...] | None:
        """What the runtime says this model reads, in PPMA's own media vocabulary (§20 R13).

        The vocabulary this answers in is PPMA's (``image``, ``pdf``, ``text``), not the runtime's,
        because "vision" is one daemon's word for a capability while the routing rule is PPMA's:
        the adapter translates and the caller records. Asking the runtime at all is the point —
        the reviewed catalog is a hand-written claim about a model the owner may have re-tagged.

        ``None`` is "the runtime did not say" — an older daemon whose management answer carries no
        capability list, or a model it will not describe — and it is never "reads nothing", so a
        caller keeps the catalogued claim and a runtime that cannot answer never narrows what a
        model may be sent (§20 R13's fourth state: unknown never blocks).
        """
        ...

    def running_window(self, model: str) -> int | None:
        """The window the runtime is serving this model with right now, in tokens (§20 R13).

        A window belongs to a *load*, not to the weights: the same bytes read 2K when the daemon
        was started with one setting and 32K with another, so neither a manifest nor the number
        PPMA handed a launcher is evidence of what an ask will be held against. This asks the
        running daemon what it actually loaded.

        ``None`` is "the runtime did not say", and it covers two states this port cannot tell
        apart: a model that is not loaded at all — most runtimes describe only what they are
        serving — and a daemon too old or too reticent to report a window. Neither is "zero", so a
        caller keeps the window it already had rather than concluding the engine can read nothing
        (§20 R13's fourth state: unknown never blocks, and never narrows).

        What a daemon reports may be smaller than what the caller asked for, because asking is not
        enforcing; deciding what to do with that is the caller's judgement, and this port only
        reports what is being read, never what was requested.
        """
        ...

    def context_room(self, model: str, window: int) -> int | None:
        """How many tokens of prompt this runtime really accepts at ``window``, measured (§20 R13).

        A window is not a room. A daemon advertises the context it loaded and then keeps a slice of
        it back for the answer, so a prompt at the window's size is cut in the middle: measured on
        this build's runtime, a 4096 window took 2050 prompt tokens and a 8192 window took 4098, cut
        silently, with the truncated prompt evaluated and answered as if nothing had been lost. That
        is the failure §20 R13 exists to prevent, and no advertised number states it — the reserve
        is a property of the load, of the runtime's version, and of an argument PPMA may not even
        send (the ask path carries no ``options``), so it cannot be read off anything.

        It can be measured, which is what this method is for: send one prompt far larger than
        ``window`` and read back how many tokens the runtime actually evaluated. A cut prompt
        reports the room rather than its own size, so the number that comes back is the room.
        ``window`` sizes the probe (its prompt is a fixed multiple of it), which is why the caller
        passes the window it believes it has: a window that is overstated is corrected here, and a
        probe that was not cut at all establishes nothing rather than guessing.

        ``None`` is "this runtime did not say", and it covers a daemon that answers nothing usable
        and the case where the answer came back smaller than the prompt could possibly have been —
        the same "not known" the rest of this port keeps, which never blocks an ask and never
        widens a window. A daemon that refuses the probe raises, like every other call here, and it
        is the caller's judgement that a missing room is not a failed install.
        """
        ...

    def measure(self, model: str, ask: SyntheticAsk) -> Measurement:
        """Run one synthetic check and report what it took, on PPMA's clock (§8.4, D13).

        This is the technical check the record's ``benchmarking`` phase claims: the model loads,
        returns text, and — when the ask names one — respects the answer-length cap, with the
        runtime's own token counts recorded beside PPMA's wall time.

        It is deliberately shallow: it says nothing about answer quality, and a model that fails
        only under a long real request shows up here or not at all. The measurement is data, not a
        verdict: whether the answer satisfies the check is the install flow's judgement, so a
        blank answer comes back as an empty ``text`` rather than an exception.
        """
        ...

    def remove(self, model: str) -> None:
        """Delete a model this PPMA installed; the caller has already checked it owns it."""
        ...
