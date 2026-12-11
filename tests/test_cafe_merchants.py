"""Tests for the Time Plan cafe paying only at its six designated chains.

The official table names 스타벅스, 투썸플레이스, 폴바셋, 커피빈, 메가MGC커피 and
이디야. The merchant dictionary already classifies only those, but the owner can
classify any shop as ``cafe`` by hand in the panel or through a category
override, and that choice claimed a 10% discount the card never pays: the
2026-12-01 08:27 ``라떼`` purchase of 2,500원 was calculated as 500원 while the
card actually paid 0원. The area now carries its own allowed-merchant list, so
the category says where a purchase belongs and the list says whether the card
pays there.
"""

from __future__ import annotations

import copy
from datetime import datetime

import pytest

from custom_components.card_benefit import categories, engine, presets
from tests.fixtures import KST, NOW, make_profile, tx


def at(day: int, hour: int = 8, month: int = 12) -> datetime:
    """Return a KST datetime in the test period."""
    return datetime(2026, month, day, hour, 0, tzinfo=KST)


def previous_spend(amount: float = 900_000):
    """Return a previous-month qualifying transaction that unlocks a tier."""
    return tx(amount, at(20, 12, month=11), "이마트")


def services_without_cafe_list() -> list:
    """Return the preset services as a card stored them before this rule."""
    services = copy.deepcopy(presets.SERVICES)
    services[0]["areas"][0].pop("merchants", None)
    return services


def cafe_area(profile):
    """Return the evaluated cafe area of the Time Plan."""
    return profile.service("time_plan").area("cafe")


def evaluated(profile, *transactions, now=NOW):
    """Evaluate transactions with a previous month that unlocks a tier."""
    return engine.evaluate(profile, [previous_spend(), *transactions], now)


# --- The six chains of the table -------------------------------------------


@pytest.mark.parametrize(
    "merchant",
    [
        "스타벅스 강남",
        "스타벅스 사이렌오더",
        "투썸플레이스 해운대",
        "투썸 창원",
        "폴바셋 센텀",
        "커피빈 부산",
        "메가MGC커피 김해",
        "메가커피 역삼",
        "이디야커피 진해",
    ],
)
def test_a_designated_chain_earns_the_cafe_discount(merchant):
    """Every shop the table names earns the 07-15 10% as before."""
    profile = make_profile()
    state = evaluated(profile, tx(8_000, at(7, 10), merchant))

    assert state.month_benefit == 800
    assert state.discounts[0]["area"] == "cafe"
    assert state.discounts[0]["rate"] == 0.10


@pytest.mark.parametrize(
    "merchant",
    [
        "STARBUCKS COFFEE",
        "TWOSOME PLACE 강남",
        "PAUL BASSETT",
        "COFFEE BEAN",
        "MEGA MGC COFFEE",
        "EDIYA COFFEE",
    ],
)
def test_a_designated_chain_listed_in_english_earns_the_discount(merchant):
    """A statement prints the English name; the owner classified it as cafe."""
    profile = make_profile()
    state = evaluated(
        profile, tx(8_000, at(7, 10), merchant, categories=("cafe",))
    )

    assert state.month_benefit == 800
    assert state.discounts[0]["area"] == "cafe"


def test_the_preset_names_the_six_chains_and_no_generic_word():
    """The list is the six chains, without a word that would accept anything."""
    merchants = presets.CAFE_MERCHANTS

    for name in ("스타벅스", "투썸", "폴바셋", "커피빈", "메가MGC", "이디야"):
        assert name in merchants
    # ``카페`` would match every shop called a cafe, and a bare ``MEGA`` would
    # also match 메가박스 and 메가마트.
    assert "카페" not in merchants
    assert "MEGA" not in merchants


# --- A shop the card does not pay for --------------------------------------


def test_the_latte_purchase_earns_nothing():
    """The 2026-12-01 case: 2,500원 at 라떼 is 0원, not 500원.

    One cafe purchase a day is discounted, so the wrong answer was not only a
    wrong amount: it also spent the day's only cafe chance.
    """
    profile = make_profile()
    latte = tx(2_500, at(1, 8), "라떼", categories=("cafe",), id="latte")
    state = evaluated(profile, latte)

    assert state.month_benefit == 0
    assert state.discounts == []
    assert {item["merchant"]: item["reason"] for item in state.skipped} == {
        "라떼": "카페 지정 가맹점 아님"
    }
    cafe = state.services["time_plan"].areas["cafe"]
    assert cafe.discount == 0
    assert cafe.used_spend == 0
    assert cafe.count_monthly == 0
    assert cafe.remaining_daily == 1


def test_an_unlisted_cafe_does_not_spend_the_days_only_cafe_chance():
    """A 라떼 purchase does not stop the Starbucks an hour later."""
    profile = make_profile()
    state = evaluated(
        profile,
        tx(2_500, at(7, 8), "라떼", categories=("cafe",), id="latte"),
        tx(6_000, at(7, 9), "스타벅스 강남", id="starbucks"),
    )

    assert state.month_benefit == 600
    assert [item["transaction_id"] for item in state.discounts] == ["starbucks"]


def test_a_category_override_does_not_widen_the_cafe_area():
    """Rules > 카테고리 보정으로 라떼를 카페에 묶어도 할인은 없습니다."""
    overrides = {"cafe": ["라떼"]}
    profile = make_profile(category_overrides=overrides)
    latte = tx(
        2_500,
        at(1, 8),
        "라떼",
        categories=categories.resolve("라떼", overrides),
        id="latte",
    )

    assert latte.categories == ("cafe",)
    assert evaluated(profile, latte).month_benefit == 0


@pytest.mark.parametrize("merchant", ["메가마트", "메가박스"])
def test_a_mega_store_that_is_not_a_cafe_earns_nothing(merchant):
    """The list has no bare ``MEGA``, so 메가마트·메가박스 stay out."""
    profile = make_profile()

    state = evaluated(
        profile, tx(8_000, at(7, 10), merchant, categories=("cafe",))
    )

    assert state.month_benefit == 0


def test_a_quote_explains_that_the_shop_is_not_a_designated_cafe():
    """The pre-payment quote tells why the purchase earns nothing."""
    profile = make_profile()
    latte = tx(2_500, at(7, 8), "라떼", categories=("cafe",), id="latte")
    starbucks = tx(8_000, at(7, 9), "스타벅스", id="starbucks")

    unlisted = engine.quote(profile, [previous_spend()], latte, NOW)
    listed = engine.quote(profile, [previous_spend()], starbucks, NOW)

    assert unlisted["discount"] == 0
    assert unlisted["eligible"] is False
    assert unlisted["reason"] == "카페 지정 가맹점 아님"
    assert listed["discount"] == 800
    assert listed["eligible"] is True
    assert listed["area"] == "cafe"


def test_the_panel_rate_of_an_unlisted_cafe_is_none():
    """No rate is applied to a shop the cafe area does not pay for."""
    profile = make_profile()
    latte = tx(2_500, at(1, 8), "라떼", categories=("cafe",), id="latte")

    rate = engine.transaction_rate(profile, [previous_spend(), latte], latte, NOW)

    assert rate is None


# --- Other areas and cards keep their behaviour ----------------------------


def test_an_area_without_a_merchant_list_still_takes_every_shop():
    """A list the owner cleared means any merchant of the category."""
    services = copy.deepcopy(presets.SERVICES)
    services[0]["areas"][0]["merchants"] = []
    profile = make_profile(services=services)

    assert cafe_area(profile).merchants == ()
    assert evaluated(
        profile, tx(2_500, at(1, 8), "라떼", categories=("cafe",))
    ).month_benefit == 500


def test_a_hand_built_area_without_a_list_is_unaffected():
    """Another card's custom cafe-named area keeps matching by category."""
    services = copy.deepcopy(presets.SERVICES)
    area = services[0]["areas"][0]
    area["id"] = "coffee"
    area.pop("merchants", None)
    profile = make_profile(services=services)

    state = evaluated(profile, tx(4_000, at(7, 10), "라떼", categories=("cafe",)))

    assert state.month_benefit == 400
    assert state.discounts[0]["area"] == "coffee"


def test_the_mart_area_is_untouched():
    """Only the cafe area carries a list; the other areas match as before."""
    profile = make_profile()
    state = evaluated(profile, tx(30_000, at(7, 11), "이마트"))

    assert state.month_benefit == 3_000
    assert state.discounts[0]["area"] == "mart"


# --- The migrated card -----------------------------------------------------


def test_a_card_added_before_this_rule_gets_the_list():
    """A card keeps its own stored rules, so the list is filled in on upgrade."""
    profile = make_profile(services=services_without_cafe_list())

    assert cafe_area(profile).merchants == tuple(presets.CAFE_MERCHANTS)
    latte = tx(2_500, at(1, 8), "라떼", categories=("cafe",))
    assert evaluated(profile, latte).month_benefit == 0
    assert evaluated(profile, tx(8_000, at(7, 10), "스타벅스")).month_benefit == 800


def test_a_card_that_set_its_own_list_keeps_it():
    """A list the owner wrote is not replaced by the preset."""
    services = copy.deepcopy(presets.SERVICES)
    services[0]["areas"][0]["merchants"] = ["라떼"]
    profile = make_profile(services=services)

    assert cafe_area(profile).merchants == ("라떼",)
    assert evaluated(
        profile, tx(2_500, at(1, 8), "라떼", categories=("cafe",))
    ).month_benefit == 500


def test_an_area_edited_another_way_is_left_alone():
    """A stored cafe area with extra categories is the owner's own area."""
    services = services_without_cafe_list()
    services[0]["areas"][0]["categories"] = ["cafe", "restaurant"]
    profile = make_profile(services=services)

    assert cafe_area(profile).merchants == ()
    assert len(profile.services[0].areas) == len(presets.SERVICES[0]["areas"])


def test_a_current_card_is_not_rewritten():
    """The migration returns the stored services as they are when nothing is old."""
    services = copy.deepcopy(presets.SERVICES)

    assert presets.migrate_services(services) is services


def test_a_string_list_from_the_json_editor_is_read():
    """A comma separated string in the rules JSON is read like the panel fields."""
    services = services_without_cafe_list()
    services[0]["areas"][0]["merchants"] = "스타벅스, 이디야"
    profile = make_profile(services=services)

    assert cafe_area(profile).merchants == ("스타벅스", "이디야")
    assert evaluated(profile, tx(4_000, at(7, 10), "이디야커피")).month_benefit == 400
