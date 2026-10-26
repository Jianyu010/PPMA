"""Owner-controlled rollout of the managed Missions execution path."""

from collections.abc import Mapping


def missions_enabled(environ: Mapping[str, str], *, injected_peer: bool = False) -> bool:
    """Opt in with ``PPMA_MISSIONS=on`` or an explicitly supplied internal peer.

    The default keeps legacy dispatch execution available until live acceptance. An explicit
    ``off`` wins over peer injection, and invalid settings fail before any process is started.
    Existing managed task records remain durable; disabling the Host never authorizes their
    replay through the legacy runner.
    """
    setting = environ.get("PPMA_MISSIONS")
    if setting is None:
        return injected_peer
    if setting == "on":
        return True
    if setting == "off":
        return False
    raise ValueError("PPMA_MISSIONS must be on or off")
