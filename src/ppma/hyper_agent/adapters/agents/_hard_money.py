"""Fail closed on unverified S2 hard-money ceilings before provider egress (#157 B3).

Neither OpenAI-compatible chat-completions nor the current Claude/Codex/OpenCode
CLI adapters prove an upper bound on what a *physical* attempt can be billed.
A postflight usage report, a CLI --max-budget-usd flag, or a max_tokens hint is
not such a proof. Until a provider-specific hard guarantee and B2's persistent
pre-egress admission are integrated, money-capped live calls must send nothing.

This is deliberately a refusal, not an estimated price-based admission.
"""

from ppma.hyper_agent.ports import BudgetExhaustedError


def refuse_unverified_hard_cost(max_cost_usd: float | None) -> None:
    """Reject a money-capped live call without sending any physical request.

    Replay and fake adapters have no provider egress and do not use this guard.
    Missing caps are unchanged *for now*; B2 will require authoritative Space
    and Dispatch ceilings before admitting production S2 egress.
    """
    if max_cost_usd is not None:
        error = BudgetExhaustedError(
            "S2 hard monetary cap cannot be verified before provider egress; nothing was sent"
        )
        error.calls = 0
        raise error
