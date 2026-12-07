"""Infer the payment channel of a card approval.

A card notification does not say how the card was used: an in-app delivery
order, an automatic bill payment and a plain store purchase all look the same.
The benefit table does distinguish them, though, and an area that requires a
channel never matches when every approval defaults to the offline store.

The inference below reads the merchant, the resolved categories and the raw
message. It only supplies a default: a channel the owner picked in the panel or
passed to a service is stored as a tag and always wins over the guess.
"""

from __future__ import annotations

from collections.abc import Iterable

CHANNEL_OFFLINE = "offline"
CHANNEL_APP = "app"
CHANNEL_SMART_ORDER = "smart_order"
CHANNEL_INAPP = "inapp"
CHANNEL_AUTO_PAY = "auto_pay"

# Phrases that state the channel in the message itself.
SMART_ORDER_KEYWORDS: tuple[str, ...] = (
    "사이렌오더",
    "사이렌 오더",
    "스마트오더",
    "스마트 오더",
)
AUTO_PAY_KEYWORDS: tuple[str, ...] = (
    "자동납부",
    "자동이체",
    "자동결제",
    "정기결제",
    "정기청구",
)

# A delivery order is charged inside the delivery app, never at the store.
DELIVERY_CATEGORY = "delivery"
DELIVERY_KEYWORDS: tuple[str, ...] = (
    "배달의민족",
    "배민",
    "요기요",
    "쿠팡이츠",
    "땡겨요",
)

# Every area of the Monthly Plan is paid by an automatic billing registration.
AUTO_PAY_CATEGORIES = frozenset(
    {"utility", "telecom", "subscription", "membership"}
)


def infer(
    merchant: str | None = None,
    categories: Iterable[str] = (),
    raw: str | None = None,
) -> str | None:
    """Return the channel an approval was made on, or None when unknown.

    A stated phrase wins over the merchant, and the merchant wins over the
    category: the message is the most direct evidence and a category only
    narrows what kind of store it was.
    """
    merchant_text = (merchant or "").casefold()
    whole_text = f"{merchant_text} {(raw or '').casefold()}"

    if any(keyword.casefold() in whole_text for keyword in SMART_ORDER_KEYWORDS):
        return CHANNEL_SMART_ORDER
    if any(keyword.casefold() in whole_text for keyword in AUTO_PAY_KEYWORDS):
        return CHANNEL_AUTO_PAY

    values = {str(category) for category in categories or ()}
    if DELIVERY_CATEGORY in values or any(
        keyword.casefold() in merchant_text for keyword in DELIVERY_KEYWORDS
    ):
        return CHANNEL_INAPP

    if values & AUTO_PAY_CATEGORIES:
        return CHANNEL_AUTO_PAY

    return None
