"""Tests for the Discount Plan+ P1 rules.

The three rules below come straight from the official table: a message does not
say how the card was used, an overseas approval belongs to the overseas area
only, and the overseas area is outside Plan Day. The merchant dictionary is
checked against the shops the table names.
"""

from __future__ import annotations

from datetime import datetime, time

import pytest

from custom_components.card_benefit import categories, channels, engine, parser
from custom_components.card_benefit.models import Area
from tests.fixtures import KST, NOW, make_profile, tx


def at(day: int, hour: int = 8, month: int = 12) -> datetime:
    """Return a KST datetime in the test period."""
    return datetime(2026, month, day, hour, 0, tzinfo=KST)


def previous_spend(amount: float = 900_000) -> object:
    """Return a previous-month qualifying transaction."""
    return tx(amount, at(20, 12, month=11), "이마트")


def message(merchant: str, hour: int, minute: int = 0, amount: str = "20,000") -> str:
    """Return a Shinhan approval message of the real layout."""
    return (
        f"신한카드(0330)승인 김*욱 {amount}원(일시불) "
        f"12/07 {hour:02d}:{minute:02d} {merchant} 누적631,799원"
    )


def parsed(merchant: str, hour: int, minute: int = 0, amount: str = "20,000"):
    """Parse a message posted right after the purchase."""
    posted_at = datetime(2026, 12, 7, hour, minute, tzinfo=KST)
    return parser.parse_message(
        message(merchant, hour, minute, amount),
        template_id="shinhan",
        posted_at=posted_at,
        tz=KST,
    )


# --- 1. The channel a message only implies --------------------------------


@pytest.mark.parametrize(
    ("merchant", "hour", "expected"),
    [
        ("배달의민족", 19, channels.CHANNEL_INAPP),
        ("쿠팡이츠", 19, channels.CHANNEL_INAPP),
        ("요기요", 18, channels.CHANNEL_INAPP),
        ("아파트관리비", 10, channels.CHANNEL_AUTO_PAY),
        ("SKT 통신요금", 10, channels.CHANNEL_AUTO_PAY),
        ("넷플릭스", 10, channels.CHANNEL_AUTO_PAY),
        ("쿠팡 와우 멤버십", 10, channels.CHANNEL_AUTO_PAY),
        ("스타벅스 사이렌오더", 10, channels.CHANNEL_SMART_ORDER),
        ("스타벅스 강남", 10, None),
        ("이마트", 10, None),
    ],
)
def test_the_message_supplies_the_channel(merchant, hour, expected):
    """A delivery, bill, subscription, smart order or plain store purchase."""
    assert parsed(merchant, hour).channel == expected


def test_a_new_transaction_stores_the_channel_it_implies():
    """The row keeps the inferred channel, so the panel and the ledger agree."""
    result = parsed("배달의민족", 19)
    transaction = tx(20_000, at(7, 19), result.merchant, tags={result.channel})

    assert transaction.channel == channels.CHANNEL_INAPP


def test_a_delivery_order_earns_the_night_area_without_a_tag():
    """배달의민족 at 19:00 earns the delivery 10% from the merchant alone."""
    profile = make_profile()
    state = engine.evaluate(
        profile, [previous_spend(), tx(20_000, at(7, 19), "배달의민족")], NOW
    )

    assert state.month_benefit == 1_000
    assert state.discounts[0]["area"] == "delivery"


def test_the_owner_choice_beats_the_inference():
    """A channel picked in the panel is used as picked."""
    profile = make_profile()
    state = engine.evaluate(
        profile,
        [previous_spend(), tx(20_000, at(7, 19), "배달의민족", tags={"offline"})],
        NOW,
    )

    assert state.month_benefit == 0
    assert {item["reason"] for item in state.skipped} == {"영역 미매칭"}


def test_an_automatic_bill_earns_the_monthly_area_without_a_tag():
    """The utility bill is an automatic payment, so the Monthly Plan matches."""
    profile = make_profile()
    state = engine.evaluate(
        profile, [previous_spend(), tx(50_000, at(7, 10), "아파트관리비")], NOW
    )

    assert state.services["monthly_plan"].areas["utility"].discount == 5_000


def test_a_subscription_earns_twenty_percent_without_a_tag():
    """Netflix is a registered automatic payment of the digital subscription."""
    profile = make_profile()
    state = engine.evaluate(
        profile, [previous_spend(), tx(17_900, at(7, 10), "넷플릭스")], NOW
    )

    # 20% of the first 10,000 won of the bill is 2,000 won.
    assert state.services["monthly_plan"].areas["subscription"].discount == 2_000


# --- 2. Overseas comes first ----------------------------------------------


@pytest.mark.parametrize("hour", [10, 19])
def test_an_overseas_starbucks_earns_the_overseas_area(hour):
    """A foreign cafe charge earns 해외 5% at any hour, never the cafe 10%."""
    profile = make_profile()
    state = engine.evaluate(
        profile,
        [
            previous_spend(),
            tx(
                5.71,
                at(7, hour),
                "스타벅스",
                foreign=True,
                currency="USD",
                krw_amount=8_000,
                country="US",
            ),
        ],
        NOW,
    )

    assert state.month_benefit == 400
    assert state.discounts[0]["area"] == "overseas"
    assert state.services["daily_plan"].areas["overseas"].used_spend == 8_000


def test_a_domestic_starbucks_keeps_the_cafe_area():
    """A local cafe charge is a cafe charge."""
    profile = make_profile()
    state = engine.evaluate(
        profile, [previous_spend(), tx(8_000, at(7, 10), "스타벅스")], NOW
    )

    assert state.month_benefit == 800
    assert state.discounts[0]["area"] == "cafe"


def test_a_merchant_classified_by_hand_keeps_its_area():
    """A merchant the owner classified is not forced into the overseas area.

    The owner's choice still wins over the automatic overseas classification,
    so this charge is not settled by 해외 5%. It earns nothing either: the cafe
    area pays only at the six chains the table names, and this shop classified
    as cafe by hand is not one of them.
    """
    profile = make_profile(category_overrides={"cafe": ["WWW.ALIEXP"]})
    state = engine.evaluate(
        profile,
        [
            previous_spend(),
            tx(
                20.88,
                at(7, 10),
                "WWW.ALIEXP",
                foreign=True,
                currency="USD",
                krw_amount=29_232,
                country="LU",
                categories=categories.with_overseas(
                    categories.resolve("WWW.ALIEXP", {"cafe": ["WWW.ALIEXP"]}),
                    currency="USD",
                    country="LU",
                    foreign=True,
                    merchant="WWW.ALIEXP",
                    overrides={"cafe": ["WWW.ALIEXP"]},
                ),
            ),
        ],
        NOW,
    )

    assert state.discounts == []
    assert state.services["daily_plan"].areas["overseas"].discount == 0
    assert {item["reason"] for item in state.skipped} == {"카페 지정 가맹점 아님"}


# --- 3. Plan Day leaves the overseas area out -----------------------------


def test_plan_day_skips_an_overseas_purchase_and_keeps_the_quota():
    """An overseas purchase on the 1st earns 5% and leaves the doubled rate."""
    profile = make_profile()
    overseas = tx(
        20.88,
        at(1, 0),
        "WWW.ALIEXP",
        foreign=True,
        currency="USD",
        krw_amount=29_232,
        country="LU",
    )
    accessories = tx(30_000, at(1, 10), "올리브영")
    state = engine.evaluate(profile, [previous_spend(), overseas, accessories], NOW)

    by_merchant = {item["merchant"]: item for item in state.discounts}
    assert by_merchant["WWW.ALIEXP"]["discount"] == 1_461
    assert by_merchant["WWW.ALIEXP"]["plan_day"] is False
    # The first Daily Plan purchase that is inside Plan Day still gets 20%.
    assert by_merchant["올리브영"]["discount"] == 6_000
    assert by_merchant["올리브영"]["plan_day"] is True


def test_plan_day_still_doubles_a_domestic_purchase():
    """The ordinary Plan Day example of the official table."""
    profile = make_profile()
    state = engine.evaluate(
        profile, [previous_spend(), tx(30_000, at(1, 10), "올리브영")], NOW
    )

    assert state.month_benefit == 6_000
    assert state.discounts[0]["plan_day"] is True


def test_the_quote_agrees_with_the_ledger_about_plan_day():
    """The quote of an overseas purchase on the 1st shows the plain 5%."""
    profile = make_profile()
    candidate = tx(
        20.88,
        at(1, 0),
        "WWW.ALIEXP",
        foreign=True,
        currency="USD",
        krw_amount=29_232,
        country="LU",
        id="quote-overseas",
    )
    result = engine.quote(profile, [previous_spend()], candidate, NOW)

    assert result["rate"] == pytest.approx(0.05)
    assert result["plan_day"] is False
    assert result["discount"] == 1_461


# --- 4. The merchant dictionary follows the table -------------------------


@pytest.mark.parametrize(
    ("merchant", "expected"),
    [
        ("이마트", ("mart",)),
        ("트레이더스 홀세일 클럽", ("mart",)),
        ("롯데마트", ("mart",)),
        ("코스트코 양재점", ()),
        ("이마트 에브리데이 강남", ()),
        ("이마트24 역삼", ("convenience",)),
        ("홈플러스 동대문", ()),
        ("쿠팡", ("online_shopping",)),
        ("쿠팡이츠", ("delivery",)),
        ("쿠팡 와우 멤버십", ("membership",)),
        ("11번가", ()),
        ("CGV 용산", ("movie",)),
        ("메가박스 코엑스", ()),
        ("SKT 통신요금", ("telecom",)),
        ("알뜰폰 통신요금", ()),
        ("교보문고", ("bookstore",)),
        ("알라딘", ()),
        ("쏘카", ("car_sharing",)),
        ("그린카", ()),
        ("카카오T 택시", ("taxi",)),
        ("우버", ()),
    ],
)
def test_the_dictionary_matches_the_official_merchants(merchant, expected):
    """Only the shops the table names are classified."""
    assert categories.resolve(merchant) == expected


def test_a_hand_made_classification_stands_against_the_screen():
    """A merchant the owner classified stays in the category they chose."""
    overrides = {"mart": ["이마트 에브리데이"]}

    assert categories.resolve("이마트 에브리데이 강남", overrides) == ("mart",)


def test_an_over_broad_merchant_earns_nothing():
    """Costco and Megabox are outside the table, so no discount is claimed."""
    profile = make_profile()
    state = engine.evaluate(
        profile,
        [
            previous_spend(),
            tx(30_000, at(7, 10), "코스트코 양재점", id="costco"),
            tx(15_000, at(7, 20), "메가박스 코엑스", id="megabox"),
        ],
        NOW,
    )

    assert state.month_benefit == 0
    reasons = {item["id"]: item["reason"] for item in state.skipped}
    assert reasons["costco"] == "영역 미매칭"
    assert reasons["megabox"] == "영역 미매칭"


# --- The closing minute of a window ---------------------------------------


@pytest.mark.parametrize(
    ("moment", "allowed"),
    [
        (time(7, 0), True),
        (time(14, 59), True),
        (time(15, 0), True),
        (time(15, 1), False),
        (time(6, 59), False),
    ],
)
def test_the_time_window_includes_its_closing_minute(moment, allowed):
    """The table writes "07시 00분부터 15시 00분까지"."""
    area = Area(id="cafe", name="카페", start=time(7, 0), end=time(15, 0))

    assert area.time_allowed(moment) is allowed


def test_a_purchase_at_the_closing_minute_earns_the_cafe_area():
    """A 15:00 purchase is still inside the DAY window."""
    profile = make_profile()
    state = engine.evaluate(
        profile,
        [previous_spend(), tx(8_000, at(7, 15), "스타벅스 강남")],
        NOW,
    )

    assert state.month_benefit == 800
