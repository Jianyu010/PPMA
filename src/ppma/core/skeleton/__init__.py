"""The skeleton: what PPMA keeps for good, and what ``explain`` reads (spec §11, PPMA#255).

A node per event, entry, decision, command, outcome, mission, plan and plug-in version, each
with a one-line readable summary and typed links to the nodes it touched. Nodes live in state
under ``skeleton/nodes/<node_id>`` (plug-in versions in ``records.SYSTEM_SPACE``) and are written
in the same commit as the change they describe. Links are independent records under
``skeleton/links/<from>/<kind>/<to>`` (#294), loaded explicitly by explain; working nodes may
still carry new or legacy inline links. Nothing here is ever deleted: ``merge`` only
accumulates. Raw payloads may expire later; v0 tracks the pointers (``pointed_events``) and
deletes nothing.

Modules: ``nodes`` (the model and its builders), ``links`` (link kinds, state keys, deltas,
raw pointers), ``explain`` (the readable form of a decision).
"""
