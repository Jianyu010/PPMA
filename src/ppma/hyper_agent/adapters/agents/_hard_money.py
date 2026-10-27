"""Fail closed on unverified S2 hard-money ceilings before provider egress (#157 B3).

No adapter in this package proves an upper bound on what a *physical* attempt can be
billed. A postflight usage report, a CLI --max-budget-usd flag, or a max_tokens hint is
not such a proof. B3 therefore refused every money-capped live call, and it still
refuses every one that carries no admission: nothing reserves the cap, so nothing
bounds what the provider may bill.

What lifts the refusal is B2's persistent pre-egress admission — but only where the
admission bounds the ask. An ask that carries ``AskRequest.money`` was admitted by the
ledger before this adapter was reached: ``MoneyAgent`` holds the attempt's ceiling under
the Space/day and Dispatch ceilings durably, before any egress, and settles or keeps it
afterwards. That reservation is an upper bound on the bill only when one ``ask`` spends
at most one provider request: a CLI adapter can spawn several turns for one ask, and a
tool-using ``claude -p`` / ``codex`` / ``opencode`` invocation issues an unbounded number
of internal paid calls (codex and opencode report no cost at all), so its ceiling bounds
nothing. Those adapters keep refusing a cap even when terms are present (#157 review F6).

This is deliberately a refusal, not an estimated price-based admission: an adapter
still refuses rather than guessing.
"""

from ppma.hyper_agent.ports import UnverifiableBudgetError
from ppma.hyper_agent.ports.ask import AskRequest


def refuse_unverified_hard_cost(request: AskRequest, *, bounded_attempt: bool) -> None:
    """Reject a money-capped live call this adapter cannot bound, sending nothing.

    Replay and fake adapters have no provider egress and do not use this guard. A missing
    cap is unchanged: an ask with no cost ceiling spends nothing the guard must bound.

    ``bounded_attempt`` is the adapter's own claim that its one ``ask`` issues at most one
    provider request and reports what it cost, so the reservation B2 holds on the attempt
    ceiling is an upper bound on that ask's bill. Only such an adapter sends a cap that
    ``request.money`` admits.
    """
    if request.budget.max_cost_usd is None:
        return
    if request.money is not None:
        if bounded_attempt:
            # B2 admission: the attempt's ceiling is already reserved in the ledger, and one
            # ask spends at most that one bound, so the cap is held before egress.
            return
        raise UnverifiableBudgetError(
            "this adapter cannot bound what one attempt is billed, so a held attempt ceiling "
            "is not an upper bound; nothing was sent"
        )
    refuse_unverified_client_cost(request.budget.max_cost_usd)


def refuse_unverified_client_cost(max_cost_usd: float | None) -> None:
    """Reject a money-capped client call made without an ask, and so without any admission.

    For a caller that reaches the client directly (``LLMClient.complete``): there is no
    ``AskRequest`` to carry terms, so a cap here is never held by the ledger.
    """
    if max_cost_usd is None:
        return
    raise UnverifiableBudgetError(
        "S2 hard monetary cap cannot be verified before provider egress; nothing was sent"
    )
