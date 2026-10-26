"""Fault probe: a type error fails mypy (throwaway #805 evidence)."""


def probe() -> int:
    return "three"
