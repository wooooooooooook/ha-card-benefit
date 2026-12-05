"""Tests for the panel screen grouping (shared limit groups)."""

from __future__ import annotations

from custom_components.card_benefit import ui_data
from tests.fixtures import make_profile


def family_profiles():
    """Return two family cards and one standalone card."""
    return {
        "family_a": make_profile(slug="family_a", name="본인 카드", group="가족"),
        "family_b": make_profile(slug="family_b", name="가족 카드", group="가족"),
        "solo": make_profile(slug="solo", name="단독 카드", group=""),
    }


def test_group_members_sorted_and_singleton():
    """Cards of a group list together; a lone card is its own group."""
    profiles = family_profiles()
    assert ui_data.group_members(profiles, "family_b") == ["family_a", "family_b"]
    assert ui_data.group_members(profiles, "solo") == ["solo"]
    assert ui_data.group_members(profiles, "missing") == ["missing"]


def test_primary_slug_uses_the_first_group_card():
    """Every member of a group is represented by the same card."""
    profiles = family_profiles()
    assert ui_data.primary_slug(profiles, "family_a") == "family_a"
    assert ui_data.primary_slug(profiles, "family_b") == "family_a"
    assert ui_data.primary_slug(profiles, "solo") == "solo"
    assert ui_data.is_primary(profiles, "family_b") is False
    assert ui_data.is_primary(profiles, "family_a") is True


def test_screen_entries_collapse_a_shared_group():
    """A shared group is one screen; its members are listed once."""
    profiles = family_profiles()
    screens = ui_data.screen_entries(profiles)

    assert [screen["slug"] for screen in screens] == ["family_a", "solo"]
    family = screens[0]
    assert family["shared"] is True
    assert family["group"] == "가족"
    assert [member["slug"] for member in family["members"]] == [
        "family_a",
        "family_b",
    ]
    assert [member["name"] for member in family["members"]] == [
        "본인 카드",
        "가족 카드",
    ]
    assert screens[1]["shared"] is False
    assert screens[1]["members"][0]["slug"] == "solo"


def test_screen_entries_keep_the_configured_order():
    """The selector follows the subentry order, not the slug order."""
    profiles = family_profiles()
    screens = ui_data.screen_entries(profiles, order=["solo", "family_b"])

    assert [screen["slug"] for screen in screens] == ["solo", "family_a"]


def test_group_with_a_single_card_is_not_shared():
    """A group name on one card alone never folds another screen into it."""
    profiles = {
        "only": make_profile(slug="only", name="한 장뿐", group="가족"),
    }
    screens = ui_data.screen_entries(profiles)

    assert len(screens) == 1
    assert screens[0]["shared"] is False
    assert screens[0]["group"] == "가족"


def test_cards_without_a_group_stay_separate():
    """Unrelated cards are never merged into one screen."""
    profiles = {
        "one": make_profile(slug="one", name="첫 카드", group=""),
        "two": make_profile(slug="two", name="둘째 카드", group=""),
    }
    screens = ui_data.screen_entries(profiles)

    assert [screen["slug"] for screen in screens] == ["one", "two"]
    assert all(screen["shared"] is False for screen in screens)
