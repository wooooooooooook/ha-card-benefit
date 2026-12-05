"""Number platform for the Card Benefit integration."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .models import CardProfile
from .sensor import _device_info, _service_label

PARALLEL_UPDATES = 0

USAGE_SERVICES = ("time_plan", "daily_plan", "monthly_plan")


class ServiceBenefitNumber(NumberEntity):
    """The actual benefit-limit consumption of one service, entered by hand.

    The value is the discount consumed from the monthly benefit limit,
    including the detected transactions. Changing it stores the difference
    from the detected discount as a signed offset, so setting the value
    back to the detected amount does not count it twice.
    """

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_native_min_value = 0
    _attr_native_max_value = 1_000_000
    _attr_native_step = 1
    _attr_native_unit_of_measurement = "원"
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:counter"

    def __init__(
        self,
        runtime: object,
        entry_id: str,
        slug: str,
        profile: CardProfile,
        service_id: str,
    ) -> None:
        service = profile.service(service_id)
        name = _service_label(
            service_id, service.name if service is not None else None
        )
        self._runtime = runtime
        self._slug = slug
        self._service_id = service_id
        self._attr_name = f"{name} 혜택한도 사용액"
        self._attr_unique_id = f"{entry_id}_{slug}_usage_{service_id}"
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
        """Return the actual benefit-limit consumption of the service."""
        state = self._runtime.state(self._slug)
        if state is None:
            return 0
        service = state.services.get(self._service_id)
        return 0 if service is None else service.discount

    @property
    def extra_state_attributes(self) -> dict[str, float]:
        """Return the detected benefit and the stored correction."""
        state = self._runtime.state(self._slug)
        if state is None:
            return {}
        service = state.services.get(self._service_id)
        if service is None:
            return {}
        return {
            "detected_discount": service.detected_discount,
            "manual_discount": service.manual_discount,
            "discount": service.discount,
        }

    async def async_set_native_value(self, value: float) -> None:
        """Store the actual benefit-limit consumption of the service."""
        await self._runtime.async_set_service_benefit(
            self._slug, self._service_id, value
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the usage numbers of every primary card."""
    runtime = entry.runtime_data

    grouped: dict[str, list[NumberEntity]] = {}
    for slug, profile in runtime.profiles.items():
        if not runtime.is_primary(slug):
            # Family cards share the primary card's limits, so one number per
            # group avoids counting the same usage twice.  The primary can be
            # a card of another hub when the group spans hubs.
            continue
        subentry_id = runtime.subentry_ids.get(slug)
        if subentry_id is None:
            continue

        entities = grouped.setdefault(subentry_id, [])
        for service_id in USAGE_SERVICES:
            if profile.service(service_id) is None:
                continue
            entities.append(
                ServiceBenefitNumber(
                    runtime, entry.entry_id, slug, profile, service_id
                )
            )

    for subentry_id, entities in grouped.items():
        async_add_entities(entities, config_subentry_id=subentry_id)
