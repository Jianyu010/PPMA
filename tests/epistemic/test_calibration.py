"""Tests for ``ppma.epistemic.calibration``: FixedCalibrator and the Calibrator Protocol."""

import pytest

from ppma.epistemic.calibration import Calibrator, FixedCalibrator
from ppma.epistemic.decisions import CommandDraft


def _draft(
    *,
    type_: str = "calendar.add_block",
    confidence: float = 0.9,
    calibrated: bool = False,
) -> CommandDraft:
    return CommandDraft(
        target="calendar",
        type=type_,
        args={},
        confidence=confidence,
        calibrated=calibrated,
        rationale="why",
    )


def test_calibrated_draft_passes_confidence_through_unchanged() -> None:
    calibrator = FixedCalibrator(default=0.5)
    assert calibrator.calibrate(_draft(confidence=0.9, calibrated=True)) == 0.9


def test_uncalibrated_draft_gets_the_fixed_default() -> None:
    calibrator = FixedCalibrator(default=0.5)
    assert calibrator.calibrate(_draft(confidence=0.9, calibrated=False)) == 0.5


def test_uncalibrated_draft_gets_its_per_type_value() -> None:
    calibrator = FixedCalibrator(default=0.5, per_type={"calendar.add_block": 0.7})
    assert calibrator.calibrate(_draft(confidence=0.9, calibrated=False)) == 0.7


def test_per_type_value_is_ignored_for_calibrated_draft() -> None:
    calibrator = FixedCalibrator(default=0.5, per_type={"calendar.add_block": 0.7})
    assert calibrator.calibrate(_draft(confidence=0.9, calibrated=True)) == 0.9


def test_uncalibrated_unknown_type_falls_back_to_default() -> None:
    calibrator = FixedCalibrator(default=0.5, per_type={"other.tool": 0.7})
    assert calibrator.calibrate(_draft(confidence=0.9, calibrated=False)) == 0.5


@pytest.mark.parametrize("value", [0.0, 1.0])
def test_boundary_values_are_accepted(value: float) -> None:
    calibrator = FixedCalibrator(default=value)
    assert calibrator.calibrate(_draft(calibrated=False)) == value


@pytest.mark.parametrize("value", [-0.01, 1.01])
def test_out_of_range_default_is_rejected(value: float) -> None:
    with pytest.raises(ValueError, match="must be in \\[0, 1\\]"):
        FixedCalibrator(default=value)


def test_out_of_range_per_type_value_is_rejected() -> None:
    with pytest.raises(ValueError, match="must be in \\[0, 1\\]"):
        FixedCalibrator(per_type={"calendar.add_block": 1.5})


def test_fixed_calibrator_satisfies_the_protocol() -> None:
    calibrator: Calibrator = FixedCalibrator(default=0.5)
    assert calibrator.calibrate(_draft(calibrated=False)) == 0.5
