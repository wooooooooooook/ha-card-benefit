"""Parse card usage messages into structured data."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import date, datetime, time, tzinfo
from typing import Any

from . import categories, channels, exchange, presets
from .models import ParsedMessage

_WHITESPACE = re.compile(r"[ \t\u00a0\u200b]+")
_CUMULATIVE = re.compile(r"누적\s*(?:금액\s*)?:?\s*([\d,]+)\s*원?")
# A labelled message can end with the issuer footer (e.g. `[신한카드 1544-7000]`)
# or a dangling separator once the cumulative total is cut out.
_TRAILING_FOOTER = re.compile(r"\s*\[[^\]]*\]\s*$")
_TRAILING_SEPARATORS = re.compile(r"[\s\-–—·,|/]+$")
_CURRENCIES = {
    "엔": "JPY",
    "JPY": "JPY",
    "달러": "USD",
    "USD": "USD",
    "유로": "EUR",
    "EUR": "EUR",
}


def normalize(text: str) -> str:
    """Normalize a notification text for matching.

    NFC keeps Hangul composed, NFKC turns full-width characters into their
    half-width counterparts (common when messages are copied), and whitespace is
    collapsed because Korean card messages vary in spacing.
    """
    value = unicodedata.normalize("NFC", text or "")
    value = unicodedata.normalize("NFKC", value)
    return _WHITESPACE.sub(" ", value).strip()


def _number(value: str | None) -> float:
    """Parse a Korean amount such as ``8,700`` into a float."""
    if not value:
        return 0.0
    digits = re.sub(r"[^\d.]", "", value)
    if not digits:
        return 0.0
    try:
        return float(digits)
    except ValueError:
        return 0.0


def _parse_time(value: str | None) -> time | None:
    """Parse an ``HH:MM`` time, tolerating a missing zero padding."""
    if not value:
        return None
    match = re.fullmatch(r"\s*(\d{1,2})\s*:\s*(\d{1,2})\s*", value)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour=hour, minute=minute)


def _parse_date(value: str | None, reference: datetime) -> date | None:
    """Parse ``MM/DD`` and infer the year from the notification time.

    Messages have no year. A December transaction received in January belongs to
    the previous year and a January transaction received in December belongs to
    the next year.
    """
    if not value:
        return None
    numbers = re.findall(r"\d+", value)
    if len(numbers) < 2:
        return None

    # A layout that prints the year keeps it; otherwise the year is inferred.
    year: int | None = None
    if len(numbers) >= 3 and len(numbers[0]) == 4:
        year = int(numbers[0])
        month, day = int(numbers[1]), int(numbers[2])
    else:
        month, day = int(numbers[0]), int(numbers[1])
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None

    if year is None:
        # Messages arrive immediately, so only the December/January boundary
        # can cross a year. Older month mismatches are stale messages and keep
        # the reference year.
        year = reference.year
        if reference.month == 1 and month == 12:
            year -= 1
        elif reference.month == 12 and month == 1:
            year += 1

    try:
        return date(year, month, day)
    except ValueError:
        return None


def split_cumulative(text: str) -> tuple[str, float | None]:
    """Split a raw merchant field into the merchant and the optional 누적 total."""
    match = _CUMULATIVE.search(text)
    if not match:
        return text.strip(), None
    merchant = text[: match.start()].strip(" ,/|")
    return merchant, _number(match.group(1))


def clean_merchant(value: str) -> str:
    """Strip footer and separator noise a labelled layout leaves behind."""
    merchant = value.strip()
    for _ in range(2):
        cleaned = _TRAILING_FOOTER.sub("", merchant)
        cleaned = _TRAILING_SEPARATORS.sub("", cleaned)
        if cleaned == merchant:
            break
        merchant = cleaned
    return merchant


def _currency(value: str | None) -> str:
    """Map a currency label to an ISO currency code."""
    if not value:
        return "KRW"
    return _CURRENCIES.get(value.strip(), value.strip())


def parse_message(
    message: str,
    *,
    template_id: str | None = None,
    template: str | None = None,
    overrides: Mapping[str, Iterable[str]] | None = None,
    posted_at: datetime | None = None,
    tz: tzinfo | None = None,
    markup_pct: float | None = None,
) -> ParsedMessage:
    """Parse a single phone notification.

    ``template`` wins over ``template_id``. ``posted_at`` is the notification
    time and is used to infer the missing year and time. ``markup_pct`` is the
    card's 전신환매도율 spread and overseas fees (2.18% when omitted), added
    once to a foreign amount to reach the won charge. It never raises: a
    message that does not match returns ``matched=False`` with an ``error``.
    """
    raw = message or ""
    # Card messages contain Korean local time without an offset. Interpret
    # them in the card timezone even when the notification timestamp is UTC.
    reference_tz = tz or (posted_at.tzinfo if posted_at else None)
    reference = posted_at or datetime.now(reference_tz)
    if reference_tz is not None:
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=reference_tz)
        else:
            reference = reference.astimezone(reference_tz)
    text = normalize(raw)

    patterns: list[str] = []
    template_id = template_id or presets.TEMPLATE_SHINHAN
    if template:
        patterns.append(template)
    elif template_id in presets.TEMPLATES:
        # One card receives both domestic and foreign messages, so a preset
        # card tries the foreign patterns as well. A template can carry more
        # than one layout (current and legacy).
        patterns.extend(presets.template_patterns(template_id))
        if template_id == presets.TEMPLATE_SHINHAN:
            patterns.extend(
                presets.template_patterns(presets.TEMPLATE_SHINHAN_FOREIGN)
            )
    else:
        return ParsedMessage(raw=raw, matched=False, error="template_missing")

    match = None
    for pattern in patterns:
        try:
            compiled = re.compile(pattern, re.IGNORECASE)
        except re.error as err:
            return ParsedMessage(raw=raw, matched=False, error=f"invalid_template: {err}")
        match = compiled.search(text)
        if match is not None:
            break

    if match is None:
        return ParsedMessage(raw=raw, matched=False, error="no_match")

    data = match.groupdict()
    error: str | None = None

    foreign = bool(data.get("foreign_amount"))
    amount = _number(data.get("foreign_amount") if foreign else data.get("amount"))
    if amount <= 0:
        error = "missing_amount"

    occurred_at: datetime | None = None
    day = _parse_date(data.get("date"), reference)
    if day is None:
        error = error or "invalid_date"
    else:
        parsed_time = _parse_time(data.get("time"))
        if parsed_time is None:
            parsed_time = reference.time().replace(microsecond=0)
        occurred_at = datetime.combine(day, parsed_time, tzinfo=reference.tzinfo)

    merchant_raw = (data.get("merchant") or "").strip()
    merchant, cumulative = split_cumulative(merchant_raw)
    merchant = clean_merchant(merchant)
    if not merchant:
        error = error or "missing_merchant"

    installment_months: int | None = None
    if data.get("installment"):
        try:
            installment_months = int(data["installment"])
        except ValueError:
            installment_months = None

    kind = data.get("kind")
    if installment_months:
        kind = "할부"
    elif kind is None and data.get("kind_word"):
        kind = data["kind_word"]
    if kind is None and data.get("card_kind") == "체크":
        kind = "체크"
    if foreign and not kind:
        kind = "해외"

    if data.get("cumulative"):
        cumulative = _number(data["cumulative"])

    currency = _currency(data.get("currency")) if foreign else "KRW"
    country = (data.get("country") or "").strip() or None

    # A foreign approval is classified by the charge itself: the merchant
    # dictionary rarely knows an overseas store, yet the overseas benefit area
    # has to match it. A hand-made classification still wins.
    resolved = categories.resolve(merchant, overrides)
    resolved = categories.with_overseas(
        resolved,
        currency=currency,
        country=country,
        foreign=foreign,
        merchant=merchant,
        overrides=overrides,
    )
    # The message never states the channel, so the merchant, the categories and
    # the wording decide between an in-app delivery order, an automatic bill
    # payment, a smart order and a plain store purchase.
    channel = channels.infer(merchant, resolved, raw)

    # A foreign amount is kept as it arrived and priced in won right here, so
    # the stored transaction carries the applied rate, the issuer markup and
    # the resulting won charge, and never needs the network when the rules are
    # evaluated again.
    conversion = (
        exchange.convert(amount, currency, markup_pct=markup_pct)
        if foreign
        else None
    )

    return ParsedMessage(
        raw=raw,
        matched=True,
        brand=data.get("brand"),
        card_ref=data.get("card_ref"),
        amount=amount,
        currency=currency,
        krw_amount=conversion.krw_amount if conversion else None,
        exchange_rate=conversion.rate if conversion else None,
        exchange_rate_source=conversion.source if conversion else None,
        krw_base_amount=conversion.base_krw_amount if conversion else None,
        fx_markup_pct=conversion.markup_pct if conversion else None,
        foreign=foreign,
        country=country,
        cancelled="취소" in (data.get("action") or ""),
        installment_months=installment_months,
        kind=kind,
        merchant=merchant,
        occurred_at=occurred_at,
        cumulative=cumulative,
        categories=resolved,
        channel=channel,
        error=error,
    )


def validate_template(template: str) -> dict[str, Any]:
    """Validate a user supplied template and report the captured groups."""
    try:
        compiled = re.compile(template, re.IGNORECASE)
    except re.error as err:
        return {"valid": False, "error": str(err), "groups": []}

    groups = list(compiled.groupindex)
    missing = [group for group in ("amount", "merchant") if group not in groups]
    return {
        "valid": not missing,
        "error": f"missing groups: {', '.join(missing)}" if missing else None,
        "groups": groups,
    }
