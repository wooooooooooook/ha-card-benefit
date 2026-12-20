"""Tests for the persisted ledger."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

pytest.importorskip("homeassistant")

pytest_plugins = ["pytest_homeassistant_custom_component"]

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.card_benefit.storage import CardBenefitStore, fingerprint
from tests.fixtures import KST, tx


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations for every test."""
    yield


def _sample():
    return tx(8700, dt_util.utcnow().astimezone(KST), "스타벅스 강남")


def test_fingerprint_is_stable():
    """The same notification hashes to the same fingerprint."""
    first = fingerprint("2026-12-05T09:00:00+09:00", "title", "message")
    second = fingerprint("2026-12-05T09:00:00+09:00", "title", "message")
    other = fingerprint("2026-12-05T09:00:00+09:00", "title", "other")

    assert first == second
    assert first != other
    assert len(first) == 40


async def test_store_roundtrip(hass: HomeAssistant):
    """Transactions and fingerprints survive a reload."""
    store = CardBenefitStore(hass, "test_entry")
    transaction = _sample()
    store.set_transactions("shinhan_0330", [transaction])
    store.add_fingerprint("abc")
    store.async_save()

    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()

    loaded = CardBenefitStore(hass, "test_entry")
    await loaded.async_load()

    assert loaded.has_fingerprint("abc")
    restored = loaded.transactions("shinhan_0330")
    assert len(restored) == 1
    assert restored[0].amount == 8700
    assert restored[0].merchant == "스타벅스 강남"
    assert restored[0].categories


async def test_legacy_utc_time_is_read_as_kst(hass: HomeAssistant):
    """A legacy UTC timestamp keeps its Korean wall-clock time."""
    store = CardBenefitStore(hass, "legacy_time")
    raw = _sample().to_dict()
    raw["occurred_at"] = "2026-12-03T16:28:00+00:00"
    store.data["cards"] = {
        "shinhan_0330": {"transactions": [raw]},
    }

    restored = store.transactions("shinhan_0330")
    assert len(restored) == 1
    assert restored[0].occurred_at == datetime(2026, 12, 3, 16, 28, tzinfo=KST)


async def test_legacy_manual_utc_time_keeps_the_instant(hass: HomeAssistant):
    """A manual row saved in UTC keeps the real time in KST."""
    store = CardBenefitStore(hass, "legacy_manual_time")
    raw = _sample().to_dict()
    raw["manual"] = True
    raw["occurred_at"] = "2026-12-17T02:48:00+00:00"
    store.data["cards"] = {
        "shinhan_0330": {"transactions": [raw]},
    }

    restored = store.transactions("shinhan_0330")
    assert len(restored) == 1
    assert restored[0].occurred_at == datetime(2026, 12, 17, 11, 48, tzinfo=KST)
    assert restored[0].occurred_at.isoformat() == "2026-12-17T11:48:00+09:00"


async def test_usage_roundtrip(hass: HomeAssistant):
    """Manual service usage offsets survive a reload."""
    store = CardBenefitStore(hass, "usage_entry")
    store.set_usage("shinhan_0330", "2026-12", "time_plan", 3_000)
    assert store.usage("shinhan_0330", "2026-12") == {"time_plan": 3_000}
    store.async_save()

    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()

    loaded = CardBenefitStore(hass, "usage_entry")
    await loaded.async_load()
    assert loaded.usage("shinhan_0330", "2026-12") == {"time_plan": 3_000}

    loaded.set_usage("shinhan_0330", "2026-12", "time_plan", 0)
    assert loaded.usage("shinhan_0330", "2026-12") == {}


async def test_fingerprints_are_bounded(hass: HomeAssistant):
    """The fingerprint list never grows without bound."""
    store = CardBenefitStore(hass, "bounded")
    for index in range(50):
        store.add_fingerprint(f"value-{index}")

    assert len(store.data["fingerprints"]) == 50
    assert store.has_fingerprint("value-49")
    assert not store.has_fingerprint("value-0-missing")


async def test_remove_entry(hass: HomeAssistant):
    """Removing an entry deletes the stored ledger."""
    store = CardBenefitStore(hass, "removable")
    store.set_transactions("shinhan_0330", [_sample()])
    store.async_save()
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()

    await store.async_remove()

    reloaded = CardBenefitStore(hass, "removable")
    await reloaded.async_load()
    assert reloaded.transactions("shinhan_0330") == []


def test_learned_category_replaces_and_can_be_forgotten(hass: HomeAssistant):
    """A merchant is mapped to one category and can be forgotten again."""
    store = CardBenefitStore(hass, "learned")

    store.learn_category("shinhan_0330", "cafe", "주식회사 카")
    store.learn_category("shinhan_0330", "cafe", "  주식회사 카  ")
    assert store.category_overrides("shinhan_0330") == {"cafe": ["주식회사 카"]}

    store.learn_category("shinhan_0330", "restaurant", "주식회사 카")
    assert store.category_overrides("shinhan_0330") == {
        "restaurant": ["주식회사 카"]
    }

    store.learn_category("shinhan_0330", "cafe", "스타벅스")
    assert store.category_overrides("shinhan_0330") == {
        "restaurant": ["주식회사 카"],
        "cafe": ["스타벅스"],
    }

    store.forget_category("shinhan_0330", "주식회사 카")
    assert store.category_overrides("shinhan_0330") == {"cafe": ["스타벅스"]}

    store.forget_category("shinhan_0330", "스타벅스")
    assert store.category_overrides("shinhan_0330") == {}
