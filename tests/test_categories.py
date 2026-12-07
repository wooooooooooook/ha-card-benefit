"""Tests for the merchant category dictionary and the overseas rule."""

from __future__ import annotations

from custom_components.card_benefit import categories


def test_foreign_currency_is_overseas():
    """A charge in a foreign currency was approved abroad."""
    assert categories.is_overseas("USD") is True
    assert categories.is_overseas("JPY", "JP") is True
    assert categories.is_overseas(None, "LU") is True


def test_won_charge_without_a_country_is_domestic():
    """A won charge without a country code is not an overseas approval."""
    assert categories.is_overseas("KRW") is False
    assert categories.is_overseas(None) is False
    assert categories.is_overseas("") is False
    assert categories.is_overseas(" ", "") is False


def test_country_code_alone_is_overseas():
    """An issuer can mark an overseas store while billing in won."""
    assert categories.is_overseas("KRW", "LU") is True


def test_overseas_is_added_once_for_a_foreign_charge():
    """A foreign merchant gains the overseas category ahead of its own."""
    values = categories.with_overseas(
        ("cafe",), currency="USD", country="LU", foreign=True
    )

    assert values == ("overseas", "cafe")
    assert (
        categories.with_overseas(
            values, currency="USD", country="LU", foreign=True
        )
        == values
    )


def test_domestic_charge_keeps_its_categories():
    """A domestic charge is classified by its merchant keywords only."""
    assert categories.with_overseas(("mart",), currency="KRW") == ("mart",)
    assert categories.with_overseas((), currency="KRW") == ()


def test_hand_classified_merchant_keeps_its_category():
    """A merchant classified in the panel is not forced back to overseas."""
    values = categories.with_overseas(
        ("cafe",),
        currency="USD",
        country="LU",
        foreign=True,
        merchant="WWW.ALIEXP",
        overrides={"cafe": ["WWW.ALIEXP"]},
    )

    assert values == ("cafe",)
    assert categories.manually_classified(
        "www.aliexp", {"cafe": ["WWW.ALIEXP"]}
    )
    assert not categories.manually_classified(
        "www.aliexp", {"overseas": ["WWW.ALIEXP"]}
    )
    assert not categories.manually_classified("www.aliexp", {})


def test_toss_shopping_is_not_online_shopping():
    """토스 쇼핑 is not one of the stores the online shopping area pays for."""
    assert categories.resolve("토스 쇼핑") == ()
    assert categories.resolve("토스쇼핑") == ()
    # The stores the table pays for keep their category.
    assert categories.resolve("쿠팡") == ("online_shopping",)
