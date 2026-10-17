"""Pairing for notify: the SDK's ``NativePairing`` over a frame-skipping client (#548).

Native-app pairing is owned by the App SDK; the connector only chooses the client the pairing
builds, so a single unreadable stream frame cannot send it into an endless reconnect loop
(:mod:`ppma_notify.client`, remove with #550).
"""

from __future__ import annotations

from ppma_bridge.sdk.pairing import Connection, NativePairing

from ppma_notify.client import SkippingContractClient


class NotifyPairing(NativePairing):
    """A pairing whose runtime talks through :class:`SkippingContractClient`."""

    def _client_for(self, body: Connection) -> SkippingContractClient:
        """Build the paired client, matching the SDK's identity and space exactly."""
        return SkippingContractClient(
            body.ppma_url,
            body.token.get_secret_value(),
            space=body.space,
            app=self.manifest.app,
            app_version=self.manifest.version,
            trust_env=False,
        )
