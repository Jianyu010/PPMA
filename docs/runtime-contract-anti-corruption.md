# PPMA Runtime Contract Anti-corruption

## Scope and architecture

CI contract gates protect code at review/merge time. Runtime admission protects
against capabilities disappearing from APP manifests or incompatible *explicit*
contract versions being admitted after deployment.

- Source of truth for public wire shapes: contracts/src/ppma_contracts.
- APP manifest: app identity, APP release version, events, tools and resources.
- Runtime compatibility: local policy and handshake. It **does not** amend the
  published v0 HTTP API, mutate a manifest, or rewrite any contract.
- Core remains responsible for persisting a successfully registered manifest.

## What is actually implemented

| Protection | Entry point | Status |
| --- | --- | --- |
| Capability presence (legacy handshake) | runtime/contract_handshake.py | Implemented |
| Explicit stable SemVer comparison | runtime/contract_compatibility.py | Implemented |
| 0.x minor treated as breaking | runtime/contract_compatibility.py | Implemented |
| Exact-pair migration approvals | runtime/migration_registry.py | Implemented as a trusted registry primitive |
| Manifest capability admission | API PUT /v0/apps/{app}/manifest | Implemented **only when a server-side policy is configured** |
| Wire-level contract version negotiation during HTTP registration | Not available in current v0 manifest schema | **Not implemented** |
| Bootstrap wiring for per-APP policies and bridge-managed negotiation | Future integration | **Not implemented** |

These status labels do **not** mean production deployments automatically check
versions. No new fields were added to the published manifest.

## Runtime manifest admission

When the PPMA application is created with trusted per-APP
ManifestAdmissionPolicy entries, the PUT manifest handler checks required
tool names, event types, and resource URI templates *before* invoking
core.register_manifest. A failure returns the existing 422 validation error
shape and must not persist the attempted manifest.

No policy is configured by default: ordinary existing v0 registration remains
compatible. Policies come from PPMA/bridge operator configuration, never from
the APP's own manifest. Internal calls that bypass the HTTP handler and invoke
core.register_manifest directly do not pass through this check.

The policy can be passed to create_app(..., manifest_policies={...}). A full
bootstrap configuration and deployment policy loader are not yet wired.

## Explicit version handshake

The runtime handshake accepts required_contract_version and
provided_contract_version **as independent inputs**. Both must be present
when version comparison is requested; one-sided or malformed values are denied.

An APP's AppManifest.version means the APP's release version and **must not**
be silently used as a PPMA wire contract version. The existing public manifest
does not advertise a separately negotiated wire version.

Rules for two *explicit stable contract versions*:

| Consumer requires | Provider supplies | Outcome without deployed adapter |
| --- | --- | --- |
| 1.0.0 | 1.0.1 | Compatible |
| 1.0.0 | 1.2.0 | Compatible (assuming additive contract) |
| 1.2.0 | 1.1.9 | Rejected (too old) |
| 1.0.0 | 2.0.0 | Rejected (breaking) |
| 0.2.0 | 0.2.1 | Compatible |
| 0.2.0 | 0.3.0 | Rejected (0.x breaking-minor rule) |
| 1.0.0 | 1.0 or 1.0.0-rc1 | Rejected (not a stable three-part version) |

Same-major SemVer compatibility is a policy assumption, not a substitute for
schema drift checks or consumer contract tests.

## Migration registry: operational boundary

MigrationRegistry accepts only trusted server-side MigrationApproval entries
for an **exact** required/provider version pair, with an adapter identifier
and a verified flag. An unverified or mismatched entry cannot authorize
admission. Registry entries are not derived from incoming APP data.

The verified flag is an operator assertion that the appropriate translation
adapter has been deployed and compatibility-tested; the registry itself does
not implement, deploy, or execute an adapter. Do not set verified=True until
the integration has actual evidence and the adapter is on the traffic path.
Without that, major-version admission would be unsafe despite a green check.

## End-to-end flow and remaining gap

Current versioned helper flow:

    Bridge/operator-supplied versions + capability requirements
      -> negotiate(...)
      -> missing capability? reject
      -> missing/invalid version pair? reject
      -> compatible stable versions? accept
      -> breaking pair? require exact verified migration approval

Current HTTP registration flow:

    PUT /v0/apps/{app}/manifest
      -> existing Pydantic contract validation
      -> app path/body identity check
      -> optional server-side ManifestAdmissionPolicy
      -> core.register_manifest only after successful admission

The two flows are **not yet automatically connected** for version checks.
To complete P1, define a trusted way for the bridge to provide its contract
version independently of AppManifest.version, configure admission policies
at bootstrap, verify the adapter is deployed, and test cross-repository
APP upgrade/downgrade scenarios. Do not widen public Contract v0
opportunistically to achieve this.

## Regression coverage

- tests/runtime/test_contract_compatibility.py
- tests/runtime/test_contract_handshake.py
- tests/api/test_manifest_admission.py

Code committed to a branch must still pass GitHub Actions plus the
cross-repository suite before this work is considered release-ready.
