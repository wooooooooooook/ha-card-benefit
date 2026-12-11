"""Render the panel's three tabs with real data in the QuickJS engine.

The panel is a browser module, so the DOM is stubbed: the point of this test is
that every tab can be built from the data the WebSocket commands send, which
catches a missing helper or a broken template before the file reaches Home
Assistant.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from custom_components.card_benefit import engine
from tests.fixtures import NOW, make_profile, tx

PANEL = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "card_benefit"
    / "frontend"
    / "panel.js"
)


def _context():
    quickjs = pytest.importorskip("quickjs")
    context = quickjs.Context()
    context.eval(
        "class HTMLElement {};"
        "globalThis.HTMLElement = HTMLElement;"
        "globalThis.customElements = { define() {} };"
    )
    context.eval(PANEL.read_text(encoding="utf-8"))
    return context


def _panel_data():
    """Return the data the panel receives from its WebSocket commands."""
    profile = make_profile(slug="shinhan_0330", name="신한카드 Discount Plan+")
    transactions = [
        tx(8_700, NOW.replace(day=3, hour=10), "스타벅스 강남"),
        tx(12_623, NOW.replace(day=4, hour=12), "비바리퍼블리카", categories=()),
    ]
    state = engine.evaluate(profile, transactions, NOW)
    card = state.as_dict()
    card.update(
        {
            "slug": "shinhan_0330",
            "name": profile.name,
            "brand": "신한카드",
            "group": "",
            "shared": False,
            "members": [
                {
                    "slug": "shinhan_0330",
                    "name": profile.name,
                    "ledger_count": len(transactions),
                }
            ],
            "ledger_count": len(transactions),
            "unparsed": 1,
            "unparsed_no_match": 1,
            "uncategorized": 1,
            "period_key": "2026-12",
        }
    )

    rows = []
    for index, transaction in enumerate(transactions):
        data = transaction.to_dict()
        data["card_name"] = profile.name
        data["benefit"] = 870 if index == 0 else 0
        data["benefit_base"] = 8_700 if index == 0 else 0
        rows.append(data)

    rules = {
        "tiers": [{"min_spend": 0, "limits": {"daily_plan": 30_000}, "monthly_cap": 0, "reward": 0}],
        "services": [
            {
                "id": "daily_plan",
                "name": "데일리플랜",
                "areas": [
                    {
                        "id": "cafe",
                        "name": "카페",
                        "rate": 0.1,
                        "categories": ["cafe"],
                        "channels": ["offline", "smart_order"],
                        "priority": 30,
                    }
                ],
            }
        ],
        "exclusions": [],
        "category_overrides": {},
    }

    return {
        "cards": [
            {
                "slug": "shinhan_0330",
                "name": profile.name,
                "brand": "신한카드",
                "group": "",
                "primary": True,
            }
        ],
        "groups": [
            {
                "slug": "shinhan_0330",
                "name": profile.name,
                "brand": "신한카드",
                "group": "",
                "shared": False,
                "members": [{"slug": "shinhan_0330", "name": profile.name, "holder": "본인"}],
            }
        ],
        "categories": [
            {"id": "cafe", "name": "카페"},
            {"id": "mart", "name": "마트"},
            {"id": "hospital", "name": "병원"},
        ],
        "overview": [card],
        "transactions": rows,
        "rules": rules,
        "services": [{"id": "daily_plan", "name": "데일리플랜", "areas": [{"id": "cafe", "name": "카페"}]}],
        "template": {"template_id": "shinhan", "template": ""},
        "months": ["2026-12", "2026-11"],
        "stats": {"count": 2, "uncategorized": 1, "zero_benefit": 1},
        "logs": [
            {
                "id": "log-1",
                "reason": "no_match",
                "card": "shinhan_0330",
                "card_name": "신한카드 Discount Plan+",
                "raw": "신한카드(0330)승인 김*욱 12,623원(일시불) 12/07 09:09 비바리퍼블리카",
                "posted_at": "2026-12-07T09:09:00+09:00",
                "recorded_at": "2026-12-07T09:10:00+09:00",
            }
        ],
    }


def _make_panel(context, data):
    """Build a panel instance whose DOM writes are captured."""
    payload = json.dumps(data, ensure_ascii=False)
    context.eval(f"globalThis.panelData = {payload};")
    context.eval(
        """
        globalThis.makePanel = () => {
          const panel = Object.create(CardBenefitPanel.prototype);
          panel._hass = {};
          panel._status = "";
          panel._overviewStatus = "";
          panel._card = "shinhan_0330";
          panel._cards = panelData.cards;
          panel._groups = panelData.groups;
          panel._categories = panelData.categories;
          panel._overview = panelData.overview;
          panel._transactions = panelData.transactions;
          panel._selected = null;
          panel._adding = null;
          panel._month = "2026-12";
          panel._months = panelData.months;
          panel._currentMonth = "2026-12";
          panel._stats = panelData.stats;
          panel._search = "";
          panel._onlyUncategorized = false;
          panel._onlyZero = false;
          panel._logs = panelData.logs;
          panel._logsStatus = "";
          panel._logsOpen = true;
          panel._testResults = {};
          panel._quoteResult = null;
          panel._quoteStatus = "";
          panel._rules = panelData.rules;
          panel._serviceDefs = panelData.services;
          panel._templates = [];
          panel._cardSettings = panelData.template;
          panel._rulesStatus = "";
          panel._confirmDelete = false;
          panel.shadowRoot = {
            innerHTML: "",
            getElementById: () => null,
            querySelector: () => null,
            querySelectorAll: () => [],
          };
          return panel;
        };
        """
    )
    return context.eval("makePanel()")


def test_overview_tab_renders_the_quote_calculator_and_unclassified_badge():
    """The status screen offers the pre-payment quote and the 정리 badge."""
    context = _context()
    panel = _make_panel(context, _panel_data())
    context.set("p", panel)
    context.eval('p._tab = "overview"; p._render();')

    html = context.eval("p.shadowRoot.innerHTML")
    assert "카드 혜택 현황" in html
    assert "결제 전 예상 조회" in html
    assert "미분류 거래 1건" in html
    assert "인식 실패 알림" in html
    assert "로그 보기" in html
    assert "id=\"quote-merchant\"" in html


def test_transactions_tab_renders_month_filters_and_the_diagnostics_log():
    """The ledger screen carries the month selector, filters and the log."""
    context = _context()
    panel = _make_panel(context, _panel_data())
    context.set("p", panel)
    context.eval('p._tab = "transactions"; p._render();')

    html = context.eval("p.shadowRoot.innerHTML")
    assert "2026-12" in html
    assert "id=\"month-prev\"" in html and "id=\"month-next\"" in html
    assert "+ 누락 거래 추가" in html
    assert "가맹점 검색" in html
    assert "미분류만" in html and "혜택 0원만" in html
    assert "스타벅스 강남" in html
    assert "diagnostics" in html
    assert "신한카드(0330)승인" in html
    assert "원문으로 추가" in html and "템플릿 테스트" in html


def test_transactions_tab_renders_the_editor_sheet_with_delete():
    """Opening a row builds the editor sheet instead of an inline block."""
    context = _context()
    panel = _make_panel(context, _panel_data())
    context.set("p", panel)
    context.eval(
        'p._tab = "transactions"; p._selected = p._transactions[0]; p._render();'
    )

    html = context.eval("p.shadowRoot.innerHTML")
    assert "editor-overlay" in html
    assert "role=\"dialog\"" in html
    assert "id=\"save\"" in html and "id=\"delete\"" in html
    assert "스타벅스 강남" in html


def test_transactions_tab_renders_the_add_sheet_in_both_modes():
    """The add sheet opens on the pasted message and can switch to typing."""
    context = _context()
    panel = _make_panel(context, _panel_data())
    context.set("p", panel)

    context.eval('p._tab = "transactions"; p._openAdd("paste");')
    html = context.eval("p.shadowRoot.innerHTML")
    assert "add-overlay" in html
    assert "id=\"add-message\"" in html
    assert "파싱 미리보기" in html
    assert "data-add-mode=\"manual\"" in html

    context.eval('p._adding.mode = "manual"; p._render();')
    html = context.eval("p.shadowRoot.innerHTML")
    assert "id=\"add-merchant\"" in html
    assert "id=\"add-amount\"" in html
    assert "id=\"add-channel\"" in html


def test_rules_tab_still_renders_its_sections():
    """The rules editor keeps working next to the new screens."""
    context = _context()
    panel = _make_panel(context, _panel_data())
    context.set("p", panel)
    context.eval('p._tab = "rules"; p._render();')

    html = context.eval("p.shadowRoot.innerHTML")
    assert "카드 혜택 규칙" in html
    assert "전월 실적과 서비스 한도" in html
    assert "서비스 · 영역 · 적용 조건" in html


def test_the_area_editor_shows_the_allowed_merchants():
    """The cafe whitelist is visible where the area is edited."""
    context = _context()
    data = _panel_data()
    data["rules"]["services"][0]["areas"][0]["merchants"] = ["스타벅스", "이디야"]
    panel = _make_panel(context, data)
    context.set("p", panel)
    context.eval('p._tab = "rules"; p._render();')

    html = context.eval("p.shadowRoot.innerHTML")
    assert "대상 가맹점" in html
    assert "스타벅스, 이디야" in html


def test_saving_the_rules_keeps_the_allowed_merchants():
    """An area saved from the editor keeps its list instead of dropping it."""
    context = _context()
    data = _panel_data()
    data["rules"]["services"][0]["areas"][0]["merchants"] = ["스타벅스", "이디야"]
    panel = _make_panel(context, data)
    context.set("p", panel)
    context.eval(
        """
        p.shadowRoot.querySelector = (selector) =>
          selector.includes('data-field="merchants"')
            ? { value: "스타벅스, 이디야" }
            : null;
        p.shadowRoot.querySelectorAll = () => [];
        globalThis.saved = p._collectRules();
        """
    )

    assert context.eval("saved.services[0].areas[0].merchants.join()") == (
        "스타벅스,이디야"
    )


def test_card_tag_separates_cards_with_the_same_product_name():
    """The last digits of the slug distinguish two cards of one product."""
    context = _context()
    _make_panel(context, _panel_data())
    context.eval('globalThis.t = Object.create(CardBenefitPanel.prototype);')
    assert context.eval('t._cardTag("shinhan_5704")') == "5704"
    assert context.eval('t._cardTag("shinhan_0330")') == "0330"
    assert context.eval('t._cardTag("solo")') == ""
    assert context.eval('t._cardTag("")') == ""


def test_filtering_and_month_labels_are_pure():
    """Search, the two filters and the month label work on the loaded rows."""
    context = _context()
    _make_panel(context, _panel_data())
    context.eval(
        """
        globalThis.f = Object.create(CardBenefitPanel.prototype);
        f._transactions = panelData.transactions;
        f._search = "스타벅스";
        f._onlyUncategorized = false;
        f._onlyZero = false;
        f._month = "2026-12";
        f._currentMonth = "2026-12";
        """
    )
    assert context.eval("f._visibleTransactions().length") == 1
    assert context.eval('f._monthLabel()') == "2026-12"

    context.eval("f._search = ''; f._onlyUncategorized = true;")
    assert context.eval("f._visibleTransactions().length") == 1
    assert (
        context.eval("f._visibleTransactions()[0].merchant") == "비바리퍼블리카"
    )

    context.eval("f._onlyUncategorized = false; f._onlyZero = true;")
    assert context.eval("f._visibleTransactions().length") == 1
    assert context.eval("f._visibleTransactions()[0].merchant") == "비바리퍼블리카"


def test_quote_and_preview_cards_explain_a_match_and_a_miss():
    """The quote and preview blocks show the area and the reason."""
    context = _context()
    _make_panel(context, _panel_data())
    context.eval(
        """
        globalThis.q = Object.create(CardBenefitPanel.prototype);
        q._categories = panelData.categories;
        q._quoteStatus = "";
        q._quoteResult = { eligible: true, discount: 1000, rate: 0.1,
          area_name: "카페", spendable: 9000, count_remaining: 1,
          remaining: 12000, plan_day: false };
        """
    )
    html = context.eval("q._quoteResultHtml()")
    # QuickJS has no locale data, so the thousands separator is added by the
    # browser only; the numbers themselves still have to be right.
    plain = html.replace(",", "")
    assert "1000원" in plain
    assert "카페" in html and "10%" in html
    assert "남은 횟수 1회" in html
    assert "결제 후 남은 횟수 1회" in html
    assert "결제 후 남은 한도 12000원" in plain

    context.eval("q._quoteResult = { eligible: false, discount: 0, reason: '영역 미매칭 또는 할인 제외' };")
    assert "영역 미매칭" in context.eval("q._quoteResultHtml()")

    context.eval(
        """
        globalThis.pv = Object.create(CardBenefitPanel.prototype);
        pv._categories = panelData.categories;
        pv._adding = { previewStatus: "", preview: { ok: true,
          parsed: { merchant: "스타벅스 강남", amount: 8700,
            categories: ["cafe"], occurred_at: "2026-12-03T10:00:00+09:00" },
          quote: { eligible: true, discount: 870, area_name: "카페", plan_day: false } } };
        """
    )
    html = context.eval("pv._renderPreviewHtml()")
    assert "스타벅스 강남" in html
    assert "8700원" in html.replace(",", "")
    assert "카페" in html and "예상 혜택 870원" in html.replace(",", "")

    context.eval(
        'pv._adding = { previewStatus: "", preview: { ok: false, parsed: { error: "no_match" } } };'
    )
    assert "직접 입력 모드" in context.eval("pv._renderPreviewHtml()")
