- 2026-10-27 — **Every connector shows its asked commands (#1607)**:
  `ppma_bridge.sdk.confirmations.Confirmer` is the one loop that puts an app's pending
  confirmations to the owner and answers them; the bridge host (gcal, gmail) and every standalone
  connector run it, and the four copies in eventkit, outlook, feishu and code are gone. Obsidian
  (`--allow-writes`) and anki, which had no loop, no longer leave asked writes waiting unseen until
  they expire; Obsidian names the note and vault, shows a bounded diff, and refuses an Allow if the
  note changed after the owner reviewed it. `ppma_bridge.sdk.dialogs.default_asker` asks the PPMA
  desktop app on every OS (Windows included), with macOS dialogs as the Mac fallback;
  `--no-dialogs` still asks nobody.
- 2026-10-27 — **The loop's fallbacks fail safe (#1651 review)**:
  `Confirmer` tells a settled command apart from a failing asker, so a `KeyError` raised while
  showing a window no longer silences that command for good. Obsidian's create question stays
  bounded and escaped when the path or vault cannot be checked, instead of falling back to the
  raw body, and Feishu's approval keeps its one-line quoted text when the chat cannot be read,
  losing only the destination context. Offline tests cover all three.
