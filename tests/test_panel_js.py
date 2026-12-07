"""Checks for the panel script: syntax, group helpers and scroll guards.

The panel is a plain browser module, so it is parsed with the embedded QuickJS
engine instead of a browser. Only the pure helpers and the style rules that fix
the transaction table scrolling are asserted; the DOM rendering itself is not
executed here.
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


def test_panel_script_parses():
    """The whole file must be valid JavaScript, not only the edited methods."""
    context = _context()
    assert context.eval("typeof CardBenefitPanel") == "function"


def test_group_leader_maps_every_member_to_the_first_card():
    """Selecting any card of a group shows the same shared screen."""
    context = _context()
    context.eval(
        "globalThis.groups = ["
        "{ slug: 'family_a', group: '가족', shared: true,"
        "  members: [{ slug: 'family_a', name: '본인' },"
        "            { slug: 'family_b', name: '가족' }] },"
        "{ slug: 'solo', group: '', shared: false,"
        "  members: [{ slug: 'solo', name: '단독' }] }"
        "];"
    )
    assert context.eval("groupLeader(groups, 'family_b')") == "family_a"
    assert context.eval("groupLeader(groups, 'family_a')") == "family_a"
    assert context.eval("groupLeader(groups, 'solo')") == "solo"
    assert context.eval("groupLeader(groups, 'unknown')") == "unknown"


def test_group_label_names_the_group_and_its_cards():
    """The selector shows one option per group with its member cards."""
    context = _context()
    label = context.eval(
        "groupLabel({ slug: 'family_a', group: '가족', shared: true,"
        " members: [{ slug: 'family_a', name: '본인' },"
        "           { slug: 'family_b', name: '가족' }] })"
    )
    assert "가족" in label
    assert "본인" in label and "가족 카드" not in label  # name, not slug
    assert "2장" in label

    solo = context.eval(
        "groupLabel({ slug: 'solo', group: '', shared: false,"
        " members: [{ slug: 'solo', name: '단독' }] })"
    )
    assert solo == "단독 (solo)"


def test_foreign_amount_shows_the_converted_won_value():
    """A foreign row keeps its own amount and adds the won equivalent."""
    context = _context()
    context.eval("globalThis.stub = { _won: (v) => `${Number(v || 0)}원` };")
    value = context.eval(
        "CardBenefitPanel.prototype._amount.call(stub,"
        " { amount: 20.88, currency: 'USD', krw_amount: 29232 })"
    )
    assert "20.88 USD" in value
    assert "≈29232원" in value

    won = context.eval(
        "CardBenefitPanel.prototype._amount.call(stub,"
        " { amount: 8700, currency: 'KRW' })"
    )
    assert won == "8700원"


def test_category_lists_follow_korean_order():
    """Every category list is rendered in 가나다 order of the label."""
    context = _context()
    order = context.eval(
        "sortCategories(["
        "{ id: 'transit', name: '대중교통' },"
        "{ id: 'cafe', name: '카페' },"
        "{ id: 'other', name: '기타' },"
        "{ id: 'hospital', name: '병원·약국' },"
        "{ id: 'movie', name: '영화' }"
        "]).map((category) => category.name).join(',') "
    )
    assert order == "기타,대중교통,병원·약국,영화,카페"
    # Plain labels (a transaction row's list) sort the same way.
    assert context.eval("sortCategories(['카페', '기타', '마트']).join(',')") == (
        "기타,마트,카페"
    )


def test_foreign_editor_shows_the_applied_rate():
    """The detail view explains which rate produced the won amount."""
    context = _context()
    context.eval("globalThis.stub = { _won: (v) => `${Number(v || 0)}원` };")
    note = context.eval(
        "CardBenefitPanel.prototype._exchangeNote.call(stub,"
        " { amount: 20.88, currency: 'USD', exchange_rate: 1400, krw_amount: 29232 })"
    )
    assert "적용 환율 1 USD = 1400원" in note
    assert "원화 환산 29232원" in note

    assert (
        context.eval(
            "CardBenefitPanel.prototype._exchangeNote.call(stub,"
            " { amount: 8700, currency: 'KRW' })"
        )
        == ""
    )


def test_host_can_shrink_inside_the_home_assistant_layout():
    """Every tab host needs min-width: 0 or the table widens the app shell."""
    source = PANEL.read_text(encoding="utf-8")
    hosts = re.findall(r":host \{(.*?)\}", source, re.S)
    assert len(hosts) == 3
    for block in hosts:
        assert "display: block" in block
        assert "min-width: 0" in block
        assert "max-width: 100%" in block
        assert "box-sizing: border-box" in block

    wraps = [
        block
        for block in re.findall(r"\.wrap \{([^}]*)\}", source)
        if "max-width" in block
    ]
    assert len(wraps) == 3
    for block in wraps:
        assert "box-sizing: border-box" in block
        assert "width: 100%" in block


def test_transaction_table_scrolls_inside_its_wrapper():
    """The wide table must overflow its own scroll container, not the page."""
    source = PANEL.read_text(encoding="utf-8")
    match = re.search(r"\.table-wrap \{([^}]*)\}", source)
    assert match is not None
    block = match.group(1)
    assert "overflow-x: auto" in block
    assert "max-width: 100%" in block
    assert "-webkit-overflow-scrolling: touch" in block

    # Amount columns shown per transaction row.
    assert "혜택적용금액" in source
    assert "this._won(tx.benefit_base)" in source
    assert "this._won(tx.benefit)" in source
    # Shared group rows name the card that paid.
    assert "<th>카드</th>" in source
    assert "tx.card_name || this._cardName(tx.card_slug" in source
