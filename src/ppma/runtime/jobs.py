"""Job lifecycle: a START_JOB decision becomes a bounded sandboxed run (docs/architecture.md §2).

After ``core.handle`` returns a START_JOB decision, the Runtime runs ``JobRunner.start_job`` as a
background task. It advances the job to running, runs the harness in a fresh sandbox, marks the
job reviewing, then submits the staged result to the jobs lane so the Core reviews it. The worker
enforces the budget and stages a proposal; nothing here commits state (invariant 4).
"""

from ppma.agents.sandbox import Sandbox
from ppma.agents.worker import run_job
from ppma.epistemic.core import EpistemicCore
from ppma.epistemic.decisions import ActivationDecision
from ppma.epistemic.triggers import JobResultTrigger
from ppma.gateway.harness import Harness, JobEnvelope
from ppma.runtime.lanes import LaneItem, Lanes
from ppma_contracts.jobs import JobStatus


class JobRunner:
    """Executes one START_JOB decision and submits the result back to the jobs lane."""

    def __init__(
        self, core: EpistemicCore, harness: Harness, sandbox: Sandbox, lanes: Lanes
    ) -> None:
        self._core = core
        self._harness = harness
        self._sandbox = sandbox
        self._jobs = lanes["jobs"]

    async def start_job(self, space: str, decision: ActivationDecision, job_id: str) -> None:
        assert decision.job is not None  # enforced by ActivationDecision.__post_init__
        job = decision.job
        await self._core.job_status(space, job_id, JobStatus.RUNNING)
        envelope = JobEnvelope(
            job_id=job_id,
            goal=job.goal,
            completion_criteria=job.completion_criteria,
            context=job.context,
            tool_scope=job.tool_scope,
            budget=job.budget,
            deadline=job.deadline,
            stop_conditions=job.stop_conditions,
            workspace=self._sandbox.create(job_id),
        )
        result = await run_job(self._harness, envelope)
        await self._core.job_status(space, job_id, JobStatus.REVIEWING)
        self._jobs.submit_detached(
            LaneItem(
                trigger=JobResultTrigger(
                    space=space,
                    job_id=job_id,
                    decision_id=decision.decision_id,
                    result=result,
                )
            )
        )
