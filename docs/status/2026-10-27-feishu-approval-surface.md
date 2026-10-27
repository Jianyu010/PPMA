- 2026-10-27 — **The Feishu/Lark send approval names the destination honestly (#1524)**: the
  question lists the chat name and its id as separate fields, shows the workspace the destination
  chat belongs to and states a mismatch with the connector's binding, drops bidi/format controls
  from provider-supplied names and spells them out in the text, and no longer marks a confirmation
  seen when building its question fails, so a transient store error is retried instead of skipping
  that send's approval. Offline tests cover a cross-workspace chat, a bidi override in a name and
  in the text, and the retry; the live-tenant acceptance remains blocked on a throwaway tenant.
