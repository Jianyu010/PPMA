- 2026-10-23 — **A bounded HTTP transport exists for the JiuwenSwarm A2A harness, still unwired
  (#807)**: `adapters/harnesses/jiuwenswarm_http.py` resolves the gateway host once, classifies
  every answer and connects to the admitted address while TLS still verifies the host name, so a
  later DNS answer cannot move a dispatch; remote endpoints must be `https` and public (plain
  `http` only for an all-loopback gateway behind an explicit switch), embedded credentials,
  queries, fragments and zone ids are refused, a 3xx is a refusal rather than a second request
  to a `Location` host, environment proxies are ignored, responses are read to a fixed cap under
  a monotonic deadline that also guards the overflow probe, and the bearer token never enters an
  error. Each dispatch owns its worker thread for the blocking POST, so a cancelled dispatch can
  neither hold the loop's shared pool nor delay the next dispatch; the number of workers is
  capped and a dispatch beyond the cap is refused unsent.
  `DeploymentAttestation` refuses to construct the
  transport or probe the Agent Card unless the owner attests tools disabled/read-only and
  reasoning not exposed; `fetch_agent_card` admits only a same-origin card naming the pinned
  protocol version, and every request carries that version in the required `A2A-Version`
  header. An opt-in live check (`tests/live/test_live_jiuwenswarm_a2a.py`, run as
  `make live`, never in PR CI) admits a real gateway's card and runs one dispatch, and records
  what that gateway served so its fixtures come from the wire. Nothing in `bootstrap` builds it
  and no test in the default run opens a non-loopback socket; live server-side verification,
  task reconciliation and usage accounting remain open.
