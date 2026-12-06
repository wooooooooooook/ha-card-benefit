"""The notification time arrives as an epoch from the Companion app."""

from __future__ import annotations

from datetime import UTC, datetime

from custom_components.card_benefit import _parse_post_time

EPOCH_MS = 1_796_539_589_273  # 2026-12-06T06:46:29.273Z (15:46:29 KST)
EXPECTED = datetime(2026, 12, 6, 6, 46, 29, 273000, tzinfo=UTC)


def test_milliseconds_epoch() -> None:
    """The Companion app's post_time (epoch ms) is understood."""
    assert _parse_post_time(EPOCH_MS) == EXPECTED


def test_seconds_epoch() -> None:
    """A plain epoch in seconds is understood too."""
    assert _parse_post_time(EPOCH_MS / 1000) == EXPECTED


def test_iso_string() -> None:
    """An ISO string with an offset keeps its instant."""
    assert _parse_post_time("2026-12-06T15:46:29.273+09:00") == EXPECTED


def test_datetime_passthrough() -> None:
    """A datetime is used as is."""
    assert _parse_post_time(EXPECTED) == EXPECTED


def test_unusable_values() -> None:
    """Missing or malformed values fall back to now, not an exception."""
    for value in (None, "", "not a date", True, object()):
        assert _parse_post_time(value) is None
