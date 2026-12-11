"""Build card profiles from stored config data.

This module has no Home Assistant imports so the parser, period and rule engine
can be unit tested without a running Home Assistant instance.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import time, tzinfo
from typing import Any

from . import exchange, parser, presets
from .const import (
    CONF_BILLING_DAY,
    CONF_BRAND,
    CONF_CARD_KIND,
    CONF_CARD_REF,
    CONF_CATEGORY_OVERRIDES,
    CONF_DETECT_KEYWORDS,
    CONF_EXCLUDE_KEYWORDS,
    CONF_EXCLUSIONS,
    CONF_FX_MARKUP_PCT,
    CONF_GROUP,
    CONF_HOLDER,
    CONF_NAME,
    CONF_PLAN_DAY,
    CONF_PRODUCT,
    CONF_REGISTERED_MONTH,
    CONF_RESET_BASIS,
    CONF_SERVICES,
    CONF_SLUG,
    CONF_TEMPLATE,
    CONF_TEMPLATE_ID,
    CONF_TIERS,
    CONF_TRANSIT_TYPE,
    RESET_BASIS_CALENDAR,
    TRANSIT_MOBILE,
)
from .models import Area, CardProfile, Service, Tier


def _parse_time(value: Any) -> time | None:
    """Parse a stored ``HH:MM`` window boundary."""
    if not value:
        return None
    try:
        return time.fromisoformat(str(value))
    except ValueError:
        return None


def _area(data: Mapping[str, Any]) -> Area:
    """Build a benefit area from stored data."""
    weekdays = data.get("weekdays")
    channels = data.get("channels")
    merchants = data.get("merchants") or ()
    if isinstance(merchants, str):
        # The JSON editor is typed by hand, so a comma separated string is read
        # the same way the panel reads the other keyword fields.
        merchants = merchants.split(",")
    return Area(
        id=str(data.get("id", "")),
        name=str(data.get("name", data.get("id", ""))),
        rate=float(data.get("rate", 0) or 0),
        fixed_amount=(
            float(data["fixed_amount"]) if data.get("fixed_amount") is not None else None
        ),
        per_txn_cap=(
            float(data["per_txn_cap"]) if data.get("per_txn_cap") is not None else None
        ),
        min_amount=(
            float(data["min_amount"]) if data.get("min_amount") is not None else None
        ),
        daily_count=(
            int(data["daily_count"]) if data.get("daily_count") is not None else None
        ),
        monthly_count=(
            int(data["monthly_count"]) if data.get("monthly_count") is not None else None
        ),
        start=_parse_time(data.get("start")),
        end=_parse_time(data.get("end")),
        weekdays=frozenset(int(day) for day in weekdays) if weekdays else None,
        channels=frozenset(str(item) for item in channels) if channels else None,
        categories=frozenset(str(item) for item in data.get("categories", ())),
        exclude_keywords=tuple(str(item) for item in data.get("exclude_keywords", ())),
        merchants=tuple(
            str(item).strip() for item in merchants if str(item).strip()
        ),
        priority=int(data.get("priority", 0) or 0),
    )


def _service(data: Mapping[str, Any]) -> Service:
    """Build a benefit service from stored data."""
    areas: Sequence[Mapping[str, Any]] = data.get("areas", ())
    return Service(
        id=str(data.get("id", "")),
        name=str(data.get("name", data.get("id", ""))),
        areas=tuple(_area(area) for area in areas),
    )


def _tier(data: Mapping[str, Any]) -> Tier:
    """Build a previous-month spend tier from stored data."""
    limits = data.get("limits") or {}
    return Tier(
        min_spend=float(data.get("min_spend", 0) or 0),
        limits={str(key): float(value) for key, value in limits.items()},
        monthly_cap=float(data.get("monthly_cap", 0) or 0),
        reward=float(data.get("reward", 0) or 0),
    )


def build_profile(
    data: Mapping[str, Any], timezone: tzinfo | None = None
) -> CardProfile:
    """Build a runtime card profile from stored card data."""
    brand = data.get(CONF_BRAND)
    template_id = str(data.get(CONF_TEMPLATE_ID, presets.TEMPLATE_SHINHAN))

    detect = data.get(CONF_DETECT_KEYWORDS)
    if not detect:
        detect = presets.detect_keywords(brand)

    services = presets.migrate_services(
        data.get(CONF_SERVICES) or presets.SERVICES
    )
    tiers = data.get(CONF_TIERS) or presets.TIERS
    exclusions = data.get(CONF_EXCLUSIONS) or presets.EXCLUSIONS

    return CardProfile(
        slug=str(data[CONF_SLUG]),
        name=str(data.get(CONF_NAME, data[CONF_SLUG])),
        brand=brand,
        product=data.get(CONF_PRODUCT) or "Discount Plan+",
        card_ref=data.get(CONF_CARD_REF),
        kind=data.get(CONF_CARD_KIND),
        holder=data.get(CONF_HOLDER),
        group=data.get(CONF_GROUP) or None,
        billing_day=int(data.get(CONF_BILLING_DAY, 1) or 1),
        reset_basis=str(data.get(CONF_RESET_BASIS, RESET_BASIS_CALENDAR)),
        transit_type=str(data.get(CONF_TRANSIT_TYPE, TRANSIT_MOBILE)),
        registered_month=data.get(CONF_REGISTERED_MONTH) or None,
        plan_day=bool(data.get(CONF_PLAN_DAY, True)),
        fx_markup_pct=exchange.clamp_markup(data.get(CONF_FX_MARKUP_PCT)),
        timezone=timezone,
        template_id=template_id,
        template=data.get(CONF_TEMPLATE) or None,
        detect_keywords=tuple(str(item) for item in detect),
        exclude_keywords=tuple(
            str(item) for item in data.get(CONF_EXCLUDE_KEYWORDS, ())
        ),
        tiers=tuple(_tier(item) for item in tiers),
        services=tuple(_service(item) for item in services),
        exclusions=tuple(dict(item) for item in exclusions),
        category_overrides={
            str(key): [str(item) for item in value]
            for key, value in (data.get(CONF_CATEGORY_OVERRIDES) or {}).items()
        },
    )


def matches_card(profile: CardProfile, message: str) -> bool:
    """Return True when a notification belongs to the card.

    Every detection keyword must be present, no exclusion keyword may be
    present, and the card identifier (last four digits, a masked pattern or a
    card name such as "the Green") must match.
    """
    text = parser.normalize(message)

    for keyword in profile.exclude_keywords:
        if keyword and keyword.casefold() in text.casefold():
            return False

    for keyword in profile.detect_keywords:
        if keyword and keyword.casefold() not in text.casefold():
            return False

    if profile.card_ref:
        reference = profile.card_ref.strip()
        # Masked references keep the literal characters, so ``1*3*`` matches
        # only the masked digits and ``12x4`` matches any digit at ``x``.
        pattern = reference.replace("*", r"\*")
        pattern = pattern.replace("x", r"\d").replace("X", r"\d")
        if re.search(pattern, text, re.IGNORECASE) is None:
            return False

    return True
