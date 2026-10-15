"""Task-specific provider controls and output budgets (#263); no Core routing decisions."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Effort = Literal["none", "low", "medium", "high", "max"]


class TaskPolicy(BaseModel):
    """A cap includes visible output and any hidden reasoning, as billed by the provider."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    effort: Effort = "none"
    max_tokens: int = Field(default=4096, gt=0, strict=True)


class LLMPolicy(BaseModel):
    """Explicit compatibility mode plus per-task overrides; unknown tasks use ``default``."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    reasoning_style: Literal["auto", "omit", "deepseek", "effort"] = "auto"
    default: TaskPolicy = TaskPolicy()
    tasks: dict[str, TaskPolicy] = Field(
        default_factory=lambda: {
            # Live reviews exhausted the cap on hidden reasoning before producing an action.
            "surface.action": TaskPolicy(),
            "dispatch.run": TaskPolicy(effort="low"),
            "converse.reply": TaskPolicy(effort="low"),
            # A batch contains up to 25 independent plans, not one small classification.
            "memory.interpret": TaskPolicy(max_tokens=8192),
            "surface.command": TaskPolicy(max_tokens=512),
            "runtime.triage": TaskPolicy(max_tokens=256),
        }
    )

    def for_task(self, task: str) -> TaskPolicy:
        return self.tasks.get(task, self.default)

    def controls(self, model: str, task: str) -> dict[str, object]:
        """Use only the selected provider's fields; never retry by dropping controls."""
        style = self.reasoning_style
        if style == "auto":
            style = "deepseek" if "deepseek" in model.lower() else "omit"
        effort = self.for_task(task).effort
        if style == "deepseek":
            if effort == "none":
                return {"thinking": {"type": "disabled"}}
            return {"thinking": {"type": "enabled"}, "reasoning_effort": effort}
        if style == "effort":
            return {"reasoning_effort": effort}
        return {}


def load_policy(path: Path) -> LLMPolicy:
    """Load TOML overrides on top of defaults, failing startup on unknown or invalid fields."""
    import tomllib

    with path.open("rb") as handle:
        document = tomllib.load(handle)
    defaults = LLMPolicy().model_dump()
    overrides = document.get("tasks", {})
    if isinstance(overrides, dict):
        document["tasks"] = {**defaults["tasks"], **overrides}
    return LLMPolicy.model_validate({**defaults, **document})
