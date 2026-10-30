"""South-port failure vocabulary: how a model/harness failure is classified (PPMA#109).

Adapters raise these from the HyperAgent ports so the Runtime can tell a failure worth
retrying (a timeout, a 429, a dropped connection) from one that will never succeed (a validation
error, a replay miss). The Runtime classifies **without importing adapters** (invariant 6): it
imports these classes and :func:`is_transient`, never a concrete adapter.

Unknown exceptions are **permanent**: the classifier is conservative, so an unclassified error is
recorded, never retried in a loop.
"""

from ppma.hyper_agent.ports.types import Usage


class InferenceError(Exception):
    """Base class for a failure raised by a south-port adapter (model or harness).

    ``retryable`` is the adapter's own answer to "would another attempt, now, be a different
    question?". It is ``True`` by default and only a transient failure ever reaches the retry
    policy; an adapter clears it on a transient subtype when the reason for the failure is not
    going to change within the attempt — a local send that never left the queue, say (#2125) —
    so the policy switches engines instead of re-queueing behind the same send.

    ``calls`` counts engine calls made *within the invocation that raised this error*.
    A raw failing transport attempt reports only its own egress (0 for a proven unsent
    preflight refusal, otherwise 1 unless known more). An outer shape re-ask or retry wrapper
    then adds calls already spent in earlier attempts. The default is conservatively 1 when
    exact egress is unknown. Each failed invocation must raise its own exception instance:
    wrappers update ``calls`` as they propagate it, so reusing an old error object across
    independent invocations would double-count and violate this accounting contract.

    ``reason`` is the engine's own account of the failure (a CLI's error event, say), already
    one redacted line safe to show the owner and to log; ``None`` when the engine gave none
    (#1345).
    """

    calls: int = 1
    reason: str | None = None
    retryable: bool = True
    usage: Usage | None = None
    """Reported usage observed before failure, if available; may be partial for failed sends.

    None is unknown, never proof of zero. Shape failures with two complete responses can report
    both; transports that did not receive final usage leave it unknown.
    """


class TransientInferenceError(InferenceError):
    """A failure that may succeed on a bounded retry: timeout, rate limit, connection reset.

    ``retry_after`` is the seconds the engine asked the caller to wait (a 429's ``Retry-After``);
    ``None`` when it named none. The call policy waits at least that long, within its own cap.
    """

    retry_after: float | None = None


class EngineUnavailableError(TransientInferenceError):
    """A configured engine is offline; keep its trigger pending for reconnection (#679).

    Runtime resumes the trigger outside the bounded ask budget. This is not an answer-shape,
    trust or per-request budget failure, and must never become a terminal NOOP decision.
    """


class PermanentInferenceError(InferenceError):
    """A failure a retry cannot fix: validation, malformed output, a replay miss, bad config."""


class ProviderUnavailableError(PermanentInferenceError):
    """A CLI/provider refused execution; configured engines can await user repair (#679)."""


class AnswerShapeError(PermanentInferenceError):
    """An ``ask`` answer still broke its shape after the one re-ask (spec §15); permanent."""


class AttachmentError(PermanentInferenceError):
    """A request's attachment could not be used (gone, malformed or too big); the request's fault,
    not the engine's, so it never marks an engine failing (#852)."""


class BudgetExhaustedError(PermanentInferenceError):
    """The ask ran out of its money or token budget (ADR-0028 §5); permanent, never retried.

    Its own class so the Core can tell "out of budget" from "engine down" and decide what to do.
    """


class UnverifiableBudgetError(PermanentInferenceError):
    """A hard monetary ceiling cannot be verified before egress (#157).

    No paid request was sent. This is a capability/configuration refusal,
    not exhausted funds, and must not be shown as a top-up prompt.
    """

    calls: int = 0


class NotClearedError(PermanentInferenceError):
    """The engine is not cleared for a label the request carries (ADR-0033, #159); nothing was
    sent. Permanent: the same request to the same engine is refused again.

    ``engine``, ``level`` and ``missing`` say the refusal as data (names, never content,
    ADR-0028 decision 5), so the home screen can tell the owner what was set aside (#530).
    ``task`` is the ask task that was refused, when the boundary knows it (#559).
    """

    calls: int = 0  # Trust refusal is preflight: no engine call was sent.

    def __init__(
        self,
        message: str,
        *,
        engine: str | None = None,
        level: str | None = None,
        missing: frozenset[str] = frozenset(),
        task: str | None = None,
    ) -> None:
        super().__init__(message)
        self.engine = engine
        self.level = level
        self.missing = missing
        self.task = task


def is_transient(exc: BaseException) -> bool:
    """Whether ``exc`` is a transient south-port failure worth retrying.

    Only an explicit :class:`TransientInferenceError` is transient; every other exception
    (including a bare ``TimeoutError`` an adapter forgot to wrap) is treated as permanent. A
    transient error whose adapter cleared ``retryable`` is not retried either: the adapter is the
    one place that knows a second attempt would ask nothing new (``LocalQueueTimeoutError``: the
    send never started because the local slot was busy, so the retry would queue behind the same
    send and only spend the slice the other engine needed).
    """
    return isinstance(exc, TransientInferenceError) and exc.retryable
