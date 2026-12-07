"""Tests for the message parser."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from custom_components.card_benefit import builder, parser, presets
from tests.fixtures import (
    KST,
    card_data,
    NOW,
    SAMPLE_SHINHAN,
    SAMPLE_SHINHAN_CANCEL,
    SAMPLE_SHINHAN_FOREIGN,
    SAMPLE_SHINHAN_FOREIGN_USD,
    SAMPLE_SHINHAN_FOREIGN_USD_CANCEL,
    SAMPLE_SHINHAN_LABELED,
    SAMPLE_SHINHAN_OLD,
    SAMPLE_SHINHAN_TYPO,
)


def _parse(message: str, posted_at: datetime = NOW, **kwargs):
    return parser.parse_message(
        message, posted_at=posted_at, tz=KST, **kwargs
    )


def test_real_shinhan_sample():
    """The real sample is parsed with amount, merchant and time."""
    parsed = _parse(SAMPLE_SHINHAN)

    assert parsed.matched is True
    assert parsed.error is None
    assert parsed.card_ref == "0330"
    assert parsed.amount == 8700
    assert parsed.currency == "KRW"
    assert parsed.kind == "일시불"
    assert parsed.installment_months is None
    assert parsed.merchant == "서울아동병원"
    assert parsed.cumulative == 585154
    assert parsed.cancelled is False
    assert parsed.occurred_at == datetime(2026, 12, 3, 16, 28, tzinfo=KST)
    assert "hospital" in parsed.categories


def test_message_time_uses_card_timezone():
    """A UTC notification timestamp does not turn KST card time into UTC."""
    parsed = parser.parse_message(
        SAMPLE_SHINHAN,
        posted_at=datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc),
        tz=KST,
    )

    assert parsed.ok
    assert parsed.occurred_at == datetime(2026, 12, 3, 16, 28, tzinfo=KST)


def test_naive_notification_time_uses_card_timezone():
    """A timestamp without an offset is interpreted as card local time."""
    parsed = parser.parse_message(
        SAMPLE_SHINHAN,
        posted_at=datetime(2026, 12, 5, 9, 0),
        tz=KST,
    )

    assert parsed.ok
    assert parsed.occurred_at == datetime(2026, 12, 3, 16, 28, tzinfo=KST)


def test_real_shinhan_sample_with_typo_date():
    """A malformed 11:/29 date still parses instead of being dropped."""
    parsed = _parse(SAMPLE_SHINHAN_TYPO)

    assert parsed.ok
    assert parsed.amount == 8705
    assert parsed.merchant == "주식회사 카"
    assert parsed.occurred_at == datetime(2026, 11, 29, 18, 37, tzinfo=KST)


def test_old_format_without_space():
    """The older template without spaces after the kind still parses."""
    parsed = _parse(SAMPLE_SHINHAN_OLD)

    assert parsed.ok
    assert parsed.amount == 10000
    assert parsed.card_ref == "7912"
    assert parsed.occurred_at == datetime(2026, 2, 7, 17, 21, tzinfo=KST)


def test_cancellation_message():
    """A cancellation message is flagged as a cancellation."""
    parsed = _parse(SAMPLE_SHINHAN_CANCEL)

    assert parsed.ok
    assert parsed.cancelled is True
    assert parsed.amount == 8700


def test_foreign_message():
    """A foreign purchase is parsed and flagged as foreign."""
    parsed = _parse(SAMPLE_SHINHAN_FOREIGN)

    assert parsed.ok
    assert parsed.foreign is True
    assert parsed.currency == "JPY"
    assert parsed.amount == 12205
    # 12,205 엔 at the fallback 9.30 won/엔, marked up by the default 2.18%.
    assert parsed.krw_base_amount == 113_507
    assert parsed.krw_amount == 115_981
    assert parsed.fx_markup_pct == 2.18
    assert parsed.exchange_rate == 9.30
    assert parsed.exchange_rate_source == "fallback"
    assert parsed.country == "JP"
    assert parsed.merchant == "LAWSON ENT"


def test_foreign_message_honours_the_card_markup():
    """The card's spread and fees decide the won value of a foreign charge."""
    at = datetime(2026, 12, 7, 0, 10, tzinfo=KST)

    off = _parse(SAMPLE_SHINHAN_FOREIGN_USD, posted_at=at, markup_pct=0)
    visa = _parse(SAMPLE_SHINHAN_FOREIGN_USD, posted_at=at, markup_pct=2.28)

    assert off.krw_amount == 29_232
    assert off.fx_markup_pct == 0
    assert visa.krw_amount == round(29_232 * 1.0228)
    assert visa.fx_markup_pct == 2.28


def test_foreign_dollar_message_from_the_app():
    """The current overseas layout (USD, country glued to the date) parses."""
    parsed = _parse(
        SAMPLE_SHINHAN_FOREIGN_USD,
        posted_at=datetime(2026, 12, 7, 0, 10, tzinfo=KST),
    )

    assert parsed.ok
    assert parsed.foreign is True
    assert parsed.card_ref == "0330"
    assert parsed.amount == 20.88
    assert parsed.currency == "USD"
    # 20.88 USD at the fallback 1,400 won/USD, plus the 2.18% card markup.
    assert parsed.krw_base_amount == 29_232
    assert parsed.krw_amount == 29_869
    assert parsed.fx_markup_pct == 2.18
    assert parsed.exchange_rate == 1400.0
    assert parsed.exchange_rate_source == "fallback"
    assert parsed.country == "LU"
    assert parsed.kind == "해외"
    assert parsed.merchant == "WWW.ALIEXP"
    assert parsed.cumulative == 619176
    assert parsed.cancelled is False
    assert parsed.occurred_at == datetime(2026, 12, 7, 0, 5, tzinfo=KST)


def test_foreign_dollar_message_accepts_iso_currency_and_us_country():
    """An overseas layout with ``USD`` and ``(US)`` parses the same way."""
    parsed = _parse(
        "신한카드(0330)해외승인 김*욱 20.88 USD (US)12/07 00:05 AMAZON.COM 누적619,176원",
        posted_at=datetime(2026, 12, 7, 0, 10, tzinfo=KST),
    )

    assert parsed.ok
    assert parsed.amount == 20.88
    assert parsed.currency == "USD"
    assert parsed.country == "US"
    assert parsed.merchant == "AMAZON.COM"
    assert parsed.cumulative == 619176


def test_foreign_dollar_message_is_classified_as_overseas():
    """A foreign approval earns the overseas category for an unknown store."""
    parsed = _parse(
        SAMPLE_SHINHAN_FOREIGN_USD,
        posted_at=datetime(2026, 12, 7, 0, 10, tzinfo=KST),
    )

    assert parsed.ok
    assert parsed.categories == ("overseas",)


def test_domestic_message_is_not_classified_as_overseas():
    """A won charge keeps its merchant category without overseas."""
    parsed = _parse(SAMPLE_SHINHAN)

    assert "overseas" not in parsed.categories
    assert "hospital" in parsed.categories


def test_hand_classified_merchant_is_not_forced_to_overseas():
    """A merchant classified in the panel keeps that category."""
    parsed = _parse(
        SAMPLE_SHINHAN_FOREIGN_USD,
        posted_at=datetime(2026, 12, 7, 0, 10, tzinfo=KST),
        overrides={"cafe": ["WWW.ALIEXP"]},
    )

    assert parsed.ok
    assert parsed.categories == ("cafe",)


def test_foreign_dollar_cancellation_message():
    """The overseas cancellation layout keeps its flag and foreign amount."""
    parsed = _parse(
        SAMPLE_SHINHAN_FOREIGN_USD_CANCEL,
        posted_at=datetime(2026, 12, 7, 0, 10, tzinfo=KST),
    )

    assert parsed.ok
    assert parsed.foreign is True
    assert parsed.cancelled is True
    assert parsed.amount == 20.88
    assert parsed.currency == "USD"
    assert parsed.krw_amount == 29_869
    assert parsed.cumulative == 616479


def test_labelled_shinhan_message():
    """The labelled app layout (bracketed header, `- 승인금액:` fields) parses."""
    parsed = _parse(
        SAMPLE_SHINHAN_LABELED,
        posted_at=datetime(2026, 12, 7, 9, 15, tzinfo=KST),
    )

    assert parsed.ok
    assert parsed.card_ref == "0330"
    assert parsed.amount == 12623
    assert parsed.currency == "KRW"
    assert parsed.kind == "일시불"
    assert parsed.installment_months is None
    assert parsed.merchant == "비바리퍼블리카"
    assert parsed.cumulative == 631799
    assert parsed.cancelled is False
    assert parsed.occurred_at == datetime(2026, 12, 7, 9, 9, tzinfo=KST)


def test_labelled_message_without_commas_or_cumulative():
    """Amount without commas and a missing 누적금액/footer still parse."""
    parsed = _parse(
        "[신한카드(0330)승인] 김*욱 - 승인금액: 12623원(일시불) - 승인일시: 12/07 09:09 "
        "- 가맹점명: 비바리퍼블리카"
    )

    assert parsed.ok
    assert parsed.amount == 12623
    assert parsed.merchant == "비바리퍼블리카"
    assert parsed.cumulative is None


def test_labelled_message_keeps_merchant_without_cumulative_label():
    """A footer and a dangling separator do not leak into the merchant."""
    parsed = _parse(
        "[신한카드(0330)승인] 김*욱 - 승인금액: 12,623원(일시불) - 승인일시: 12/07 09:09 "
        "- 가맹점명: 비바리퍼블리카 - [신한카드 1544-7000]"
    )

    assert parsed.ok
    assert parsed.merchant == "비바리퍼블리카"
    assert parsed.cumulative is None


def test_labelled_message_installment():
    """An installment label records the months and the 할부 kind."""
    parsed = _parse(
        "[신한카드(0330)승인] 김*욱 - 승인금액: 300,000원(3개월 무이자) "
        "- 승인일시: 12/07 09:09 - 가맹점명: 이마트 - 누적금액: 631,799원"
    )

    assert parsed.ok
    assert parsed.kind == "할부"
    assert parsed.installment_months == 3
    assert parsed.merchant == "이마트"
    assert parsed.cumulative == 631799
    assert parsed.categories == ("mart",)


def test_labelled_cancellation_with_year_and_seconds():
    """A cancellation with a full year and seconds keeps every field."""
    parsed = _parse(
        "[Web발신][신한카드(0330)승인취소] 김*욱 - 승인금액: 12,623원(일시불) "
        "- 승인일시: 2026/12/07 09:09:31 - 가맹점명: 비바리퍼블리카 "
        "- 누적금액: 619,176원 [신한카드 1544-7000]"
    )

    assert parsed.ok
    assert parsed.cancelled is True
    assert parsed.amount == 12623
    assert parsed.cumulative == 619176
    assert parsed.occurred_at == datetime(2026, 12, 7, 9, 9, tzinfo=KST)


def test_labelled_message_is_matched_by_the_card_profile():
    """The detection keyword in the bracketed header is enough to claim it."""
    profile = builder.build_profile(card_data(), KST)

    assert builder.matches_card(profile, SAMPLE_SHINHAN_LABELED) is True


def test_unrelated_message_does_not_match():
    """A non-card message is ignored instead of raising."""
    parsed = _parse("안녕하세요. 내일 회의 시간 변경되었습니다.")

    assert parsed.matched is False
    assert parsed.error == "no_match"


def test_fullwidth_message_is_normalized():
    """Full width characters from copy/paste still parse."""
    full_width = (
        "신한카드（０３３０）승인 김*욱 ８,７００원（일시불） "
        "１２/０３ １６:２８ 서울아동병원 누적５８５,１５４원"
    )
    parsed = _parse(full_width)

    assert parsed.ok
    assert parsed.amount == 8700
    assert parsed.merchant == "서울아동병원"


def test_year_rollover_to_previous_year():
    """A December message received in January belongs to the previous year."""
    parsed = _parse(
        "신한카드(0330)승인 김*욱 8,700원(일시불) 12/31 23:10 서울아동병원 누적585,154원",
        posted_at=datetime(2026, 1, 2, 9, 0, tzinfo=KST),
    )

    assert parsed.ok
    assert parsed.occurred_at == datetime(2025, 12, 31, 23, 10, tzinfo=KST)


def test_year_rollover_to_next_year():
    """A January message received in December belongs to the next year."""
    parsed = _parse(
        "신한카드(0330)승인 김*욱 8,700원(일시불) 01/02 10:10 서울아동병원 누적585,154원",
        posted_at=datetime(2026, 12, 31, 23, 0, tzinfo=KST),
    )

    assert parsed.ok
    assert parsed.occurred_at == datetime(2027, 1, 2, 10, 10, tzinfo=KST)


def test_installment_kind():
    """An installment message records the number of months."""
    parsed = _parse(
        "신한카드(0330)승인 김*욱 300,000원(6개월 무이자) 12/03 16:28 이마트 누적585,154원"
    )

    assert parsed.ok
    assert parsed.kind == "할부"
    assert parsed.installment_months == 6
    assert parsed.categories == ("mart",)


def test_custom_template_validation():
    """Templates must compile and capture the amount and merchant groups."""
    pattern = presets.TEMPLATES[presets.TEMPLATE_SHINHAN]["pattern"]
    assert parser.validate_template(pattern)["valid"] is True
    assert parser.validate_template("(")["valid"] is False
    assert parser.validate_template("^abc$")["valid"] is False


def test_custom_template_is_used():
    """A custom template overrides the preset."""
    template = (
        r"^\[카드\] (?P<amount>[\d,]+)원 (?P<merchant>.+?) "
        r"(?P<date>\d{1,2}/\d{1,2}) (?P<time>\d{1,2}:\d{2})$"
    )
    parsed = parser.parse_message(
        "[카드] 12,000원 스타벅스 12/03 10:00",
        template=template,
        posted_at=NOW,
        tz=KST,
    )

    assert parsed.ok
    assert parsed.amount == 12000
    assert parsed.merchant == "스타벅스"
    assert parsed.occurred_at == datetime(2026, 12, 3, 10, 0, tzinfo=KST)


def test_matches_card_requires_detection_keywords():
    """Detection keywords and exclusions gate the card."""
    profile = builder.build_profile(card_data(), KST)

    assert builder.matches_card(profile, SAMPLE_SHINHAN) is True
    assert builder.matches_card(profile, "다른카드(1234)승인 김*욱 8,700원") is False
    assert (
        builder.matches_card(
            profile,
            "신한카드(0330)승인 김*욱 8,700원 http://evil.example.com",
        )
        is False
    )


def test_masked_card_reference():
    """Masked references (1*3*) match the literal characters."""
    profile = builder.build_profile(
        card_data(card_ref="1*3*", detect_keywords=["신한"]), KST
    )
    assert (
        builder.matches_card(
            profile, "신한카드(1*3*)승인 김*욱 8,700원(일시불) 12/03 16:28 병원"
        )
        is True
    )


def test_unknown_template_returns_error():
    """A missing template is reported instead of raising."""
    parsed = parser.parse_message(SAMPLE_SHINHAN, template_id="missing", posted_at=NOW)

    assert parsed.matched is False
    assert parsed.error == "template_missing"


@pytest.mark.parametrize("message", ["", "   "])
def test_empty_message(message: str):
    """Empty messages never raise."""
    parsed = parser.parse_message(message, posted_at=NOW)
    assert parsed.matched is False
