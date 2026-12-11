"""해외 결제 혜택 확정과 화면 보정 API.

A foreign charge is an estimate until the card app shows the billed amount and
the benefit it paid. These tests cover both directions of the confirmation
(the real benefit derives the charge, the charge confirms its benefit), the
service benefit correction the panel now offers, and the reset of a
previous-month spend correction.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.card_benefit import (
    _ws_reset_spend_adjustment,
    _ws_set_service_benefit,
    _ws_transactions,
    _ws_update_transaction,
    engine,
    exchange,
)
from custom_components.card_benefit.const import TAG_NO_BENEFIT
from custom_components.card_benefit.models import Transaction
from tests.fixtures import NOW, SAMPLE_SHINHAN_FOREIGN_USD, make_profile
from tests.test_panel_api import Connection, moment, setup_hub

SLUG = "shinhan_0330"


def _stored(runtime, transaction_id: str) -> Transaction:
    """Return one stored transaction by id."""
    return next(
        item for item in runtime.ledger(SLUG) if item.id == transaction_id
    )


async def _foreign_charge(runtime) -> Transaction:
    """Store the sample overseas approval and return it."""
    await runtime.async_parse_message(
        SLUG, SAMPLE_SHINHAN_FOREIGN_USD, posted_at=moment(7, 0)
    )
    return runtime.ledger(SLUG)[-1]


def test_model_keeps_the_confirmed_benefit_through_a_reload():
    """The confirmed amount is stored with the transaction."""
    transaction = Transaction(
        id="tx-1",
        occurred_at=NOW,
        amount=20.88,
        merchant="WWW.ALIEXP",
        currency="USD",
        foreign=True,
        krw_amount=29_869,
        confirmed_benefit=1_200,
    )

    stored = Transaction.from_dict(transaction.to_dict())

    assert stored.confirmed_benefit == 1_200
    assert stored.to_dict()["confirmed_benefit"] == 1_200


def test_engine_prefers_the_confirmed_benefit_over_the_rate():
    """A confirmed benefit replaces base × rate but keeps the limits."""
    profile = make_profile()
    charge = Transaction(
        id="tx-1",
        occurred_at=NOW,
        amount=20.88,
        merchant="WWW.ALIEXP",
        currency="USD",
        foreign=True,
        krw_amount=29_869,
        categories=("overseas",),
    )

    estimated = engine.evaluate(profile, [charge], NOW)
    entry = estimated.discounts[0]
    # 20.88 USD → 29,869원, 해외 5% → 1,493원.
    assert entry["discount"] == 1_493
    assert entry["applied_rate"] == 0.05
    assert entry["benefit_confirmed"] is False
    assert entry["area_name"]

    charge.confirmed_benefit = 2_000
    confirmed = engine.evaluate(profile, [charge], NOW)
    entry = confirmed.discounts[0]
    assert entry["discount"] == 2_000
    assert entry["confirmed_benefit"] == 2_000
    assert entry["benefit_confirmed"] is True

    # Clearing it returns to the estimate, exactly as before the feature.
    charge.confirmed_benefit = None
    assert engine.evaluate(profile, [charge], NOW).month_benefit == 1_493


def test_engine_clamps_a_confirmed_benefit_to_the_remaining_limit():
    """A confirmed amount can never exceed the service's remaining limit."""
    profile = make_profile()
    # The assumed tier gives 데일리플랜 15,000원; spend it first.
    used = Transaction(
        id="tx-used",
        occurred_at=NOW - timedelta(hours=2),
        amount=100_000,
        merchant="이마트",
        categories=("mart",),
        confirmed_benefit=15_000,
    )
    charge = Transaction(
        id="tx-1",
        occurred_at=NOW,
        amount=20.88,
        merchant="WWW.ALIEXP",
        currency="USD",
        foreign=True,
        krw_amount=29_869,
        categories=("overseas",),
        confirmed_benefit=3_000,
    )

    state = engine.evaluate(profile, [used, charge], NOW)

    assert state.month_benefit == 15_000
    assert [item["transaction_id"] for item in state.discounts] == ["tx-used"]
    assert "Daily Plan 한도 소진" in [item["reason"] for item in state.skipped]


def test_a_confirmed_benefit_is_clamped_by_the_monthly_cap():
    """확정 혜택도 이번 달 통합 한도를 넘을 수 없다."""
    profile = make_profile(
        tiers=[
            {
                "min_spend": 0,
                "limits": {"daily_plan": 50_000},
                "monthly_cap": 1_000,
                "reward": 0,
            }
        ]
    )
    charge = Transaction(
        id="tx-1",
        occurred_at=NOW,
        amount=20.88,
        merchant="WWW.ALIEXP",
        currency="USD",
        foreign=True,
        krw_amount=29_869,
        categories=("overseas",),
        confirmed_benefit=5_000,
    )

    state = engine.evaluate(profile, [charge], NOW)

    assert state.discounts[0]["discount"] == 1_000
    assert state.month_benefit == 1_000
    assert state.month_benefit_remaining == 0


def test_engine_reports_the_rate_of_a_stored_transaction():
    """The panel gets the rate it needs to turn a benefit into a charge."""
    profile = make_profile()
    charge = Transaction(
        id="tx-1",
        occurred_at=NOW,
        amount=20.88,
        merchant="WWW.ALIEXP",
        currency="USD",
        foreign=True,
        krw_amount=29_869,
        categories=("overseas",),
    )

    info = engine.transaction_rate(profile, [charge], charge, NOW)

    assert info is not None
    assert info["rate"] == 0.05
    assert info["area"] == "overseas"
    assert info["area_name"]
    assert info["service"] == "daily_plan"

    unknown = Transaction(
        id="tx-2",
        occurred_at=NOW,
        amount=1_000,
        merchant="동네분식",
        categories=(),
    )
    assert engine.transaction_rate(profile, [unknown], unknown, NOW) is None


@pytest.mark.asyncio
async def test_confirming_the_benefit_derives_the_charge(monkeypatch):
    """실제 받은 혜택을 넣으면 적용 할인율로 청구 원화 금액을 역계산한다."""
    _hass, runtime = await setup_hub((SLUG, "내 카드"))
    charge = await _foreign_charge(runtime)
    assert charge.krw_amount == 29_869
    assert runtime.state(SLUG).month_benefit == 1_493

    result = await runtime.async_update_transaction(
        SLUG,
        charge.id,
        confirmed_benefit=2_000,
        recalculate_krw=True,
    )

    stored = _stored(runtime, charge.id)
    # 2,000원 ÷ 5% = 40,000원.
    assert stored.krw_amount == 40_000
    assert stored.confirmed_benefit == 2_000
    assert stored.exchange_rate_source == "manual"
    assert stored.exchange_rate == round(
        40_000 / (20.88 * (1 + (stored.fx_markup_pct or 0) / 100)), 4
    )
    assert result["benefit_confirmed"] is True
    assert result["applied_rate"] == 0.05
    assert result["benefit"] == 2_000
    assert runtime.state(SLUG).month_benefit == 2_000

    # Once confirmed, a rate refresh leaves the benefit alone.
    async def fake_refresh(_hass, *, force: bool = False) -> bool:
        exchange.set_table(
            exchange.RateTable({"KRW": 1.0, "USD": 1450.0}, datetime.now(UTC), "api")
        )
        return True

    monkeypatch.setattr(exchange, "async_refresh", fake_refresh)
    await runtime._async_refresh_exchange_rates()

    assert runtime.state(SLUG).month_benefit == 2_000
    assert _stored(runtime, charge.id).krw_amount == 40_000


@pytest.mark.asyncio
async def test_confirming_from_the_charge_freezes_its_predicted_benefit():
    """사용금액을 확정하면 그 금액의 예측 혜택이 확정 상태가 된다."""
    _hass, runtime = await setup_hub((SLUG, "내 카드"))
    charge = await _foreign_charge(runtime)

    result = await runtime.async_update_transaction(
        SLUG,
        charge.id,
        krw_amount=30_100,
        confirm_benefit_from_krw=True,
    )

    stored = _stored(runtime, charge.id)
    assert stored.krw_amount == 30_100
    # 30,100원 × 5% = 1,505원.
    assert stored.confirmed_benefit == 1_505
    assert result["confirmed_benefit"] == 1_505
    assert runtime.state(SLUG).month_benefit == 1_505


@pytest.mark.asyncio
async def test_resetting_the_confirmation_returns_to_the_estimate():
    """확정 해제는 다시 예측 혜택으로 되돌린다."""
    _hass, runtime = await setup_hub((SLUG, "내 카드"))
    charge = await _foreign_charge(runtime)
    await runtime.async_update_transaction(
        SLUG, charge.id, confirmed_benefit=2_400
    )
    assert runtime.state(SLUG).month_benefit == 2_400

    result = await runtime.async_update_transaction(
        SLUG, charge.id, reset_benefit_confirmation=True
    )

    assert _stored(runtime, charge.id).confirmed_benefit is None
    assert result["benefit_confirmed"] is False
    # The stored charge is still the one the card app reported, so the
    # estimate is back exactly as it was.
    assert runtime.state(SLUG).month_benefit == 1_493


@pytest.mark.asyncio
async def test_a_purchase_without_a_rate_keeps_its_charge_and_reports_why():
    """할인율이 없으면 사용금액을 덮어쓰지 않고 경고를 돌려준다."""
    _hass, runtime = await setup_hub((SLUG, "내 카드"))
    charge = await _foreign_charge(runtime)
    await runtime.async_update_transaction(
        SLUG, charge.id, tags=[TAG_NO_BENEFIT]
    )

    result = await runtime.async_update_transaction(
        SLUG,
        charge.id,
        confirmed_benefit=2_000,
        recalculate_krw=True,
    )

    stored = _stored(runtime, charge.id)
    assert stored.krw_amount == 29_869
    assert stored.confirmed_benefit == 2_000
    assert "역계산" in result["warning"]
    assert runtime.state(SLUG).month_benefit == 0


@pytest.mark.asyncio
async def test_a_negative_confirmed_benefit_is_rejected():
    """A typo must not store a negative benefit."""
    _hass, runtime = await setup_hub((SLUG, "내 카드"))
    charge = await _foreign_charge(runtime)

    with pytest.raises(HomeAssistantError):
        await runtime.async_update_transaction(
            SLUG, charge.id, confirmed_benefit=-1
        )


@pytest.mark.asyncio
async def test_a_negative_service_correction_lowers_the_benefit():
    """음수 보정은 혜택을 깎되 0원 밑으로 가라앉지 않는다."""
    hass, runtime = await setup_hub((SLUG, "내 카드"))
    await runtime.async_add_manual_transaction(
        SLUG, amount=8_700, merchant="스타벅스 강남", occurred_at=moment(4, 10)
    )

    connection = Connection()
    await _ws_set_service_benefit(
        hass,
        connection,
        {"id": 51, "card": SLUG, "service": "time_plan", "amount": -500},
    )

    payload = connection.results[0][1]
    assert payload["manual_discount"] == -500
    assert payload["discount"] == 370

    await _ws_set_service_benefit(
        hass,
        Connection(),
        {"id": 52, "card": SLUG, "service": "time_plan", "amount": -5_000},
    )
    assert runtime.state(SLUG).services["time_plan"].discount == 0


@pytest.mark.asyncio
async def test_the_panel_confirms_a_benefit_over_the_websocket():
    """패널의 확정 호출은 확정 상태와 적용 혜택을 돌려준다."""
    hass, runtime = await setup_hub((SLUG, "내 카드"))
    charge = await _foreign_charge(runtime)
    connection = Connection()

    await _ws_update_transaction(
        hass,
        connection,
        {
            "id": 41,
            "card": SLUG,
            "transaction_id": charge.id,
            "confirmed_benefit": 1_800,
            "recalculate_krw": True,
        },
    )

    assert connection.errors == []
    payload = connection.results[0][1]
    assert payload["updated"] is True
    assert payload["benefit_confirmed"] is True
    assert payload["confirmed_benefit"] == 1_800
    assert payload["applied_rate"] == 0.05
    assert payload["benefit"] == 1_800
    # 1,800원 ÷ 5% = 36,000원.
    assert payload["krw_amount"] == 36_000

    # A plain edit keeps the old answer, so existing callers see no change.
    connection = Connection()
    await _ws_update_transaction(
        hass,
        connection,
        {"id": 42, "card": SLUG, "transaction_id": charge.id, "tags": []},
    )
    assert connection.results[0][1] == {"updated": True}


@pytest.mark.asyncio
async def test_the_transaction_list_marks_confirmed_rows_and_their_rate():
    """거래 목록은 확정 여부와 적용 할인율을 함께 내려준다."""
    hass, runtime = await setup_hub((SLUG, "내 카드"))
    charge = await _foreign_charge(runtime)
    await runtime.async_update_transaction(
        SLUG, charge.id, confirmed_benefit=2_000
    )
    connection = Connection()

    await _ws_transactions(hass, connection, {"id": 43, "card": SLUG})

    row = connection.results[0][1]["transactions"][0]
    assert row["benefit"] == 2_000
    assert row["confirmed_benefit"] == 2_000
    assert row["benefit_confirmed"] is True
    assert row["applied_rate"] == 0.05


@pytest.mark.asyncio
async def test_a_service_benefit_correction_and_its_reset():
    """서비스 혜택 보정은 오프셋으로 저장되고 초기화는 0으로 되돌린다."""
    hass, runtime = await setup_hub((SLUG, "내 카드"))
    await runtime.async_add_manual_transaction(
        SLUG, amount=8_700, merchant="스타벅스 강남", occurred_at=moment(4, 10)
    )
    # 카페 10% → 870원.
    assert runtime.state(SLUG).month_benefit == 870

    connection = Connection()
    await _ws_set_service_benefit(
        hass,
        connection,
        {"id": 44, "card": SLUG, "service": "time_plan", "amount": 2_000},
    )

    payload = connection.results[0][1]
    assert payload["manual_discount"] == 2_000
    # The correction is an offset on the detected 870원, not a replacement.
    assert payload["detected_discount"] == 870
    assert runtime.state(SLUG).services["time_plan"].discount == 2_870
    assert runtime.state(SLUG).month_benefit == 2_870

    connection = Connection()
    await _ws_set_service_benefit(
        hass,
        connection,
        {"id": 45, "card": SLUG, "service": "time_plan", "reset": True},
    )

    assert connection.results[0][1]["manual_discount"] == 0
    assert runtime.state(SLUG).services["time_plan"].discount == 870
    assert runtime.store.benefit(SLUG, runtime.state(SLUG).month_key) == {}


@pytest.mark.asyncio
async def test_a_service_benefit_correction_is_kept_once_in_a_group():
    """한도 공유 그룹의 보정은 대표 카드에만 저장된다."""
    hass, runtime = await setup_hub(
        ("family_a", "본인", "가족"), ("family_b", "가족 카드", "가족")
    )

    await _ws_set_service_benefit(
        hass,
        Connection(),
        {"id": 46, "card": "family_a", "service": "time_plan", "amount": 1_500},
    )

    period = runtime._period(runtime.profiles["family_a"]).key
    assert runtime.store_for("family_a").benefit("family_a", period) == {
        "time_plan": 1_500
    }
    assert runtime.store_for("family_b").benefit("family_b", period) == {}


@pytest.mark.asyncio
async def test_an_unknown_service_is_rejected():
    """오타난 서비스에 보정을 저장하지 않는다."""
    hass, _runtime = await setup_hub((SLUG, "내 카드"))
    connection = Connection()

    await _ws_set_service_benefit(
        hass,
        connection,
        {"id": 47, "card": SLUG, "service": "nope", "amount": 1_000},
    )

    assert connection.errors[0][1] == "invalid_benefit"


@pytest.mark.asyncio
async def test_resetting_the_spend_adjustment_clears_only_that_month():
    """실적 보정 초기화는 그 달의 보정 거래만 지운다."""
    hass, runtime = await setup_hub((SLUG, "내 카드"))
    await runtime.async_adjust_spend(SLUG, 100_000, "2026-11")
    await runtime.async_adjust_spend(SLUG, 50_000, "2026-10")
    assert runtime.state(SLUG).previous_month_spend == 100_000
    assert runtime.state(SLUG).previous_month_assumed is False

    connection = Connection()
    await _ws_reset_spend_adjustment(hass, connection, {"id": 48, "card": SLUG})

    assert connection.results[0][1] == {"removed": 1, "cleared": True}
    rows = runtime.ledger(SLUG)
    assert [item.amount for item in rows] == [50_000]
    # With no previous-month row left the tier falls back to the assumed one.
    assert runtime.state(SLUG).previous_month_assumed is True

    connection = Connection()
    await _ws_reset_spend_adjustment(
        hass, connection, {"id": 49, "card": SLUG, "month": "2026-10"}
    )
    assert connection.results[0][1]["removed"] == 1
    assert runtime.ledger(SLUG) == []


@pytest.mark.asyncio
async def test_resetting_the_spend_adjustment_covers_the_whole_group():
    """그룹 화면의 초기화는 두 카드에 흩어진 보정을 함께 지운다."""
    hass, runtime = await setup_hub(
        ("family_a", "본인", "가족"), ("family_b", "가족 카드", "가족")
    )
    await runtime.async_adjust_spend("family_a", 30_000, "2026-11")
    await runtime.async_adjust_spend("family_b", 20_000, "2026-11")

    connection = Connection()
    await _ws_reset_spend_adjustment(
        hass, connection, {"id": 50, "card": "family_a"}
    )

    assert connection.results[0][1]["removed"] == 2
    assert runtime.ledger("family_a") == []
    assert runtime.ledger("family_b") == []
