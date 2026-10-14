from pathlib import Path



def test_architecture_gate_script_exists() -> None:
    assert Path("scripts/architecture_gate.py").exists()


def test_quality_gate_script_exists() -> None:
    assert Path("scripts/quality_gate.py").exists()
