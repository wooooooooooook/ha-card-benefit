"""Panel API: manual entries, month view, delete and the ignored-notification log.

The handlers are called directly with lightweight stand-ins for Home Assistant,
like ``test_ws_group.py`` and ``test_cross_hub.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.card_benefit import (
    CardBenefitRuntime,
    _ws_add_transaction,
    _ws_cards,
    _ws_clear_unparsed_logs,
    _ws_parse_message,
    _ws_preview_message,
    _ws_quote,
    _ws_remove_transaction,
    _ws_transactions,
    _ws_unparsed_logs,
    _ws_update_transaction,
    builder,
    categories,
    exchange,
)
from custom_components.card_benefit.const import DOMAIN
from custom_components.card_benefit.registry import CardBenefitRegistry
from custom_components.card_benefit.storage import CardBenefitStore
from tests.fixtures import (
    KST,
    SAMPLE_SHINHAN,
    SAMPLE_SHINHAN_FOREIGN_USD,
    card_data,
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
    """The Home Assistant surface used by the runtime and the handlers."""

    def __init__(self, entries) -> None:
        self.data = {}
        self.bus = Bus()
        self._entries = list(entries)
        self.updated_subentries = []
        self.config_entries = SimpleNamespace(
            async_entries=lambda domain: self._entries,
            async_update_subentry=self._update_subentry,
        )

    def _update_subentry(self, entry, subentry, *, data=None):
        """Store a card's edited settings the way Home Assistant does."""
        if data is not None:
            subentry.data = dict(data)
        self.updated_subentries.append((entry, subentry))
        return True


def make_subentry(slug: str, name: str, group: str = ""):
    """Return one card subentry."""
    return SimpleNamespace(
        subentry_type="card",
        subentry_id=f"{slug}_subentry",
        data=card_data(
            slug=slug,
            name=name,
            group=group,
            card_ref=slug.rsplit("_", 1)[-1],
        ),
    )


async def setup_hub(*cards):
    """Return a set-up hub whose entry holds the given (slug, name) cards."""
    subentries = {}
    for slug, name, *rest in cards:
        group = rest[0] if rest else ""
        subentry = make_subentry(slug, name, group)
        subentries[subentry.subentry_id] = subentry
    entry = SimpleNamespace(
        entry_id="entry_1",
        title="내 폰",
        data={},
        options={},
        subentries=subentries,
        runtime_data=None,
    )
    hass = Hass([entry])
    registry = CardBenefitRegistry(hass)
    hass.data.setdefault(DOMAIN, {})["registry"] = registry
    runtime = CardBenefitRuntime(hass, entry, registry)
    registry.async_register(runtime)
    await runtime.async_setup()
    entry.runtime_data = runtime
    return hass, runtime


def moment(day: int, hour: int = 12, month: int = 12) -> datetime:
    """Return a KST datetime."""
    return datetime(2026, month, day, hour, 0, tzinfo=KST)


@pytest.mark.asyncio
async def test_manual_transaction_is_stored_recalculated_and_learned():
    """A typed-in purchase lands in the ledger and earns its benefit at once."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"

    transaction = await runtime.async_add_manual_transaction(
        slug,
        amount=8_700,
        merchant="스타벅스 강남",
        occurred_at=moment(4, 10),
        channel="smart_order",
        category_ids=["cafe"],
    )

    ledger = runtime.ledger(slug)
    assert [item.id for item in ledger] == [transaction.id]
    assert transaction.manual is True
    assert transaction.categories == ("cafe",)
    assert "smart_order" in transaction.tags
    # The 카페 area gives 10%, so the shared state is recomputed immediately.
    assert runtime.state(slug).month_benefit == 870
    # The chosen category is remembered for the merchant, like an edit.
    assert "스타벅스 강남" in runtime.store.category_overrides(slug)["cafe"]
    event_types = [event[0] for event in hass.bus.events]
    assert "card_benefit_transaction" in event_types


@pytest.mark.asyncio
async def test_manual_transaction_stores_utc_input_in_the_card_timezone():
    """A UTC instant from the panel is saved as card time (+09:00)."""
    _hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"

    transaction = await runtime.async_add_manual_transaction(
        slug,
        amount=10_300,
        merchant="맥도날드",
        occurred_at=datetime(2026, 12, 17, 2, 48, tzinfo=UTC),
    )

    expected = datetime(2026, 12, 17, 11, 48, tzinfo=KST)
    assert transaction.occurred_at == expected
    assert transaction.occurred_at.isoformat() == "2026-12-17T11:48:00+09:00"
    stored = runtime.store.data["cards"][slug]["transactions"][0]
    assert stored["occurred_at"] == "2026-12-17T11:48:00+09:00"
    assert runtime.ledger(slug)[0].occurred_at == expected


@pytest.mark.asyncio
async def test_manual_transaction_reads_a_naive_time_in_the_card_timezone():
    """A naive time is taken as card wall-clock time, not UTC."""
    _hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))

    transaction = await runtime.async_add_manual_transaction(
        "shinhan_0330",
        amount=10_300,
        merchant="맥도날드",
        occurred_at=datetime(2026, 12, 17, 11, 48),
    )

    assert transaction.occurred_at == datetime(2026, 12, 17, 11, 48, tzinfo=KST)
    assert transaction.occurred_at.isoformat() == "2026-12-17T11:48:00+09:00"


@pytest.mark.asyncio
async def test_update_transaction_normalizes_a_utc_time_to_the_card_timezone():
    """The edit command also stores an occurred_at in card time."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"
    transaction = await runtime.async_add_manual_transaction(
        slug,
        amount=24_720,
        merchant="쿠팡",
        occurred_at=moment(12, 9),
    )
    connection = Connection()

    await _ws_update_transaction(
        hass,
        connection,
        {
            "id": 51,
            "card": slug,
            "transaction_id": transaction.id,
            "at": "2026-12-12T04:38:00+00:00",
        },
    )

    assert connection.errors == []
    assert connection.results[0][1]["occurred_at"] == "2026-12-12T13:38:00+09:00"
    stored = next(item for item in runtime.ledger(slug) if item.id == transaction.id)
    assert stored.occurred_at == datetime(2026, 12, 12, 13, 38, tzinfo=KST)


@pytest.mark.asyncio
async def test_manual_transaction_without_categories_uses_the_merchant_dictionary():
    """Leaving the category empty classifies the merchant automatically."""
    _hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))

    transaction = await runtime.async_add_manual_transaction(
        "shinhan_0330", amount=10_000, merchant="이마트 여좌점"
    )

    assert transaction.categories == ("mart",)
    assert transaction.tags == set()
    assert runtime.state("shinhan_0330").month_benefit == 1_000


@pytest.mark.asyncio
async def test_manual_transaction_rejects_an_empty_merchant_or_amount():
    """A typo must not create an empty row in the ledger."""
    _hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))

    with pytest.raises(HomeAssistantError):
        await runtime.async_add_manual_transaction(
            "shinhan_0330", amount=8_700, merchant="  "
        )
    with pytest.raises(HomeAssistantError):
        await runtime.async_add_manual_transaction(
            "shinhan_0330", amount=0, merchant="스타벅스"
        )
    with pytest.raises(HomeAssistantError):
        await runtime.async_add_manual_transaction(
            "unknown", amount=1_000, merchant="스타벅스"
        )
    assert runtime.ledger("shinhan_0330") == []


@pytest.mark.asyncio
async def test_add_transaction_websocket_returns_the_new_row():
    """The panel adds a missing row over the WebSocket command."""
    hass, _runtime = await setup_hub(("shinhan_0330", "내 카드"))
    connection = Connection()

    await _ws_add_transaction(
        hass,
        connection,
        {
            "id": 1,
            "card": "shinhan_0330",
            "merchant": "스타벅스 역삼",
            "amount": 4_000,
            "at": "2026-12-04T11:00:00+09:00",
            "channel": "smart_order",
            "categories": ["cafe"],
        },
    )

    assert connection.errors == []
    payload = connection.results[0][1]
    assert payload["added"] is True
    assert payload["transaction"]["merchant"] == "스타벅스 역삼"
    assert payload["transaction"]["tags"] == ["smart_order"]


@pytest.mark.asyncio
async def test_add_transaction_websocket_reports_a_rejected_row():
    """An invalid row comes back as an error code the panel can show."""
    hass, _runtime = await setup_hub(("shinhan_0330", "내 카드"))
    connection = Connection()

    await _ws_add_transaction(
        hass,
        connection,
        {
            "id": 2,
            "card": "shinhan_0330",
            "merchant": "스타벅스",
            "amount": 0,
        },
    )

    assert connection.results == []
    assert connection.errors[0][1] == "invalid_transaction"


@pytest.mark.asyncio
async def test_transactions_websocket_defaults_to_this_month_with_stats():
    """The ledger view opens on the current month and counts what needs work."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"
    await runtime.async_add_manual_transaction(
        slug, amount=8_700, merchant="스타벅스 강남", occurred_at=moment(4, 10)
    )
    await runtime.async_add_manual_transaction(
        slug,
        amount=3_000,
        merchant="동네분식",
        occurred_at=moment(5, 13),
        category_ids=[],
    )
    await runtime.async_add_manual_transaction(
        slug, amount=9_000, merchant="이마트 여좌점", occurred_at=moment(15, 11, 11)
    )

    connection = Connection()
    await _ws_transactions(hass, connection, {"id": 3, "card": slug})

    payload = connection.results[0][1]
    assert payload["month"] == "2026-12"
    assert payload["months"] == ["2026-12", "2026-11"]
    merchants = {row["merchant"] for row in payload["transactions"]}
    assert merchants == {"스타벅스 강남", "동네분식"}
    # The row without a category is counted for the 미분류 filter.
    assert payload["stats"]["count"] == 2
    assert payload["stats"]["uncategorized"] == 1

    connection = Connection()
    await _ws_transactions(
        hass, connection, {"id": 4, "card": slug, "month": "2026-11"}
    )
    previous = connection.results[0][1]
    assert [row["merchant"] for row in previous["transactions"]] == [
        "이마트 여좌점"
    ]
    assert previous["stats"]["uncategorized"] == 0


@pytest.mark.asyncio
async def test_remove_transaction_websocket_deletes_and_recalculates():
    """Deleting a wrong row takes it out of the benefit calculation."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"
    transaction = await runtime.async_add_manual_transaction(
        slug, amount=8_700, merchant="스타벅스 강남", occurred_at=moment(4, 10)
    )
    assert runtime.state(slug).month_benefit == 870

    connection = Connection()
    await _ws_remove_transaction(
        hass,
        connection,
        {"id": 5, "card": slug, "transaction_id": transaction.id},
    )

    assert connection.results[0][1] == {"removed": True}
    assert runtime.ledger(slug) == []
    assert runtime.state(slug).month_benefit == 0

    connection = Connection()
    await _ws_remove_transaction(
        hass, connection, {"id": 6, "card": slug, "transaction_id": transaction.id}
    )
    assert connection.errors[0][1] == "not_found"


@pytest.mark.asyncio
async def test_a_card_message_no_configured_card_owns_is_kept_in_the_log():
    """An approval of another card is not lost when no card matches it."""
    _hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))

    handled = await runtime.async_handle_notification(
        "KB국민카드 승인 12,000원 스타벅스",
        title="KB국민카드",
        post_time="2026-12-06T10:00:00+09:00",
        package="com.samsung.android.messaging",
    )

    assert handled is False
    assert runtime.no_match == 1
    log = runtime.unparsed_logs()[0]
    assert log["reason"] == "no_match"
    assert log["card"] is None
    assert log["raw"] == "KB국민카드 승인 12,000원 스타벅스"
    assert log["package"] == "com.samsung.android.messaging"
    assert log["posted_at"] == "2026-12-06T10:00:00+09:00"
    # The buffer is saved with the hub's store, not only held in memory.
    assert runtime.store.data["unparsed_logs"][0]["id"] == log["id"]


@pytest.mark.asyncio
async def test_an_unrelated_sms_does_not_fill_the_log():
    """Ads and delivery notices arrive on the same sensor and are skipped."""
    _hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))

    handled = await runtime.async_handle_notification(
        "택배가 문 앞에 도착했습니다",
        post_time="2026-12-06T10:02:00+09:00",
    )

    assert handled is False
    assert runtime.no_match == 0
    assert runtime.unparsed_logs() == []


@pytest.mark.asyncio
async def test_a_card_notification_with_an_unreadable_layout_is_logged():
    """A message from the card that no template reads is counted as unparsed."""
    _hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))

    handled = await runtime.async_handle_notification(
        "신한카드(0330) 안내 메시지입니다",
        title="신한카드",
        post_time="2026-12-06T10:05:00+09:00",
        package="com.shinhan.smartcaremgr",
    )

    assert handled is True
    assert runtime.unparsed["shinhan_0330"] == 1
    log = runtime.unparsed_logs()[0]
    assert log["reason"] == "no_match"
    assert log["card"] == "shinhan_0330"
    assert "no_match" in runtime.last_errors["shinhan_0330"]


@pytest.mark.asyncio
async def test_a_preview_does_not_touch_the_ledger_or_the_failure_count():
    """Checking a pasted message is read-only, even when it cannot be read."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    connection = Connection()

    await _ws_parse_message(
        hass,
        connection,
        {
            "id": 7,
            "card": "shinhan_0330",
            "message": "신한카드(0330) 안내 메시지입니다",
            "save": False,
        },
    )

    assert connection.results[0][1]["saved"] is False
    assert runtime.unparsed == {}
    assert runtime.ledger("shinhan_0330") == []
    assert runtime.unparsed_logs() == []


@pytest.mark.asyncio
async def test_preview_shows_the_parsed_row_and_its_expected_benefit():
    """Pasting a real approval returns the merchant, amount and quote."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    connection = Connection()

    await _ws_preview_message(
        hass,
        connection,
        {
            "id": 8,
            "card": "shinhan_0330",
            "message": SAMPLE_SHINHAN,
            "posted_at": "2026-12-03T16:28:00+09:00",
        },
    )

    payload = connection.results[0][1]
    assert payload["ok"] is True
    assert payload["parsed"]["merchant"] == "서울아동병원"
    assert payload["parsed"]["amount"] == 8_700
    assert payload["parsed"]["categories"] == ["hospital"]
    assert payload["quote"]["discount"] == 435
    assert payload["quote"]["area"] == "hospital"
    # Nothing is stored until the user presses save.
    assert runtime.ledger("shinhan_0330") == []


@pytest.mark.asyncio
async def test_pasting_a_known_message_adds_it_once():
    """Saving the preview stores the row and a repeat is deduplicated."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    connection = Connection()

    msg = {
        "id": 9,
        "card": "shinhan_0330",
        "message": SAMPLE_SHINHAN,
        "posted_at": "2026-12-03T16:28:00+09:00",
        "save": True,
    }
    await _ws_parse_message(hass, connection, msg)
    assert connection.results[0][1]["saved"] is True
    assert len(runtime.ledger("shinhan_0330")) == 1
    assert runtime.state("shinhan_0330").month_benefit == 435

    await _ws_parse_message(hass, connection, {**msg, "id": 10})
    assert len(runtime.ledger("shinhan_0330")) == 1


@pytest.mark.asyncio
async def test_quote_websocket_answers_before_paying():
    """The calculator returns the area, the discount and the remaining limit."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    connection = Connection()

    await _ws_quote(
        hass,
        connection,
        {
            "id": 11,
            "card": "shinhan_0330",
            "merchant": "스타벅스 강남",
            "amount": 10_000,
            "channel": "smart_order",
            "at": "2026-12-07T10:00:00+09:00",
        },
    )

    quote = connection.results[0][1]
    assert quote["eligible"] is True
    assert quote["area"] == "cafe"
    assert quote["discount"] == 1_000
    assert quote["remaining"] > 0
    # A quote never writes to the ledger.
    assert runtime.ledger("shinhan_0330") == []


@pytest.mark.asyncio
async def test_unparsed_logs_websocket_lists_newest_first_and_clears():
    """The panel reads the log of its group and can empty it."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    await runtime.async_handle_notification(
        "첫 번째 카드 승인 1,000원", post_time="2026-12-06T09:00:00+09:00"
    )
    await runtime.async_handle_notification(
        "두 번째 카드 승인 2,000원", post_time="2026-12-06T11:00:00+09:00"
    )

    connection = Connection()
    await _ws_unparsed_logs(hass, connection, {"id": 12, "card": "shinhan_0330"})
    payload = connection.results[0][1]
    assert payload["count"] == 2
    assert payload["no_match"] == 2
    assert [entry["raw"] for entry in payload["logs"]] == [
        "두 번째 카드 승인 2,000원",
        "첫 번째 카드 승인 1,000원",
    ]

    connection = Connection()
    await _ws_clear_unparsed_logs(hass, connection, {"id": 13, "card": "shinhan_0330"})
    assert connection.results[0][1] == {"cleared": 1}
    assert runtime.unparsed_logs() == []


@pytest.mark.asyncio
async def test_unparsed_logs_of_one_group_skip_the_other_cards():
    """A card's log does not show a failure that belongs to another group."""
    hass, runtime = await setup_hub(
        ("shinhan_0330", "내 카드"),
        ("shinhan_5704", "가족 카드"),
    )
    runtime.unparsed["shinhan_5704"] = 1
    runtime._record_unparsed(
        "parse_error", "가족 카드 메시지", "shinhan_5704", posted_at=moment(4)
    )

    connection = Connection()
    await _ws_unparsed_logs(hass, connection, {"id": 14, "card": "shinhan_0330"})
    assert connection.results[0][1]["count"] == 0

    connection = Connection()
    await _ws_unparsed_logs(hass, connection, {"id": 15, "card": "shinhan_5704"})
    payload = connection.results[0][1]
    assert payload["count"] == 1
    assert payload["logs"][0]["card_name"] == "가족 카드"


def test_unparsed_log_buffer_is_bounded_and_deduplicated():
    """The store keeps the newest entries only, without repeating one."""
    store = CardBenefitStore(SimpleNamespace(), "entry_1")

    for index in range(40):
        store.add_unparsed_log({"id": f"log-{index}", "raw": f"메시지 {index}"})
    store.add_unparsed_log({"id": "log-39", "raw": "메시지 39"})

    logs = store.unparsed_logs()
    assert len(logs) == 30
    assert logs[-1]["id"] == "log-39"
    assert [entry["id"] for entry in logs].count("log-39") == 1
    assert logs[0]["id"] == "log-10"


@pytest.mark.asyncio
async def test_a_foreign_quote_uses_the_overseas_area():
    """A quote of a purchase abroad shows 해외 5%, not the cafe rate."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    connection = Connection()

    await _ws_quote(
        hass,
        connection,
        {
            "id": 12,
            "card": "shinhan_0330",
            "merchant": "스타벅스",
            "amount": 5.71,
            "currency": "USD",
            "foreign": True,
            "krw_amount": 8_000,
            "at": "2026-12-08T10:00:00+09:00",
        },
    )

    quote = connection.results[0][1]
    assert quote["area"] == "overseas"
    assert quote["discount"] == 400


@pytest.mark.asyncio
async def test_a_preview_of_a_foreign_message_quotes_the_overseas_area():
    """The preview carries the currency of the message into its quote."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    connection = Connection()

    await _ws_preview_message(
        hass,
        connection,
        {
            "id": 13,
            "card": "shinhan_0330",
            "message": (
                "신한(0330)해외승인 김*욱 5.71 달러       "
                "(US)12/08 10:00 스타벅스 누적631,799원"
            ),
            "posted_at": "2026-12-08T10:00:00+09:00",
        },
    )

    payload = connection.results[0][1]
    assert payload["parsed"]["channel"] is None
    assert payload["quote"]["area"] == "overseas"
    assert payload["quote"]["rate"] == pytest.approx(0.05)
    # 5.71 USD is 7,994 won at the fallback rate, 8,168 with the 2.18%
    # spread and fees, so 5% is 408 won.
    assert payload["parsed"]["fx_markup_pct"] == 2.18
    assert payload["quote"]["won_amount"] == 8_168
    assert payload["quote"]["base_won_amount"] == 7_994
    assert payload["quote"]["fx_markup_pct"] == 2.18
    assert payload["quote"]["discount"] == 408


@pytest.mark.asyncio
async def test_a_chosen_channel_replaces_the_inferred_one():
    """Picking offline for a delivery order keeps it offline afterwards."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"

    transaction = await runtime.async_add_manual_transaction(
        slug,
        amount=20_000,
        merchant="배달의민족",
        occurred_at=moment(7, 19),
    )
    # The merchant alone makes it an in-app delivery order.
    assert transaction.channel == "inapp"
    assert runtime.state(slug).month_benefit == 1_000

    await runtime.async_update_transaction(
        slug, transaction.id, channel="offline"
    )

    stored = next(item for item in runtime.ledger(slug) if item.id == transaction.id)
    # The explicit choice is stored, so the inference does not bring in-app back.
    assert stored.channel == "offline"
    assert stored.tags == {"offline"}
    assert runtime.state(slug).month_benefit == 0


@pytest.mark.asyncio
async def test_a_foreign_charge_is_corrected_to_the_billed_won(monkeypatch):
    """The 전표 is bought: the card app의 청구 원화 금액이 최종값이 된다."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"

    await runtime.async_parse_message(
        slug, SAMPLE_SHINHAN_FOREIGN_USD, posted_at=moment(7, 0)
    )
    stored = runtime.ledger(slug)[-1]
    # 20.88 USD × 1,400 = 29,232원, +2.18% = 29,869원, so 5% is 1,493원.
    assert stored.krw_amount == 29_869
    assert runtime.state(slug).month_benefit == 1_493

    connection = Connection()
    await _ws_update_transaction(
        hass,
        connection,
        {
            "id": 21,
            "card": slug,
            "transaction_id": stored.id,
            "krw_amount": 30_100,
        },
    )

    assert connection.errors == []
    assert connection.results[0][1] == {"updated": True}
    after = runtime.ledger(slug)[-1]
    assert after.krw_amount == 30_100
    assert after.exchange_rate_source == "manual"
    assert runtime.state(slug).month_benefit == 1_505

    # A later rate refresh leaves the charge the card app reported alone.
    async def fake_refresh(_hass, *, force: bool = False) -> bool:
        exchange.set_table(
            exchange.RateTable({"KRW": 1.0, "USD": 1450.0}, datetime.now(UTC), "api")
        )
        return True

    monkeypatch.setattr(exchange, "async_refresh", fake_refresh)
    await runtime._async_refresh_exchange_rates()

    assert runtime.ledger(slug)[-1].krw_amount == 30_100


@pytest.mark.asyncio
async def test_a_won_charge_is_corrected_and_the_benefit_follows():
    """Editing the amount of a won purchase recomputes the ledger at once."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"

    transaction = await runtime.async_add_manual_transaction(
        slug, amount=20_000, merchant="이마트", occurred_at=moment(2, 8)
    )
    assert runtime.state(slug).month_benefit == 2_000

    await runtime.async_update_transaction(slug, transaction.id, amount=30_000)

    stored = next(item for item in runtime.ledger(slug) if item.id == transaction.id)
    assert stored.amount == 30_000
    assert runtime.state(slug).month_benefit == 3_000

    with pytest.raises(HomeAssistantError):
        await runtime.async_update_transaction(slug, transaction.id, amount=0)


@pytest.mark.asyncio
async def test_a_missed_foreign_charge_is_priced_from_its_currency():
    """A 해외 결제 typed in by hand is converted and can keep a known charge."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"

    converted = await runtime.async_add_manual_transaction(
        slug,
        amount=20.88,
        merchant="WWW.ALIEXP",
        occurred_at=moment(6, 9),
        currency="USD",
    )
    assert converted.foreign is True
    assert converted.krw_amount == 29_869
    assert converted.fx_markup_pct == 2.18
    assert runtime.state(slug).month_benefit == 1_493

    known = await runtime.async_add_manual_transaction(
        slug,
        amount=20.88,
        merchant="AMAZON.COM",
        occurred_at=moment(6, 10),
        currency="USD",
        krw_amount=30_500,
    )
    assert known.krw_amount == 30_500
    assert known.exchange_rate_source == "manual"


@pytest.mark.asyncio
async def test_a_quote_can_price_the_plain_mid_rate_or_visa():
    """The markup used by a quote follows the card unless one is given."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"

    connection = Connection()
    await _ws_quote(
        hass,
        connection,
        {
            "id": 31,
            "card": slug,
            "merchant": "WWW.ALIEXP",
            "amount": 20.88,
            "currency": "USD",
        },
    )
    marked = connection.results[0][1]
    assert marked["won_amount"] == 29_869
    assert marked["base_won_amount"] == 29_232
    assert marked["fx_markup_pct"] == 2.18

    connection = Connection()
    await _ws_quote(
        hass,
        connection,
        {
            "id": 32,
            "card": slug,
            "merchant": "WWW.ALIEXP",
            "amount": 20.88,
            "currency": "USD",
            "markup_pct": 0,
        },
    )
    plain = connection.results[0][1]
    assert plain["won_amount"] == 29_232
    assert plain["fx_markup_pct"] == 0


@pytest.mark.asyncio
async def test_the_cards_markup_is_kept_from_the_panel_settings():
    """The percentage set in the rules screen is what the next parse uses."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"

    settings = {
        "template_id": "shinhan",
        "template": "",
        "detect_keywords": ["신한"],
        "exclude_keywords": [],
        "fx_markup_pct": 2.28,
    }
    assert await runtime.async_set_rules(slug, {}, settings) is True

    subentry = runtime.subentry(slug)
    assert subentry.data["fx_markup_pct"] == 2.28
    rebuilt = builder.build_profile(subentry.data)
    assert rebuilt.fx_markup_pct == 2.28

    with pytest.raises(HomeAssistantError):
        await runtime.async_set_rules(
            slug, {}, {**settings, "fx_markup_pct": 80}
        )


@pytest.mark.asyncio
async def test_marking_a_purchase_no_benefit_drops_only_its_discount():
    """A 혜택 제외 purchase keeps its spend but frees the area's count."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"

    excluded = await runtime.async_add_manual_transaction(
        slug, amount=30_000, merchant="이마트", occurred_at=moment(2, 12)
    )
    assert runtime.state(slug).month_benefit == 3_000

    await runtime.async_update_transaction(slug, excluded.id, tags=["no_benefit"])

    stored = next(item for item in runtime.ledger(slug) if item.id == excluded.id)
    assert stored.tags == {"no_benefit"}
    assert runtime.state(slug).month_benefit == 0
    assert runtime.state(slug).previous_month_spend == 400_000

    # The excluded purchase used no daily count, so a second purchase that day
    # still earns the area's benefit.
    await runtime.async_add_manual_transaction(
        slug, amount=30_000, merchant="이마트", occurred_at=moment(2, 13)
    )
    assert runtime.state(slug).month_benefit == 3_000

    # Turning the flag back on makes it earn again (the area's one daily use
    # then goes to the earlier purchase).
    await runtime.async_update_transaction(slug, excluded.id, tags=[])
    state = runtime.state(slug)
    assert excluded.id in {item["transaction_id"] for item in state.discounts}
    assert state.month_benefit == 3_000


@pytest.mark.asyncio
async def test_adding_a_purchase_with_no_benefit_tag_keeps_it_off_the_benefit():
    """The add sheet's 혜택 제외 checkbox lands as a tag and is honoured."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"

    connection = Connection()
    await _ws_add_transaction(
        hass,
        connection,
        {
            "id": 41,
            "card": slug,
            "merchant": "이마트",
            "amount": 30_000,
            "categories": ["mart"],
            "tags": ["no_benefit"],
        },
    )

    added = connection.results[0][1]["transaction"]
    assert "no_benefit" in added["tags"]
    assert runtime.state(slug).month_benefit == 0


@pytest.mark.asyncio
async def test_a_quote_can_exclude_the_purchase_from_the_benefit():
    """The quote form can ask what a 혜택 제외 purchase would earn."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"

    connection = Connection()
    await _ws_quote(
        hass,
        connection,
        {
            "id": 42,
            "card": slug,
            "merchant": "이마트",
            "amount": 30_000,
            "no_benefit": True,
        },
    )

    result = connection.results[0][1]
    assert result["eligible"] is False
    assert result["no_benefit"] is True
    assert "혜택 제외" in result["reason"]


def test_the_quote_call_carries_every_choice_the_service_has():
    """The panel's quote schema must accept what the service accepts.

    v0.7.6 shipped the 혜택 제외 toggle only on the service schema, and the
    panel's own call was rejected by the WebSocket command until this was
    pinned down.
    """
    import voluptuous as vol

    from custom_components.card_benefit import QUOTE_FIELDS, QUOTE_SCHEMA

    service = QUOTE_SCHEMA(
        {
            "card": "shinhan_0330",
            "merchant": "이마트",
            "amount": 30_000,
            "no_benefit": True,
        }
    )
    panel = vol.Schema(QUOTE_FIELDS)(
        {
            "card": "shinhan_0330",
            "merchant": "이마트",
            "amount": 30_000,
            "no_benefit": True,
        }
    )

    assert service["no_benefit"] is True
    assert panel["no_benefit"] is True


@pytest.mark.asyncio
async def test_cards_websocket_lists_categories_in_korean_order():
    """The panel's category choices arrive in 가나다 order and include 기타."""
    hass, _runtime = await setup_hub(("shinhan_0330", "내 카드"))
    connection = Connection()

    await _ws_cards(hass, connection, {"id": 9})

    rows = connection.results[0][1]["categories"]
    names = [row["name"] for row in rows]
    ids = {row["id"]: row["name"] for row in rows}
    assert ids["other"] == "기타"
    assert names == sorted(names, key=categories.sort_key)
    assert names.index("기타") < names.index("대중교통")
    assert names.index("대중교통") < names.index("카페")


@pytest.mark.asyncio
async def test_other_category_is_not_uncategorized_and_earns_no_discount():
    """기타 counts as classified, earns 0원 and still adds to 전월 실적."""
    hass, runtime = await setup_hub(("shinhan_0330", "내 카드"))
    slug = "shinhan_0330"

    transaction = await runtime.async_add_manual_transaction(
        slug,
        amount=120_000,
        merchant="삼성생명 보험료",
        occurred_at=moment(10, 10, month=11),
        category_ids=["other"],
    )

    assert transaction.categories == ("other",)
    # No benefit area listens to 기타, so the row earns no discount...
    assert runtime.state(slug).month_benefit == 0
    # ...but the payment still builds the previous month's 실적.
    assert runtime.state(slug).previous_month_spend == 120_000

    connection = Connection()
    await _ws_transactions(
        hass, connection, {"id": 10, "card": slug, "month": "2026-11"}
    )
    payload = connection.results[0][1]
    assert payload["transactions"][0]["categories"] == ["other"]
    assert payload["stats"]["uncategorized"] == 0
    assert payload["stats"]["zero_benefit"] == 1
