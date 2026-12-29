# Copyright (c) 2026 Filip Marić. See LICENCE.
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from lib.timetable_common import split_composite_group


MODULE_TOKENS = {"a", "af", "i", "l", "lm", "m", "p", "r", "s"}


def test_module_tokens_prefer_af_and_lm_and_reject_mlm():
    atoms = {"4af", "4a", "4f", "5m", "5l", "5lm"}

    assert split_composite_group("4af", atoms, MODULE_TOKENS) == ("4af",)
    assert split_composite_group("5lm", atoms, MODULE_TOKENS) == ("5lm",)
    assert split_composite_group("5mlm", atoms, MODULE_TOKENS) == ("5m", "5lm")


def test_repeated_year_prefix_is_not_a_special_case():
    atoms = {"4i", "4r", "4m", "4af"}

    assert split_composite_group("4irm", atoms, MODULE_TOKENS) == (
        "4i",
        "4r",
        "4m",
    )
    assert split_composite_group("4af", atoms, MODULE_TOKENS) == ("4af",)


def test_unknown_or_ambiguous_group_is_left_for_review():
    assert split_composite_group("5mmlk", {"5m", "5l", "5lm"}, MODULE_TOKENS) is None
    assert split_composite_group(
        "5ммлк", set(), MODULE_TOKENS, aliases={"5mmlk": ("5m", "5l", "5lm")}
    ) == ("5m", "5l", "5lm")


def test_accreditation_and_subgroup_suffixes():
    atoms = {"3p", "3s", "3l", "3l15", "3r", "3r15", "4m", "4p", "4r15"}
    assert split_composite_group("3psl15", atoms, MODULE_TOKENS) == (
        "3p", "3s", "3l15",
    )
    assert split_composite_group("3r153r22a", atoms, MODULE_TOKENS) == (
        "3r15", "3r22a",
    )
    assert split_composite_group("3r4p224mpr15", atoms, MODULE_TOKENS) == (
        "3r", "4p22", "4m", "4p", "4r15",
    )
    assert split_composite_group("4af", {"4a", "4f"}, MODULE_TOKENS) == ("4af",)


def test_shared_prefixes_and_repeated_years_are_supported():
    atoms = {
        "1o1",
        "1o2",
        "1o3",
        "1o4",
        "2m",
        "2p",
        "3l",
        "3r",
        "3s",
        "4r",
        "4s",
    }
    assert split_composite_group("1o12", atoms, MODULE_TOKENS | {"o"}) == (
        "1o1",
        "1o2",
    )
    assert split_composite_group("1o34", atoms, MODULE_TOKENS | {"o"}) == (
        "1o3",
        "1o4",
    )
    assert split_composite_group("2mp3l4sr", atoms, MODULE_TOKENS) == (
        "2m",
        "2p",
        "3l",
        "4s",
        "4r",
    )
    assert split_composite_group("2p3rs", atoms, MODULE_TOKENS) == (
        "2p",
        "3r",
        "3s",
    )


def test_fixed_catalog_splits_without_database_atoms():
    aliases = {"5mmlk": ("5m", "5l", "5lm"), "5mlk": ("5l", "5lm")}
    assert split_composite_group("1o12", set(), MODULE_TOKENS, aliases=aliases) == (
        "1o1", "1o2"
    )
    assert split_composite_group("2mp3l4sr", set(), MODULE_TOKENS, aliases=aliases) == (
        "2m", "2p", "3l", "4s", "4r"
    )
    assert split_composite_group("5imrsp", set(), MODULE_TOKENS, aliases=aliases) == (
        "5i", "5m", "5r", "5s", "5p"
    )
    assert split_composite_group("5mlk", set(), MODULE_TOKENS, aliases=aliases) == (
        "5l", "5lm"
    )
