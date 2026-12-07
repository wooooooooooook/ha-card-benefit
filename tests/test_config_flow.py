"""Integration tests for the config, subentry and options flows."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("homeassistant")

pytest_plugins = ["pytest_homeassistant_custom_component"]

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.card_benefit import presets
from custom_components.card_benefit.const import DOMAIN
from tests.fixtures import SAMPLE_SHINHAN


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations for every test."""
    yield


async def _create_entry(hass: HomeAssistant):
    hass.states.async_set("sensor.phone_last_notification", "idle")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] == "form"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "source_entity": "sensor.phone_last_notification",
            "package_allowlist": "",
            "detailed_sensors": True,
        },
    )
    assert result["type"] == "create_entry"
    entry = result["result"]
    if entry.state is ConfigEntryState.NOT_LOADED:
        assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def _entity_id(
    hass: HomeAssistant, entry: ConfigEntry, platform: str, key: str
) -> str:
    """Return the entity id registered with a known unique id."""
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        platform, DOMAIN, f"{entry.entry_id}_shinhan_0330_{key}"
    )
    assert entity_id is not None
    return entity_id


def _state(hass: HomeAssistant, entry: ConfigEntry, platform: str, key: str):
    """Return the state registered with a known unique id."""
    state = hass.states.get(_entity_id(hass, entry, platform, key))
    assert state is not None
    return state


async def _add_card(hass: HomeAssistant, entry: ConfigEntry, **overrides):
    """Create one card subentry with the default advanced rules.

    Pass a pre-built ``advanced`` dictionary as an override to change the
    tier or service rules for the test.
    """
    advanced = overrides.pop("advanced", presets.advanced_defaults())
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "card"), context={"source": "user"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], _card_payload(**overrides)
    )
    assert result["type"] == "form"
    assert result["step_id"] == "advanced"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"advanced": json.dumps(advanced)},
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()


def _card_payload(**overrides):
    payload = {
        "name": "신한카드 Discount Plan+",
        "slug": "shinhan_0330",
        "brand": "신한카드",
        "product": "Discount Plan+",
        "card_ref": "0330",
        "card_kind": "신용",
        "holder": "본인",
        "group": "",
        "template_id": presets.TEMPLATE_SHINHAN,
        "template": "",
        "detect_keywords": "신한",
        "exclude_keywords": "http, https",
        "billing_day": 1,
        "reset_basis": "calendar",
        "transit_type": "mobile",
        "registered_month": "",
        "plan_day": True,
        "sample": SAMPLE_SHINHAN,
    }
    payload.update(overrides)
    return payload


async def test_card_subentry_and_services(hass: HomeAssistant):
    """A card subentry is created and the services update the sensors."""
    entry = await _create_entry(hass)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "card"), context={"source": "user"}
    )
    assert result["type"] == "form"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], _card_payload()
    )
    assert result["type"] == "form"
    assert result["step_id"] == "advanced"

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"advanced": json.dumps(presets.advanced_defaults())},
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    assert len(entry.subentries) == 1
    card = next(iter(entry.subentries.values()))
    assert card.data["slug"] == "shinhan_0330"
    assert card.data["tiers"] == presets.TIERS

    # The update listener reloaded the entry.
    assert entry.state is ConfigEntryState.LOADED
    assert hass.services.has_service(DOMAIN, "parse_message")

    await hass.services.async_call(
        DOMAIN,
        "adjust_spend",
        {"card": "shinhan_0330", "amount": 900_000, "month": "2026-11"},
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        "parse_message",
        {
            "card": "shinhan_0330",
            "message": SAMPLE_SHINHAN,
            "posted_at": "2026-12-05T09:00:00+09:00",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    benefit = _state(hass, entry, "sensor", "month_benefit")
    # 서울아동병원 is a hospital, so it earns the Daily Plan 병원·약국 5% rate
    # (8,700 × 5% = 435) rather than the Time Plan cafe rate.
    assert float(benefit.state) == 435
    assert benefit.attributes["limit"] == 50_000
    assert benefit.attributes["remaining"] == 49_565

    # The service sensor shows the 5% earned from the hospital transaction
    # (8,700 × 5% = 435), separately from the manual usage input.
    daily_benefit = _state(hass, entry, "sensor", "daily_plan_benefit")
    assert float(daily_benefit.state) == 435
    assert daily_benefit.attributes["used"] == 435
    assert daily_benefit.attributes["used_spend"] == 8_700
    assert daily_benefit.attributes["remaining"] == 24_565

    # The number input shows the benefit limit consumed by the hospital
    # transaction (8,700 × 5% = 435), not the transaction amount.
    daily_benefit = _state(hass, entry, "number", "usage_daily_plan")
    assert float(daily_benefit.state) == 435
    assert daily_benefit.attributes["step"] == 1
    assert daily_benefit.attributes["detected_discount"] == 435
    assert daily_benefit.attributes["manual_discount"] == 0

    # Entering the detected benefit again keeps the same total and benefit.
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": daily_benefit.entity_id, "value": 435},
        blocking=True,
    )
    await hass.async_block_till_done()
    daily_benefit = _state(hass, entry, "number", "usage_daily_plan")
    assert float(daily_benefit.state) == 435
    assert daily_benefit.attributes["manual_discount"] == 0
    benefit = _state(hass, entry, "sensor", "month_benefit")
    assert float(benefit.state) == 435

    # A manual benefit correction changes the consumed benefit limit.
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": daily_benefit.entity_id, "value": 500},
        blocking=True,
    )
    await hass.async_block_till_done()
    daily_benefit = _state(hass, entry, "number", "usage_daily_plan")
    assert float(daily_benefit.state) == 500
    assert daily_benefit.attributes["manual_discount"] == 65
    benefit = _state(hass, entry, "sensor", "month_benefit")
    assert float(benefit.state) == 500
    assert benefit.attributes["remaining"] == 49_500

    # Setting it back to the detected 435 removes the correction.
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": daily_benefit.entity_id, "value": 435},
        blocking=True,
    )
    await hass.async_block_till_done()
    daily_benefit = _state(hass, entry, "number", "usage_daily_plan")
    assert daily_benefit.attributes["manual_discount"] == 0
    benefit = _state(hass, entry, "sensor", "month_benefit")
    assert float(benefit.state) == 435

    previous = _state(hass, entry, "sensor", "previous_month_spend")
    assert float(previous.state) == 900_000
    assert previous.attributes["tier_min_spend"] == 800_000

    cafe = _state(hass, entry, "sensor", "time_plan_cafe_spendable")
    assert float(cafe.state) == 100_000
    assert cafe.attributes["remaining_daily"] == 1

    response = await hass.services.async_call(
        DOMAIN,
        "quote",
        {
            "card": "shinhan_0330",
            "amount": 5_000,
            "merchant": "스타벅스 강남",
            "at": "2026-12-05T10:00:00+09:00",
            "channel": "offline",
        },
        blocking=True,
        return_response=True,
    )
    assert response["service"] == "time_plan"
    assert response["area"] == "cafe"
    assert response["area"] == "cafe"
    assert response["discount"] == 500
    assert response["remaining"] == 9_500

    # Parsing the same message again keeps a single transaction.
    await hass.services.async_call(
        DOMAIN,
        "parse_message",
        {
            "card": "shinhan_0330",
            "message": SAMPLE_SHINHAN,
            "posted_at": "2026-12-05T09:00:00+09:00",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()
    benefit = _state(hass, entry, "sensor", "month_benefit")
    assert float(benefit.state) == 435

    # A missed notification can be pasted into the card's text entity.
    text = _state(hass, entry, "text", "missing_message")
    assert text.state == ""

    message = (
        "신한카드(0330)승인 김*욱 8,700원(일시불) "
        "12/06 09:00 서울아동병원 누적593,854원"
    )
    await hass.services.async_call(
        "text",
        "set_value",
        {"entity_id": text.entity_id, "value": message},
        blocking=True,
    )
    await hass.async_block_till_done()

    text = _state(hass, entry, "text", "missing_message")
    assert text.state == message
    benefit = _state(hass, entry, "sensor", "month_benefit")
    assert float(benefit.state) == 870

    # The card device and its entities belong to the card subentry, not only
    # to the hub entry. This is what links the device to its card.
    usage = _state(hass, entry, "number", "usage_time_plan")
    registry_entry = er.async_get(hass).async_get(usage.entity_id)
    assert registry_entry is not None
    assert registry_entry.config_subentry_id == card.subentry_id
    device = dr.async_get(hass).async_get(registry_entry.device_id)
    assert device is not None
    assert card.subentry_id in device.config_entries_subentries[entry.entry_id]

    # The number input is the actual benefit-limit consumption.
    assert float(usage.state) == 0
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": usage.entity_id, "value": 3_000},
        blocking=True,
    )
    await hass.async_block_till_done()

    usage = _state(hass, entry, "number", "usage_time_plan")
    assert float(usage.state) == 3_000
    # The correction is benefit-limit consumption, so the month benefit grows
    # by the entered 3,000 and the remaining benefit limit shrinks by it.
    benefit = _state(hass, entry, "sensor", "month_benefit")
    assert float(benefit.state) == 3_870
    remaining = _state(hass, entry, "sensor", "time_plan_remaining")
    assert float(remaining.state) == 7_000
    assert remaining.attributes["used"] == 3_000
    assert remaining.attributes["spendable"] == 70_000


async def test_panel_rules_edit(hass: HomeAssistant, hass_ws_client):
    """The panel reads and saves the advanced rules of a card."""
    entry = await _create_entry(hass)
    await _add_card(hass, entry, slug="shinhan_0330")
    client = await hass_ws_client(hass)

    await client.send_json(
        {"id": 1, "type": "card_benefit/rules", "card": "shinhan_0330"}
    )
    result = await client.receive_json()
    assert result["success"] is True
    rules = result["result"]["rules"]
    settings = result["result"]["card"]
    assert rules["tiers"]
    assert any(
        service["id"] == "time_plan"
        for service in result["result"]["services"]
    )

    template = r"^테스트 (?P<amount>[\d,]+)원 (?P<merchant>.+)$"
    settings["template_id"] = "generic"
    settings["template"] = template
    settings["detect_keywords"] = ["테스트"]
    settings["exclude_keywords"] = ["http", "https"]

    tier = next(item for item in rules["tiers"] if item["min_spend"] == 800_000)
    tier.setdefault("limits", {})["time_plan"] = 12_000
    await client.send_json(
        {
            "id": 2,
            "type": "card_benefit/update_rules",
            "card": "shinhan_0330",
            "rules": rules,
            "settings": settings,
        }
    )
    updated = await client.receive_json()
    assert updated["success"] is True
    await hass.async_block_till_done()

    entry = hass.config_entries.async_get_entry(entry.entry_id)
    assert entry is not None
    card = next(
        subentry
        for subentry in entry.subentries.values()
        if subentry.data.get("slug") == "shinhan_0330"
    )
    saved = next(
        item for item in card.data["tiers"] if item["min_spend"] == 800_000
    )
    assert saved["limits"]["time_plan"] == 12_000
    assert card.data["template_id"] == "generic"
    assert card.data["template"] == template
    assert card.data["detect_keywords"] == ["테스트"]
    assert card.data["exclude_keywords"] == ["http", "https"]

    await client.send_json(
        {"id": 3, "type": "card_benefit/rules", "card": "shinhan_0330"}
    )
    again = await client.receive_json()
    assert again["success"] is True
    assert again["result"]["card"]["template"] == template


async def test_websocket_transaction_edit(hass: HomeAssistant, hass_ws_client):
    """The panel lists a transaction and replaces its tags and category."""
    entry = await _create_entry(hass)
    await _add_card(hass, entry, slug="shinhan_0330")
    await hass.services.async_call(
        DOMAIN,
        "adjust_spend",
        {"card": "shinhan_0330", "amount": 500_000, "month": "2026-11"},
        blocking=True,
    )
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)

    await client.send_json({"id": 1, "type": "card_benefit/cards"})
    cards = await client.receive_json()
    assert cards["success"] is True
    assert cards["result"]["cards"][0]["slug"] == "shinhan_0330"
    assert any(
        category["id"] == "cafe" for category in cards["result"]["categories"]
    )

    await client.send_json(
        {
            "id": 2,
            "type": "card_benefit/transactions",
            "card": "shinhan_0330",
        }
    )
    listing = await client.receive_json()
    assert listing["success"] is True
    transaction = listing["result"]["transactions"][0]
    assert transaction["amount"] == 500_000
    assert transaction["benefit"] == 0.0

    await client.send_json(
        {
            "id": 3,
            "type": "card_benefit/update_transaction",
            "card": "shinhan_0330",
            "transaction_id": transaction["id"],
            "channel": "app",
            "tags": ["interest_free"],
            "categories": ["cafe"],
        }
    )
    updated = await client.receive_json()
    assert updated["success"] is True

    await client.send_json(
        {
            "id": 4,
            "type": "card_benefit/transactions",
            "card": "shinhan_0330",
        }
    )
    listing = await client.receive_json()
    transaction = listing["result"]["transactions"][0]
    assert "app" in transaction["tags"]
    assert "interest_free" in transaction["tags"]
    assert transaction["categories"] == ["cafe"]


async def test_websocket_overview(hass: HomeAssistant, hass_ws_client):
    """The panel overview returns the evaluated card and service status."""
    entry = await _create_entry(hass)
    await _add_card(hass, entry, slug="shinhan_0330")
    await hass.services.async_call(
        DOMAIN,
        "adjust_spend",
        {"card": "shinhan_0330", "amount": 900_000, "month": "2026-11"},
        blocking=True,
    )
    await hass.async_block_till_done()
    await hass.services.async_call(
        DOMAIN,
        "parse_message",
        {
            "card": "shinhan_0330",
            "message": SAMPLE_SHINHAN,
            "posted_at": "2026-12-05T09:00:00+09:00",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "card_benefit/overview"})
    response = await client.receive_json()

    assert response["success"] is True
    card = response["result"]["cards"][0]
    assert card["slug"] == "shinhan_0330"
    assert card["month_benefit"] == 435
    assert card["month_benefit_limit"] == 50_000
    assert card["month_benefit_remaining"] == 49_565
    assert card["discount_count"] == 1
    assert card["ledger_count"] == 2
    assert card["unparsed"] == 0
    assert card["previous_month_spend"] == 900_000
    daily = card["services"]["daily_plan"]
    assert daily["used"] == 435
    assert daily["used_spend"] == 8_700
    assert daily["discount"] == 435
    assert daily["detected_discount"] == 435
    assert daily["manual_discount"] == 0
    assert daily["manual_used"] == 0
    assert daily["detected_used"] == 435
    assert daily["areas"]["hospital"]["discount"] == 435
    assert daily["areas"]["hospital"]["used_spend"] == 8_700
    assert card["last_transaction"]["merchant"] == "서울아동병원"
    assert card["last_transaction"]["benefit"] == 435
    assert card["last_transaction"]["benefit_area_name"] == "병원·약국"

    await client.send_json(
        {
            "id": 3,
            "type": "card_benefit/transactions",
            "card": "shinhan_0330",
        }
    )
    listing = await client.receive_json()
    transaction = listing["result"]["transactions"][0]
    assert transaction["amount"] == 8_700
    assert transaction["benefit"] == 435
    assert transaction["benefit_area"] == "hospital"

    # A 1,300 won unassigned transaction can fill a 65 won benefit gap.
    await hass.services.async_call(
        DOMAIN,
        "parse_message",
        {
            "card": "shinhan_0330",
            "message": (
                "신한카드(0330)승인 김*욱 1,300원(일시불) "
                "12/04 10:00 알수없는가맹점 누적586,454원"
            ),
            "posted_at": "2026-12-05T09:00:00+09:00",
        },
        blocking=True,
        return_response=True,
    )
    daily_number = _state(hass, entry, "number", "usage_daily_plan")
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": daily_number.entity_id, "value": 500},
        blocking=True,
    )
    await hass.async_block_till_done()

    await client.send_json({"id": 4, "type": "card_benefit/overview"})
    response = await client.receive_json()
    card = response["result"]["cards"][0]
    daily = card["services"]["daily_plan"]
    assert daily["manual_discount"] == 65
    assert daily["suggestion_difference"] == 0
    # Several 5% areas fill the same gap, so any of them is a valid answer.
    suggestions = [
        item for item in daily["suggestions"] if item["expected_discount"] == 65
    ]
    assert suggestions
    assert all(item["exact"] for item in suggestions)


async def test_overview_benefit_limit_is_consumed_by_benefit(
    hass: HomeAssistant, hass_ws_client
):
    """8,700 won spend consumes 435 won of a 15,000 won benefit limit."""
    entry = await _create_entry(hass)
    advanced = presets.advanced_defaults()
    advanced["tiers"] = json.loads(json.dumps(presets.TIERS))
    advanced["tiers"][2]["limits"]["daily_plan"] = 15_000
    await _add_card(hass, entry, slug="shinhan_0330", advanced=advanced)
    await hass.services.async_call(
        DOMAIN,
        "adjust_spend",
        {"card": "shinhan_0330", "amount": 900_000, "month": "2026-11"},
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        "parse_message",
        {
            "card": "shinhan_0330",
            "message": SAMPLE_SHINHAN,
            "posted_at": "2026-12-05T09:00:00+09:00",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "card_benefit/overview"})
    response = await client.receive_json()

    assert response["success"] is True
    card = response["result"]["cards"][0]
    daily = card["services"]["daily_plan"]
    assert daily["limit"] == 15_000
    assert daily["used"] == 435
    assert daily["used_spend"] == 8_700
    assert daily["discount"] == 435
    assert daily["remaining"] == 14_565
    hospital = daily["areas"]["hospital"]
    assert hospital["discount"] == 435
    assert hospital["used_spend"] == 8_700


async def test_manual_benefit_number_reduces_the_remaining_limit(
    hass: HomeAssistant, hass_ws_client
):
    """Entering the real benefit usage lowers the remaining service limit."""
    entry = await _create_entry(hass)
    advanced = presets.advanced_defaults()
    advanced["tiers"] = json.loads(json.dumps(presets.TIERS))
    advanced["tiers"][2]["limits"]["daily_plan"] = 15_000
    await _add_card(hass, entry, slug="shinhan_0330", advanced=advanced)
    await hass.services.async_call(
        DOMAIN,
        "adjust_spend",
        {"card": "shinhan_0330", "amount": 900_000, "month": "2026-11"},
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        "parse_message",
        {
            "card": "shinhan_0330",
            "message": SAMPLE_SHINHAN,
            "posted_at": "2026-12-05T09:00:00+09:00",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    daily_number = _state(hass, entry, "number", "usage_daily_plan")
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": daily_number.entity_id, "value": 1_615},
        blocking=True,
    )
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "card_benefit/overview"})
    response = await client.receive_json()

    daily = response["result"]["cards"][0]["services"]["daily_plan"]
    assert daily["detected_discount"] == 435
    assert daily["manual_discount"] == 1_180
    assert daily["used"] == 1_615
    assert daily["remaining"] == 13_385
    assert daily["areas"]["overseas"]["spendable"] == 13_385 / 0.05

    remaining = _state(hass, entry, "sensor", "daily_plan_remaining")
    assert float(remaining.state) == 13_385
    assert remaining.attributes["spendable"] == 133_850


async def test_relearned_category_replaces_the_old_mapping(
    hass: HomeAssistant, hass_ws_client
):
    """Moving a merchant to another category drops the earlier mapping."""
    entry = await _create_entry(hass)
    await _add_card(hass, entry, slug="shinhan_0330")
    await hass.services.async_call(
        DOMAIN,
        "parse_message",
        {
            "card": "shinhan_0330",
            "message": SAMPLE_SHINHAN,
            "posted_at": "2026-12-05T09:00:00+09:00",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": "card_benefit/transactions", "card": "shinhan_0330"}
    )
    listing = await client.receive_json()
    transaction = listing["result"]["transactions"][0]

    for index, category in ((2, "cafe"), (3, "restaurant")):
        await client.send_json(
            {
                "id": index,
                "type": "card_benefit/update_transaction",
                "card": "shinhan_0330",
                "transaction_id": transaction["id"],
                "categories": [category],
            }
        )
        updated = await client.receive_json()
        assert updated["success"] is True

    await client.send_json(
        {"id": 4, "type": "card_benefit/rules", "card": "shinhan_0330"}
    )
    rules = await client.receive_json()
    overrides = rules["result"]["rules"]["category_overrides"]
    assert overrides == {"restaurant": ["서울아동병원"]}

    response = await hass.services.async_call(
        DOMAIN,
        "parse_message",
        {
            "card": "shinhan_0330",
            "message": (
                "신한카드(0330)승인 김*욱 5,000원(일시불) "
                "12/06 10:00 서울아동병원 누적598,854원"
            ),
            "posted_at": "2026-12-06T09:00:00+09:00",
            "save": False,
        },
        blocking=True,
        return_response=True,
    )
    assert "restaurant" in response["categories"]
    assert "cafe" not in response["categories"]


async def test_adjust_spend_does_not_duplicate_the_same_correction(
    hass: HomeAssistant
):
    """Repeating the same spent correction keeps a single ledger row."""
    entry = await _create_entry(hass)
    await _add_card(hass, entry, slug="shinhan_0330")

    for _ in range(2):
        await hass.services.async_call(
            DOMAIN,
            "adjust_spend",
            {"card": "shinhan_0330", "amount": 900_000, "month": "2026-11"},
            blocking=True,
        )
    await hass.async_block_till_done()

    previous = _state(hass, entry, "sensor", "previous_month_spend")
    assert float(previous.state) == 900_000


async def test_invalid_slug_and_duplicate(hass: HomeAssistant):
    """Slug validation and duplicates are reported as form errors."""
    entry = await _create_entry(hass)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "card"), context={"source": "user"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], _card_payload(slug="Bad Slug!")
    )
    assert result["type"] == "form"
    assert result["errors"] == {"slug": "invalid_slug"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], _card_payload(slug="ok_slug")
    )
    assert result["type"] == "form"
    assert result["step_id"] == "advanced"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"advanced": "{}"}
    )
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "card"), context={"source": "user"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], _card_payload(slug="ok_slug")
    )
    assert result["type"] == "form"
    assert result["errors"] == {"slug": "duplicate_slug"}


async def test_invalid_json_and_template_sample(hass: HomeAssistant):
    """Bad JSON and a sample that does not parse are rejected."""
    entry = await _create_entry(hass)

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, "card"), context={"source": "user"}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], _card_payload(sample="not a card message")
    )
    assert result["type"] == "form"
    assert "sample" in result["errors"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], _card_payload()
    )
    assert result["type"] == "form"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"advanced": "{not json"}
    )
    assert result["type"] == "form"
    assert result["errors"] == {"advanced": "invalid_json"}

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"advanced": json.dumps(presets.advanced_defaults())},
    )
    assert result["type"] == "create_entry"


async def test_websocket_transactions_benefit_per_period(
    hass: HomeAssistant, hass_ws_client
):
    """A transaction of an earlier period shows that period's benefit."""
    entry = await _create_entry(hass)
    await _add_card(hass, entry, slug="shinhan_0330")
    await hass.services.async_call(
        DOMAIN,
        "adjust_spend",
        {"card": "shinhan_0330", "amount": 900_000, "month": "2026-10"},
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        "parse_message",
        {
            "card": "shinhan_0330",
            "message": (
                "신한카드(0330)승인 김*욱 8,700원(일시불) "
                "11/15 09:00 서울아동병원 누적593,854원"
            ),
            "posted_at": "2026-12-05T09:00:00+09:00",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": "card_benefit/transactions", "card": "shinhan_0330"}
    )
    listing = await client.receive_json()
    assert listing["success"] is True
    transaction = listing["result"]["transactions"][0]
    assert transaction["amount"] == 8_700
    assert transaction["benefit"] == 435
    assert transaction["benefit_base"] == 8_700


async def test_websocket_category_mapping_is_learned(
    hass: HomeAssistant, hass_ws_client
):
    """Editing a transaction updates the merchant category mapping."""
    entry = await _create_entry(hass)
    await _add_card(hass, entry, slug="shinhan_0330")
    await hass.services.async_call(
        DOMAIN,
        "adjust_spend",
        {"card": "shinhan_0330", "amount": 900_000, "month": "2026-11"},
        blocking=True,
    )
    await hass.services.async_call(
        DOMAIN,
        "parse_message",
        {
            "card": "shinhan_0330",
            "message": SAMPLE_SHINHAN,
            "posted_at": "2026-12-05T09:00:00+09:00",
        },
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()

    client = await hass_ws_client(hass)
    await client.send_json(
        {"id": 1, "type": "card_benefit/transactions", "card": "shinhan_0330"}
    )
    listing = await client.receive_json()
    transaction = next(
        item
        for item in listing["result"]["transactions"]
        if item["amount"] == 8_700
    )
    assert transaction["merchant"] == "서울아동병원"

    await client.send_json(
        {
            "id": 2,
            "type": "card_benefit/update_transaction",
            "card": "shinhan_0330",
            "transaction_id": transaction["id"],
            "categories": ["restaurant"],
        }
    )
    updated = await client.receive_json()
    assert updated["success"] is True

    await client.send_json(
        {"id": 3, "type": "card_benefit/rules", "card": "shinhan_0330"}
    )
    rules = await client.receive_json()
    overrides = rules["result"]["rules"]["category_overrides"]
    assert "서울아동병원" in overrides["restaurant"]

    await client.send_json(
        {"id": 4, "type": "card_benefit/transactions", "card": "shinhan_0330"}
    )
    listing = await client.receive_json()
    transaction = next(
        item
        for item in listing["result"]["transactions"]
        if item["amount"] == 8_700
    )
    assert transaction["categories"] == ["restaurant"]

    response = await hass.services.async_call(
        DOMAIN,
        "parse_message",
        {
            "card": "shinhan_0330",
            "message": (
                "신한카드(0330)승인 김*욱 5,000원(일시불) "
                "12/06 10:00 서울아동병원 누적598,854원"
            ),
            "posted_at": "2026-12-06T09:00:00+09:00",
            "save": False,
        },
        blocking=True,
        return_response=True,
    )
    assert "restaurant" in response["categories"]


async def test_options_flow(hass: HomeAssistant):
    """Options change retention and sensor detail."""
    entry = await _create_entry(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "keep_days": 30,
            "max_transactions": 100,
            "detailed_sensors": False,
            "package_allowlist": "com.samsung.android.messaging",
        },
    )
    assert result["type"] == "create_entry"
    assert entry.options["keep_days"] == 30
    assert entry.options["detailed_sensors"] is False
    assert entry.options["package_allowlist"] == [
        "com.samsung.android.messaging"
    ]
