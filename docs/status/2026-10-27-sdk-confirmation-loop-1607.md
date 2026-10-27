- 2026-10-27 — **Every connector shows its asked commands (#1607)**:
  `ppma_bridge.sdk.confirmations.Confirmer` is the one loop that puts an app's pending
  confirmations to the owner and answers them; the bridge host (gcal, gmail) and every standalone
  connector run it, and the four copies in eventkit, outlook, feishu and code are gone. Obsidian
  (`--allow-writes`) and anki, which had no loop, no longer leave asked writes waiting unseen until
  they expire; Obsidian names the note and vault, shows a bounded diff, and refuses an Allow if the
  note changed after the owner reviewed it. `ppma_bridge.sdk.dialogs.default_asker` asks the PPMA
  desktop app on every OS (Windows included), with macOS dialogs as the Mac fallback;
  `--no-dialogs` still asks nobody.
