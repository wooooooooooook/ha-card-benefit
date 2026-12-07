"""Built-in presets for Korean card usage messages.

Everything in this module is data, not behaviour: every limit, merchant
keyword, time window and exclusion can be overridden from a card subentry so a
card issuer changing its benefits never requires a code change.

The Shinhan preset reproduces the official "신한카드 Discount Plan+" benefit
table. Presets for other issuers are intentionally not shipped until real
messages are collected; users start from the Shinhan values and adjust them.
"""

from __future__ import annotations

from typing import Any

from . import categories

TEMPLATE_SHINHAN = "shinhan"
TEMPLATE_SHINHAN_FOREIGN = "shinhan_foreign"
TEMPLATE_GENERIC = "generic"

_SHINHAN = (
    r"^\s*(?:\[[^\]]*\]\s*)*"
    r"신한(?P<card_kind>체크|카드)?\s*"
    r"\((?P<card_ref>\d{3,4}|\*{2,4})\)\s*"
    r"(?P<action>승인취소|승인)\s*"
    r"(?P<holder>\S+?)\s*"
    r"(?P<amount>[\d,]+)\s*원\s*"
    r"\(\s*(?P<kind>일시불|할부|체크|(?P<installment>\d+)\s*개월[^)]*)\s*\)\s*"
    r"(?P<date>\d{1,2}\s*[:/]+\s*\d{1,2})\s*"
    r"(?P<time>\d{1,2}:\d{2})?\s*"
    r"(?P<merchant>.+)$"
)

_SHINHAN_FOREIGN = (
    # Overseas approval of the current app/check card layout: the card
    # reference sits right after the brand, the foreign amount comes before
    # the timestamp and the country code is glued to the date.
    # 신한(0330)해외승인 김*욱 20.88 달러 (LU)12/07 00:05 WWW.ALIEXP 누적619,176원
    r"^\s*(?:\[[^\]]*\]\s*)*"
    r"신한(?P<card_kind>체크|카드)?\s*"
    r"(?:\((?P<card_ref>\d{3,4}|\*{2,4})\)\s*)?"
    r"해외(?P<action>승인취소|승인)\s*"
    r"(?P<holder>\S+?)\s*"
    r"(?P<foreign_amount>[\d,.]+)\s*"
    r"(?P<currency>엔|달러|유로|USD|JPY|EUR)\s*"
    r"(?:\((?P<country>[A-Z]{2})\)\s*)?"
    r"(?P<date>\d{1,2}\s*/\s*\d{1,2})\s*"
    r"(?P<time>\d{1,2}:\d{2})\s*"
    r"(?P<merchant>.+)$"
)

_SHINHAN_FOREIGN_LEGACY = (
    # Older layout: the masked card reference follows the holder and the
    # foreign amount follows the timestamp.
    # [Web발신] 신한체크해외승인 홍*동(****) 12/05 13:23 12,205 엔 (JP)LAWSON ENT
    r"^\s*(?:\[[^\]]*\]\s*)*"
    r"신한(?P<card_kind>체크|카드)?\s*"
    r"해외(?P<action>승인취소|승인)\s*"
    r"(?P<holder>\S+?)\s*"
    r"(?:\((?P<card_ref>\d{3,4}|\*{2,4})\)\s*)?"
    r"(?P<date>\d{1,2}\s*/\s*\d{1,2})\s*"
    r"(?P<time>\d{1,2}:\d{2})\s*"
    r"(?P<foreign_amount>[\d,.]+)\s*"
    r"(?P<currency>엔|달러|유로|USD|JPY|EUR)\s*"
    r"(?:\((?P<country>[A-Z]{2})\)\s*)?"
    r"(?P<merchant>.+)$"
)

_SHINHAN_LABELED = (
    # Labelled message layout used by the Shinhan app / card SMS: the whole
    # approval header is inside one bracket and every field has a label.
    # [신한카드(0330)승인] 김*욱 - 승인금액: 12,623원(일시불)
    #   - 승인일시: 12/07 09:09 - 가맹점명: 비바리퍼블리카
    #   - 누적금액: 631,799원 [신한카드 1544-7000]
    r"^\s*(?:\[(?!\s*신한)[^\]]*\]\s*)*"
    r"\[\s*신한(?:카드)?\s*"
    r"\(\s*(?P<card_ref>[\d*]{3,4})\s*\)\s*"
    r"(?P<action>승인취소|승인)\s*\]\s*"
    r"(?P<holder>\S+?)\s*"
    r"(?:-\s*)?승인금액\s*:\s*(?P<amount>[\d,]+)\s*원?\s*"
    r"(?:\(\s*(?P<kind>일시불|할부|체크|(?:할부\s*)?(?P<installment>\d+)\s*개월[^)]*)\s*\))?\s*"
    r"(?:-\s*)?(?:(?:승인|이용)일시\s*:\s*)?"
    r"(?P<date>(?:\d{4}\s*/\s*)?\d{1,2}\s*/\s*\d{1,2})\s*"
    r"(?P<time>\d{1,2}:\d{2})(?::\d{2})?\s*"
    r"(?:-\s*)?(?:가맹점명?\s*:\s*)?"
    r"(?P<merchant>.+?)"
    r"(?:\s*-?\s*누적\s*금액\s*:\s*(?P<cumulative>[\d,]+)\s*원?)?"
    r"(?:\s*\[[^\]]*\])?"
    r"(?:\s*-\s*)?"
    r"\s*$"
)

_GENERIC = (
    r"^\s*(?:\[[^\]]*\]\s*)*"
    r"(?P<brand>[가-힣A-Za-z0-9]+카드)\s*"
    r"[\(\[]?(?P<card_ref>\d{3,4}|\*{2,4})[\)\]]?\s*"
    r"(?P<action>승인취소|승인)\s*"
    r"(?P<holder>\S+?)\s*"
    r"(?P<amount>[\d,]+)\s*원\s*"
    r"(?:\(\s*(?P<kind>[^)]*)\s*\))?\s*"
    r"(?P<date>\d{1,2}/\d{1,2})\s*"
    r"(?P<time>\d{1,2}:\d{2})\s*"
    r"(?P<merchant>.+)$"
)

TEMPLATES: dict[str, dict[str, Any]] = {
    TEMPLATE_SHINHAN: {
        "name": "신한카드 (국내 승인/취소)",
        "pattern": _SHINHAN,
        "extra_patterns": [_SHINHAN_LABELED],
    },
    TEMPLATE_SHINHAN_FOREIGN: {
        "name": "신한카드 (해외 승인)",
        "pattern": _SHINHAN_FOREIGN,
        "extra_patterns": [_SHINHAN_FOREIGN_LEGACY],
    },
    TEMPLATE_GENERIC: {
        "name": "일반 카드 (직접 조정 필요)",
        "pattern": _GENERIC,
    },
}

TIERS: list[dict[str, Any]] = [
    {
        "min_spend": 0,
        "limits": {
            "time_plan": 0,
            "daily_plan": 0,
            "monthly_plan": 0,
            "movie": 0,
        },
        "monthly_cap": 0,
        "reward": 0,
    },
    {
        "min_spend": 400_000,
        "limits": {
            "time_plan": 5_000,
            "daily_plan": 15_000,
            "monthly_plan": 5_000,
            "movie": 5_000,
        },
        "monthly_cap": 30_000,
        "reward": 0,
    },
    {
        "min_spend": 800_000,
        "limits": {
            "time_plan": 10_000,
            "daily_plan": 25_000,
            "monthly_plan": 10_000,
            "movie": 5_000,
        },
        "monthly_cap": 50_000,
        "reward": 0,
    },
    {
        "min_spend": 1_200_000,
        "limits": {
            "time_plan": 15_000,
            "daily_plan": 35_000,
            "monthly_plan": 15_000,
            "movie": 5_000,
        },
        "monthly_cap": 70_000,
        "reward": 0,
    },
    {
        "min_spend": 1_500_000,
        "limits": {
            "time_plan": 15_000,
            "daily_plan": 35_000,
            "monthly_plan": 15_000,
            "movie": 5_000,
        },
        "monthly_cap": 73_000,
        "reward": 3_000,
    },
    {
        "min_spend": 1_800_000,
        "limits": {
            "time_plan": 20_000,
            "daily_plan": 50_000,
            "monthly_plan": 20_000,
            "movie": 5_000,
        },
        "monthly_cap": 100_000,
        "reward": 5_000,
    },
]

SERVICES: list[dict[str, Any]] = [
    {
        "id": "time_plan",
        "name": "Time Plan",
        "areas": [
            {
                "id": "cafe",
                "name": "카페",
                "categories": ["cafe"],
                "rate": 0.10,
                "per_txn_cap": 10_000,
                "daily_count": 1,
                "start": "07:00",
                "end": "15:00",
                "channels": ["offline", "smart_order"],
                "priority": 30,
            },
            {
                "id": "restaurant",
                "name": "음식점",
                "categories": ["restaurant"],
                "rate": 0.10,
                "per_txn_cap": 10_000,
                "daily_count": 1,
                "start": "07:00",
                "end": "15:00",
                "channels": ["offline"],
                "priority": 20,
            },
            {
                "id": "convenience",
                "name": "편의점",
                "categories": ["convenience"],
                "rate": 0.10,
                "per_txn_cap": 10_000,
                "daily_count": 1,
                "start": "18:00",
                "end": "22:00",
                "channels": ["offline"],
                "priority": 20,
            },
            {
                "id": "delivery",
                "name": "배달앱",
                "categories": ["delivery"],
                "rate": 0.10,
                "per_txn_cap": 10_000,
                "daily_count": 1,
                "start": "18:00",
                "end": "22:00",
                "channels": ["inapp"],
                "priority": 30,
            },
        ],
    },
    {
        "id": "daily_plan",
        "name": "Daily Plan",
        "areas": [
            {
                "id": "shopping",
                "name": "쇼핑",
                "categories": ["mart", "online_shopping", "outlet", "accessories"],
                "rate": 0.10,
                "per_txn_cap": 50_000,
                "daily_count": 1,
                "monthly_count": 5,
                "channels": ["offline", "app"],
                "priority": 10,
            },
            {
                "id": "move",
                "name": "이동",
                "categories": ["fuel", "car_sharing", "parking", "taxi"],
                "rate": 0.05,
                "per_txn_cap": 50_000,
                "daily_count": 1,
                "monthly_count": 5,
                "channels": ["offline", "app"],
                "exclude_keywords": ["LPG"],
                "priority": 10,
            },
            {
                "id": "living",
                "name": "생활",
                "categories": ["overseas", "hospital", "salon", "bookstore"],
                "rate": 0.05,
                "per_txn_cap": 50_000,
                "daily_count": 1,
                "monthly_count": 5,
                "channels": ["offline", "app"],
                "priority": 10,
            },
        ],
    },
    {
        "id": "monthly_plan",
        "name": "Monthly Plan",
        "areas": [
            {
                "id": "utility",
                "name": "공과금",
                "categories": ["utility", "telecom"],
                "rate": 0.10,
                "per_txn_cap": 50_000,
                "monthly_count": 1,
                "channels": ["auto_pay"],
                "priority": 20,
            },
            {
                "id": "subscription",
                "name": "디지털구독·멤버십",
                "categories": ["subscription", "membership"],
                "rate": 0.20,
                "per_txn_cap": 10_000,
                "channels": ["auto_pay"],
                "priority": 20,
            },
            {
                "id": "fitness",
                "name": "피트니스",
                "categories": ["fitness"],
                "rate": 0.05,
                "per_txn_cap": 100_000,
                "daily_count": 1,
                "channels": ["offline"],
                "priority": 10,
            },
        ],
    },
    {
        "id": "movie",
        "name": "영화 예매",
        "areas": [
            {
                "id": "cinema",
                "name": "영화",
                "categories": ["movie"],
                "fixed_amount": 5_000,
                "min_amount": 12_000,
                "monthly_count": 1,
                "channels": ["offline", "app"],
                "priority": 10,
            },
        ],
    },
]

EXCLUSIONS: list[dict[str, Any]] = [
    {
        "id": "cash_advance",
        "name": "단기/장기카드대출",
        "keywords": ["현금서비스", "카드론"],
        "kinds": ["현금서비스", "카드론", "단기카드대출", "장기카드대출"],
        "exclude_qualifying": True,
        "exclude_discount": True,
    },
    {
        "id": "fees",
        "name": "연회비·수수료·이자",
        "keywords": ["연회비", "할부수수료", "연체이자", "수수료"],
        "exclude_qualifying": True,
        "exclude_discount": True,
    },
    {
        "id": "gift_card",
        "name": "기프트/선불카드 구매·충전",
        "keywords": ["기프트카드", "선불카드"],
        "exclude_qualifying": True,
        "exclude_discount": True,
    },
    {
        "id": "taxes",
        "name": "국세·지방세·환경개선부담금",
        "keywords": ["국세", "지방세", "환경개선부담금", "지방세외수입"],
        "exclude_qualifying": True,
        "exclude_discount": True,
    },
    {
        "id": "insurance",
        "name": "4대보험",
        "keywords": ["국민연금", "고용보험", "건강보험", "산재보험"],
        "exclude_qualifying": True,
        "exclude_discount": True,
    },
    {
        "id": "education",
        "name": "등록금·학원비",
        "keywords": [
            "등록금",
            "스쿨뱅킹",
            "유치원",
            "초등학교",
            "중학교",
            "고등학교",
            "대학교",
        ],
        "exclude_qualifying": True,
        "exclude_discount": True,
    },
    {
        "id": "utilities",
        "name": "아파트관리비·도시가스·전기·수도·TV수신료",
        "keywords": [
            "아파트관리비",
            "도시가스",
            "전기요금",
            "수도요금",
            "TV수신료",
            "KBS수신료",
        ],
        "exclude_qualifying": True,
        "exclude_discount": False,
    },
    {
        "id": "gift_certificates",
        "name": "상품권/선불전자지급수단",
        "keywords": ["상품권", "선불전자지급수단"],
        "exclude_qualifying": True,
        "exclude_discount": True,
    },
    {
        "id": "prepaid_points",
        "name": "포인트·캐시·예치금 구매·충전",
        "keywords": ["포인트충전", "캐시충전", "예치금", "사이버머니"],
        "exclude_qualifying": True,
        "exclude_discount": True,
    },
    {
        "id": "rail",
        "name": "철도 업종",
        "keywords": ["코레일", "KTX", "SRT", "무궁화", "철도"],
        "exclude_qualifying": True,
        "exclude_discount": True,
    },
    {
        "id": "interest_free",
        "name": "무이자할부",
        "tags": ["interest_free"],
        "exclude_qualifying": False,
        "exclude_discount": True,
    },
    {
        "id": "point_use",
        "name": "포인트 사용거래",
        "tags": ["point_use"],
        "exclude_qualifying": False,
        "exclude_discount": True,
    },
    {
        "id": "promotion",
        "name": "타 프로모션 할인",
        "tags": ["promo"],
        "exclude_qualifying": False,
        "exclude_discount": True,
    },
]

SHINHAN_DISCOUNT_PLAN_PLUS: dict[str, Any] = {
    "brand": "신한카드",
    "product": "Discount Plan+",
    "verified": True,
    "template_id": TEMPLATE_SHINHAN,
    "detect_keywords": ["신한"],
    "exclude_keywords": ["http", "https", "국제발신", "국외발신"],
    "billing_day": 25,
    "reset_basis": "calendar",
    "transit_type": "physical",
    "plan_day": True,
    "annual_fee": 50_000,
    "tiers": TIERS,
    "services": SERVICES,
    "exclusions": EXCLUSIONS,
    "category_overrides": {},
}


def template_pattern(template_id: str | None) -> str | None:
    """Return the primary regular expression of a preset template."""
    if not template_id:
        return None
    return TEMPLATES.get(template_id, {}).get("pattern")


def template_patterns(template_id: str | None) -> list[str]:
    """Return every regular expression of a preset template.

    A card issuer can send the same kind of message in more than one layout,
    so the preset keeps the current pattern first and older layouts in
    ``extra_patterns``.
    """
    if not template_id:
        return []
    entry = TEMPLATES.get(template_id)
    if not entry:
        return []
    patterns = [entry["pattern"]]
    patterns.extend(entry.get("extra_patterns", ()))
    return patterns


def template_name(template_id: str) -> str:
    """Return the display name of a preset template."""
    return TEMPLATES.get(template_id, {}).get("name", template_id)


def detect_keywords(brand: str | None) -> list[str]:
    """Return default detection keywords for a card brand."""
    if not brand:
        return []
    short = brand.replace("카드", "").strip()
    return [short] if short else []


def advanced_defaults() -> dict[str, Any]:
    """Return the default advanced (JSON) editor data."""
    return {
        "tiers": TIERS,
        "services": SERVICES,
        "exclusions": EXCLUSIONS,
        "category_overrides": {},
    }


def advanced_from_data(data: dict[str, Any]) -> dict[str, Any]:
    """Return a card's advanced rules, using presets for missing keys."""
    defaults = advanced_defaults()
    return {
        key: data.get(key, value)
        for key, value in defaults.items()
    }


def merge_advanced(advanced: dict[str, Any]) -> dict[str, Any]:
    """Merge user JSON over the presets, keeping missing keys as defaults."""
    merged = advanced_defaults()
    for key in ("tiers", "services", "exclusions"):
        value = advanced.get(key)
        if isinstance(value, list):
            merged[key] = value
    overrides = advanced.get("category_overrides")
    if isinstance(overrides, dict):
        merged["category_overrides"] = {
            str(category): [str(item) for item in items]
            for category, items in overrides.items()
            if isinstance(items, list)
        }
    return merged


def default_category_keywords() -> dict[str, list[str]]:
    """Return the shipped merchant keyword dictionary."""
    return {category: list(items) for category, items in categories.DEFAULT_KEYWORDS.items()}
