"""Benefit period helpers.

These helpers are pure Python so the rule engine can be unit tested without a
running Home Assistant instance. Dates are inclusive; the caller passes a timezone
aware ``now`` and the local date is derived from it.
"""

from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta, tzinfo

from .models import Period

WEEKDAY_NAMES: tuple[str, ...] = ("월", "화", "수", "목", "금", "토", "일")


def local_date(moment: datetime, tz: tzinfo | None = None) -> date:
    """Return the local date of a timezone aware datetime."""
    return moment.astimezone(tz).date() if tz else moment.date()


def month_bounds(day: date) -> tuple[date, date]:
    """Return the first and last day of the calendar month."""
    last = calendar.monthrange(day.year, day.month)[1]
    return date(day.year, day.month, 1), date(day.year, day.month, last)


def add_months(day: date, months: int) -> date:
    """Return the same day of the month shifted by a number of months."""
    index = day.year * 12 + (day.month - 1) + months
    year, month = divmod(index, 12)
    month += 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last))


def week_bounds(day: date, first_weekday: int = 0) -> tuple[date, date]:
    """Return the week bounds, Monday based by default."""
    start = day - timedelta(days=(day.weekday() - first_weekday) % 7)
    return start, start + timedelta(days=6)


def _billing_date(year: int, month: int, billing_day: int) -> date:
    """Return the billing date of a month, clamped to its last day."""
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(billing_day, last))


def statement_bounds(day: date, billing_day: int) -> tuple[date, date]:
    """Return the billing cycle (결제일 주기) containing the given day.

    The billing date of a month is clamped to the month length, but each
    month is clamped on its own so a January billing day of 31 still starts
    the February cycle.
    """
    billing_day = max(1, min(31, billing_day))
    this_month = _billing_date(day.year, day.month, billing_day)
    if day >= this_month:
        next_month = add_months(date(day.year, day.month, 1), 1)
        start = this_month
        end = _billing_date(
            next_month.year, next_month.month, billing_day
        ) - timedelta(days=1)
        return start, end
    previous = add_months(date(day.year, day.month, 1), -1)
    start = _billing_date(previous.year, previous.month, billing_day)
    end = this_month - timedelta(days=1)
    return start, end


def current_period(
    now: datetime,
    tz: tzinfo | None = None,
    *,
    reset_basis: str = "calendar",
    billing_day: int = 1,
) -> Period:
    """Return the benefit period that contains ``now``."""
    today = local_date(now, tz)
    if reset_basis == "statement":
        start, end = statement_bounds(today, billing_day)
        return Period(key=statement_key(start, end), start=start, end=end)

    start, end = month_bounds(today)
    return Period(key=month_key(today), start=start, end=end)


def previous_month_bounds(now: datetime, tz: tzinfo | None = None) -> tuple[date, date]:
    """Return the previous calendar month window used for tiers."""
    today = local_date(now, tz)
    return month_bounds(add_months(today.replace(day=1), -1))


def month_key(day: date) -> str:
    """Return a stable ``YYYY-MM`` month key."""
    return f"{day.year:04d}-{day.month:02d}"


def week_key(day: date) -> str:
    """Return an ISO like ``YYYY-Www`` week key."""
    iso = day.isocalendar()
    return f"{iso.year:04d}-W{iso.week:02d}"


def day_key(day: date) -> str:
    """Return a stable ``YYYY-MM-DD`` day key."""
    return day.isoformat()


def statement_key(start: date, end: date) -> str:
    """Return a stable billing cycle key."""
    return f"stmt:{start.isoformat()}~{end.isoformat()}"


def month_key_with_offset(day: date, months: int) -> str:
    """Return the month key shifted by a number of months."""
    return month_key(add_months(day.replace(day=1), months))


def shift_month_key(key: str, months: int) -> str:
    """Shift a ``YYYY-MM`` key by a number of months."""
    year, month = key.split("-", 1)
    index = int(year) * 12 + (int(month) - 1) + months
    new_year, new_month = divmod(index, 12)
    return f"{new_year:04d}-{new_month + 1:02d}"


def next_reset(now: datetime, tz: tzinfo | None, *, reset_basis: str, billing_day: int) -> date:
    """Return the first day of the next benefit period."""
    period = current_period(
        now, tz, reset_basis=reset_basis, billing_day=billing_day
    )
    return period.end + timedelta(days=1)


def weekday_name(day: date) -> str:
    """Return the Korean weekday name of a date."""
    return WEEKDAY_NAMES[day.weekday()]
