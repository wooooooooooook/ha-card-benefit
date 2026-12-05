"""Tests for the benefit period helpers."""

from __future__ import annotations

from datetime import date, datetime

from custom_components.card_benefit import periods
from tests.fixtures import KST


def test_month_bounds():
    """Calendar months start on the first and end on the last day."""
    assert periods.month_bounds(date(2026, 2, 10)) == (
        date(2026, 2, 1),
        date(2026, 2, 28),
    )
    assert periods.month_bounds(date(2024, 2, 10)) == (
        date(2024, 2, 1),
        date(2024, 2, 29),
    )


def test_add_months_clamps_day():
    """Month arithmetic clamps to the last day of the target month."""
    assert periods.add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert periods.add_months(date(2026, 3, 1), -1) == date(2026, 2, 1)


def test_statement_bounds_before_and_after_billing_day():
    """The billing cycle contains a day before and after the billing day."""
    assert periods.statement_bounds(date(2026, 12, 5), 25) == (
        date(2026, 11, 25),
        date(2026, 12, 24),
    )
    assert periods.statement_bounds(date(2026, 12, 25), 25) == (
        date(2026, 12, 25),
        date(2027, 1, 24),
    )


def test_statement_bounds_short_month():
    """A billing day of 31 keeps the January billing date."""
    assert periods.statement_bounds(date(2026, 2, 15), 31) == (
        date(2026, 1, 31),
        date(2026, 2, 27),
    )


def test_week_bounds_monday_based():
    """Weeks start on Monday."""
    assert periods.week_bounds(date(2026, 12, 5)) == (
        date(2026, 11, 30),
        date(2026, 12, 6),
    )


def test_period_keys():
    """Period keys are stable and sortable."""
    day = date(2026, 12, 5)
    assert periods.month_key(day) == "2026-12"
    assert periods.day_key(day) == "2026-12-05"
    assert periods.week_key(day) == "2026-W49"
    assert periods.statement_key(date(2026, 11, 25), date(2026, 12, 24)) == (
        "stmt:2026-11-25~2026-12-24"
    )


def test_shift_month_key_across_years():
    """Shifting month keys rolls the year over."""
    assert periods.shift_month_key("2026-12", 1) == "2027-01"
    assert periods.shift_month_key("2026-01", -1) == "2025-12"
    assert periods.shift_month_key("2026-06", 7) == "2027-01"


def test_current_period_calendar_and_statement():
    """The active period honours the reset basis."""
    now = datetime(2026, 12, 5, 12, 0, tzinfo=KST)

    calendar = periods.current_period(now, KST, reset_basis="calendar")
    assert calendar.key == "2026-12"
    assert calendar.start == date(2026, 12, 1)
    assert calendar.end == date(2026, 12, 31)
    assert calendar.contains(date(2026, 12, 31)) is True

    statement = periods.current_period(
        now, KST, reset_basis="statement", billing_day=25
    )
    assert statement.key == "stmt:2026-11-25~2026-12-24"
    assert statement.contains(date(2026, 12, 24)) is True
    assert statement.contains(date(2026, 12, 25)) is False


def test_previous_month_bounds_and_reset_time():
    """The previous month drives the spend tier."""
    now = datetime(2026, 1, 10, 12, 0, tzinfo=KST)
    assert periods.previous_month_bounds(now, KST) == (
        date(2025, 12, 1),
        date(2025, 12, 31),
    )

    reset = periods.next_reset(
        datetime(2026, 12, 5, 12, 0, tzinfo=KST),
        KST,
        reset_basis="statement",
        billing_day=25,
    )
    assert reset == date(2026, 12, 25)
