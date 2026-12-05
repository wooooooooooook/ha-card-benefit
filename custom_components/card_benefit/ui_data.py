"""Panel data helpers.

Cards that share a ``group`` (family cards) share one benefit limit, one
previous-month spend and one set of rules: the group is evaluated once, for the
card whose slug sorts first. The panel therefore shows one screen per group
instead of one screen per card, and the transactions of every member are
listed together with the card that paid. A group can span notification hubs,
so the panel passes the merged profiles of every set-up config entry here.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .models import CardProfile


def group_members(
    profiles: Mapping[str, CardProfile], slug: str
) -> list[str]:
    """Return the cards sharing limits with the given card, sorted by slug."""
    profile = profiles.get(slug)
    if profile is None or not profile.group:
        return [slug]
    members = sorted(
        item_slug
        for item_slug, item in profiles.items()
        if item.group == profile.group
    )
    return members or [slug]


def primary_slug(
    profiles: Mapping[str, CardProfile], slug: str
) -> str:
    """Return the card whose rules are used for a shared limit group."""
    return group_members(profiles, slug)[0]


def is_primary(profiles: Mapping[str, CardProfile], slug: str) -> bool:
    """Return True when the card represents its group in the panel."""
    return primary_slug(profiles, slug) == slug


def screen_entries(
    profiles: Mapping[str, CardProfile],
    order: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """Return one entry per panel screen: a single card or a shared group.

    ``order`` keeps the configured card order; members of a group collapse into
    the group's primary card, so the panel never shows the same shared benefit
    screen twice.
    """
    slugs = list(order) if order is not None else list(profiles)
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()

    for slug in slugs:
        if slug not in profiles:
            continue
        leader = primary_slug(profiles, slug)
        if leader in seen:
            continue
        seen.add(leader)
        profile = profiles[leader]
        members = group_members(profiles, leader)
        entries.append(
            {
                "slug": leader,
                "name": profile.name,
                "brand": profile.brand,
                "group": (profile.group or "").strip(),
                "shared": len(members) > 1,
                "members": [
                    {
                        "slug": member,
                        "name": profiles[member].name,
                        "brand": profiles[member].brand,
                        "holder": profiles[member].holder or "",
                    }
                    for member in members
                ],
            }
        )

    return entries
