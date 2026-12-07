"""Two hubs whose cards share one limit group.

Each config entry is one notification hub (one phone).  A card of one hub can
be configured with the same ``group`` as a card of another hub, and the two
must then share one benefit limit, one ledger and one panel screen.  The
handlers and runtimes are exercised with lightweight stand-ins for Home
Assistant, like ``test_ws_group.py``.
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest
from homeassistant.util import dt as dt_util

from custom_components.card_benefit import (
    CardBenefitRuntime,
    _ws_cards,
    _ws_overview,
    _ws_rules,
    _ws_transactions,
    _ws_update_transaction,
)
from custom_components.card_benefit.const import DOMAIN
from custom_components.card_benefit.registry import CardBenefitRegistry
from tests.fixtures import KST, NOW, card_data

GROUP = "디스카운트플러스"
CARD_A = "shinhan_0330"
CARD_B = "shinhan_7788"
MESSAGE_A = (
    "신한카드(0330)승인 김*욱 8,700원(일시불) 12/03 16:28 서울아동병원 누적585,154원"
)
MESSAGE_B = (
    "신한카드(7788)승인 홍*동 4,000원(일시불) 12/04 11:00 스타벅스 역삼 누적120,000원"
)


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    """Pin the clock so the parsed December transactions stay current."""
    moment = NOW.astimezone(dt_util.UTC).replace(tzinfo=None)
    monkeypatch.setattr(
        dt_util, "utcnow", lambda: moment.replace(tzinfo=dt_util.UTC)
    )


class Connection:
    """Collect a panel response instead of sending it over a socket."""

    def __init__(self) -> None:
        self.results = []
        self.errors = []

    def send_result(self, msg_id, payload) -> None:
        self.results.append((msg_id, payload))

    def send_error(self, msg_id, code, message) -> None:
        self.errors.append((msg_id, code, message))


class Bus:
    """Collect the fired events."""

    def __init__(self) -> None:
        self.events = []

    def async_fire(self, event_type, data=None) -> None:
        self.events.append((event_type, data))


class Hass:
    """The Home Assistant surface used by the runtimes and the panel."""

    def __init__(self, entries) -> None:
        self.data = {}
        self.bus = Bus()
        self._entries = list(entries)
        self.config_entries = SimpleNamespace(
            async_entries=lambda domain: self._entries
        )


def make_entry(entry_id: str, title: str, slug: str, card_ref: str):
    """Return a hub entry with one card subentry."""
    subentry = SimpleNamespace(
        subentry_type="card",
        subentry_id=f"{entry_id}_card",
        data=card_data(
            slug=slug,
            card_ref=card_ref,
            name=f"{title} 카드",
            group=GROUP,
        ),
    )
    return SimpleNamespace(
        entry_id=entry_id,
        title=title,
        data={},
        options={},
        subentries={subentry.subentry_id: subentry},
        runtime_data=None,
    )


async def setup_hub(hass: Hass, entry) -> CardBenefitRuntime:
    """Set up one hub the way ``async_setup_entry`` does."""
    registry = hass.data.get(DOMAIN, {}).get("registry")
    if not isinstance(registry, CardBenefitRegistry):
        registry = CardBenefitRegistry(hass)
        hass.data.setdefault(DOMAIN, {})["registry"] = registry
    runtime = CardBenefitRuntime(hass, entry, registry)
    registry.async_register(runtime)
    await runtime.async_setup()
    entry.runtime_data = runtime
    return runtime


async def two_hubs():
    """Return two set-up hubs, each with one card of the same group."""
    entry_a = make_entry("entry_a", "본인", CARD_A, "0330")
    entry_b = make_entry("entry_b", "가족", CARD_B, "7788")
    hass = Hass([entry_a, entry_b])
    runtime_a = await setup_hub(hass, entry_a)
    runtime_b = await setup_hub(hass, entry_b)
    return hass, runtime_a, runtime_b


@pytest.mark.asyncio
async def test_group_spans_hubs_for_state_and_ledger():
    """Both hubs share one evaluated state and one combined ledger."""
    hass, runtime_a, runtime_b = await two_hubs()
    updates: list[int] = []
    runtime_b.async_add_listener(lambda: updates.append(1))
    await runtime_a.async_adjust_spend(CARD_A, 900_000, "2026-11")
    await runtime_a.async_parse_message(
        CARD_A,
        MESSAGE_A,
        posted_at=datetime(2026, 12, 3, 16, 28, tzinfo=KST),
    )
    await runtime_b.async_parse_message(
        CARD_B,
        MESSAGE_B,
        posted_at=datetime(2026, 12, 4, 11, 0, tzinfo=KST),
    )

    assert runtime_a.group_members(runtime_a.profiles[CARD_A]) == [CARD_A, CARD_B]
    assert runtime_b.group_members(runtime_b.profiles[CARD_B]) == [CARD_A, CARD_B]
    # The group is represented once, by the card whose slug sorts first.
    assert runtime_b.primary_slug(CARD_B) == CARD_A
    assert runtime_a.is_primary(CARD_A) is True
    assert runtime_b.is_primary(CARD_B) is False
    assert runtime_b.state(CARD_B) is runtime_a.state(CARD_A)
    # A transaction of one hub wakes the entities of the other hub.
    assert updates

    state = runtime_a.state(CARD_A)
    # 435 from the hospital visit and 400 from the cafe are counted once.
    assert state.month_benefit == 835
    assert state.services["daily_plan"].used == 435
    assert state.services["time_plan"].used == 400
    assert len(runtime_a.ledger(CARD_A)) == 2
    assert len(runtime_b.ledger(CARD_B)) == 1

    connection = Connection()
    await _ws_cards(hass, connection, {"id": 1})
    payload = connection.results[0][1]
    assert [group["slug"] for group in payload["groups"]] == [CARD_A]
    assert payload["groups"][0]["group"] == GROUP
    assert [member["slug"] for member in payload["groups"][0]["members"]] == [
        CARD_A,
        CARD_B,
    ]
    assert {card["slug"]: card["primary"] for card in payload["cards"]} == {
        CARD_A: True,
        CARD_B: False,
    }


@pytest.mark.asyncio
async def test_overview_and_transactions_merge_both_hubs():
    """The panel shows one group screen with both hubs' transactions."""
    hass, runtime_a, runtime_b = await two_hubs()
    await runtime_a.async_adjust_spend(CARD_A, 900_000, "2026-11")
    await runtime_a.async_parse_message(
        CARD_A,
        MESSAGE_A,
        posted_at=datetime(2026, 12, 3, 16, 28, tzinfo=KST),
    )
    await runtime_b.async_parse_message(
        CARD_B,
        MESSAGE_B,
        posted_at=datetime(2026, 12, 4, 11, 0, tzinfo=KST),
    )

    connection = Connection()
    await _ws_overview(hass, connection, {"id": 1})
    cards = connection.results[0][1]["cards"]
    assert [card["slug"] for card in cards] == [CARD_A]
    assert cards[0]["shared"] is True
    # The manual previous-month correction and the two parsed spendings.
    assert cards[0]["ledger_count"] == 3
    assert cards[0]["month_benefit"] == 835
    assert {member["slug"] for member in cards[0]["members"]} == {CARD_A, CARD_B}

    connection = Connection()
    await _ws_transactions(hass, connection, {"id": 2, "card": CARD_B})
    payload = connection.results[0][1]
    assert payload["shared"] is True
    # The current month is the default view, so the previous-month correction
    # is reachable by moving the month selector instead of being mixed in.
    assert payload["month"] == "2026-12"
    assert payload["months"] == ["2026-12", "2026-11"]
    rows = {row["merchant"]: row for row in payload["transactions"]}
    assert set(rows) == {"스타벅스 역삼", "서울아동병원"}
    assert rows["스타벅스 역삼"]["card_slug"] == CARD_B
    assert rows["스타벅스 역삼"]["card_name"] == "가족 카드"
    assert rows["스타벅스 역삼"]["benefit"] == 400
    assert rows["서울아동병원"]["card_slug"] == CARD_A
    assert rows["서울아동병원"]["benefit"] == 435

    connection = Connection()
    await _ws_transactions(
        hass, connection, {"id": 3, "card": CARD_B, "month": "2026-11"}
    )
    previous = connection.results[0][1]["transactions"]
    assert [row["merchant"] for row in previous] == ["수동 실적 보정"]


@pytest.mark.asyncio
async def test_category_edit_from_other_hub_reaches_the_paying_card():
    """Editing through one hub stores the change with the card that paid."""
    hass, runtime_a, runtime_b = await two_hubs()
    await runtime_a.async_adjust_spend(CARD_A, 900_000, "2026-11")
    await runtime_a.async_parse_message(
        CARD_A,
        MESSAGE_A,
        posted_at=datetime(2026, 12, 3, 16, 28, tzinfo=KST),
    )
    await runtime_b.async_parse_message(
        CARD_B,
        MESSAGE_B,
        posted_at=datetime(2026, 12, 4, 11, 0, tzinfo=KST),
    )
    cafe = runtime_b.ledger(CARD_B)[0]
    assert cafe.categories == ("cafe",)

    connection = Connection()
    await _ws_update_transaction(
        hass,
        connection,
        {
            "id": 1,
            "card": CARD_A,
            "transaction_id": cafe.id,
            "categories": ["mart"],
        },
    )
    assert connection.results == [(1, {"updated": True})]
    assert connection.errors == []

    # The transaction and its learned mapping stay with the paying card.
    assert runtime_b.ledger(CARD_B)[0].categories == ("mart",)
    assert "스타벅스 역삼" in (
        runtime_b.store.category_overrides(CARD_B).get("mart") or []
    )
    # Every card of the group gets the mapping, whichever hub learned it.
    for runtime, slug in ((runtime_a, CARD_A), (runtime_b, CARD_B)):
        assert "스타벅스 역삼" in runtime.profiles[slug].category_overrides.get(
            "mart", []
        )
    # The transaction was re-evaluated in the merged ledger of both hubs:
    # the cafe area no longer applies and the shopping area takes over.
    state = runtime_a.state(CARD_A)
    assert state.services["time_plan"].used == 0
    assert state.services["daily_plan"].used == 835
    assert runtime_a.benefit_index(CARD_A)[cafe.id]["area"] == "shopping"
    assert runtime_b.state(CARD_B).services["daily_plan"].used == 835

    # The rules editor shows the mapping the other hub's card learned too.
    connection = Connection()
    await _ws_rules(hass, connection, {"id": 2, "card": CARD_A})
    rules = connection.results[0][1]["rules"]
    assert "스타벅스 역삼" in rules["category_overrides"].get("mart", [])

    # Clearing the categories forgets the mapping for the whole group.
    connection = Connection()
    await _ws_update_transaction(
        hass,
        connection,
        {
            "id": 3,
            "card": CARD_B,
            "transaction_id": cafe.id,
            "categories": [],
        },
    )
    assert connection.results == [(3, {"updated": True})]
    assert runtime_b.ledger(CARD_B)[0].categories == ()
    for runtime, slug in ((runtime_a, CARD_A), (runtime_b, CARD_B)):
        assert "스타벅스 역삼" not in runtime.profiles[slug].category_overrides.get(
            "mart", []
        )


@pytest.mark.asyncio
async def test_usage_correction_in_one_hub_updates_the_other():
    """A number entity of the primary card corrects the group's usage."""
    hass, runtime_a, runtime_b = await two_hubs()
    await runtime_a.async_adjust_spend(CARD_A, 900_000, "2026-11")
    await runtime_a.async_parse_message(
        CARD_A,
        MESSAGE_A,
        posted_at=datetime(2026, 12, 3, 16, 28, tzinfo=KST),
    )
    await runtime_b.async_parse_message(
        CARD_B,
        MESSAGE_B,
        posted_at=datetime(2026, 12, 4, 11, 0, tzinfo=KST),
    )

    await runtime_a.async_set_service_benefit(CARD_A, "daily_plan", 2_000)
    # The entered value is the consumed limit, and the cafe benefit of the
    # other service stays in the month's total.
    assert runtime_a.state(CARD_A).services["daily_plan"].used == 2_000
    assert runtime_a.state(CARD_A).month_benefit == 2_400
    assert runtime_b.state(CARD_B).services["daily_plan"].used == 2_000
    assert runtime_b.state(CARD_B).month_benefit == 2_400

    # The group's number is the whole group's total, so setting it from the
    # other hub replaces the stored correction instead of adding to it.
    await runtime_b.async_set_service_benefit(CARD_B, "daily_plan", 2_500)
    assert runtime_a.state(CARD_A).services["daily_plan"].used == 2_500
    assert runtime_a.state(CARD_A).month_benefit == 2_900
    assert runtime_a.store.benefit(CARD_A, runtime_a._period(
        runtime_a.profiles[CARD_A]
    ).key).get("daily_plan", 0) == 0


@pytest.mark.asyncio
async def test_unloading_a_hub_returns_the_group_to_its_own_cards():
    """The remaining hub keeps only its own ledger after the other leaves."""
    hass, runtime_a, runtime_b = await two_hubs()
    await runtime_a.async_adjust_spend(CARD_A, 900_000, "2026-11")
    await runtime_a.async_parse_message(
        CARD_A,
        MESSAGE_A,
        posted_at=datetime(2026, 12, 3, 16, 28, tzinfo=KST),
    )
    await runtime_b.async_parse_message(
        CARD_B,
        MESSAGE_B,
        posted_at=datetime(2026, 12, 4, 11, 0, tzinfo=KST),
    )
    assert runtime_a.state(CARD_A).month_benefit == 835

    registry = hass.data[DOMAIN]["registry"]
    registry.async_unregister(runtime_b)

    assert runtime_a.group_members(runtime_a.profiles[CARD_A]) == [CARD_A]
    assert runtime_a.state(CARD_A).month_benefit == 435
    assert runtime_b.state(CARD_B) is None
