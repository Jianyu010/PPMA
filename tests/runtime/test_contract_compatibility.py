from ppma.runtime.contract_compatibility import (
    CompatibilityStatus,
    check_contract_compatibility,
)


def test_patch_upgrade_is_compatible() -> None:
    result = check_contract_compatibility("1.0.0", "1.0.1")
    assert result.status == CompatibilityStatus.COMPATIBLE


def test_major_change_is_rejected() -> None:
    result = check_contract_compatibility("1.0.0", "2.0.0")
    assert result.status == CompatibilityStatus.INCOMPATIBLE
