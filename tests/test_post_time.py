"""The notification time arrives as an epoch from the Companion app."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from homeassistant.util import dt as dt_util

from custom_components.card_benefit import (
    CardBenefitRuntime,
    _parse_post_time,
    parser,
)
from custom_components.card_benefit.const import DOMAIN
from custom_components.card_benefit.registry import CardBenefitRegistry
from tests.fixtures import NOW, SAMPLE_SHINHAN_FOREIGN_USD, card_data

EPOCH_MS = 1_796_539_589_273  # 2026-12-06T06:46:29.273Z (15:46:29 KST)
EXPECTED = datetime(2026, 12, 6, 6, 46, 29, 273000, tzinfo=UTC)

CARD = "shinhan_0330"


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


class Bus:
    """Collect the fired events."""

    def __init__(self) -> None:
        self.events = []

    def async_fire(self, event_type, data=None) -> None:
        self.events.append((event_type, data))


class Hass:
    """The Home Assistant surface the runtime needs, without a task runner."""

    def __init__(self, entries) -> None:
        self.data = {}
        self.bus = Bus()
        self._entries = list(entries)
        self.config_entries = SimpleNamespace(
            async_entries=lambda domain: self._entries
        )


async def setup_runtime() -> CardBenefitRuntime:
    """Set up one hub the way ``async_setup_entry`` does."""
    subentry = SimpleNamespace(
        subentry_type="card",
        subentry_id="entry_card",
        data=card_data(slug=CARD, card_ref="0330"),
    )
    entry = SimpleNamespace(
        entry_id="entry",
        title="본인",
        data={},
        options={},
        subentries={subentry.subentry_id: subentry},
        runtime_data=None,
    )
    hass = Hass([entry])
    registry = CardBenefitRegistry(hass)
    hass.data.setdefault(DOMAIN, {})["registry"] = registry
    runtime = CardBenefitRuntime(hass, entry, registry)
    registry.async_register(runtime)
    await runtime.async_setup()
    entry.runtime_data = runtime
    return runtime


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    """Pin the clock so the parsed transaction stays in the current month."""
    moment = NOW.astimezone(dt_util.UTC)
    monkeypatch.setattr(dt_util, "utcnow", lambda: moment)


async def test_epoch_post_time_is_handled() -> None:
    """A notification with an epoch post_time is stored, not dropped."""
    runtime = await setup_runtime()

    handled = await runtime.async_handle_notification(
        SAMPLE_SHINHAN_FOREIGN_USD,
        title="신한카드",
        post_time=EPOCH_MS,
    )

    assert handled is True
    stored = runtime.ledger(CARD)[-1]
    assert stored.amount == 20.88
    occurred = stored.occurred_at.astimezone(UTC)
    assert occurred == datetime(2026, 12, 6, 15, 5, tzinfo=UTC)


async def test_a_failed_parse_leaves_the_notification_retryable(monkeypatch) -> None:
    """A parser crash must not record the fingerprint, so a retry still lands."""
    runtime = await setup_runtime()
    real_parse = parser.parse_message

    def broken_parse(*args, **kwargs):
        raise TypeError("argument must be str")

    monkeypatch.setattr(parser, "parse_message", broken_parse)
    with pytest.raises(TypeError):
        await runtime.async_handle_notification(
            SAMPLE_SHINHAN_FOREIGN_USD,
            title="신한카드",
            post_time=EPOCH_MS,
        )

    monkeypatch.setattr(parser, "parse_message", real_parse)
    handled = await runtime.async_handle_notification(
        SAMPLE_SHINHAN_FOREIGN_USD,
        title="신한카드",
        post_time=EPOCH_MS,
    )

    assert handled is True
    assert runtime.ledger(CARD)[-1].amount == 20.88
