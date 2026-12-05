"""Text platform for the Card Benefit integration."""

from __future__ import annotations

from homeassistant.components.text import TextEntity, TextMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .models import CardProfile
from .sensor import _device_info

PARALLEL_UPDATES = 0


class MissingMessageText(TextEntity):
    """Paste a notification the Companion app did not deliver.

    The value is parsed for this card only when the user sets it, so a missed
    notification can be recovered without calling the service from a script.
    """

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_native_min = 0
    _attr_native_max = 255
    _attr_mode = TextMode.TEXT
    _attr_icon = "mdi:message-text-outline"

    def __init__(
        self,
        runtime: object,
        entry_id: str,
        slug: str,
        profile: CardProfile,
    ) -> None:
        self._runtime = runtime
        self._slug = slug
        self._profile = profile
        self._attr_name = "누락 알림 입력"
        self._attr_unique_id = f"{entry_id}_{slug}_missing_message"
        self._attr_native_value = ""
        self._attr_device_info = _device_info(entry_id, profile)

    async def async_set_value(self, value: str) -> None:
        """Parse a missed notification typed by the user."""
        message = value.strip()
        if not message:
            self._attr_native_value = ""
            self.async_write_ha_state()
            return

        parsed = await self._runtime.async_parse_message(
            self._slug, message, save=True
        )
        if not parsed.matched:
            raise HomeAssistantError(
                "카드 사용내역으로 인식하지 못했습니다."
            )
        if parsed.error:
            raise HomeAssistantError(f"파싱 실패: {parsed.error}")

        self._attr_native_value = message
        self.async_write_ha_state()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the missing-message text of every configured card."""
    runtime = entry.runtime_data
    grouped: dict[str, list[MissingMessageText]] = {}
    for slug, profile in runtime.profiles.items():
        subentry_id = runtime.subentry_ids.get(slug)
        if subentry_id is None:
            continue
        grouped.setdefault(subentry_id, []).append(
            MissingMessageText(runtime, entry.entry_id, slug, profile)
        )

    for subentry_id, entities in grouped.items():
        async_add_entities(entities, config_subentry_id=subentry_id)
