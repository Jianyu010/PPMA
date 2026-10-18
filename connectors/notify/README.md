# Notifications (Mac) — the notify connector

PPMA's voice on this Mac, app `notify` (PPMA#548). It shows the standard `ui.*` commands PPMA
sends when an event has no `came_in` app, or when that app cannot show them. It is built on the App
SDK (`ppma_bridge.sdk`) and imports only the contract and the SDK; PPMA never imports it.

## Use it

```bash
uv run ppma-notify                 # serve the pairing routes on 127.0.0.1:8792
uv run ppma-notify --no-dialogs    # log notifications; answer no questions (development)
```

Then open PPMA → *Link your apps* → **Notifications (Mac)** → Link. The connector advertises itself
in the private discovery file `~/.local/share/ppma-native/notify.json`; PPMA's bridge reads it,
mints an app token and hands it over. From then on the runtime stream is live.

`--port` moves the pairing address (default 8792), `--data-dir` the data directory (default
`~/.local/share/ppma-suite/notify`).

## What PPMA can and cannot do here

> Retiring (ADR-0038, #629): once PPMA's inbox (#607, #612) is on `main`, the inbox answers
> `ui.*` sent to PPMA and the desktop app announces it; this connector is then removed.

- **`ui.notify`** — shown as a PPMA notification by the PPMA app when it runs, else a macOS one
  (`warning` and `critical` say *Needs your attention*).
- **`ui.ask`** — shown in PPMA's question window when the PPMA app runs (every option a button,
  *Why?*, *Ask me later*); otherwise a dialog: up to three options become buttons, more become a
  `choose from list` dialog; no options become a free-text field. The dialog gives up when the
  question's deadline passes (at most an hour). A question you close before the deadline is
  reported as dismissed; one that times out (after at most an hour) or cannot be shown stays
  pending and is shown again later, until PPMA's deadline expires it. One dialog is
  shown at a time, and a question is never shown twice by one running connector.
- **`ui.deliver_brief`** — written as markdown to
  `~/.local/share/ppma-suite/notify/briefs/<UTC stamp>-<command id>.md` (file `0600`, directory
  `0700`) and announced with its title and first line.
- It declares **no tools and emits no events**: it only listens, so it cannot change anything and
  sends nothing outward.
- **Nothing leaves the machine.** It makes no network calls except to the linked PPMA on loopback,
  and never calls a model.

## How it is built

| Module | Job |
|---|---|
| `manifest.py` | the app's manifest: no events, no tools (`DESCRIPTION` holds the one-liner `AppManifest` cannot carry) |
| `app.py` | `NotifyApp`: the three `ui.*` handlers and the question loop |
| `client.py` | `SkippingContractClient`: skip one unreadable stream frame (remove with #550) |
| `pairing.py` | `NativePairing` over the skipping client |
| `main.py` | `ppma-notify` entry point: pairing routes on loopback |

Tests run offline on a `FakeAsker` and `httpx.MockTransport` (`connectors/notify/tests`).
