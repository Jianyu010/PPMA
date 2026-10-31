"""A bounded cold/warm prompt-cache trial (#1959 scope 3).

The Nightly soak reports one cache-read ratio per night, and a night's asks each carry a
different payload, so its log can never separate "the prefix was reusable and the provider
declined" from "there was no reusable prefix at all" (`scripts/report_soak_cache.py` says the
same about its first-ask proxy). This runs the missing comparison instead: three shapes, each
trial with its own prefix nonce so it starts cold, sent one after another to one model on one
gateway.

- ``cold`` — one send per trial, each with a fresh nonce. The baseline: nothing to reuse.
- ``warm-identical`` — the same request repeated. The provider may reuse the whole prefix.
- ``warm-append`` — a conversation grown one line at a time. The provider may reuse the part
  already sent.

Prompts are synthetic, generated here from the trial's own nonce and a filler sentence, so no
user note, event text or app content can reach the model or the report. The report keeps
counts and latencies only — no prompts, completions, ids or keys.

Every prompt is salted with the run's own id, because a provider's cache outlives the process:
a rerun of the same text would start warm, and its ``cold`` shape would measure the previous
run's prefixes rather than nothing.

It is stdlib only, like the other CI scripts, and never runs itself: ``--plan`` prints the call
plan without a request, and a live run needs ``--authorize RUN_BOUNDED_CACHE_TRIAL`` and a
``--max-calls`` ceiling the plan fits under, or it stops before the first call. The model
endpoint comes from the environment (``PPMA_CACHE_TRIAL_URL``/``_MODEL``/``_KEY``) so a key
never appears in a process list or a log. A call that fails ends the run rather than being
retried or counted, and what it already bought is still written, as a ``PARTIAL`` report.

A provider that reports no cache field per ask leaves its shape ``UNREPORTED``; that is not a
zero, and the attribution stays ``UNATTRIBUTED`` rather than guessing (#1959).
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

FORMAT = 1
AUTHORIZATION = "RUN_BOUNDED_CACHE_TRIAL"
SHAPES = ("cold", "warm-identical", "warm-append")
"""The three shapes, in the order the acceptance criteria name them."""

FILLER = (
    "The registry keeps a short ledger for each room, and the ledger notes the hour a lamp was "
    "lit, the hour it was put out and the name written beside it. "
)
"""Filler a trial repeats to reach a prefix of a chosen size. Synthetic on purpose: a real note
would put user content into a request and a cost experiment must not need one."""

MAX_TOKENS = 1
"""The completion the trial asks for: one token. The measurement is the input side, so a longer
answer would only add cost and latency variance."""

TIMEOUT = 120.0


class SendError(RuntimeError):
    """A request that produced no usable usage record: an HTTP error, a timeout, or a gateway
    that answered 200 with an error envelope or no choices."""


@dataclass(frozen=True, slots=True)
class Usage:
    """What one send cost, as the provider reported it. ``None`` is "not reported", never zero."""

    input_tokens: int | None
    output_tokens: int | None
    cache_read_tokens: int | None
    seconds: float


class Transport(Protocol):
    """An engine that answers one request. The live one is :class:`HttpTransport`; tests pass
    a fake and assert nothing is sent when the plan does not authorize it."""

    def send(self, messages: Sequence[dict[str, str]]) -> Usage: ...


@dataclass(frozen=True, slots=True)
class Send:
    """One request the plan will make: which shape and trial, and the messages it carries."""

    shape: str
    trial: int
    index: int
    messages: tuple[dict[str, str], ...]

    @property
    def first(self) -> bool:
        """Whether this is its trial's first send, the one that cannot have a cached prefix."""
        return self.index == 0


@dataclass(frozen=True, slots=True)
class Record:
    """A send and what it cost."""

    send: Send
    usage: Usage


def nonce(shape: str, trial: int, run_id: str) -> str:
    """A trial's own marker, and the run's before it.

    It leads the system message, so two trials share no prefix: the provider's cache matches
    from the first token (``docs/specs/prompt-cache.md`` §3). The run's own id goes first
    because a provider's cache outlives the process — a rerun of the same prompts would start
    warm, and its ``cold`` shape would measure the previous run's prefixes instead of nothing.
    """
    return f"run={run_id} trial={shape}/{trial}"


def filler(tokens: int) -> str:
    """Deterministic filler of roughly ``tokens`` tokens. Four characters per token is the
    usual approximation; the report says what was requested, and the provider's own
    ``input_tokens`` is what the ratios use."""
    if tokens <= 0:
        return ""
    text = FILLER * (tokens // 32 + 1)
    return text[: tokens * 4]


def messages_for(
    shape: str, trial: int, index: int, prefix_tokens: int, run_id: str
) -> tuple[dict[str, str], ...]:
    """The messages one send carries.

    ``cold`` sends its one request; ``warm-identical`` repeats it byte for byte; ``warm-append``
    grows the user turn by one line per send, so every send after the first extends what the
    provider was already shown.
    """
    system = {"role": "system", "content": f"{nonce(shape, trial, run_id)} Reply with OK."}
    body = filler(prefix_tokens)
    if shape == "warm-append":
        body = "\n".join([body, *(f"line {number}" for number in range(1, index + 1))])
    return (system, {"role": "user", "content": body})


def plan(*, trials: int, sends: int, prefix_tokens: int, run_id: str | None = None) -> list[Send]:
    """Every request the three shapes make. ``trials`` independent trials per shape, each of
    them starting cold, which is the "at least three independent trials per shape" of #1959.

    ``run_id`` salts every prompt so a rerun cannot inherit the previous run's cached prefixes;
    a caller passes one to make its plan reproducible.
    """
    salt = run_id if run_id is not None else secrets.token_hex(8)
    planned: list[Send] = []
    for shape in SHAPES:
        per_trial = 1 if shape == "cold" else sends
        for trial in range(trials):
            for index in range(per_trial):
                planned.append(
                    Send(
                        shape=shape,
                        trial=trial,
                        index=index,
                        messages=messages_for(shape, trial, index, prefix_tokens, salt),
                    )
                )
    return planned


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _tally(records: Sequence[Record]) -> dict[str, Any]:
    """The cache and cost totals of a group of sends. A group with no reported read count has
    ``cache_read_tokens: None``: an unreported field is not a measured zero (#1959). Neither is
    an empty group a zero, so the cold shape's empty ``later_sends`` says nothing was sent."""
    inputs = [record.usage.input_tokens for record in records]
    reads = [record.usage.cache_read_tokens for record in records]
    outputs = [record.usage.output_tokens for record in records]
    input_total = sum(value for value in inputs if value is not None)
    output_total = sum(value for value in outputs if value is not None)
    read_total = sum(value for value in reads if value is not None)
    complete = (
        bool(records)
        and all(value is not None for value in inputs)
        and all(value is not None for value in reads)
    )
    seconds = sorted(record.usage.seconds for record in records)
    return {
        "sends": len(records),
        "input_tokens": input_total,
        "output_tokens": output_total,
        "cache_read_tokens": read_total if complete else None,
        "cache_hit_ratio": _ratio(read_total, input_total) if complete else None,
        "cache_read_reported_sends": sum(1 for value in reads if value is not None),
        "latency_s_mean": round(sum(seconds) / len(seconds), 3) if seconds else None,
        "latency_s_max": round(seconds[-1], 3) if seconds else None,
    }


def attribution(shapes: dict[str, dict[str, Any]]) -> str:
    """Whether the run proves prefix reuse at all.

    ``UNATTRIBUTED`` when no shape reported a cache read (the provider or the gateway did not
    expose the counter), or when the repeat shapes hit no more than the cold baseline — the
    run then measured a cost, not a reuse. The string names what was observed and never claims
    a cause beyond it (#1959's "identify first prefix divergence or honestly report
    UNATTRIBUTED").
    """
    cold = shapes["cold"]["cache_hit_ratio"]
    identical = shapes["warm-identical"]["cache_hit_ratio"]
    append = shapes["warm-append"]["cache_hit_ratio"]
    if cold is None or identical is None or append is None:
        return "UNATTRIBUTED: a shape reported no cache-read count"
    if identical <= cold and append <= cold:
        return "UNATTRIBUTED: repeats did not reuse more than the cold baseline"
    if identical > cold:
        return "prefix reuse on an identical repeat"
    return "prefix reuse on an appended conversation"


def report(
    records: Sequence[Record],
    *,
    model: str,
    run_id: str,
    trials: int,
    sends: int,
    prefix_tokens: int,
    planned_calls: int,
    failure: str | None = None,
) -> dict[str, Any]:
    """The privacy-safe result: per shape, its first (cold) sends against its later ones.

    A run that stopped early still reports what it spent — ``state: PARTIAL`` and the ``failure``
    that ended it — because losing the completed calls would force another full spend (F2).
    """
    shapes: dict[str, dict[str, Any]] = {}
    for shape in SHAPES:
        mine = [record for record in records if record.send.shape == shape]
        shapes[shape] = {
            **_tally(mine),
            "first_sends": _tally([record for record in mine if record.send.first]),
            "later_sends": _tally([record for record in mine if not record.send.first]),
        }
    spent = len(records)
    return {
        "format": FORMAT,
        "model": model,
        "run_id": run_id,
        "trials": trials,
        "sends_per_trial": sends,
        "prefix_tokens_requested": prefix_tokens,
        "planned_calls": planned_calls,
        "spent_calls": spent,
        "shapes": shapes,
        "attribution": attribution(shapes),
        "state": "COMPLETE" if failure is None and spent == planned_calls else "PARTIAL",
        "failure": failure,
        "privacy": "Synthetic prompts only: no prompts, completions, ids or keys retained.",
    }


def refusals(planned: Sequence[Send], max_calls: int, *, authorized: bool) -> str | None:
    """Why this plan must not run, or ``None``. Every refusal comes before the first call."""
    if not authorized:
        return f"a live run needs --authorize {AUTHORIZATION}"
    if max_calls < 1:
        return "a live run needs --max-calls"
    if len(planned) > max_calls:
        return f"the plan needs {len(planned)} calls; --max-calls is {max_calls}"
    return None


class HttpTransport:
    """One OpenAI-compatible chat-completions endpoint, called with ``max_tokens=1``."""

    def __init__(self, url: str, model: str, key: str, *, timeout: float = TIMEOUT) -> None:
        self.url = url.rstrip("/")
        self.model = model
        self.key = key
        self.timeout = timeout

    def send(self, messages: Sequence[dict[str, str]]) -> Usage:
        body = json.dumps(
            {
                "model": self.model,
                "messages": list(messages),
                "max_tokens": MAX_TOKENS,
                "temperature": 0,
                "stream": False,
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            f"{self.url}/chat/completions",
            data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"},
            method="POST",
        )
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                answer = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise SendError(f"HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            # ``HTTPException`` (BadStatusLine, IncompleteRead) is not an ``OSError``.
            raise SendError(type(exc).__name__) from exc
        except json.JSONDecodeError as exc:
            raise SendError("the gateway answered with a body that is not JSON") from exc
        seconds = time.perf_counter() - started
        if not isinstance(answer, dict) or answer.get("error") or not answer.get("choices"):
            # A 200 with an error envelope or no choices is a failed call, not an ask that
            # reported no cache: counting it as one would hide the failure behind UNATTRIBUTED.
            raise SendError("the gateway answered with an error envelope or no choices")
        return _usage(answer, seconds)


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _usage(answer: dict[str, Any], seconds: float) -> Usage:
    """``usage`` as the provider wrote it. DeepSeek reports ``prompt_cache_hit_tokens``; an
    OpenAI-compatible endpoint reports ``prompt_tokens_details.cached_tokens``; a gateway may
    report neither, and then the read is unknown rather than zero."""
    usage = answer.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get("prompt_tokens_details")
    details = details if isinstance(details, dict) else {}
    cached = _int(usage.get("prompt_cache_hit_tokens"))
    if cached is None:
        cached = _int(details.get("cached_tokens"))
    return Usage(
        input_tokens=_int(usage.get("prompt_tokens")),
        output_tokens=_int(usage.get("completion_tokens")),
        cache_read_tokens=cached,
        seconds=seconds,
    )


def run(planned: Sequence[Send], transport: Transport) -> tuple[list[Record], str | None]:
    """Send every planned request in order, stopping at the first failure.

    A failed call ends the run rather than being retried or counted: the remaining calls would
    be spent on a comparison that already lost a point, and what was bought is kept so the
    report can be written (F2). Returns the completed records and the reason it stopped.
    """
    records: list[Record] = []
    for send in planned:
        try:
            records.append(Record(send=send, usage=transport.send(send.messages)))
        except SendError as exc:
            return records, f"{send.shape} trial {send.trial} send {send.index}: {exc}"
    return records, None


def _summary(document: dict[str, Any]) -> str:
    lines = [
        f"cache trial: {document['spent_calls']} calls, model {document['model']}, "
        f"prefix ~{document['prefix_tokens_requested']} tokens, state {document['state']}",
        f"attribution: {document['attribution']}",
    ]
    if document.get("failure"):
        lines.append(f"stopped: {document['failure']}")
    for shape in SHAPES:
        row = document["shapes"][shape]
        lines.append(
            f"  {shape:15s} sends={row['sends']:2d} input={row['input_tokens']:7d} "
            f"cache_read={row['cache_read_tokens']} hit={row['cache_hit_ratio']}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--trials", type=int, default=3, help="independent trials per shape")
    parser.add_argument(
        "--sends", type=int, default=3, help="sends per trial of the two warm shapes"
    )
    parser.add_argument(
        "--prefix-tokens",
        type=int,
        default=2048,
        help="size of the synthetic prefix each trial carries",
    )
    parser.add_argument("--max-calls", type=int, default=0, help="ceiling on model calls")
    parser.add_argument("--authorize", default="", help=f"the literal {AUTHORIZATION}")
    parser.add_argument("--plan", action="store_true", help="print the call plan, send nothing")
    parser.add_argument("--out", type=Path, help="write the report to this JSON file")
    parser.add_argument(
        "--model", default=os.environ.get("PPMA_CACHE_TRIAL_MODEL", ""), help="model name"
    )
    args = parser.parse_args(argv)
    if args.trials < 1 or args.sends < 1:
        print("cache trial: --trials and --sends must be at least 1", file=sys.stderr)
        return 2
    run_id = secrets.token_hex(8)
    planned = plan(
        trials=args.trials, sends=args.sends, prefix_tokens=args.prefix_tokens, run_id=run_id
    )
    if args.plan:
        print(f"cache trial plan: {len(planned)} calls")
        for shape in SHAPES:
            count = sum(1 for send in planned if send.shape == shape)
            print(f"  {shape:15s} {count} calls")
        return 0
    refusal = refusals(planned, args.max_calls, authorized=args.authorize == AUTHORIZATION)
    url = os.environ.get("PPMA_CACHE_TRIAL_URL", "")
    key = os.environ.get("PPMA_CACHE_TRIAL_KEY", "")
    if refusal is None and not url:
        refusal = "a live run needs PPMA_CACHE_TRIAL_URL"
    if refusal is None and not key:
        refusal = "a live run needs PPMA_CACHE_TRIAL_KEY"
    if refusal is None and not args.model:
        refusal = "a live run needs --model or PPMA_CACHE_TRIAL_MODEL"
    if refusal is not None:
        print(f"cache trial: {refusal}", file=sys.stderr)
        return 2
    transport = HttpTransport(url, args.model, key)
    records, failure = run(planned, transport)
    document = report(
        records,
        model=args.model,
        run_id=run_id,
        trials=args.trials,
        sends=args.sends,
        prefix_tokens=args.prefix_tokens,
        planned_calls=len(planned),
        failure=failure,
    )
    if args.out is not None:
        args.out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print(_summary(document))
    return 0 if failure is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
