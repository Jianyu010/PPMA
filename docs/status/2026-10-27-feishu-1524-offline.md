- 2026-10-27 — **The Feishu/Lark connector's #1524 offline acceptance is complete (#1524)**:
  the send approval now reaches PPMA's desktop app on Windows and Linux too, and names the chat,
  workspace, declared sensitivity and exact text; the connector documents tenant-approved
  installation, polling instead of event subscriptions, its 1/s + 20/h budget and unsupported
  message shapes; an ambiguous send stays `failed` with a bounded `Blocked:` detail. Strict offline
  negatives cover the full read → draft → approve → send → echo → outcome chain, restart
  idempotency, a 429 send, a removed chat and a smuggled label or `@all`. Live-tenant acceptance
  remains blocked on a throwaway workspace and is not claimed by these tests.
