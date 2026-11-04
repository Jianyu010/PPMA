"""The owner's client for PPMA's own loopback routes (ADR-0053, #2229).

The routes under ``/_local`` are the one door to what only the owner may do on an install: they
answer loopback clients only and take the owner token the server was started with. The GUI and
the Feed call them over HTTP; ``ppma deliveries`` and ``ppma promote`` do too, through this
client, instead of opening a data directory a running server owns.

Four properties are deliberate:

* It speaks the routes ``api.local`` serves and parses their answers into
  :class:`ppma.core.delivery.DeliveryRecord`, so a server whose reply no longer matches the
  record model is reported, never half-shown.
* It never routes through an environment proxy: the server is on this machine, and an operator's
  ``HTTP_PROXY`` has no say in where an owner request goes.
* It refuses to send the owner token in the clear to anything but this machine's loopback
  (:func:`ppma.api.local.is_loopback`), the same rule the JiuwenSwarm transport follows: plain
  ``http`` is for a loopback literal, anything else needs ``https``. The token is the whole
  install.
* A refusal keeps the server's own sentence and status, and a timeout is told apart from an
  absent server, so a caller can say why rather than guess.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from ppma.api.local import is_loopback
from ppma.core.delivery import DeliveryRecord
from ppma.core.records import OWNER_SPACE

__all__ = [
    "ATTENTION_PATH",
    "DEFAULT_SERVER_URL",
    "DEFAULT_TIMEOUT",
    "DELIVERIES_PATH",
    "PROMOTE_PATH",
    "OwnerClient",
    "OwnerRefused",
    "OwnerTimedOut",
    "OwnerUnreachable",
    "OwnerUnreadable",
    "server_url",
]

DEFAULT_SERVER_URL = "http://127.0.0.1:8765"
"""Where ``ppma serve`` listens unless ``--port`` says otherwise."""

DEFAULT_TIMEOUT = 60.0
"""Wall seconds one owner request may take; activation waits on the target's own network call."""

DELIVERIES_PATH = "/_local/deliveries"
"""The owner's listing route: every committed delivery in the space, newest first."""

PROMOTE_PATH = "/_local/deliveries/{delivery}/promote"
"""The owner's activation route: one withheld publication, named by its delivery id."""

ATTENTION_PATH = "/_local/metrics/attention"
"""The owner's north-star report (#181): UTC daily cohorts from durable records."""


class OwnerUnreachable(Exception):
    """No PPMA server answered at the URL (nothing listening, a refused connection)."""


class OwnerTimedOut(OwnerUnreachable):
    """The server took longer than the wall limit to answer — it may still be working.

    A subclass, so a caller that only knows "unreachable" still catches it; the difference
    matters where the remedy does: an absent server needs starting, a slow one needs waiting.
    """


class OwnerRefused(Exception):
    """The server answered and said no; ``reason`` is its own sentence, never a guess."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(f"{status}: {reason}")
        self.status = status
        self.reason = reason


class OwnerUnreadable(Exception):
    """The server answered 2xx with something this client cannot read (a version mismatch)."""


def server_url(value: str) -> str:
    """``--server`` normalized: a bare ``host:port`` means ``http://`` there; no trailing slash."""
    text = value.strip()
    if "://" not in text:
        text = f"http://{text}"
    return text.rstrip("/")


@dataclass(frozen=True, slots=True)
class OwnerClient:
    """One owner of one install, calling the owner routes of its running server."""

    base_url: str = DEFAULT_SERVER_URL
    token: str = ""
    timeout: float = DEFAULT_TIMEOUT

    def __post_init__(self) -> None:
        object.__setattr__(self, "base_url", server_url(self.base_url))
        object.__setattr__(self, "token", self.token.strip())
        # Checked here, before any request: httpx raises from inside the call for a base URL it
        # cannot use, and a caller has already returned from this class by then.
        try:
            address = httpx.URL(self.base_url)
        except httpx.InvalidURL as exc:
            raise ValueError(f"not a usable server URL: {exc}") from exc
        if address.scheme not in {"http", "https"} or not address.host:
            raise ValueError(f"the server URL must be http(s)://host:port, not {self.base_url!r}")
        if address.query or address.fragment:
            raise ValueError("the server URL cannot carry a query or a fragment")
        # The owner routes answer loopback clients only, so a non-loopback --server is a proxy in
        # front of the server; sending the install's owner token there in the clear would hand it
        # to anyone on the path. Same rule the JiuwenSwarm transport follows.
        if address.scheme == "http" and not is_loopback(address.host):
            raise ValueError(
                f"the owner token is not sent in the clear to {address.host!r}: use https, or "
                "the loopback address the server listens on"
            )
        if not self.token:
            raise ValueError("the owner token is empty")
        # `not (timeout > 0)` also refuses a NaN, which would time out at once and say nothing.
        if not self.timeout > 0:
            raise ValueError("the wall limit must be a positive number of seconds")

    def deliveries(self, space: str = OWNER_SPACE) -> list[DeliveryRecord]:
        """Every committed delivery in ``space``, newest first."""
        answer = self._send("GET", DELIVERIES_PATH, space)
        if not isinstance(answer, list):
            raise OwnerUnreadable("the delivery listing is not a JSON array")
        return [_record(item) for item in answer]

    def promote(self, delivery: str, space: str = OWNER_SPACE) -> DeliveryRecord:
        """Activate the withheld publication of one delivery and return the record it committed.

        An already-promoted delivery answers the same way, so repeating the call is not an
        error; a target that refuses answers with the record in ``promotion: failed``, whose
        ``promotion_error`` says why.
        """
        path = PROMOTE_PATH.format(delivery=quote(delivery, safe=""))
        return _record(self._send("POST", path, space))

    def attention(self, space: str = OWNER_SPACE, *, days: int = 7) -> dict[str, Any]:
        """The north-star attention report of the last ``days`` UTC days (#181).

        The report is returned as the server wrote it: a ``daily`` list of cohort rows plus
        ``totals`` and the limitations that come with them. Its shape is checked here, so a
        server whose answer no longer matches is reported rather than printed as numbers: a
        renamed field must never read as a compliant day of zero.
        """
        if not 1 <= days <= 366:
            raise ValueError(f"days must be in [1, 366], not {days}")
        answer = self._send("GET", ATTENTION_PATH, space, extra={"days": days})
        _check_report(answer)
        return cast("dict[str, Any]", answer)

    def _send(
        self, method: str, path: str, space: str, *, extra: dict[str, Any] | None = None
    ) -> Any:
        """One request to the owner route at ``path``; the server's JSON answer."""
        params: dict[str, Any] = {"space": space, **(extra or {})}
        try:
            with httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout,
                trust_env=False,  # the server is on this machine, never behind a configured proxy
                headers={"authorization": f"Bearer {self.token}"},
            ) as http:
                response = http.request(method, path, params=params)
        # A timeout in the connection phase means no connection ever existed — the server is not
        # there — while one after it means a server that has the request and is still working.
        # `PoolTimeout` belongs with the first: no connection was obtained either way.
        except (httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise OwnerUnreachable(
                f"could not connect within {self.timeout:g}s ({type(exc).__name__})"
            ) from exc
        except httpx.TimeoutException as exc:
            raise OwnerTimedOut(
                f"no answer within {self.timeout:g}s ({type(exc).__name__})"
            ) from exc
        except httpx.HTTPError as exc:
            raise OwnerUnreachable(str(exc) or type(exc).__name__) from exc
        if response.status_code >= 400:
            raise OwnerRefused(response.status_code, _reason(response))
        try:
            return response.json()
        except ValueError as exc:
            raise OwnerUnreadable(f"the answer is not JSON: {exc}") from exc


def _reason(response: httpx.Response) -> str:
    """The server's own sentence: FastAPI's ``detail``, else its status line."""
    try:
        detail: Any = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    return response.reason_phrase or f"HTTP {response.status_code}"


def _record(answer: Any) -> DeliveryRecord:
    """One delivery record, as the server committed it."""
    try:
        return DeliveryRecord.model_validate(answer)
    except ValidationError as exc:
        raise OwnerUnreadable(f"the answer is not a delivery record: {exc}") from exc


_ATTENTION_COUNTS = (
    "explicit_inputs",
    "actions_executed",
    "actions_auto",
    "questions",
    "questions_dismissed",
    "questions_unanswered_expired",
)
"""The counts the north-star table reads; every one is required inside a row and in the totals."""


def _is_count(value: Any) -> bool:
    """A whole number; ``True`` is not one, whatever Python's bool arithmetic says."""
    return isinstance(value, int) and not isinstance(value, bool)


def _check_counts(counts: dict[str, Any], where: str) -> None:
    """Every count the table prints, and the Brier score it may print as ``-``."""
    for key in _ATTENTION_COUNTS:
        if not _is_count(counts.get(key)):
            raise OwnerUnreadable(
                f"the attention report is not the shape this PPMA reads: {where}.{key} is not a "
                "count"
            )
    if "outcome_proxy_brier" not in counts:
        raise OwnerUnreadable(
            f"the attention report is not the shape this PPMA reads: {where} has no "
            "outcome_proxy_brier"
        )
    brier = counts["outcome_proxy_brier"]
    if brier is not None and (isinstance(brier, bool) or not isinstance(brier, (int, float))):
        raise OwnerUnreadable(
            f"the attention report is not the shape this PPMA reads: {where}.outcome_proxy_brier "
            "is not a number"
        )


def _check_report(answer: Any) -> None:
    """Refuse a report the north-star table would misprint, before any number is shown.

    A missing or renamed count is not a zero: printing it as one would report a day of 20
    inputs as compliant, which is worse than an error for a milestone report. So every daily
    row and the totals must carry the fields the table reads, each row must be a mapping with a
    string date, and the report must say whether its scan was truncated and whose zone its days
    are in.
    """
    if not isinstance(answer, dict):
        raise OwnerUnreadable("the attention report is not the shape this PPMA reads")
    daily, totals = answer.get("daily"), answer.get("totals")
    if not isinstance(daily, list) or not isinstance(totals, dict):
        raise OwnerUnreadable("the attention report is not the shape this PPMA reads")
    if not isinstance(answer.get("truncated"), bool):
        raise OwnerUnreadable(
            "the attention report is not the shape this PPMA reads: it does not say whether its "
            "scan was truncated"
        )
    if not isinstance(answer.get("timezone"), str) or not answer["timezone"].strip():
        raise OwnerUnreadable(
            "the attention report is not the shape this PPMA reads: it does not name the zone "
            "its days are in"
        )
    for index, row in enumerate(daily):
        if not isinstance(row, dict) or not isinstance(row.get("date"), str):
            raise OwnerUnreadable(
                f"the attention report is not the shape this PPMA reads: daily[{index}] is not a "
                "day with a date"
            )
        _check_counts(row, f"daily[{index}]")
    _check_counts(totals, "totals")
