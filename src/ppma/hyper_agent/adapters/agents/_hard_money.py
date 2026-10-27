"""Fail closed on unverified S2 hard-money ceilings before provider egress (#157 B3).

Neither OpenAI-compatible chat-completions nor the current Claude/Codex/OpenCode
CLI adapters prove an upper bound on what a *physical* attempt can be billed.
A postflight usage report, a CLI --max-budget-usd flag, or a max_tokens hint is
not such a proof. B3 therefore refused every money-capped live call, and it still
refuses every one that carries no admission: nothing reserves the cap, so nothing
bounds what the provider may bill.

What lifts the refusal is B2's persistent pre-egress admission, not a provider
guarantee. An ask that carries ``AskRequest.money`` was admitted by the ledger
before this adapter was reached — ``MoneyAgent`` holds the attempt's ceiling under
the Space/day and Dispatch ceilings durably, before any egress, and settles or keeps
it afterwards. The cap is then held rather than hoped for, so the call is sent.

This is deliberately a refusal, not an estimated price-based admission: an adapter
still refuses rather than guessing.
"""

from ppma.hyper_agent.ports import UnverifiableBudgetError
from ppma.hyper_agent.ports.ask import AskRequest


def refuse_unverified_hard_cost(request: AskRequest) -> None:
    """Reject a money-capped live call that carries no B2 admission, sending nothing.

    Replay and fake adapters have no provider egress and do not use this guard. A missing
    cap is unchanged: an ask with no cost ceiling spends nothing the guard must bound.
    """
    if request.money is not None:
        # B2 admission: the attempt's ceiling is already reserved in the ledger, so the cap
        # is held before egress rather than asserted about a provider.
        return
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
