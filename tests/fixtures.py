"""Sample messages and helpers shared by the tests."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from custom_components.card_benefit import builder, categories, presets
from custom_components.card_benefit.models import Transaction

KST = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 12, 5, 9, 0, tzinfo=KST)

# Real messages provided by the card owner.
SAMPLE_SHINHAN = (
    "신한카드(0330)승인 김*욱 8,700원(일시불) 12/03 16:28 서울아동병원 누적585,154원"
)
SAMPLE_SHINHAN_TYPO = (
    "신한카드(0330)승인 김*욱 8,705원(일시불) 11:/29 18:37 주식회사 카 누적585,154원"
)
SAMPLE_SHINHAN_OLD = (
    "신한카드(7912)승인 홍*동 10,000원(일시불)02/07 17:21 감성타코강남역점 누적 5,123,1234원"
)
SAMPLE_SHINHAN_CANCEL = (
    "신한카드(0330)승인취소 김*욱 8,700원(일시불) 12/04 10:05 서울아동병원 누적576,454원"
)
SAMPLE_SHINHAN_FOREIGN = (
    "[Web발신] 신한체크해외승인 홍*동(****) 12/05 13:23 12,205 엔 (JP)LAWSON ENT"
)
# Real overseas approval from the Shinhan app: the card reference follows the
# brand, the dollar amount precedes the timestamp and the country code is
# attached to the date.
SAMPLE_SHINHAN_FOREIGN_USD = (
    "신한(0330)해외승인 김*욱 20.88 달러       (LU)12/07 00:05 WWW.ALIEXP 누적619,176원"
)
SAMPLE_SHINHAN_FOREIGN_USD_CANCEL = (
    "신한(0330)해외승인취소 김*욱 20.88 달러 (LU)12/07 00:05 WWW.ALIEXP 누적616,479원"
)
# Labelled layout sent by the Shinhan app/SMS: the approval header is inside one
# bracket and every field carries a label, with the issuer footer at the end.
SAMPLE_SHINHAN_LABELED = (
    "[신한카드(0330)승인] 김*욱 - 승인금액: 12,623원(일시불) "
    "- 승인일시: 12/07 09:09 - 가맹점명: 비바리퍼블리카 "
    "- 누적금액: 631,799원 [신한카드 1544-7000]"
)


def card_data(**overrides):
    """Return the stored data of a test card."""
    data = {
        "name": "신한카드 Discount Plan+",
        "slug": "shinhan_0330",
        "brand": "신한카드",
        "product": "Discount Plan+",
        "card_ref": "0330",
        "card_kind": "신용",
        "holder": "본인",
        "group": "",
        "template_id": "shinhan",
        "template": "",
        "detect_keywords": ["신한"],
        "exclude_keywords": ["http", "https", "국제발신", "국외발신"],
        "billing_day": 1,
        "reset_basis": "calendar",
        "transit_type": "mobile",
        "registered_month": "",
        "plan_day": True,
        "tiers": presets.TIERS,
        "services": presets.SERVICES,
        "exclusions": presets.EXCLUSIONS,
        "category_overrides": {},
    }
    data.update(overrides)
    return data


def make_profile(**overrides):
    """Build a test card profile."""
    return builder.build_profile(card_data(**overrides), KST)


def tx(amount, at, merchant, **kwargs):
    """Build a test transaction with resolved merchant categories."""
    tags = set(kwargs.pop("tags", ()))
    return Transaction(
        id=kwargs.pop("id", f"{at.isoformat()}-{merchant}"),
        occurred_at=at,
        amount=amount,
        merchant=merchant,
        categories=kwargs.pop("categories", categories.resolve(merchant)),
        tags=tags,
        **kwargs,
    )
