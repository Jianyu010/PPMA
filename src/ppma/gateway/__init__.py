"""South ports — capability interfaces to models and agent harnesses (ADR-0008).

``decide`` (System-1 typed decisions; JEV-class), ``extract``, ``perceive``, ``generate``,
``embed``, and ``Harness.run(JobEnvelope) -> JobResult``. Protocols only; implementations live
in ``ppma.adapters``. Core code depends on these ports, never on a vendor SDK.

Planned modules: ``models`` (model capability ports), ``harness``.
"""
