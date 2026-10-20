- 2026-10-19 — **Token usage shows session vs total with a dismissible warning (#779)**: a small
  display fixed bottom-right always shows tokens and calls for Session and Total; a saved change to
  the main Backend starts a new session, while an unsaved edit or an identical save does not. The
  warning sits beside the centered greeting and reads "Usage warning: token usage passed threshold
  of 20k"; dismissing it waits for the next whole multiple (2×, 3×, …), and a new session resets it.
