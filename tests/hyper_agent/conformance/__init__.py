"""The HyperAgent conformance kits: the checks every ``Agent`` and ``Harness`` adapter must pass.

An agent adapter joins by providing a :class:`~tests.hyper_agent.conformance.kit.ScriptedAgentFactory`
and subclassing :class:`~tests.hyper_agent.conformance.kit.AgentConformance`; see ``kit.py``. A
harness adapter joins a :class:`~tests.hyper_agent.conformance.harness_kit.HarnessFactory` and
subclassing :class:`~tests.hyper_agent.conformance.harness_kit.HarnessConformance`; see
``harness_kit.py``.
"""
