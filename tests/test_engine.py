"""Tests for the benefit rule engine."""

from __future__ import annotations

from datetime import datetime

from custom_components.card_benefit import engine
from tests.fixtures import KST, NOW, make_profile, tx


def at(day: int, hour: int = 8, month: int = 12) -> datetime:
    """Return a KST datetime in the test period."""
    return datetime(2026, month, day, hour, 0, tzinfo=KST)


def previous_spend(amount: float = 900_000, merchant: str = "이마트") -> object:
    """Return a previous-month qualifying transaction."""
    return tx(amount, at(20, 12, month=11), merchant)


def test_assignment_suggestion_matches_manual_benefit_gap():
    """An unassigned transaction is suggested when it fills the gap."""
    profile = make_profile()
    transactions = [
        previous_spend(),
        tx(8_700, at(3, 16), "서울아동병원"),
        tx(1_300, at(4, 10), "알수없는가맹점", categories=()),
    ]

    result = engine.suggest_assignments(
        profile, transactions, NOW, "daily_plan", 500
    )

    assert result["detected"] == 435
    assert result["difference"] == 65
    assert result["suggestions"]
    matches = [
        suggestion
        for suggestion in result["suggestions"]
        if suggestion["area"] == "living"
    ]
    assert matches
    suggestion = matches[0]
    assert suggestion["merchant"] == "알수없는가맹점"
    assert "hospital" in suggestion["categories"]
    assert suggestion["expected_discount"] == 65
    assert suggestion["exact"] is True


def test_missing_previous_spend_assumes_the_minimum_tier():
    """Without any previous-month data the minimum tier is assumed."""
    state = engine.evaluate(make_profile(), [tx(8700, at(2), "스타벅스 강남")], NOW)

    assert state.previous_month_spend == 400_000
    assert state.previous_month_assumed is True
    assert state.tier_min_spend == 400_000
    # The 40-80 tier unlocks a 5,000 won Time Plan benefit limit, and
    # the 8,700 won cafe purchase earns 870 won, so it is not truncated.
    assert state.month_benefit == 870
    assert state.month_benefit_limit == 30_000
    assert state.services["time_plan"].limit == 5_000
    assert state.services["time_plan"].areas["cafe"].used_spend == 8_700


def test_previous_month_data_below_the_minimum_is_used_as_is():
    """Real previous-month data disables the minimum tier assumption."""
    state = engine.evaluate(
        make_profile(),
        [
            tx(100_000, at(20, 12, month=11), "이마트"),
            tx(8_700, at(2), "스타벅스 강남"),
        ],
        NOW,
    )

    assert state.previous_month_spend == 100_000
    assert state.previous_month_assumed is False
    assert state.tier_min_spend == 0
    assert state.month_benefit == 0


def test_cafe_discount_with_tier_limit():
    """10% of the transaction, capped by the service limit."""
    profile = make_profile()
    state = engine.evaluate(
        profile, [previous_spend(), tx(8700, at(2), "스타벅스 강남")], NOW
    )

    assert state.previous_month_spend == 900_000
    assert state.tier_min_spend == 800_000
    assert state.month_benefit == 870
    assert state.month_benefit_limit == 50_000
    assert state.month_benefit_remaining == 49_130

    time_plan = state.services["time_plan"]
    assert time_plan.limit == 10_000
    assert time_plan.remaining == 9_130

    cafe = time_plan.areas["cafe"]
    assert cafe.discount == 870
    assert cafe.used_spend == 8700
    assert cafe.spendable == 91_300
    assert cafe.spendable_per_transaction == 10_000


def test_per_transaction_cap():
    """The eligible amount is capped before applying the rate."""
    profile = make_profile()
    state = engine.evaluate(
        profile, [previous_spend(), tx(15_000, at(2), "스타벅스 강남")], NOW
    )

    cafe = state.services["time_plan"].areas["cafe"]
    assert cafe.used_spend == 15_000
    assert cafe.discount == 1_000
    assert state.services["time_plan"].remaining == 9_000


def test_service_limit_is_a_benefit_limit():
    """The service limit caps the benefit, not the transaction amount."""
    profile = make_profile()
    state = engine.evaluate(
        profile, [previous_spend(400_000), tx(20_000, at(2), "스타벅스 강남")], NOW
    )

    assert state.services["time_plan"].limit == 5_000
    assert state.services["time_plan"].used == 1_000
    assert state.services["time_plan"].remaining == 4_000
    assert state.month_benefit == 1_000


def test_daily_count_limit():
    """Only one cafe transaction per day is discounted."""
    profile = make_profile()
    state = engine.evaluate(
        profile,
        [
            previous_spend(),
            tx(5_000, at(2, 8), "스타벅스 강남"),
            tx(5_000, at(2, 9), "투썸플레이스"),
        ],
        at(2, 10),
    )

    assert state.month_benefit == 500
    assert state.services["time_plan"].areas["cafe"].remaining_daily == 0
    assert any("횟수" in item["reason"] for item in state.skipped)


def test_daily_count_only_counts_today():
    """A transaction from another day does not consume today's count."""
    profile = make_profile()
    state = engine.evaluate(
        profile, [previous_spend(), tx(5_000, at(2, 8), "스타벅스 강남")], NOW
    )

    cafe = state.services["time_plan"].areas["cafe"]
    assert cafe.discount == 500
    assert cafe.count_daily == 0
    assert cafe.remaining_daily == 1

    same_day = engine.evaluate(
        profile, [previous_spend(), tx(5_000, at(5, 8), "스타벅스 강남")], NOW
    )
    assert same_day.services["time_plan"].areas["cafe"].remaining_daily == 0


def test_plan_day_doubles_the_rate():
    """The first Plan Day transaction doubles the rate."""
    profile = make_profile()
    state = engine.evaluate(
        profile, [previous_spend(400_000), tx(5_000, at(1), "스타벅스")], NOW
    )

    assert state.month_benefit == 1_000
    assert state.discounts[0]["plan_day"] is True
    assert state.discounts[0]["rate"] == 0.2


def test_time_window_is_enforced():
    """A cafe purchase outside 07-15 is not matched."""
    profile = make_profile()
    state = engine.evaluate(
        profile,
        [previous_spend(), tx(8_700, at(2, 16), "스타벅스 강남")],
        NOW,
    )

    assert state.month_benefit == 0
    assert any("영역 미매칭" in item["reason"] for item in state.skipped)


def test_channel_is_enforced():
    """Delivery discounts need an in-app payment."""
    profile = make_profile()
    offline = engine.evaluate(
        profile, [previous_spend(), tx(20_000, at(2, 19), "배달의민족")], NOW
    )
    in_app = engine.evaluate(
        profile,
        [
            previous_spend(),
            tx(20_000, at(2, 19), "배달의민족", tags={"inapp"}),
        ],
        NOW,
    )

    assert offline.month_benefit == 0
    assert in_app.month_benefit == 1_000


def test_tax_is_excluded_from_spend_and_discount():
    """Taxes never count towards the tier and never earn a discount."""
    profile = make_profile()
    state = engine.evaluate(profile, [tx(500_000, at(20, 12, 11), "국세청")], NOW)

    assert state.previous_month_spend == 0
    assert state.previous_month_assumed is False
    assert state.month_benefit == 0


def test_utilities_are_excluded_from_spend_but_discounted():
    """Utility bills skip the tier but earn the Monthly Plan discount."""
    profile = make_profile()
    previous_only = engine.evaluate(
        profile, [tx(500_000, at(20, 12, 11), "한국전력 전기요금")], NOW
    )
    assert previous_only.previous_month_spend == 0

    state = engine.evaluate(
        profile,
        [
            previous_spend(),
            tx(50_000, at(2, 12), "한국전력 전기요금", tags={"auto_pay"}),
        ],
        NOW,
    )
    # The 80-120 tier unlocks a 10,000 won Monthly Plan benefit limit,
    # so the full 5,000 won utility discount is counted.
    assert state.month_benefit == 5_000
    assert state.services["monthly_plan"].areas["utility"].discount == 5_000


def test_cancellation_restores_limits():
    """A cancellation removes the original transaction and restores the limit."""
    profile = make_profile()
    original = tx(10_000, at(2, 8), "스타벅스 강남")
    state = engine.evaluate(profile, [previous_spend(), original], NOW)
    assert state.month_benefit == 1_000

    cancel = tx(10_000, at(2, 9), "스타벅스 강남", is_cancellation=True)
    state = engine.evaluate(profile, [previous_spend(), original, cancel], NOW)

    assert original.cancelled is True
    assert state.month_benefit == 0
    assert state.services["time_plan"].used == 0


def test_foreign_transactions_never_consume_limits():
    """Foreign purchases are parsed but excluded from the limits."""
    profile = make_profile()
    state = engine.evaluate(
        profile,
        [
            previous_spend(),
            tx(
                20_000,
                at(2),
                "LAWSON ENT",
                foreign=True,
                currency="JPY",
                tags={"jpy"},
            ),
        ],
        NOW,
    )

    assert state.month_benefit == 0
    assert state.services["time_plan"].used == 0


def test_physical_transit_uses_two_months_ago():
    """A physical transit card is billed with a two month delay."""
    profile = make_profile(transit_type="physical")
    state = engine.evaluate(
        profile,
        [
            tx(500_000, at(15, 12, month=10), "지하철"),
            tx(300_000, at(15, 12, month=11), "지하철"),
        ],
        NOW,
    )

    assert state.previous_month_spend == 500_000


def test_mobile_transit_uses_previous_month():
    """A mobile transit card is reflected in the previous month."""
    profile = make_profile(transit_type="mobile")
    state = engine.evaluate(
        profile, [tx(500_000, at(15, 12, month=11), "지하철")], NOW
    )

    assert state.previous_month_spend == 500_000


def test_manual_spend_adjustment_counts():
    """Manual adjustments feed the previous month spend."""
    profile = make_profile()
    adjustment = tx(
        400_000,
        at(15, 12, month=11),
        "수동 실적 보정",
        tags={"adjustment"},
        manual=True,
    )
    state = engine.evaluate(profile, [adjustment], NOW)

    assert state.previous_month_spend == 400_000
    assert state.month_benefit == 0


def test_first_month_grace_uses_the_first_tier():
    """A card registered last month is granted the first tier."""
    profile = make_profile(registered_month="2026-11")
    state = engine.evaluate(profile, [], NOW)

    assert state.previous_month_spend == 400_000
    assert state.month_benefit_limit == 30_000


def test_movie_fixed_discount_and_monthly_count():
    """Movies give a fixed 5,000 won once per month."""
    profile = make_profile()
    state = engine.evaluate(
        profile,
        [
            previous_spend(),
            tx(15_000, at(2, 19), "CGV 용산"),
            tx(15_000, at(3, 19), "롯데시네마"),
        ],
        NOW,
    )

    assert state.month_benefit == 5_000
    assert state.services["movie"].areas["cinema"].remaining_monthly == 0


def test_family_group_shares_limits():
    """Family cards share the previous spend and the service limits."""
    profile_a = make_profile(slug="family_a", group="family")
    profile_b = make_profile(slug="family_b", group="family")
    ledger = [
        previous_spend(400_000),
        tx(5_000, at(2), "스타벅스 강남", card_slug="family_b"),
    ]

    state = engine.evaluate(
        profile_a, ledger, NOW, group_transactions=ledger
    )

    assert state.previous_month_spend == 400_000
    assert state.month_benefit == 500
    assert state.services["time_plan"].used == 500


def test_quote_reports_discount_and_remaining():
    """A quote reports the discount and the remaining spendable amount."""
    profile = make_profile()
    ledger = [previous_spend(), tx(8_700, at(2), "스타벅스 강남")]
    candidate = tx(
        5_000, at(4, 10), "스타벅스 강남", id="candidate", card_slug="shinhan_0330"
    )

    result = engine.quote(profile, ledger, candidate, NOW)

    assert result["discount"] == 500
    assert result["service"] == "time_plan"
    assert result["area"] == "cafe"
    assert result["remaining"] == 8_630
    assert result["eligible"] is True


def test_quote_reports_unmatched_merchant():
    """A quote for an unmatched merchant explains why nothing applies."""
    profile = make_profile()
    candidate = tx(5_000, at(4, 10), "동네철물점", id="candidate")

    result = engine.quote(profile, [], candidate, NOW)

    assert result["discount"] == 0
    assert result["eligible"] is False
    assert "reason" in result
