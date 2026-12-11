"""Benefit rule engine.

The engine is deliberately a full recompute over the stored ledger instead of
an incremental counter: the official benefit rules depend on the order of
transactions ("영역별 이용 순서대로 적용"), restore limits when a transaction is
cancelled, and double the rate for the first Plan Day transaction. A few hundred
transactions per month make the recompute cheap and always correct.
"""

from __future__ import annotations

import difflib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, tzinfo
from typing import Any

from . import categories, exchange, periods
from .const import TAG_NO_BENEFIT
from .models import Area, CardProfile, Service, Transaction, Tier

CANCEL_WINDOW_DAYS = 7
MERCHANT_MATCH_RATIO = 0.5
PLAN_DAY_SERVICES = frozenset({"time_plan", "daily_plan"})
PLAN_DAY_TIER_GRANT = 400_000


@dataclass(slots=True)
class AreaState:
    """The usage and remaining limits of a benefit area."""

    id: str
    name: str
    service_id: str
    service_name: str
    rate: float
    per_txn_cap: float | None = None
    used_spend: float = 0.0
    discount: float = 0.0
    count_daily: int = 0
    count_monthly: int = 0
    remaining_daily: int | None = None
    remaining_monthly: int | None = None
    spendable: float = 0.0
    spendable_per_transaction: float = 0.0
    eligible_now: bool = False

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON serialisable representation."""
        return {
            "area": self.id,
            "name": self.name,
            "service": self.service_id,
            "rate": self.rate,
            "per_txn_cap": self.per_txn_cap,
            "used_spend": self.used_spend,
            "discount": self.discount,
            "remaining_daily": self.remaining_daily,
            "remaining_monthly": self.remaining_monthly,
            "spendable": self.spendable,
            "spendable_per_transaction": self.spendable_per_transaction,
            "eligible_now": self.eligible_now,
        }


@dataclass(slots=True)
class ServiceState:
    """The benefit usage and remaining monthly benefit limit of a service."""

    id: str
    name: str
    limit: float
    used: float
    remaining: float
    spendable: float
    areas: dict[str, AreaState] = field(default_factory=dict)
    manual_used: float = 0.0
    manual_discount: float = 0.0

    @property
    def detected_discount(self) -> float:
        """Return the discount detected from the transactions."""
        return sum(area.discount for area in self.areas.values())

    @property
    def used_spend(self) -> float:
        """Return the spend that earned the service benefit."""
        return sum(area.used_spend for area in self.areas.values())

    @property
    def discount(self) -> float:
        """Return the discount consumed from the benefit limit."""
        return max(0.0, self.detected_discount + self.manual_discount)

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON serialisable representation."""
        return {
            "service": self.id,
            "name": self.name,
            "limit": self.limit,
            "used": self.used,
            "used_spend": self.used_spend,
            "discount": self.discount,
            "detected_discount": self.detected_discount,
            "manual_discount": self.manual_discount,
            "manual_used": self.manual_used,
            "detected_used": max(0.0, self.used - self.manual_used),
            "remaining": self.remaining,
            "spendable": self.spendable,
            "areas": {key: area.as_dict() for key, area in self.areas.items()},
        }


@dataclass(slots=True)
class CardState:
    """The evaluated benefit state of one card (or card group)."""

    month_key: str
    period_start: date
    period_end: date
    previous_month_spend: float
    tier_min_spend: float
    tier_index: int
    qualified: bool
    reward: float
    month_benefit: float
    month_benefit_limit: float
    month_benefit_remaining: float
    services: dict[str, ServiceState] = field(default_factory=dict)
    discounts: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, Any]] = field(default_factory=list)
    last_transaction: dict[str, Any] | None = None
    previous_month_assumed: bool = False

    @property
    def benefit_rate(self) -> float:
        """Return the percentage of the monthly limit already used."""
        if self.month_benefit_limit <= 0:
            return 0.0
        return round(self.month_benefit * 100 / self.month_benefit_limit, 1)

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON serialisable snapshot for the panel."""
        return {
            "month": self.month_key,
            "period_start": self.period_start.isoformat(),
            "period_end": self.period_end.isoformat(),
            "previous_month_spend": self.previous_month_spend,
            "previous_month_assumed": self.previous_month_assumed,
            "tier_min_spend": self.tier_min_spend,
            "tier_index": self.tier_index,
            "qualified": self.qualified,
            "reward": self.reward,
            "month_benefit": self.month_benefit,
            "month_benefit_limit": self.month_benefit_limit,
            "month_benefit_remaining": self.month_benefit_remaining,
            "benefit_rate": self.benefit_rate,
            "discount_count": len(self.discounts),
            "skipped_count": len(self.skipped),
            "last_transaction": self.last_transaction,
            "services": {
                service_id: service.as_dict()
                for service_id, service in self.services.items()
            },
        }


def _merchant_ratio(first: str, second: str) -> float:
    """Return how similar two merchant names are."""
    if not first or not second:
        return 0.0
    if first == second:
        return 1.0
    if first in second or second in first:
        return 1.0
    return difflib.SequenceMatcher(None, first, second).ratio()


def link_cancellations(
    transactions: Iterable[Transaction],
    *,
    window_days: int = CANCEL_WINDOW_DAYS,
) -> list[Transaction]:
    """Match cancellation messages to their original transaction.

    A cancellation is matched on amount, merchant similarity and time proximity
    and flags the original as cancelled, which restores the consumed limits on
    the next recompute.
    """
    items = list(transactions)
    cancellations = sorted(
        (item for item in items if item.is_cancellation),
        key=lambda item: item.occurred_at,
    )

    for cancel in cancellations:
        best: tuple[float, float, Transaction] | None = None
        cancel_value = cancel.won_amount
        if cancel_value is None:
            continue
        for original in items:
            if original is cancel or original.cancelled or original.is_cancellation:
                continue
            original_value = original.won_amount
            if original_value is None:
                continue
            # Both sides are compared in won, so a foreign approval and its
            # cancellation match even though the stored amount is not won.
            # A foreign pair may have been priced a fraction apart, while won
            # amounts must match to the won.
            tolerance = 1.0
            if original.foreign or cancel.foreign:
                tolerance = max(1.0, original_value * 0.03)
            if abs(original_value - cancel_value) > tolerance:
                continue
            if abs((cancel.occurred_at - original.occurred_at).total_seconds()) > (
                window_days * 86_400
            ):
                continue
            ratio = _merchant_ratio(original.merchant, cancel.merchant)
            if ratio < MERCHANT_MATCH_RATIO:
                continue
            score = (ratio, -abs((cancel.occurred_at - original.occurred_at).total_seconds()))
            if best is None or score > best[:2]:
                best = (*score, original)

        if best is not None:
            best[2].cancelled = True

    return items


def effective_categories(
    profile: CardProfile, transaction: Transaction
) -> tuple[str, ...]:
    """Return the categories a transaction is evaluated with.

    A foreign approval is classified as ``overseas`` even when the merchant
    dictionary does not know the store, so a ledger row stored before that rule
    existed still earns the overseas area. The stored categories are left
    untouched: a merchant the user classified by hand keeps that choice and the
    next recompute reads the same ledger row again.
    """
    return categories.with_overseas(
        transaction.categories,
        currency=transaction.currency,
        country=transaction.country,
        foreign=transaction.foreign,
        merchant=transaction.merchant,
        overrides=profile.category_overrides,
    )


def _exclusion_matches(
    rule: dict[str, Any], transaction: Transaction, values: tuple[str, ...]
) -> bool:
    """Return True when a transaction matches an exclusion rule."""
    tags = {str(tag).casefold() for tag in rule.get("tags", ())}
    if tags and transaction.tags & tags:
        return True

    kinds = rule.get("kinds") or ()
    if kinds and transaction.kind in kinds:
        return True

    merchant = transaction.merchant.casefold()
    if any(str(keyword).casefold() in merchant for keyword in rule.get("keywords", ())):
        return True

    rule_categories = rule.get("categories") or ()
    return bool(rule_categories and set(rule_categories) & set(values))


def exclusion_for(
    profile: CardProfile, transaction: Transaction
) -> dict[str, Any] | None:
    """Return the first exclusion rule matched by the transaction."""
    values = effective_categories(profile, transaction)
    for rule in profile.exclusions:
        if _exclusion_matches(rule, transaction, values):
            return rule
    return None


def _skip_reason(transaction: Transaction) -> str | None:
    """Return why a transaction can never consume a limit, if it cannot."""
    if transaction.cancelled:
        return "취소된 거래"
    if transaction.is_cancellation:
        return "취소 알림"
    amount = transaction.won_amount
    if amount is None:
        return "환율 미확인 (해외 거래)"
    if amount <= 0:
        return "금액 없음"
    return None


def _area_fits(
    area: Area,
    transaction: Transaction,
    local: datetime,
    values: tuple[str, ...],
    *,
    merchant: bool = True,
) -> bool:
    """Return True when an area covers the purchase.

    ``merchant=False`` leaves the area's allowed-merchant list out, which is how
    a purchase that fits an area in every other way is recognised as a store the
    area does not pay for.
    """
    if categories.OVERSEAS in values and categories.OVERSEAS not in area.categories:
        return False
    if area.categories and not (area.categories & set(values)):
        return False
    if area.channels and transaction.channel not in area.channels:
        return False
    if not area.time_allowed(local.time()):
        return False
    if not area.weekday_allowed(local.weekday()):
        return False
    if any(
        keyword.casefold() in transaction.merchant.casefold()
        for keyword in area.exclude_keywords
    ):
        return False
    return not merchant or area.merchant_allowed(transaction.merchant)


def _match_area(
    profile: CardProfile,
    transaction: Transaction,
    local: datetime,
    values: tuple[str, ...] | None = None,
) -> tuple[Service, Area] | None:
    """Return the best matching area for a transaction.

    Areas are compared by priority so a cafe merchant that also carries a
    restaurant category wins the cafe benefit, as the official rules require.

    An overseas approval is settled by the overseas area alone. The official
    table counts 해외 as its own area of the Daily Plan, so a foreign Starbucks
    charge earns the overseas 5% whether it was made in the morning or the
    evening, instead of the cafe 10% during the day and nothing at night.
    """
    best: tuple[Service, Area] | None = None
    if values is None:
        values = effective_categories(profile, transaction)

    for service in profile.services:
        for area in service.areas:
            if not _area_fits(area, transaction, local, values):
                continue
            if best is None or area.priority > best[1].priority:
                best = (service, area)

    return best


def _unlisted_area(
    profile: CardProfile,
    transaction: Transaction,
    local: datetime,
    values: tuple[str, ...] | None = None,
) -> Area | None:
    """Return the area a purchase fits except for its allowed-merchant list.

    The Time Plan cafe pays only at the six chains the table names, so a shop
    classified as ``cafe`` by hand earns nothing there. Naming that area in the
    skip reason explains the zero to the owner instead of a bare 영역 미매칭.
    """
    if values is None:
        values = effective_categories(profile, transaction)
    for service in profile.services:
        for area in service.areas:
            if not area.merchants:
                continue
            if _area_fits(area, transaction, local, values, merchant=False):
                return area
    return None


def previous_month_spend(
    profile: CardProfile,
    transactions: Iterable[Transaction],
    now: datetime,
    tz: tzinfo | None = None,
) -> float:
    """Return the previous-month qualifying spend used for the tier.

    Transactions excluded from the previous-month spend (taxes, utilities,
    insurance, ...) never count. With a physical transit card the transit
    spend of two months ago counts instead, because transit is billed late.
    Foreign purchases count with their converted won amount: the tier is
    measured in won, and the conversion rate is stored with the transaction.
    """
    tz = tz or profile.timezone or now.tzinfo
    start, end = periods.previous_month_bounds(now, tz)
    total = 0.0

    for transaction in transactions:
        if not transaction.counts_discount or not transaction.counts_qualifying:
            continue
        amount = transaction.won_amount
        if amount is None:
            continue
        day = periods.local_date(transaction.occurred_at, tz)
        if not (start <= day <= end):
            continue
        if profile.transit_type == "physical" and "transit" in transaction.categories:
            continue
        rule = exclusion_for(profile, transaction)
        if rule is not None and rule.get("exclude_qualifying"):
            continue
        total += amount

    if profile.transit_type == "physical":
        today = periods.local_date(now, tz)
        transit_start, transit_end = periods.month_bounds(
            periods.add_months(today.replace(day=1), -2)
        )
        for transaction in transactions:
            if "transit" not in transaction.categories:
                continue
            if not transaction.counts_discount:
                continue
            day = periods.local_date(transaction.occurred_at, tz)
            if not (transit_start <= day <= transit_end):
                continue
            rule = exclusion_for(profile, transaction)
            if rule is not None and rule.get("exclude_qualifying"):
                continue
            amount = transaction.won_amount
            if amount is not None:
                total += amount

    return total


def minimum_tier_spend(profile: CardProfile) -> float:
    """Return the lowest previous-month spend that unlocks a benefit."""
    values = [
        tier.min_spend for tier in profile.tiers if tier.min_spend > 0
    ]
    return min(values) if values else 0.0


def _has_previous_month_data(
    profile: CardProfile,
    transactions: Iterable[Transaction],
    now: datetime,
    tz: tzinfo,
) -> bool:
    """Return True when the previous month has any transaction at all.

    Without previous-month data (for example the first month after the
    integration was installed) the tier spend cannot be known. The caller then
    assumes the minimum tier instead of dropping to no benefits.
    """
    start, end = periods.previous_month_bounds(now, tz)
    for transaction in transactions:
        if transaction.occurred_at is None:
            continue
        day = periods.local_date(transaction.occurred_at, tz)
        if start <= day <= end:
            return True

    if profile.transit_type != "physical":
        return False

    # A physical transit card is billed two months late, so transit usage of
    # two months ago is the only previous-month data it can have.
    today = periods.local_date(now, tz)
    transit_start, transit_end = periods.month_bounds(
        periods.add_months(today.replace(day=1), -2)
    )
    for transaction in transactions:
        if "transit" not in transaction.categories:
            continue
        day = periods.local_date(transaction.occurred_at, tz)
        if transit_start <= day <= transit_end:
            return True
    return False


def _spendable(area: Area, remaining: float) -> float:
    """Return how much can still be spent before an area limit runs out."""
    if remaining <= 0:
        return 0.0
    if area.rate > 0:
        return remaining / area.rate
    return remaining


def evaluate(
    profile: CardProfile,
    transactions: Iterable[Transaction],
    now: datetime,
    *,
    group_transactions: Iterable[Transaction] | None = None,
    manual_usage: Mapping[str, float] | None = None,
    manual_benefit: Mapping[str, float] | None = None,
) -> CardState:
    """Evaluate every benefit rule for the current period."""
    tz = profile.timezone or now.tzinfo
    period = periods.current_period(
        now, tz, reset_basis=profile.reset_basis, billing_day=profile.billing_day
    )

    ledger = [transaction for transaction in transactions if transaction.occurred_at]
    ledger = link_cancellations(ledger)
    ledger.sort(key=lambda item: (item.occurred_at, item.id))

    if group_transactions is None:
        group_ledger = ledger
    else:
        group_ledger = link_cancellations(
            [transaction for transaction in group_transactions if transaction.occurred_at]
        )
        group_ledger.sort(key=lambda item: (item.occurred_at, item.id))

    previous_spend = previous_month_spend(profile, group_ledger, now, tz)
    assumed = False
    if not _has_previous_month_data(profile, group_ledger, now, tz):
        minimum = minimum_tier_spend(profile)
        if minimum > 0:
            # The integration cannot know the previous month before it was
            # installed, so assume the minimum qualifying spend rather than
            # showing no benefits at all.
            previous_spend = minimum
            assumed = True

    if profile.registered_month:
        grace_key = periods.shift_month_key(profile.registered_month[:7], 1)
        current_key = periods.month_key(periods.local_date(now, tz))
        # The first-month grace applies only during the month after the card
        # was registered, not to every following month.
        if current_key == grace_key:
            previous_spend = max(previous_spend, PLAN_DAY_TIER_GRANT)

    tier = profile.tier_for(previous_spend)
    tier_index = profile.tiers.index(tier) if profile.tiers else 0

    service_limits = {
        service.id: tier.limit_for(service.id) for service in profile.services
    }
    # Manual offsets arrive from number entities as floats; benefits are whole
    # won, so they are rounded once here and stay integers everywhere else.
    manual_used = {
        service_id: float(round(max(0.0, float(amount))))
        for service_id, amount in (manual_usage or {}).items()
    }
    benefit_offsets = {
        service_id: float(round(float(amount)))
        for service_id, amount in (manual_benefit or {}).items()
    }
    # A manual offset is usage that happened before the integration saw the
    # transaction, so it consumes the limit before the parsed transactions.
    # A positive benefit correction is reserved the same way, so the remaining
    # limit available to the parsed transactions is the real one. A negative
    # correction only lowers the reported usage after they are evaluated.
    service_used = {
        service_id: manual_used.get(service_id, 0.0)
        + max(0.0, benefit_offsets.get(service_id, 0.0))
        for service_id in service_limits
    }
    area_states: dict[tuple[str, str], AreaState] = {}
    for service in profile.services:
        for area in service.areas:
            area_states[(service.id, area.id)] = AreaState(
                id=area.id,
                name=area.name,
                service_id=service.id,
                service_name=service.name,
                rate=area.rate,
                per_txn_cap=area.per_txn_cap,
            )

    daily_counts: dict[tuple[str, str], int] = {}
    monthly_counts: dict[tuple[str, str], int] = {}
    plan_day_used: set[str] = set()
    # Benefit corrections are real consumption of the monthly cap, so the
    # per-transaction cap check starts from them.
    month_benefit = max(0.0, sum(benefit_offsets.values()))
    discounts: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    last_transaction: dict[str, Any] | None = None

    period_transactions = [
        transaction
        for transaction in ledger
        if period.contains(periods.local_date(transaction.occurred_at, tz))
    ]
    now_local = now.astimezone(tz)
    today = now_local.date()

    for transaction in period_transactions:
        if last_transaction is None or transaction.occurred_at >= datetime.fromisoformat(
            last_transaction["occurred_at"]
        ):
            last_transaction = transaction.to_dict()

        reason = _skip_reason(transaction)
        if reason is not None:
            skipped.append({"id": transaction.id, "reason": reason})
            continue

        # The owner marked the purchase as earning nothing (a shopping mall
        # outside the table, a rental counter inside a mart, a delivery order
        # paid on the spot). It still counts toward the previous-month spend,
        # but it earns no discount, uses no daily/monthly count and must not
        # spend the day's one doubled Plan Day chance.
        if TAG_NO_BENEFIT in transaction.tags:
            skipped.append(
                {
                    "id": transaction.id,
                    "merchant": transaction.merchant,
                    "reason": "혜택 제외 (직접 지정)",
                }
            )
            continue

        # The whole evaluation works on the won amount: a foreign charge is
        # only ever known in its own currency until it is converted.
        spend = transaction.won_amount or 0.0

        rule = exclusion_for(profile, transaction)
        if rule is not None and rule.get("exclude_discount"):
            skipped.append(
                {
                    "id": transaction.id,
                    "merchant": transaction.merchant,
                    "reason": f"할인 제외: {rule.get('name', rule.get('id'))}",
                }
            )
            continue

        local = transaction.occurred_at.astimezone(tz)
        values = effective_categories(profile, transaction)
        matched = _match_area(profile, transaction, local, values)
        if matched is None:
            # A store the area's allowed list does not name is reported by the
            # area, so the owner can tell "not one of the six cafes" apart from
            # an unclassified merchant.
            unlisted = _unlisted_area(profile, transaction, local, values)
            skipped.append(
                {
                    "id": transaction.id,
                    "merchant": transaction.merchant,
                    "reason": (
                        f"{unlisted.name} 지정 가맹점 아님"
                        if unlisted is not None
                        else "영역 미매칭"
                    ),
                }
            )
            continue

        service, area = matched
        state = area_states[(service.id, area.id)]
        day = local.date()

        if area.min_amount is not None and spend < area.min_amount:
            skipped.append(
                {
                    "id": transaction.id,
                    "merchant": transaction.merchant,
                    "reason": "최소 결제금액 미달",
                }
            )
            continue

        daily_key = (service.id, area.id, periods.day_key(day))
        monthly_key = (service.id, area.id, period.key)
        if (
            area.daily_count is not None
            and daily_counts.get(daily_key, 0) >= area.daily_count
        ):
            skipped.append(
                {
                    "id": transaction.id,
                    "merchant": transaction.merchant,
                    "reason": "일 할인 횟수 초과",
                }
            )
            continue
        if (
            area.monthly_count is not None
            and monthly_counts.get(monthly_key, 0) >= area.monthly_count
        ):
            skipped.append(
                {
                    "id": transaction.id,
                    "merchant": transaction.merchant,
                    "reason": "월 할인 횟수 초과",
                }
            )
            continue

        limit = service_limits.get(service.id, 0.0)
        used = service_used.get(service.id, 0.0)
        remaining = max(0.0, limit - used)
        if remaining <= 0:
            skipped.append(
                {
                    "id": transaction.id,
                    "merchant": transaction.merchant,
                    "reason": f"{service.name} 한도 소진",
                }
            )
            continue

        eligible = spend
        if area.per_txn_cap is not None:
            eligible = min(eligible, area.per_txn_cap)
        base = eligible

        plan_day = bool(
            profile.plan_day
            and day.day == 1
            and service.id in PLAN_DAY_SERVICES
            and service.id not in plan_day_used
            # The overseas area of the Daily Plan is outside Plan Day, so a
            # foreign purchase neither earns the doubled rate nor spends the
            # day's one doubled transaction.
            and categories.OVERSEAS not in values
        )
        rate = area.rate * (2 if plan_day else 1)

        # The benefit the card really gave wins over the rate estimate: the
        # owner reads it on the statement after the overseas charge settles.
        # The per-transaction cap and the limit are not applied to it (the
        # amount is already what the card paid), but what is left of the
        # service limit and of the monthly cap still clamps it.
        confirmed = (
            None
            if transaction.confirmed_benefit is None
            else max(0.0, float(int(transaction.confirmed_benefit)))
        )
        if confirmed is not None:
            discount = confirmed
        elif area.fixed_amount is not None:
            discount = min(area.fixed_amount, base)
        else:
            discount = base * rate
        discount = min(discount, remaining)

        if tier.monthly_cap > 0 and month_benefit + discount > tier.monthly_cap:
            discount = max(0.0, tier.monthly_cap - month_benefit)

        discount = float(int(discount))
        if discount <= 0:
            skipped.append(
                {
                    "id": transaction.id,
                    "merchant": transaction.merchant,
                    "reason": (
                        "확정 혜택 0원" if confirmed is not None else "할인액 0"
                    ),
                }
            )
            continue

        service_used[service.id] = used + discount
        month_benefit += discount
        daily_counts[daily_key] = daily_counts.get(daily_key, 0) + 1
        monthly_counts[monthly_key] = monthly_counts.get(monthly_key, 0) + 1
        if plan_day:
            plan_day_used.add(service.id)

        state.used_spend += spend
        state.discount += discount
        if day == today:
            state.count_daily += 1
        state.count_monthly += 1

        discounts.append(
            {
                "transaction_id": transaction.id,
                "merchant": transaction.merchant,
                "amount": transaction.amount,
                "won_amount": spend,
                "occurred_at": transaction.occurred_at.isoformat(),
                "service": service.id,
                "area": area.id,
                "area_name": area.name,
                "spent": spend,
                "eligible": base,
                "rate": rate,
                # The panel shows the rate that produced the benefit and
                # whether the amount is the card's real benefit or an
                # estimate, so a confirmed row can be recognised everywhere.
                "applied_rate": rate,
                "confirmed_benefit": confirmed,
                "benefit_confirmed": confirmed is not None,
                "plan_day": plan_day,
                "discount": discount,
            }
        )

    detected_by_service: dict[str, float] = {}
    adjusted_by_service: dict[str, float] = {}
    for service in profile.services:
        limit = service_limits.get(service.id, 0.0)
        detected = sum(
            area_states[(service.id, area.id)].discount for area in service.areas
        )
        adjusted = max(0.0, detected + benefit_offsets.get(service.id, 0.0))
        if limit > 0:
            adjusted = min(adjusted, limit)
        detected_by_service[service.id] = detected
        adjusted_by_service[service.id] = adjusted

    month_benefit = max(0.0, sum(adjusted_by_service.values()))
    month_remaining: float | None = None
    if tier.monthly_cap > 0:
        month_benefit = min(month_benefit, tier.monthly_cap)
        month_remaining = max(0.0, tier.monthly_cap - month_benefit)

    services: dict[str, ServiceState] = {}
    for service in profile.services:
        limit = service_limits.get(service.id, 0.0)
        manual_used_value = manual_used.get(service.id, 0.0)
        offset = benefit_offsets.get(service.id, 0.0)
        # The correction is the difference from the detected discount, so the
        # actual usage is detected + offset. It never drops below zero or above
        # the service limit.
        used = max(0.0, manual_used_value + detected_by_service[service.id] + offset)
        if limit > 0:
            used = min(used, limit)
        remaining = max(0.0, limit - used)
        if month_remaining is not None:
            # The integrated monthly cap also limits what one service can still
            # pay out, not only the sum of this month's discounts.
            remaining = min(remaining, month_remaining)
        service_state = ServiceState(
            id=service.id,
            name=service.name,
            limit=limit,
            used=used,
            remaining=remaining,
            spendable=0.0,
            manual_used=manual_used_value,
            manual_discount=offset,
        )

        best_rate = max((area.rate for area in service.areas), default=0.0)
        service_state.spendable = remaining / best_rate if best_rate > 0 else 0.0

        for area in service.areas:
            state = area_states[(service.id, area.id)]
            if area.daily_count is not None:
                state.remaining_daily = max(0, area.daily_count - state.count_daily)
            if area.monthly_count is not None:
                state.remaining_monthly = max(0, area.monthly_count - state.count_monthly)
            state.spendable = _spendable(area, remaining)
            state.spendable_per_transaction = (
                min(state.spendable, area.per_txn_cap)
                if area.per_txn_cap is not None
                else state.spendable
            )
            state.eligible_now = bool(
                area.time_allowed(now_local.time())
                and area.weekday_allowed(now_local.weekday())
                and remaining > 0
                and (state.remaining_daily is None or state.remaining_daily > 0)
            )
            service_state.areas[area.id] = state

        services[service.id] = service_state

    return CardState(
        month_key=period.key,
        period_start=period.start,
        period_end=period.end,
        previous_month_spend=previous_spend,
        tier_min_spend=tier.min_spend,
        tier_index=tier_index,
        qualified=previous_spend >= tier.min_spend and tier.min_spend > 0,
        reward=tier.reward,
        month_benefit=month_benefit,
        month_benefit_limit=tier.monthly_cap,
        month_benefit_remaining=max(0.0, tier.monthly_cap - month_benefit),
        services=services,
        discounts=discounts,
        skipped=skipped,
        last_transaction=last_transaction,
        previous_month_assumed=assumed,
    )


def quote(
    profile: CardProfile,
    transactions: Iterable[Transaction],
    candidate: Transaction,
    now: datetime,
    *,
    group_transactions: Iterable[Transaction] | None = None,
    manual_usage: Mapping[str, float] | None = None,
    manual_benefit: Mapping[str, float] | None = None,
    conversion: exchange.Conversion | None = None,
) -> dict[str, Any]:
    """Return the expected discount and remaining limits of one purchase.

    ``conversion`` is the exchange conversion of a foreign candidate; its
    rate, markup and won amount are reported next to the benefit so the caller
    can see how the won value was reached.
    """
    ledger = list(transactions)
    baseline = evaluate(
        profile,
        ledger,
        now,
        group_transactions=group_transactions,
        manual_usage=manual_usage,
        manual_benefit=manual_benefit,
    )
    after = evaluate(
        profile,
        [*ledger, candidate],
        now,
        group_transactions=group_transactions,
        manual_usage=manual_usage,
        manual_benefit=manual_benefit,
    )

    matched = None
    local = None
    values: tuple[str, ...] = ()
    if candidate.occurred_at is not None:
        local = candidate.occurred_at.astimezone(profile.timezone or now.tzinfo)
        values = effective_categories(profile, candidate)
        matched = _match_area(profile, candidate, local, values)

    delta = after.month_benefit - baseline.month_benefit
    result: dict[str, Any] = {
        "discount": round(delta, 0),
        "month_benefit": after.month_benefit,
        "month_benefit_remaining": after.month_benefit_remaining,
        "eligible": False,
    }
    if conversion is not None:
        result["won_amount"] = conversion.krw_amount
        result["base_won_amount"] = conversion.base_krw_amount
        result["exchange_rate"] = conversion.rate
        result["fx_markup_pct"] = conversion.markup_pct
        result["exchange_rate_source"] = conversion.source

    if TAG_NO_BENEFIT in candidate.tags:
        # The owner can ask what a purchase would earn when it is excluded;
        # the answer is nothing, and it would use no count either.
        result["no_benefit"] = True
        result["reason"] = "혜택 제외 (직접 지정)"
        return result

    if matched is None:
        unlisted = (
            None if local is None else _unlisted_area(profile, candidate, local, values)
        )
        result["reason"] = (
            f"{unlisted.name} 지정 가맹점 아님"
            if unlisted is not None
            else "영역 미매칭 또는 할인 제외"
        )
        return result

    service, area = matched
    before_service = baseline.services.get(service.id)
    after_service = after.services.get(service.id)
    after_area = after_service.areas.get(area.id) if after_service else None
    before_area = before_service.areas.get(area.id) if before_service else None

    # Plan Day doubles the rate only for the first Time/Daily Plan transaction
    # of the first day, so the quota already used in this period decides
    # whether this purchase still gets the doubled rate.
    plan_day_used = any(
        item.get("plan_day") and item.get("service") == service.id
        for item in baseline.discounts
    )
    plan_day = bool(
        profile.plan_day
        and local is not None
        and local.day == 1
        and service.id in PLAN_DAY_SERVICES
        and not plan_day_used
        and categories.OVERSEAS not in values
    )
    delta_entry = next(
        (
            item
            for item in after.discounts
            if item.get("transaction_id") == candidate.id
            and item.get("service") == service.id
        ),
        None,
    )
    # The candidate's own discount entry is the ground truth when it was
    # applied; otherwise show the rate the purchase would get.
    rate = (
        float(delta_entry["rate"])
        if delta_entry is not None
        else area.rate * (2 if plan_day else 1)
    )

    result.update(
        {
            "eligible": delta > 0,
            "service": service.id,
            "service_name": service.name,
            "area": area.id,
            "area_name": area.name,
            "rate": rate,
            "plan_day": plan_day and rate == area.rate * 2,
            "per_txn_cap": area.per_txn_cap,
            "remaining": after_service.remaining if after_service else 0.0,
            "spendable": after_area.spendable if after_area else 0.0,
            "count_remaining": (
                after_area.remaining_daily if after_area is not None
                else before_area.remaining_daily if before_area is not None
                else None
            ),
        }
    )
    return result


def transaction_rate(
    profile: CardProfile,
    transactions: Iterable[Transaction],
    transaction: Transaction,
    now: datetime,
    *,
    group_transactions: Iterable[Transaction] | None = None,
    manual_usage: Mapping[str, float] | None = None,
    manual_benefit: Mapping[str, float] | None = None,
) -> dict[str, Any] | None:
    """Return the discount rate the engine applies to one stored transaction.

    The panel needs the rate to turn a confirmed benefit back into the won
    charge (역산) and to preview a benefit before it is confirmed. Plan Day
    doubles the rate for the first Time/Daily Plan purchase of the month, so
    the transaction itself is left out of the evaluation that decides whether
    that chance is still open. ``None`` means the purchase falls in no benefit
    area, so no rate can be applied to it.
    """
    if transaction.occurred_at is None:
        return None

    ledger = [
        item
        for item in transactions
        if item.occurred_at is not None and item.id != transaction.id
    ]
    baseline = evaluate(
        profile,
        ledger,
        now,
        group_transactions=(
            None
            if group_transactions is None
            else [
                item
                for item in group_transactions
                if item.occurred_at is not None and item.id != transaction.id
            ]
        ),
        manual_usage=manual_usage,
        manual_benefit=manual_benefit,
    )

    tz = profile.timezone or now.tzinfo
    local = transaction.occurred_at.astimezone(tz)
    values = effective_categories(profile, transaction)
    matched = _match_area(profile, transaction, local, values)
    if matched is None:
        return None

    service, area = matched
    plan_day_used = any(
        item.get("plan_day") and item.get("service") == service.id
        for item in baseline.discounts
    )
    plan_day = bool(
        profile.plan_day
        and local.day == 1
        and service.id in PLAN_DAY_SERVICES
        and not plan_day_used
        and categories.OVERSEAS not in values
    )
    rate = area.rate * (2 if plan_day else 1)
    after_service = baseline.services.get(service.id)

    return {
        "service": service.id,
        "service_name": service.name,
        "area": area.id,
        "area_name": area.name,
        "rate": rate,
        "plan_day": plan_day,
        "fixed_amount": area.fixed_amount,
        "per_txn_cap": area.per_txn_cap,
        "no_benefit": TAG_NO_BENEFIT in transaction.tags,
        "remaining": after_service.remaining if after_service is not None else 0.0,
    }


def suggest_assignments(
    profile: CardProfile,
    transactions: Iterable[Transaction],
    now: datetime,
    service_id: str,
    target_discount: float,
    *,
    manual_usage: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Suggest categories for unassigned transactions.

    A manual benefit-limit correction implies the detected discount is
    short by a certain amount. Test each unassigned transaction against
    the categories of the service and keep the assignments that add the
    closest discount, preferring an exact match.
    """
    ledger = [transaction for transaction in transactions if transaction.occurred_at]
    baseline = evaluate(
        profile,
        ledger,
        now,
        manual_usage=manual_usage,
    )
    service = baseline.services.get(service_id)
    if service is None:
        return {
            "target": target_discount,
            "detected": 0.0,
            "difference": target_discount,
            "suggestions": [],
        }

    detected = service.detected_discount
    gap = float(target_discount) - detected
    result: dict[str, Any] = {
        "target": float(target_discount),
        "detected": detected,
        "difference": gap,
        "suggestions": [],
    }
    if gap <= 0:
        return result

    definition = next(
        (item for item in profile.services if item.id == service_id), None
    )
    if definition is None:
        return result

    unassigned = {
        str(item.get("id"))
        for item in baseline.skipped
        if item.get("reason") == "영역 미매칭"
    }
    by_id = {transaction.id: transaction for transaction in ledger}
    candidates: dict[tuple[str, str], dict[str, Any]] = {}

    ordered = sorted(
        unassigned,
        key=lambda item_id: (
            by_id[item_id].occurred_at if item_id in by_id else now
        ),
        reverse=True,
    )
    for transaction_id in ordered[:40]:
        transaction = by_id.get(transaction_id)
        if transaction is None:
            continue
        for area in definition.areas:
            if not area.categories:
                continue
            for category in area.categories:
                modified = replace(transaction, categories=(category,))
                remaining_ledger = [
                    item for item in ledger if item.id != transaction.id
                ]
                after = evaluate(
                    profile,
                    [*remaining_ledger, modified],
                    now,
                    manual_usage=manual_usage,
                )
                after_service = after.services.get(service_id)
                if after_service is None:
                    continue
                delta = after_service.detected_discount - detected
                if delta <= 0:
                    continue
                discount = next(
                    (
                        item
                        for item in after.discounts
                        if item.get("transaction_id") == transaction.id
                        and item.get("service") == service_id
                    ),
                    None,
                )
                if discount is None:
                    continue

                difference = gap - delta
                key = (transaction.id, str(discount.get("area")))
                candidate = {
                    "transaction_id": transaction.id,
                    "merchant": transaction.merchant,
                    "amount": transaction.amount,
                    "occurred_at": transaction.occurred_at.isoformat(),
                    "category": category,
                    "categories": sorted(area.categories),
                    "area": discount.get("area"),
                    "area_name": discount.get("area_name"),
                    "rate": discount.get("rate"),
                    "expected_discount": delta,
                    "difference": difference,
                    "exact": abs(difference) < 0.5,
                }
                current = candidates.get(key)
                if current is None or (
                    abs(difference), -delta
                ) < (
                    abs(current["difference"]), -current["expected_discount"]
                ):
                    candidates[key] = candidate

    result["suggestions"] = sorted(
        candidates.values(),
        key=lambda item: (
            0 if item["exact"] else 1,
            abs(item["difference"]),
            -item["expected_discount"],
        ),
    )[:5]
    return result
