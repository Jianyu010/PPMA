"""Deterministic planners that turn a settled fact into a bounded proposal (#1946).

A planner asks no model: it reads the fact, at most one bounded resource read, and the
proposal it makes is a suggestion the owner confirms, never an automatic write.
"""
