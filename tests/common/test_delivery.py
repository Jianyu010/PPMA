"""Target identity and the owner's activation rules (ppma.common.delivery, ADR-0053, #2227)."""

from __future__ import annotations

import pytest

from ppma.common.delivery import PromotionPolicy, PromotionRules, canonical_target


def test_a_scheme_folds_for_every_target_and_only_github_folds_below_it() -> None:
    """A scheme carries no case; a mail path does, so two paths stay two publications (#2211 F8)."""
    assert canonical_target("GitHub://Owner/Repo") == "github://owner/repo"
    assert canonical_target("Mail://Owner/Inbox") == "mail://Owner/Inbox", "a path keeps its case"
    assert canonical_target("github://owner/repo?base=release") == (
        "github://owner/repo?base=release"
    ), "a base query names a different revision, so it is not folded away"
    assert canonical_target("no-scheme") == "no-scheme"


def test_a_whole_target_rule_wins_over_its_scheme_rule() -> None:
    rules = PromotionRules.of({"github": "ask", "github://owner/repo": "auto", "mail": "never"})

    assert rules.for_target("github://owner/repo") is PromotionPolicy.AUTO
    assert rules.for_target("GitHub://Owner/Repo") is PromotionPolicy.AUTO, "one canonical rule"
    assert rules.for_target("github://owner/other") is PromotionPolicy.ASK
    assert rules.for_target("mail://owner/inbox") is PromotionPolicy.NEVER


def test_a_repository_rule_decides_any_base_of_it_and_a_base_rule_more() -> None:
    """A base refines the revision, not the destination, so a repair delivery is the same repo."""
    rules = PromotionRules.of(
        {
            "github://owner/repo": "auto",
            "github://owner/repo?base=release": "never",
            "mail://owner/inbox?thread=1": "never",
        }
    )

    assert rules.for_target("github://owner/repo?base=release") is PromotionPolicy.NEVER
    assert rules.for_target("github://owner/repo?base=main") is PromotionPolicy.AUTO
    assert rules.for_target("github://Owner/Repo?base=main") is PromotionPolicy.AUTO
    assert rules.for_target("mail://owner/inbox?thread=2") is PromotionPolicy.ASK, (
        "only GitHub folds a base away, as the Runtime's own identity does"
    )


def test_an_unnamed_target_asks() -> None:
    """Nothing activates on its own until the owner names the target or its scheme."""
    assert PromotionRules.of({}).for_target("github://owner/repo") is PromotionPolicy.ASK
    assert not PromotionRules.of({}), "no rule was named"
    assert PromotionRules.of({"github": "ask"}), "a named rule is not empty"


def test_rules_refuse_a_selector_that_names_nothing() -> None:
    with pytest.raises(ValueError, match="scheme or a target"):
        PromotionRules.of({"not a selector!": "auto"})
    with pytest.raises(ValueError, match="names no target"):
        PromotionRules.of({"github://": "auto"})
    with pytest.raises(ValueError, match="names no target"):  # a query alone names no target
        PromotionRules.of({"github://?base=main": "auto"})
    with pytest.raises(ValueError, match="scheme or a target"):
        PromotionRules.of({"://owner/repo": "auto"})
    with pytest.raises(ValueError, match="scheme or a target"):
        PromotionRules.of({"two words://owner/repo": "auto"})
    with pytest.raises(ValueError, match="must be auto, ask or never"):
        PromotionRules.of({"github": "alway"})


@pytest.mark.parametrize(
    "selector",
    [
        "github:// owner/repo",  # a URI carries no space
        "github://owner /repo",  # nor one inside the path
        "github://owner/repo?base",  # a bare query name names no revision
        "github://owner/repo?base=",  # nor an empty one
        "github://owner/repo?",
    ],
)
def test_rules_refuse_a_target_no_record_can_have(selector: str) -> None:
    """A rule that can never match would read as ``ask`` — the failure this validation prevents."""
    with pytest.raises(ValueError, match=r"space|query is name=value"):
        PromotionRules.of({selector: "auto"})


def test_a_policy_reads_in_any_case() -> None:
    """A setting cannot be stricter in a file than in a variable (F4)."""
    rules = PromotionRules.of({"GitHub": "AUTO", "mail": " Never "})

    assert rules.for_target("github://owner/repo") is PromotionPolicy.AUTO
    assert rules.for_target("mail://owner/inbox") is PromotionPolicy.NEVER


def test_rules_refuse_two_selectors_that_fold_into_one() -> None:
    """File order would silently decide the owner's activation, so the rules do not allow it."""
    with pytest.raises(ValueError, match="two promotion rules name one selector"):
        PromotionRules.of({"github": "ask", "GitHub": "auto"})
    with pytest.raises(ValueError, match="two promotion rules name one selector"):
        PromotionRules.of({"github://owner/repo": "ask", "GitHub://Owner/Repo": "auto"})
