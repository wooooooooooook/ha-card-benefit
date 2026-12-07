"""Panel WebSocket data for cards that share a limit group.

The handlers are called directly with lightweight stand-ins for Home Assistant
so the test runs without a running Home Assistant instance.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

from custom_components.card_benefit import (
    CardBenefitRuntime,
    _ws_cards,
    _ws_overview,
    _ws_transactions,
    engine,
)
from custom_components.card_benefit.registry import CardLookup
from custom_components.card_benefit.models import Transaction
from tests.fixtures import KST, NOW, make_profile


def at(day: int, hour: int = 8, month: int = 12) -> datetime:
    """Return a KST datetime in the test period."""
    return datetime(2026, month, day, hour, 0, tzinfo=KST)


def transaction(amount, moment, merchant, slug):
    """Return a stored transaction of a card."""
    return Transaction(
        id=f"{slug}-{moment.isoformat()}-{merchant}",
        occurred_at=moment,
        amount=amount,
        merchant=merchant,
        card_slug=slug,
        categories=("cafe",) if "스타벅스" in merchant else ("mart",),
        raw="",
    )


class Connection:
    """Collect the panel response instead of sending it over a socket."""

    def __init__(self) -> None:
        self.results = []
        self.errors = []

    def send_result(self, msg_id, payload) -> None:
        self.results.append((msg_id, payload))

    def send_error(self, msg_id, code, message) -> None:
        self.errors.append((msg_id, code, message))


class Store:
    """Minimal ledger store used by the runtime stand-in."""

    def __init__(self, ledgers) -> None:
        self.data = {
            "cards": {
                slug: {"transactions": [item.to_dict() for item in items]}
                for slug, items in ledgers.items()
            },
            "usage": {},
            "benefit": {},
            "category_overrides": {},
        }

    def transactions(self, slug):
        raw = self.data["cards"].get(slug, {}).get("transactions", [])
        return [Transaction.from_dict(item) for item in raw]

    def usage(self, slug, period_key):
        return {}

    def benefit(self, slug, period_key):
        return {}


class Runtime(CardLookup):
    """The subset of CardBenefitRuntime the panel handlers use."""

    _registry = None

    def __init__(self, profiles, states, ledgers) -> None:
        self.profiles = profiles
        self.states = states
        self.unparsed = {}
        self.no_match = 0
        self.last_errors = {}
        self.store = Store(ledgers)

    def unparsed_logs(self):
        return []

    def group_members(self, profile):
        from custom_components.card_benefit import ui_data

        return ui_data.group_members(self.profiles, profile.slug)

    def primary_slug(self, slug):
        from custom_components.card_benefit import ui_data

        return ui_data.primary_slug(self.profiles, slug)

    def state(self, slug):
        return self.states.get(self.primary_slug(slug))

    def ledger(self, slug):
        return self.store.transactions(slug)

    def _group_usage(self, profile):
        return {}

    def _group_benefit(self, profile):
        return {}

    def _period_offsets(self, profile, period_key):
        return {}, {}

    def benefit_index(self, slug):
        # Exercise the real per-transaction benefit evaluation.
        return CardBenefitRuntime.benefit_index(self, slug)


def family_setup():
    """Two family cards sharing a limit and one card of each ledger."""
    profiles = {
        "family_a": make_profile(slug="family_a", name="본인 카드", group="가족"),
        "family_b": make_profile(slug="family_b", name="가족 카드", group="가족"),
    }
    ledgers = {
        "family_a": [
            transaction(900_000, at(20, 12, month=11), "이마트", "family_a"),
            transaction(8_700, at(3, 10), "스타벅스 강남", "family_a"),
        ],
        "family_b": [
            transaction(4_000, at(4, 11), "스타벅스 역삼", "family_b"),
        ],
    }
    group_ledger = [
        item for slug in ("family_a", "family_b") for item in ledgers[slug]
    ]
    state = engine.evaluate(profiles["family_a"], group_ledger, NOW)
    runtime = Runtime(profiles, {"family_a": state}, ledgers)
    entry = SimpleNamespace(entry_id="entry_1", runtime_data=runtime)
    runtime.entry = entry
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda domain: [entry])
    )
    return hass, runtime, entry


def test_cards_websocket_lists_one_screen_per_group():
    """The card selector data has one entry for the whole group."""
    hass, _runtime, _entry = family_setup()
    connection = Connection()

    asyncio.run(_ws_cards(hass, connection, {"id": 1}))

    assert len(connection.results) == 1
    payload = connection.results[0][1]
    assert [group["slug"] for group in payload["groups"]] == ["family_a"]
    group = payload["groups"][0]
    assert group["shared"] is True
    assert group["group"] == "가족"
    assert [member["slug"] for member in group["members"]] == [
        "family_a",
        "family_b",
    ]
    assert {card["slug"]: card["primary"] for card in payload["cards"]} == {
        "family_a": True,
        "family_b": False,
    }


def test_overview_websocket_returns_one_shared_card():
    """The group is evaluated once and shown once."""
    hass, runtime, _entry = family_setup()
    connection = Connection()

    asyncio.run(_ws_overview(hass, connection, {"id": 2}))

    cards = connection.results[0][1]["cards"]
    assert [card["slug"] for card in cards] == ["family_a"]
    card = cards[0]
    assert card["shared"] is True
    assert card["group"] == "가족"
    assert [member["slug"] for member in card["members"]] == [
        "family_a",
        "family_b",
    ]
    # Both cards' transactions are counted in the shared screen.
    assert card["ledger_count"] == 3
    assert card["month_benefit"] == 1_270
    assert runtime.state("family_b").month_benefit == 1_270


def test_transactions_websocket_lists_group_rows_with_card_and_benefit():
    """A group ledger lists every member's rows with its own benefit amount."""
    hass, _runtime, _entry = family_setup()
    connection = Connection()

    asyncio.run(
        _ws_transactions(
            hass, connection, {"id": 3, "card": "family_b", "month": "2026-12"}
        )
    )

    payload = connection.results[0][1]
    assert payload["shared"] is True
    assert payload["month"] == "2026-12"
    assert payload["months"] == ["2026-12", "2026-11"]
    rows = payload["transactions"]
    assert len(rows) == 2
    assert {row["card_name"] for row in rows} == {"본인 카드", "가족 카드"}

    by_merchant = {row["merchant"]: row for row in rows}
    own = by_merchant["스타벅스 역삼"]
    assert own["card_slug"] == "family_b"
    assert own["benefit"] == 400
    assert own["benefit_base"] == 4_000
    other = by_merchant["스타벅스 강남"]
    assert other["card_slug"] == "family_a"
    assert other["benefit"] == 870
    assert other["benefit_base"] == 8_700


def test_transactions_websocket_shows_the_overseas_category_of_a_stored_row():
    """The editor shows the overseas category the benefit was computed with."""
    profiles = {"solo": make_profile(slug="solo", name="단독 카드", group="")}
    ledgers = {
        "solo": [
            Transaction(
                id="ali-1",
                occurred_at=at(7, 0),
                amount=20.88,
                merchant="WWW.ALIEXP",
                card_slug="solo",
                currency="USD",
                foreign=True,
                country="LU",
                categories=(),
                raw="",
            )
        ],
    }
    state = engine.evaluate(profiles["solo"], ledgers["solo"], NOW)
    runtime = Runtime(profiles, {"solo": state}, ledgers)
    entry = SimpleNamespace(entry_id="entry_1", runtime_data=runtime)
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda domain: [entry])
    )
    connection = Connection()

    asyncio.run(_ws_transactions(hass, connection, {"id": 5, "card": "solo"}))

    row = connection.results[0][1]["transactions"][0]
    assert row["categories"] == ["overseas"]
    assert row["benefit"] == 1_493
    assert row["benefit_area"] == "overseas"


def test_transactions_websocket_keeps_a_single_card_unchanged():
    """A card without a group still sees only its own ledger."""
    profiles = {"solo": make_profile(slug="solo", name="단독 카드", group="")}
    ledgers = {
        "solo": [transaction(8_700, at(3, 10), "스타벅스 강남", "solo")],
    }
    state = engine.evaluate(profiles["solo"], ledgers["solo"], NOW)
    runtime = Runtime(profiles, {"solo": state}, ledgers)
    entry = SimpleNamespace(entry_id="entry_1", runtime_data=runtime)
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda domain: [entry])
    )
    connection = Connection()

    asyncio.run(_ws_transactions(hass, connection, {"id": 4, "card": "solo"}))

    payload = connection.results[0][1]
    assert payload["shared"] is False
    assert len(payload["transactions"]) == 1
    assert payload["transactions"][0]["benefit"] == 870
