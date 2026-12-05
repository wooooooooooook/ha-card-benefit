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
