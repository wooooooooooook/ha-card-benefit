"""Data models for the card benefit integration."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, tzinfo
from typing import Any

from . import channels, exchange
from .const import DEFAULT_FX_MARKUP_PCT

CHANNEL_OFFLINE = channels.CHANNEL_OFFLINE
CHANNEL_APP = channels.CHANNEL_APP
CHANNEL_SMART_ORDER = channels.CHANNEL_SMART_ORDER
CHANNEL_INAPP = channels.CHANNEL_INAPP
CHANNEL_AUTO_PAY = channels.CHANNEL_AUTO_PAY

# A stored tag is an explicit choice of the owner, so it is read before the
# inferred default. "offline" is kept as a tag too: picking the offline store
# in the panel has to survive the inference that would otherwise add in-app.
_CHANNEL_TAGS = (
    CHANNEL_AUTO_PAY,
    CHANNEL_INAPP,
    CHANNEL_SMART_ORDER,
    CHANNEL_APP,
    CHANNEL_OFFLINE,
)


@dataclass(slots=True)
class ParsedMessage:
    """The result of parsing a single phone notification."""

    raw: str
    matched: bool
    brand: str | None = None
    card_ref: str | None = None
    amount: float = 0.0
    currency: str = "KRW"
    # Won value of a foreign amount and the rate it was computed with.
    krw_amount: float | None = None
    exchange_rate: float | None = None
    exchange_rate_source: str | None = None
    # 매매기준율 value and the issuer markup that turned it into krw_amount.
    krw_base_amount: float | None = None
    fx_markup_pct: float | None = None
    foreign: bool = False
    country: str | None = None
    cancelled: bool = False
    installment_months: int | None = None
    kind: str | None = None
    merchant: str | None = None
    occurred_at: datetime | None = None
    cumulative: float | None = None
    categories: tuple[str, ...] = ()
    # The channel inferred from the message; a channel the owner picked is
    # stored as a tag on the transaction instead.
    channel: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        """Return True when the message was parsed successfully."""
        return self.matched and self.error is None

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON serialisable representation."""
        return {
            "matched": self.matched,
            "brand": self.brand,
            "card_ref": self.card_ref,
            "amount": self.amount,
            "currency": self.currency,
            "krw_amount": self.krw_amount,
            "exchange_rate": self.exchange_rate,
            "exchange_rate_source": self.exchange_rate_source,
            "krw_base_amount": self.krw_base_amount,
            "fx_markup_pct": self.fx_markup_pct,
            "foreign": self.foreign,
            "country": self.country,
            "cancelled": self.cancelled,
            "installment_months": self.installment_months,
            "kind": self.kind,
            "merchant": self.merchant,
            "cumulative": self.cumulative,
            "categories": list(self.categories),
            "occurred_at": self.occurred_at.isoformat() if self.occurred_at else None,
            "channel": self.channel,
            "error": self.error,
        }


@dataclass(slots=True)
class Transaction:
    """A parsed card transaction kept in the integration ledger."""

    id: str
    occurred_at: datetime
    amount: float
    merchant: str
    card_slug: str = ""
    brand: str | None = None
    card_ref: str | None = None
    kind: str | None = None
    installment_months: int | None = None
    currency: str = "KRW"
    foreign: bool = False
    # For a foreign charge: the won equivalent, the rate used (won per unit)
    # and where that rate came from ("api", "fallback", "manual", ...).
    # ``krw_base_amount`` is the 매매기준율 value and ``fx_markup_pct`` the
    # issuer spread and fee that were added to reach ``krw_amount``.
    krw_amount: float | None = None
    exchange_rate: float | None = None
    exchange_rate_source: str | None = None
    krw_base_amount: float | None = None
    fx_markup_pct: float | None = None
    country: str | None = None
    cancelled: bool = False
    is_cancellation: bool = False
    cumulative: float | None = None
    categories: tuple[str, ...] = ()
    tags: set[str] = field(default_factory=set)
    raw: str = ""
    manual: bool = False
    counts_qualifying: bool = True
    # The benefit the card really gave (해외 결제는 청구 금액과 환율이 확정된
    # 뒤에야 알 수 있다). When set, the engine uses it as the discount instead
    # of the rate estimate; the service limit and the monthly cap still clamp
    # it, so a confirmed amount can never exceed what the card would pay.
    confirmed_benefit: float | None = None

    @property
    def channel(self) -> str:
        """Return the payment channel of the purchase.

        A channel tag is an explicit choice and is used as it is. Without one
        the channel is inferred from the merchant, the categories and the raw
        message, and a purchase that fits none of them is a store purchase.
        """
        for tag in _CHANNEL_TAGS:
            if tag in self.tags:
                return tag
        return (
            channels.infer(self.merchant, self.categories, self.raw)
            or CHANNEL_OFFLINE
        )

    @property
    def counts_discount(self) -> bool:
        """Return False when the transaction was cancelled or refunded."""
        return not self.cancelled and not self.is_cancellation

    @property
    def won_amount(self) -> float | None:
        """Return the amount in won, converting a foreign charge.

        A transaction stored before the rate feature has no ``krw_amount``;
        it is valued with the current cached rate instead of being dropped.
        A currency no rate table knows returns None.
        """
        if not self.foreign:
            return self.amount
        if self.krw_amount is not None:
            return self.krw_amount
        return exchange.convert(self.amount, self.currency).krw_amount

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON serialisable representation."""
        return {
            "id": self.id,
            "occurred_at": self.occurred_at.isoformat(),
            "amount": self.amount,
            "merchant": self.merchant,
            "channel": self.channel,
            "card_slug": self.card_slug,
            "brand": self.brand,
            "card_ref": self.card_ref,
            "kind": self.kind,
            "installment_months": self.installment_months,
            "currency": self.currency,
            "foreign": self.foreign,
            "krw_amount": self.krw_amount,
            "exchange_rate": self.exchange_rate,
            "exchange_rate_source": self.exchange_rate_source,
            "krw_base_amount": self.krw_base_amount,
            "fx_markup_pct": self.fx_markup_pct,
            "country": self.country,
            "cancelled": self.cancelled,
            "is_cancellation": self.is_cancellation,
            "cumulative": self.cumulative,
            "categories": list(self.categories),
            "tags": sorted(self.tags),
            "raw": self.raw,
            "manual": self.manual,
            "counts_qualifying": self.counts_qualifying,
            "confirmed_benefit": self.confirmed_benefit,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Transaction":
        """Build a transaction from stored data."""
        return cls(
            id=data["id"],
            occurred_at=datetime.fromisoformat(data["occurred_at"]),
            amount=float(data.get("amount", 0)),
            merchant=data.get("merchant", ""),
            card_slug=data.get("card_slug", ""),
            brand=data.get("brand"),
            card_ref=data.get("card_ref"),
            kind=data.get("kind"),
            installment_months=data.get("installment_months"),
            currency=data.get("currency", "KRW"),
            foreign=bool(data.get("foreign")),
            krw_amount=data.get("krw_amount"),
            exchange_rate=data.get("exchange_rate"),
            exchange_rate_source=data.get("exchange_rate_source"),
            krw_base_amount=data.get("krw_base_amount"),
            fx_markup_pct=data.get("fx_markup_pct"),
            country=data.get("country"),
            cancelled=bool(data.get("cancelled")),
            is_cancellation=bool(data.get("is_cancellation")),
            cumulative=data.get("cumulative"),
            categories=tuple(data.get("categories", ())),
            tags=set(data.get("tags", ())),
            raw=data.get("raw", ""),
            manual=bool(data.get("manual")),
            counts_qualifying=bool(data.get("counts_qualifying", True)),
            confirmed_benefit=(
                None
                if data.get("confirmed_benefit") is None
                else float(data["confirmed_benefit"])
            ),
        )


@dataclass(slots=True)
class Area:
    """A benefit area (영역) inside a service."""

    id: str
    name: str
    rate: float = 0.0
    fixed_amount: float | None = None
    per_txn_cap: float | None = None
    min_amount: float | None = None
    daily_count: int | None = None
    monthly_count: int | None = None
    start: time | None = None
    end: time | None = None
    weekdays: frozenset[int] | None = None
    channels: frozenset[str] | None = None
    categories: frozenset[str] = frozenset()
    exclude_keywords: tuple[str, ...] = ()
    # The stores the area pays for. An empty tuple means every merchant of the
    # category, which is how every area behaved before the field existed; a
    # listed area (the Time Plan cafe) applies only where the merchant name
    # contains one of the entries, so classifying a shop as the category by
    # hand cannot earn a benefit the card never pays.
    merchants: tuple[str, ...] = ()
    priority: int = 0

    def time_allowed(self, local_time: time) -> bool:
        """Return True when the area schedule covers the given time.

        The official table writes a window as "07시 00분부터 15시 00분까지", so
        a purchase at the closing minute still belongs to the window.
        """
        if self.start is None or self.end is None:
            return True
        if self.start <= self.end:
            return self.start <= local_time <= self.end
        return local_time >= self.start or local_time <= self.end

    def weekday_allowed(self, weekday: int) -> bool:
        """Return True when the area applies on the given weekday."""
        return self.weekdays is None or weekday in self.weekdays

    def merchant_allowed(self, merchant: str | None) -> bool:
        """Return True when the store is one the area pays for.

        Matching is a case-insensitive substring test on the merchant name, the
        same rule the category dictionary uses, so a branch suffix
        (``스타벅스 강남``) or a smart order label (``스타벅스 사이렌오더``) still
        matches the brand.
        """
        if not self.merchants:
            return True
        name = (merchant or "").casefold()
        return any(
            str(keyword).casefold() in name
            for keyword in self.merchants
            if str(keyword).strip()
        )


@dataclass(slots=True)
class Service:
    """A benefit service (Time/Daily/Monthly/Movie) with its areas."""

    id: str
    name: str
    areas: tuple[Area, ...] = ()

    def area(self, area_id: str) -> Area | None:
        """Return the area with the given id."""
        for area in self.areas:
            if area.id == area_id:
                return area
        return None


@dataclass(slots=True)
class Tier:
    """A previous-month spend tier and the limits it unlocks."""

    min_spend: float
    limits: dict[str, float] = field(default_factory=dict)
    monthly_cap: float = 0.0
    reward: float = 0.0

    def limit_for(self, service_id: str) -> float:
        """Return the monthly limit for a service."""
        return float(self.limits.get(service_id, 0.0))


@dataclass(slots=True)
class CardProfile:
    """A card configuration used by the parser and the rule engine."""

    slug: str
    name: str
    brand: str | None = None
    product: str | None = None
    card_ref: str | None = None
    kind: str | None = None
    holder: str | None = None
    group: str | None = None
    billing_day: int = 1
    reset_basis: str = "calendar"
    transit_type: str = "mobile"
    registered_month: str | None = None
    plan_day: bool = True
    # 전신환매도율 spread + overseas fees added to a foreign approval.
    fx_markup_pct: float = DEFAULT_FX_MARKUP_PCT
    timezone: tzinfo | None = None
    template_id: str = "shinhan"
    template: str | None = None
    detect_keywords: tuple[str, ...] = ()
    exclude_keywords: tuple[str, ...] = ()
    tiers: tuple[Tier, ...] = ()
    services: tuple[Service, ...] = ()
    exclusions: tuple[dict[str, Any], ...] = ()
    category_overrides: dict[str, list[str]] = field(default_factory=dict)

    def service(self, service_id: str) -> Service | None:
        """Return the service with the given id."""
        for service in self.services:
            if service.id == service_id:
                return service
        return None

    def tier_for(self, spend: float) -> Tier:
        """Return the highest tier reached with the given previous spend."""
        selected = self.tiers[0] if self.tiers else Tier(min_spend=0)
        for tier in sorted(self.tiers, key=lambda item: item.min_spend):
            if spend >= tier.min_spend:
                selected = tier
        return selected


@dataclass(frozen=True, slots=True)
class Period:
    """A benefit period window (inclusive dates)."""

    key: str
    start: date
    end: date

    def contains(self, day: date) -> bool:
        """Return True when the date falls inside the period."""
        return self.start <= day <= self.end
