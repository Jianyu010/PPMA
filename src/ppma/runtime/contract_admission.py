"""Runtime admission predicates for trusted, explicitly configured requirements.

These checks do not persist or rewrite APP manifests. Public registration can
enable strict manifest admission with a server-side policy; without a policy,
existing v0 clients retain their current registration behavior.
"""

from dataclasses import dataclass

from ppma_contracts.manifest import AppManifest


@dataclass(frozen=True)
class AdmissionResult:
    """Whether a candidate satisfies the required capabilities."""

    accepted: bool
    reason: str | None = None


@dataclass(frozen=True)
class ManifestAdmissionPolicy:
    """Required tool/event/resource names for one APP.

    These are configured by the PPMA operator, not supplied by the APP itself.
    The three categories are independently checked to avoid name collisions.
    """

    required_tools: frozenset[str] = frozenset()
    required_events: frozenset[str] = frozenset()
    required_resources: frozenset[str] = frozenset()


def admit_capabilities(provided: set[str], required: set[str]) -> AdmissionResult:
    """Fail closed if any named capability is missing."""
    missing = sorted(required - provided)
    if missing:
        return AdmissionResult(
            accepted=False,
            reason=f"missing capability: {', '.join(missing)}",
        )
    return AdmissionResult(accepted=True)


def admit_manifest(manifest: AppManifest, policy: ManifestAdmissionPolicy) -> AdmissionResult:
    """Check the existing public manifest against trusted capability requirements."""
    provided = (
        {f"tool:{tool.name}" for tool in manifest.tools}
        | {f"event:{event.type}" for event in manifest.emits}
        | {f"resource:{resource.uri_template}" for resource in manifest.resources}
    )
    required = (
        {f"tool:{name}" for name in policy.required_tools}
        | {f"event:{name}" for name in policy.required_events}
        | {f"resource:{name}" for name in policy.required_resources}
    )
    return admit_capabilities(provided, required)
