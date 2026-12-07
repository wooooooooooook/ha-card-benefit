"""The runtime prices a foreign approval and reprices it when a rate arrives."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from homeassistant.util import dt as dt_util

from custom_components.card_benefit import CardBenefitRuntime, exchange
from custom_components.card_benefit.const import DOMAIN
from custom_components.card_benefit.registry import CardBenefitRegistry
from tests.fixtures import KST, NOW, SAMPLE_SHINHAN_FOREIGN_USD, card_data

CARD = "shinhan_0330"
MESSAGE = SAMPLE_SHINHAN_FOREIGN_USD
POSTED_AT = datetime(2026, 12, 7, 0, 10, tzinfo=KST)


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    """Pin the clock so the parsed December transaction stays current."""
    moment = NOW.astimezone(dt_util.UTC).replace(tzinfo=None)
    monkeypatch.setattr(dt_util, "utcnow", lambda: moment.replace(tzinfo=dt_util.UTC))


class Bus:
    """Collect the fired events."""

    def __init__(self) -> None:
        self.events = []

    def async_fire(self, event_type, data=None) -> None:
        self.events.append((event_type, data))


class Hass:
    """The Home Assistant surface the runtime needs, without a task runner.

    ``async_create_task`` is intentionally absent so setup does not start a
    real network refresh; the test calls the refresh itself.
    """

    def __init__(self, entries) -> None:
        self.data = {}
        self.bus = Bus()
        self._entries = list(entries)
        self.config_entries = SimpleNamespace(
            async_entries=lambda domain: self._entries
        )


def make_entry():
    """Return a hub entry with the test card."""
    subentry = SimpleNamespace(
        subentry_type="card",
        subentry_id="entry_card",
        data=card_data(slug=CARD, card_ref="0330"),
    )
    return SimpleNamespace(
        entry_id="entry",
        title="본인",
        data={},
        options={},
        subentries={subentry.subentry_id: subentry},
        runtime_data=None,
    )


async def setup_runtime() -> CardBenefitRuntime:
    """Set up one hub the way ``async_setup_entry`` does."""
    entry = make_entry()
    hass = Hass([entry])
    registry = CardBenefitRegistry(hass)
    hass.data.setdefault(DOMAIN, {})["registry"] = registry
    runtime = CardBenefitRuntime(hass, entry, registry)
    registry.async_register(runtime)
    await runtime.async_setup()
    entry.runtime_data = runtime
    return runtime


async def test_foreign_approval_is_priced_and_repriced(monkeypatch):
    """The fallback price is replaced once a fetched rate table arrives."""
    runtime = await setup_runtime()

    await runtime.async_parse_message(CARD, MESSAGE, posted_at=POSTED_AT)
    stored = runtime.ledger(CARD)[-1]
    assert stored.foreign is True
    assert stored.amount == 20.88
    assert stored.krw_base_amount == 29_232
    assert stored.krw_amount == 29_869
    assert stored.fx_markup_pct == 2.18
    assert stored.exchange_rate == 1400.0
    assert stored.exchange_rate_source == "fallback"

    async def fake_refresh(_hass, *, force: bool = False) -> bool:
        exchange.set_table(
            exchange.RateTable({"KRW": 1.0, "USD": 1500.0}, datetime.now(UTC), "api")
        )
        return True

    monkeypatch.setattr(exchange, "async_refresh", fake_refresh)
    await runtime._async_refresh_exchange_rates()

    repriced = runtime.ledger(CARD)[-1]
    assert repriced.krw_base_amount == 31_320
    assert repriced.krw_amount == 32_003
    assert repriced.fx_markup_pct == 2.18
    assert repriced.exchange_rate == 1500.0
    assert repriced.exchange_rate_source == "api"


async def test_a_refresh_without_an_answer_keeps_the_stored_rate(monkeypatch):
    """An offline provider never changes or drops the stored price."""
    runtime = await setup_runtime()
    await runtime.async_parse_message(CARD, MESSAGE, posted_at=POSTED_AT)

    async def no_refresh(_hass, *, force: bool = False) -> bool:
        return False

    monkeypatch.setattr(exchange, "async_refresh", no_refresh)
    await runtime._async_refresh_exchange_rates()

    stored = runtime.ledger(CARD)[-1]
    assert stored.krw_amount == 29_869
    assert stored.exchange_rate_source == "fallback"
