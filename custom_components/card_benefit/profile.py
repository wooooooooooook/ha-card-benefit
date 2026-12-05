"""Home Assistant adapter around the pure card profile builder."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from homeassistant.config_entries import ConfigSubentry

from .builder import build_profile as _build_profile
from .builder import matches_card
from .models import CardProfile

# The benefit rules (day/time windows, monthly reset, Plan Day) are defined in
# Korean local time, so they must not follow an unrelated HA timezone.
KST = ZoneInfo("Asia/Seoul")


def build_profile(subentry: ConfigSubentry) -> CardProfile:
    """Build a runtime card profile from a config subentry."""
    return _build_profile(subentry.data, KST)


__all__ = ["build_profile", "matches_card"]
