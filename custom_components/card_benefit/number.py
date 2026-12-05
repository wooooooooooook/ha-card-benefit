"""Number platform for the Card Benefit integration."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .models import CardProfile
from .sensor import _device_info

PARALLEL_UPDATES = 0


class MissingPreviousSpendNumber(NumberEntity):
    """The additional previous-month spend entered by hand.

    The value is added to the previous-month spend the integration detected,
    so a missed transaction can still unlock the correct benefit tier.
    """

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_native_min_value = 0
    _attr_native_max_value = 10_000_000
    _attr_native_step = 1_000
    _attr_native_unit_of_measurement = "원"
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:cash-plus"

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
        self._attr_name = "전월 누락 실적"
        self._attr_unique_id = (
            f"{entry_id}_{slug}_previous_month_missing_spend"
        )
        self._attr_device_info = _device_info(entry_id, profile)

    async def async_added_to_hass(self) -> None:
        """Subscribe to recompute notifications."""
        self.async_on_remove(
            self._runtime.async_add_listener(self._async_updated)
        )

    @callback
    def _async_updated(self) -> None:
        """Write the recomputed state."""
        self.async_write_ha_state()

    @property
    def native_value(self) -> float:
        """Return the previous-month spend entered by hand."""
        return self._runtime.missing_previous_spend(self._slug)

    async def async_set_native_value(self, value: float) -> None:
        """Store the previous-month spend entered by hand."""
        await self._runtime.async_set_missing_previous_spend(self._slug, value)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the missing-spend number of every configured card."""
    runtime = entry.runtime_data
    async_add_entities(
        MissingPreviousSpendNumber(runtime, entry.entry_id, slug, profile)
        for slug, profile in runtime.profiles.items()
    )
