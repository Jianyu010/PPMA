# ppma-conformance

Black-box tests of the north contract over HTTP. Any backend that passes may serve the apps:
real PPMA, a Route-A agent backend, an Orbit facade.

```bash
PPMA_BASE_URL=http://localhost:8000 uv run pytest --pyargs ppma_conformance.suite
```

Rules: HTTP only; never import `ppma` (enforced by import-linter). Tests skip when
`PPMA_BASE_URL` is unset. The suite itself lands in Phase 2.
