"""What the notify connector tells PPMA it can do (docs/contract.md §5, #548).

The notify connector is PPMA's voice on this Mac: it shows the standard ``ui.*`` commands PPMA
sends when an event has no ``came_in`` app, or when that app cannot show them. It declares no
tools and emits no events of its own: it only listens, so its manifest is the smallest a contract
app can have. ``AppManifest`` has no free-text description field, so the app's one-line description
lives here as :data:`DESCRIPTION` (and in ``README.md``).
"""

from ppma_contracts.manifest import AppManifest

APP = "notify"
VERSION = "0.1.0"
DISPLAY_NAME = "Notifications (Mac)"
DESCRIPTION = (
    "PPMA's voice on this Mac; send ui.notify, ui.ask and ui.deliver_brief here when an event "
    "has no came_in app or that app cannot show them."
)

MANIFEST = AppManifest(app=APP, version=VERSION, display_name=DISPLAY_NAME)
"""The connector's manifest: no emits, no tools, no resources (docs/contract.md §5)."""
