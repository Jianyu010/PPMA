"""Record/replay for the HyperAgent ``ask`` port: the cassette.

``cassette`` stores recorded ``ask`` answers keyed by the canonical request and matches them on
replay; ``agents.replay.ReplayAgent`` is the wrapper that uses it.
"""
