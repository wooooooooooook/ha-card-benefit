"""Merchant keyword dictionary and category matching.

The dictionary is user editable: a card subentry stores ``category_overrides``
which are merged on top of these defaults. Matching happens on the normalized
merchant name, case insensitive, and the longest keyword wins so that
"배달의민족" is not shadowed by a generic "배달".
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

# The category an overseas benefit area listens to. It is not derived from the
# merchant name: a foreign approval is classified by the charge itself.
OVERSEAS = "overseas"

DEFAULT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "cafe": (
        "스타벅스",
        "투썸",
        "폴바셋",
        "커피빈",
        "메가MGC커피",
        "메가커피",
        "이디야",
        "커피",
        "카페",
        "베이커리",
        "파리바게뜨",
        "뚜레쥬르",
    ),
    "restaurant": (
        "한식",
        "일식",
        "양식",
        "중식",
        "패스트푸드",
        "뷔페",
        "분식",
        "김밥",
        "식당",
        "음식점",
        "맥도날드",
        "롯데리아",
        "버거킹",
        "서브웨이",
        "KFC",
    ),
    "convenience": (
        "CU",
        "GS25",
        "세븐일레븐",
        "이마트24",
        "미니스톱",
        "편의점",
    ),
    "delivery": (
        "배달의민족",
        "배민",
        "요기요",
        "쿠팡이츠",
        "땡겨요",
        "배달",
    ),
    "mart": (
        "트레이더스",
        "이마트",
        "롯데마트",
        "홈플러스",
        "코스트코",
        "하나로마트",
        "농협하나로",
        "마트",
    ),
    "online_shopping": (
        "네이버플러스",
        "네이버쇼핑",
        "쿠팡",
        "SSG",
        "무신사",
        "29CM",
        "11번가",
        "G마켓",
        "지마켓",
        "옥션",
        "컬리",
        "온라인쇼핑",
    ),
    "outlet": (
        "프리미엄아울렛",
        "신세계사이먼",
        "아울렛",
    ),
    "accessories": (
        "올리브영",
        "다이소",
        "잡화",
    ),
    "fuel": (
        "SK에너지",
        "GS칼텍스",
        "HD현대오일뱅크",
        "S-OIL",
        "주유소",
        "주유",
    ),
    "car_sharing": (
        "쏘카",
        "그린카",
        "카쉐어링",
    ),
    "parking": (
        "주차장",
        "하이파킹",
        "주차",
    ),
    "taxi": (
        "카카오T",
        "우버",
        "타다",
        "택시",
    ),
    "overseas": ("해외",),
    "hospital": (
        "종합병원",
        "개인병원",
        "병원",
        "의원",
        "약국",
        "치과",
        "한의원",
        "응급실",
    ),
    "salon": (
        "미용실",
        "미용",
        "헤어",
    ),
    "bookstore": (
        "교보문고",
        "YES24",
        "예스24",
        "알라딘",
        "온라인서점",
    ),
    "utility": (
        "아파트관리비",
        "관리비",
        "도시가스",
        "한국전력",
        "전기요금",
        "수도요금",
        "상수도",
        "TV수신료",
        "KBS수신료",
    ),
    "telecom": (
        "SKT",
        "KT",
        "LGU+",
        "LG유플러스",
        "유플러스",
        "통신요금",
        "휴대폰요금",
        "알뜰폰",
        "통신",
    ),
    "subscription": (
        "넷플릭스",
        "유튜브",
        "티빙",
        "디즈니",
        "밀리의서재",
        "왓챠",
        "웨이브",
    ),
    "membership": (
        "네이버플러스",
        "쿠팡와우",
    ),
    "fitness": (
        "스포츠센터",
        "테니스",
        "골프",
        "수영장",
        "피트니스",
        "레포츠",
    ),
    "movie": (
        "CGV",
        "롯데시네마",
        "메가박스",
        "영화",
    ),
    "transit": (
        "지하철",
        "버스",
        "코레일",
        "KTX",
        "SRT",
        "티머니",
        "캐시비",
        "하이패스",
        "교통",
    ),
}

CATEGORY_NAMES: dict[str, str] = {
    "cafe": "카페",
    "restaurant": "음식점",
    "convenience": "편의점",
    "delivery": "배달앱",
    "mart": "마트",
    "online_shopping": "온라인쇼핑",
    "outlet": "아울렛",
    "accessories": "잡화",
    "fuel": "주유",
    "car_sharing": "카쉐어링",
    "parking": "주차",
    "taxi": "택시",
    "overseas": "해외",
    "hospital": "병원·약국",
    "salon": "미용실",
    "bookstore": "온라인서점",
    "utility": "공과금",
    "telecom": "통신요금",
    "subscription": "디지털구독",
    "membership": "멤버십",
    "fitness": "피트니스",
    "movie": "영화",
    "transit": "대중교통",
}


def keywords_for(
    category: str,
    overrides: Mapping[str, Iterable[str]] | None = None,
) -> tuple[str, ...]:
    """Return the keywords of a category, including user overrides."""
    keywords = list(DEFAULT_KEYWORDS.get(category, ()))
    if overrides:
        keywords.extend(overrides.get(category, ()))
    return tuple(dict.fromkeys(keywords))


def is_overseas(
    currency: str | None,
    country: str | None = None,
    *,
    foreign: bool = False,
) -> bool:
    """Return True when a charge was approved abroad.

    A card issuer reports an overseas approval either as a foreign amount or
    with a country code; both are kept on the transaction. ``foreign`` covers a
    message the parser already recognised as an overseas approval.
    """
    if foreign:
        return True
    code = str(currency or "").strip().upper()
    if code and code != "KRW":
        return True
    return bool(str(country or "").strip())


def manually_classified(
    merchant: str | None,
    overrides: Mapping[str, Iterable[str]] | None = None,
) -> bool:
    """Return True when the user mapped this merchant to a category by hand.

    A merchant classified in the panel (or through a configured category
    override) keeps the chosen category, so the automatic ``overseas``
    classification never overrides an explicit decision.
    """
    if not merchant or not overrides:
        return False

    name = merchant.casefold()
    for category, keywords in overrides.items():
        if category == OVERSEAS:
            continue
        for keyword in keywords or ():
            folded = str(keyword).casefold().strip()
            if folded and folded in name:
                return True
    return False


def with_overseas(
    values: Iterable[str],
    *,
    currency: str | None = None,
    country: str | None = None,
    foreign: bool = False,
    merchant: str | None = None,
    overrides: Mapping[str, Iterable[str]] | None = None,
) -> tuple[str, ...]:
    """Return the categories of a charge, adding ``overseas`` when it is foreign.

    Merchant keywords alone cannot recognise every overseas store, so a foreign
    approval earns the overseas area through its currency or country code. A
    merchant the user classified by hand is left alone.
    """
    resolved = tuple(dict.fromkeys(values))
    if OVERSEAS in resolved:
        return resolved
    if not is_overseas(currency, country, foreign=foreign):
        return resolved
    if manually_classified(merchant, overrides):
        return resolved
    return (OVERSEAS, *resolved)


def resolve(
    merchant: str | None,
    overrides: Mapping[str, Iterable[str]] | None = None,
) -> tuple[str, ...]:
    """Return every category matched by the merchant name.

    Keywords are compared case insensitively against the normalized merchant
    name. A merchant can belong to more than one category; the rule engine then
    resolves the overlap with area priorities.
    """
    if not merchant:
        return ()

    name = merchant.casefold()
    matched: list[tuple[int, int, str]] = []
    categories = list(DEFAULT_KEYWORDS)
    if overrides:
        for category in overrides:
            if category not in categories:
                categories.append(category)

    for category in categories:
        for keyword in keywords_for(category, overrides):
            folded = keyword.casefold()
            if folded and folded in name:
                matched.append((len(folded), len(matched), category))

    ordered = [item[2] for item in sorted(matched, reverse=True)]
    return tuple(dict.fromkeys(ordered))


def display_name(category: str) -> str:
    """Return the Korean display name of a category."""
    return CATEGORY_NAMES.get(category, category)
