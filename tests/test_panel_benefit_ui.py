"""Checks for the benefit correction and confirmation controls of the panel.

The estimator functions are pure, so they run in QuickJS; the two card renders
are called on an object that borrows the prototype with the display helpers
stubbed, which is enough to assert the markup the browser will show.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

PANEL = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "card_benefit"
    / "frontend"
    / "panel.js"
)


def _context():
    """Load panel.js into a QuickJS context with browser globals stubbed."""
    quickjs = pytest.importorskip("quickjs")
    context = quickjs.Context()
    context.eval(
        "class HTMLElement {};"
        "globalThis.HTMLElement = HTMLElement;"
        "globalThis.customElements = { define() {} };"
    )
    context.eval(PANEL.read_text(encoding="utf-8"))
    return context


def _stub(context):
    """Return a panel-like object with the display helpers stubbed."""
    context.eval(
        "globalThis.stub = Object.create(CardBenefitPanel.prototype);"
        "stub._cards = []; stub._groups = []; stub._categories = [];"
        "stub._card = 'shinhan_0330';"
        "stub._confirmDelete = false;"
        "stub._won = (v) => `${Number(v || 0)}원`;"
        "stub._percent = (v) => `${Number(v || 0)}%`;"
        "stub._cardName = (slug) => slug;"
    )


def test_a_charge_and_a_benefit_convert_both_ways():
    """The editor previews the benefit of a charge and the charge of a benefit."""
    context = _context()

    assert context.eval("benefitFromCharge(30100, 0.05)") == 1505
    assert context.eval("chargeFromBenefit(1800, 0.05)") == 36000
    # Rounded like the engine: a benefit is cut to the won, a charge rounded.
    assert context.eval("benefitFromCharge(29869, 0.05)") == 1493
    assert context.eval("chargeFromBenefit(1493, 0.05)") == 29860
    # No rate means no conversion, so the panel must not invent a number.
    assert context.eval("benefitFromCharge(30000, 0)") == 0
    assert context.eval("chargeFromBenefit(1500, 0)") == 0


def test_the_foreign_editor_offers_both_confirmation_directions():
    """해외 결제 편집 화면은 사용금액·혜택 어느 쪽으로도 확정할 수 있다."""
    context = _context()
    _stub(context)

    html = context.eval(
        "CardBenefitPanel.prototype._renderEditorModal.call(stub,"
        " { id: 'tx-1', merchant: 'WWW.ALIEXP', occurred_at: null,"
        "   amount: 20.88, currency: 'USD', krw_amount: 29869,"
        "   exchange_rate: 1400, categories: [], tags: [],"
        "   benefit: 1493, applied_rate: 0.05, confirmed_benefit: null,"
        "   card_slug: 'shinhan_0330' })"
    )

    assert 'id="edit-krw-amount"' in html
    assert 'id="edit-confirmed-benefit"' in html
    assert 'id="confirm-krw"' in html
    assert "사용금액 확정" in html
    assert 'id="confirm-benefit"' in html
    assert "사용금액 역계산" in html
    assert "5%" in html  # the applied rate is explained
    assert "예측 1493원" in html
    # Nothing is confirmed yet, so there is nothing to release.
    assert 'id="reset-benefit"' not in html


def test_a_confirmed_benefit_can_be_released_from_the_editor():
    """확정된 거래에는 확정 해제 버튼이 함께 보인다."""
    context = _context()
    _stub(context)

    html = context.eval(
        "CardBenefitPanel.prototype._renderEditorModal.call(stub,"
        " { id: 'tx-1', merchant: 'WWW.ALIEXP', occurred_at: null,"
        "   amount: 20.88, currency: 'USD', krw_amount: 36000,"
        "   exchange_rate: 1680, categories: [], tags: [],"
        "   benefit: 1800, applied_rate: 0.05, confirmed_benefit: 1800,"
        "   card_slug: 'shinhan_0330' })"
    )

    assert "확정 1800원" in html
    assert 'id="reset-benefit"' in html
    assert 'value="1800"' in html


def test_a_won_purchase_keeps_its_plain_amount_field():
    """원화 결제에는 해외 확정 UI가 붙지 않는다."""
    context = _context()
    _stub(context)

    html = context.eval(
        "CardBenefitPanel.prototype._renderEditorModal.call(stub,"
        " { id: 'tx-2', merchant: '스타벅스 강남', occurred_at: null,"
        "   amount: 8700, currency: 'KRW', categories: ['cafe'],"
        "   tags: [], benefit: 870, applied_rate: 0.1,"
        "   confirmed_benefit: null, card_slug: 'shinhan_0330' })"
    )

    assert 'id="edit-amount"' in html
    assert 'id="edit-confirmed-benefit"' not in html
    assert 'id="confirm-krw"' not in html


def test_a_service_card_shows_calculated_correction_and_applied_benefit():
    """현황 탭의 서비스 카드에 보정 입력·초기화와 계산/보정/적용이 보인다."""
    context = _context()
    _stub(context)

    html = context.eval(
        "CardBenefitPanel.prototype._renderOverviewService.call(stub,"
        " { service: 'time_plan', name: 'Time Plan', limit: 15000,"
        "   used: 2870, used_spend: 8700, remaining: 12130,"
        "   manual_discount: 2000, detected_discount: 870, discount: 2870,"
        "   areas: {} })"
    )

    assert 'data-service="time_plan"' in html
    assert 'data-service-amount' in html
    assert "보정 적용" in html
    assert "data-service-reset" in html
    assert "계산 870원" in html
    assert "보정 +2000원" in html
    assert "적용 2870원" in html


def test_the_reset_button_is_disabled_without_a_correction():
    """보정이 0원이면 초기화 버튼은 눌리지 않는다."""
    context = _context()
    _stub(context)

    html = context.eval(
        "CardBenefitPanel.prototype._renderOverviewService.call(stub,"
        " { service: 'time_plan', name: 'Time Plan', limit: 15000,"
        "   used: 870, used_spend: 8700, remaining: 14130,"
        "   manual_discount: 0, detected_discount: 870, discount: 870,"
        "   areas: {} })"
    )

    assert re.search(r"data-service-reset disabled", html)
    assert "보정 0원" in html


def test_the_panel_posts_the_new_websocket_commands():
    """보정·초기화·확정은 모두 WebSocket 명령으로 저장된다."""
    source = PANEL.read_text(encoding="utf-8")

    assert "card_benefit/set_service_benefit" in source
    assert "card_benefit/reset_spend_adjustment" in source
    assert "confirm_benefit_from_krw" in source
    assert "recalculate_krw" in source
    assert "reset_benefit_confirmation" in source
    assert 'id="adjust-reset"' in source
