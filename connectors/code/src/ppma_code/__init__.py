"""PPMA connector for local Git and GitHub (``code``), PPMA#430.

Senses what happens in the user's repos (from each repo's reflog, on file changes) and on GitHub
(issues and pull requests that involve the user, by polling). Acts as drafts only: a comment in
the user's own pending review, which only they see until they submit it. Runs as a standalone app
on the App SDK (``ppma_bridge.sdk``): the runtime, pairing and outbox are the SDK's; ``app.py``
owns the sensing and draft logic. Imports only ``ppma_contracts`` and the App SDK.
"""
