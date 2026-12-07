"""Tests for the exchange rate cache behind foreign card transactions."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from custom_components.card_benefit import exchange, parser
from tests.fixtures import KST, SAMPLE_SHINHAN_FOREIGN_USD


class FakeResponse:
    """One provider answer."""

    def __init__(self, status: int, payload: object) -> None:
        self.status = status
        self.payload = payload

    async def json(self, **kwargs):
        """Return the prepared JSON body."""
        return self.payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> bool:
        return False


class FakeSession:
    """Answer each request with the next prepared result."""

    def __init__(self, results) -> None:
        self.results = list(results)
        self.requested: list[str] = []

    def get(self, url, **kwargs):
        self.requested.append(url)
        result = self.results.pop(0) if self.results else ValueError("no provider")
        if isinstance(result, Exception):
            raise result
        return result


def test_fallback_table_prices_a_dollar_charge_in_won():
    """20.88 USD is 29,232 won at the built-in rate, 29,869 with the markup."""
    conversion = exchange.convert(20.88, "USD")

    assert conversion.base_krw_amount == 29_232
    assert conversion.krw_amount == 29_869
    assert conversion.markup_pct == 2.18
    assert conversion.markup_applied is True
    assert conversion.rate == 1400.0
    assert conversion.source == "fallback"


def test_the_markup_can_be_turned_off_or_made_fit_visa():
    """A card can price the plain 매매기준율 or the Visa fee instead."""
    assert exchange.convert(20.88, "USD", markup_pct=0).krw_amount == 29_232
    assert exchange.convert(20.88, "USD", markup_pct=2.28).krw_amount == 29_898
    # A broken or absurd setting falls back to the default / the ceiling.
    assert exchange.clamp_markup(None) == 2.18
    assert exchange.clamp_markup("") == 2.18
    assert exchange.clamp_markup("n/a") == 2.18
    assert exchange.clamp_markup(-1) == 0.0
    assert exchange.clamp_markup(999) == exchange.MAX_MARKUP_PCT


def test_won_is_not_marked_up():
    """Only a foreign amount carries the issuer spread and fees."""
    conversion = exchange.convert(8_700, "KRW", markup_pct=2.18)

    assert conversion.krw_amount == 8_700
    assert conversion.markup_pct == 0
    assert conversion.markup_applied is False


def test_won_is_not_converted():
    """A won amount is already the value the limits are measured in."""
    conversion = exchange.convert(8_700, "KRW")

    assert conversion.krw_amount == 8_700
    assert conversion.rate == 1.0
    assert conversion.source == "krw"


def test_unknown_currency_is_not_guessed():
    """A currency without a rate returns no won amount instead of raising."""
    conversion = exchange.convert(1_000, "TRY")

    assert conversion.krw_amount is None
    assert conversion.rate is None
    assert conversion.source is None


def test_conversion_never_raises():
    """A broken amount or currency is answered with an empty conversion."""
    assert exchange.convert("n/a", "USD").krw_amount is None
    assert exchange.convert(10, None).krw_amount == 10


def test_cached_table_replaces_the_fallback_and_ignores_the_ttl():
    """A fetched table is used until the next fetch replaces it."""
    exchange.set_table(
        exchange.RateTable({"KRW": 1.0, "USD": 1500.0}, datetime.now(UTC), "api")
    )

    assert exchange.convert(10, "USD").krw_amount == 15_327
    assert exchange.cache_is_fresh() is True
    assert exchange.cache_is_fresh(datetime.now(UTC) + timedelta(hours=7)) is False
    # Even past the TTL the fetched rate stays in use; the TTL only decides
    # when the next fetch happens.
    assert exchange.convert(10, "USD").krw_amount == 15_327


def test_parser_uses_the_cached_rate():
    """A notification parsed while a fetched table is cached uses it."""
    exchange.set_table(
        exchange.RateTable({"KRW": 1.0, "USD": 1500.0}, datetime.now(UTC), "api")
    )

    parsed = parser.parse_message(
        SAMPLE_SHINHAN_FOREIGN_USD,
        posted_at=datetime(2026, 12, 7, 0, 10, tzinfo=KST),
    )

    assert parsed.krw_amount == 32_003
    assert parsed.exchange_rate == 1500.0
    assert parsed.exchange_rate_source == "api"


def test_fetch_inverts_the_first_provider():
    """open.er-api.com answers 1 KRW = N currency; the table is won per unit."""
    session = FakeSession(
        [
            FakeResponse(
                200,
                {
                    "result": "success",
                    "base_code": "KRW",
                    "rates": {"USD": 0.0007, "JPY": 0.107},
                },
            )
        ]
    )

    table = asyncio.run(exchange.async_fetch(session))

    assert table is not None
    assert table.source == "api"
    assert round(table.rates["USD"], 4) == 1428.5714
    assert round(table.rates["JPY"], 4) == 9.3458
    assert len(session.requested) == 1


def test_fetch_falls_back_to_the_next_provider():
    """A failing or broken provider does not stop the next one."""
    session = FakeSession(
        [
            ValueError("broken payload"),
            FakeResponse(200, {"krw": {"USD": 0.0008, "EUR": 0.0006}}),
        ]
    )

    table = asyncio.run(exchange.async_fetch(session))

    assert table is not None
    assert round(table.rates["USD"], 2) == 1250.0
    assert len(session.requested) == 2


def test_fetch_rejects_an_implausible_table():
    """A payload quoted the other way round must not reprice everything."""
    session = FakeSession(
        [FakeResponse(200, {"rates": {"USD": 1400.0}})]  # 1 KRW = 1400 USD? no
    )

    table = asyncio.run(exchange.async_fetch(session))

    assert table is None


def test_fetch_returns_none_when_every_provider_fails():
    """No network and no usable answer leaves the cache untouched."""
    session = FakeSession(
        [ValueError("offline"), TimeoutError("slow"), FakeResponse(500, {})]
    )

    table = asyncio.run(exchange.async_fetch(session))

    assert table is None
    assert len(session.requested) == 3
    assert exchange.current_table().source == "fallback"
