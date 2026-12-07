"""Exchange rates for foreign card transactions.

A foreign approval arrives as an amount in its own currency, but every benefit
limit and the previous-month spend are measured in won. The integration
therefore turns the foreign amount into won with a free, unauthenticated rate
API, cached in memory for six hours so a notification never waits for the
network.

The network is always optional: until the first successful fetch - and when
every provider is unreachable - a built-in table of major currencies keeps the
integration working offline and in tests.

The free providers quote the 매매기준율 (the mid rate), while the issuer bills
the 전신환매도율 (the selling rate for outgoing transfers) plus its overseas
fees. Shinhan charges roughly +1.0% for the selling-rate spread, +1.0% (Master)
or +1.1% (Visa) for the international brand and +0.18% for its own overseas
service fee, so a foreign approval is marked up by ``fx_markup_pct`` (2.18% by
default, per card) to sit close to the real won charge. The markup is applied
here, once, and the resulting won amount is what the ledger keeps.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import aiohttp

from .const import DEFAULT_FX_MARKUP_PCT

_LOGGER = logging.getLogger(__name__)

BASE_CURRENCY = "KRW"
# Rates are fetched at most once per window, so a stream of notifications
# never sends more than a handful of requests a day.
CACHE_TTL = timedelta(hours=6)
REFRESH_INTERVAL = timedelta(hours=6)
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)

# Every supported provider answers with "1 KRW = N <currency>", which is
# inverted into the "won per one unit" table used here.
_PROVIDERS: tuple[tuple[str, str], ...] = (
    ("open.er-api.com", "https://open.er-api.com/v6/latest/KRW"),
    (
        "jsdelivr currency-api",
        "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest"
        "/v1/currencies/krw.json",
    ),
    ("frankfurter.app", "https://api.frankfurter.app/latest?from=KRW"),
)

# Won per one unit of the currency. Round numbers on purpose: they are a
# safety net, not a quote, and the issuer's own rate always decides the bill.
FALLBACK_RATES: dict[str, float] = {
    "KRW": 1.0,
    "USD": 1400.0,
    "JPY": 9.30,
    "EUR": 1640.0,
    "GBP": 1890.0,
    "CNY": 196.0,
    "AUD": 930.0,
    "CAD": 1030.0,
    "HKD": 180.0,
    "SGD": 1090.0,
    "TWD": 44.0,
    "THB": 42.0,
    "VND": 0.055,
    "PHP": 24.0,
    "MYR": 320.0,
    "IDR": 0.088,
    "NZD": 860.0,
    "CHF": 1760.0,
    "MOP": 174.0,
}

SOURCE_FALLBACK = "fallback"
SOURCE_KRW = "krw"
# The won charge was read from the card app after the 전표 was bought, so it is
# the real bill and never recomputed from a rate.
SOURCE_MANUAL = "manual"
# A markup far beyond the card fees would be a typo, not a setting.
MAX_MARKUP_PCT = 50.0


@dataclass(frozen=True, slots=True)
class Conversion:
    """A foreign amount expressed in won.

    ``base_krw_amount`` is the plain 매매기준율 value, ``krw_amount`` the value
    after the issuer's spread and fees, and ``markup_pct`` the percentage that
    was added between the two.
    """

    krw_amount: float | None = None
    rate: float | None = None
    source: str | None = None
    base_krw_amount: float | None = None
    markup_pct: float = 0.0

    @property
    def markup_applied(self) -> bool:
        """Return True when the won amount carries the issuer markup."""
        return self.markup_pct > 0 and self.rate not in (None, 1.0)


@dataclass(frozen=True, slots=True)
class RateTable:
    """A set of rates (won per unit) and where they came from."""

    rates: Mapping[str, float]
    fetched_at: datetime | None = None
    source: str = SOURCE_FALLBACK

    def rate(self, currency: str) -> float | None:
        """Return the won value of one unit of the currency."""
        value = self.rates.get((currency or BASE_CURRENCY).strip().upper())
        if value is None or value <= 0:
            return None
        return float(value)


_table: RateTable | None = None


def fallback_table() -> RateTable:
    """Return the built-in rates used before and without a fetched table."""
    return RateTable(dict(FALLBACK_RATES), None, SOURCE_FALLBACK)


def current_table() -> RateTable:
    """Return the table to convert with.

    A fetched table stays in use after its TTL: a six-hour-old API rate is
    still far closer to the real rate than the built-in fallback. The TTL only
    decides when the next fetch happens.
    """
    return _table or fallback_table()


def cache_is_fresh(now: datetime | None = None) -> bool:
    """Return True while the cached table is younger than the TTL."""
    table = _table
    if table is None or table.fetched_at is None:
        return False
    moment = now or datetime.now(UTC)
    return moment - table.fetched_at < CACHE_TTL


def set_table(table: RateTable | None) -> None:
    """Replace the cached table (used by the refresh and by tests)."""
    global _table
    _table = table


def reset_cache() -> None:
    """Forget the cached table so the next conversion uses the fallback."""
    set_table(None)


def clamp_markup(markup_pct: float | None) -> float:
    """Return a usable markup percentage for a card setting."""
    if markup_pct is None or markup_pct == "":
        return float(DEFAULT_FX_MARKUP_PCT)
    try:
        value = float(markup_pct)
    except (TypeError, ValueError):
        return float(DEFAULT_FX_MARKUP_PCT)
    if value != value:  # NaN
        return float(DEFAULT_FX_MARKUP_PCT)
    return min(max(value, 0.0), MAX_MARKUP_PCT)


def convert(
    amount: float,
    currency: str | None,
    *,
    table: RateTable | None = None,
    markup_pct: float | None = None,
) -> Conversion:
    """Return the won amount of a foreign charge, incl. the issuer markup.

    ``markup_pct`` is the card's 전신환매도율 spread and overseas fees (2.18%
    by default for a Master card); 0 prices the plain 매매기준율. Never raises:
    a currency the table does not know stays unconverted (``krw_amount`` is
    None) instead of being guessed or counted one to one.
    """
    try:
        value = float(amount)
    except (TypeError, ValueError):
        return Conversion()

    code = str(currency or BASE_CURRENCY).strip().upper()
    if code == BASE_CURRENCY:
        return Conversion(value, 1.0, SOURCE_KRW, value, 0.0)

    rates = table or current_table()
    rate = rates.rate(code)
    if rate is None:
        return Conversion(None, None, None)

    markup = clamp_markup(markup_pct)
    base = value * rate
    billed = base * (1 + markup / 100)
    return Conversion(
        float(round(billed)), rate, rates.source, float(round(base)), markup
    )


def _invert(values: Any) -> dict[str, float] | None:
    """Turn ``{"USD": 0.00071}`` (1 KRW) into won per unit."""
    if not isinstance(values, Mapping):
        return None
    rates: dict[str, float] = {BASE_CURRENCY: 1.0}
    for code, value in values.items():
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number <= 0:
            continue
        rate = 1.0 / number
        # A single broken quote must not poison the whole table.
        if 0 < rate <= 1_000_000:
            rates[str(code).upper()] = rate
    if len(rates) <= 1:
        return None
    return rates


def _er_api(payload: Any) -> dict[str, float] | None:
    """Parse open.er-api.com."""
    if not isinstance(payload, Mapping):
        return None
    if payload.get("result") not in (None, "success"):
        return None
    if str(payload.get("base_code") or BASE_CURRENCY).upper() != BASE_CURRENCY:
        return None
    return _invert(payload.get("rates"))


def _currency_api(payload: Any) -> dict[str, float] | None:
    """Parse the fawazahmed0 currency-api."""
    if not isinstance(payload, Mapping):
        return None
    return _invert(payload.get("krw"))


def _frankfurter(payload: Any) -> dict[str, float] | None:
    """Parse frankfurter.app."""
    if not isinstance(payload, Mapping):
        return None
    return _invert(payload.get("rates"))


_PARSERS = (_er_api, _currency_api, _frankfurter)


def _plausible(rates: Mapping[str, float]) -> bool:
    """Reject a table whose anchor rate is clearly not a won rate.

    A provider that answered in the opposite direction, or a proxy page that
    happens to be JSON, would otherwise reprice every foreign charge by four
    orders of magnitude.
    """
    usd = rates.get("USD")
    return usd is None or 500 <= usd <= 5000


async def async_fetch(
    session: aiohttp.ClientSession,
) -> RateTable | None:
    """Fetch a fresh table, trying each provider in turn."""
    for (name, url), parser in zip(_PROVIDERS, _PARSERS, strict=True):
        try:
            async with session.get(url, timeout=REQUEST_TIMEOUT) as response:
                if response.status != 200:
                    _LOGGER.debug(
                        "Exchange rate provider %s answered %s", name, response.status
                    )
                    continue
                payload = await response.json(content_type=None)
        except (
            TimeoutError,
            aiohttp.ClientError,
            ValueError,
        ) as err:
            _LOGGER.debug("Exchange rate provider %s failed: %s", name, err)
            continue

        rates = parser(payload)
        if rates is None or not _plausible(rates):
            _LOGGER.debug("Exchange rate provider %s returned no usable rates", name)
            continue

        _LOGGER.debug(
            "Exchange rates updated from %s (%s currencies)", name, len(rates) - 1
        )
        return RateTable(rates, datetime.now(UTC), "api")

    return None


async def async_refresh(hass: Any, *, force: bool = False) -> bool:
    """Refresh the cached table when it is older than the TTL.

    Returns True when a new table was stored. Failures are swallowed: the
    previous or fallback table stays in use.
    """
    if not force and cache_is_fresh():
        return False

    # Imported lazily so the module stays importable without Home Assistant.
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    session = async_get_clientsession(hass)
    table = await async_fetch(session)
    if table is None:
        _LOGGER.debug("No exchange rate provider answered; keeping current rates")
        return False

    set_table(table)
    return True
