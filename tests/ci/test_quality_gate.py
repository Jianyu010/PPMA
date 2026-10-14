"""Coverage for CI quality gate wiring.

These tests intentionally verify the gate contract rather than execute the full
static analysis toolchain.
"""

from pathlib import Path


ROOT = Path(__file__).parents[2]


def test_quality_gate_exists() -> None:
    assert (ROOT / "scripts" / "quality_gate.py").exists()


def test_quality_gate_wires_architecture_and_security() -> None:
    content = (ROOT / "scripts" / "quality_gate.py").read_text()
    assert "architecture_gate.py" in content
    assert "security_gate.py" in content
    assert "lint-imports" in content
    assert "mypy" in content
