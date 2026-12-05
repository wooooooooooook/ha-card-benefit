"""Sensor platform for the Card Benefit integration."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, time
from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .engine import CardState, ServiceState
from .models import CardProfile

PARALLEL_UPDATES = 0

SERVICE_LABELS: dict[str, str] = {
    "time_plan": "타임플랜",
    "daily_plan": "데일리플랜",
    "monthly_plan": "먼슬리플랜",
    "movie": "영화",
}


def _service_label(service_id: str, fallback: str | None = None) -> str:
    """Return the Korean display name of a benefit service."""
    return SERVICE_LABELS.get(service_id, fallback or service_id)


def _device_info(entry_id: str, profile: CardProfile) -> DeviceInfo:
    """Return the device that owns the entities of a card."""
    label = " ".join(
        part
        for part in (
            profile.brand,
            profile.product,
            f"({profile.card_ref})" if profile.card_ref else None,
        )
        if part
    )
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry_id}_{profile.slug}")},
        name=label or profile.name,
        manufacturer=profile.brand or "Card",
        model=profile.product or "Discount Plan+",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url="https://www.shinhancard.com",
    )


class CardBenefitEntity(SensorEntity):
    """Base entity that follows the recomputed card state."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        runtime: Any,
        entry_id: str,
        slug: str,
        profile: CardProfile,
        key: str,
        name: str,
        *,
        unit: str | None = None,
        icon: str | None = None,
        state_class: SensorStateClass | None = None,
    ) -> None:
        self._runtime = runtime
        self._slug = slug
        self._profile = profile
        self._attr_name = name
        self._attr_unique_id = f"{entry_id}_{slug}_{key}"
        self._attr_native_unit_of_measurement = unit
        self._attr_icon = icon
        self._attr_state_class = state_class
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
    def _state(self) -> CardState | None:
        """Return the evaluated state of the card."""
        return self._runtime.state(self._slug)

    @property
    def available(self) -> bool:
        """Return True when the card was evaluated."""
        return self._state is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the shared card attributes."""
        return {
            "card": self._slug,
            "card_name": self._profile.name,
            "brand": self._profile.brand,
        }

    def _period_attributes(self, state: CardState) -> dict[str, Any]:
        """Return the benefit period attributes."""
        return {
            "period": state.month_key,
            "period_start": state.period_start.isoformat(),
            "period_end": state.period_end.isoformat(),
            "benefit_rate": state.benefit_rate,
        }


class MonthBenefitSensor(CardBenefitEntity):
    """The discount earned in the current benefit period."""

    def __init__(self, runtime, entry_id, slug, profile) -> None:
        super().__init__(
            runtime,
            entry_id,
            slug,
            profile,
            "month_benefit",
            "이번 달 받은 혜택",
            unit="원",
            icon="mdi:credit-card-check",
            state_class=SensorStateClass.TOTAL,
        )

    @property
    def native_value(self) -> float | None:
        """Return the earned discount."""
        state = self._state
        return None if state is None else state.month_benefit

    @property
    def last_reset(self) -> datetime | None:
        """Return the start of the current benefit period."""
        state = self._state
        if state is None:
            return None
        return datetime.combine(
            state.period_start, time.min, tzinfo=self._profile.timezone
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the period and limit attributes."""
        state = self._state
        attributes = dict(super().extra_state_attributes)
        if state is None:
            return attributes
        attributes.update(self._period_attributes(state))
        attributes["limit"] = state.month_benefit_limit
        attributes["remaining"] = state.month_benefit_remaining
        attributes["transactions"] = len(state.discounts)
        return attributes


class MonthLimitSensor(CardBenefitEntity):
    """The monthly benefit limit unlocked by the previous month spend."""

    def __init__(self, runtime, entry_id, slug, profile) -> None:
        super().__init__(
            runtime,
            entry_id,
            slug,
            profile,
            "month_benefit_limit",
            "이번 달 혜택 한도",
            unit="원",
            icon="mdi:credit-card-settings",
        )

    @property
    def native_value(self) -> float | None:
        """Return the monthly benefit limit."""
        state = self._state
        return None if state is None else state.month_benefit_limit


class MonthRemainingSensor(CardBenefitEntity):
    """How much benefit is left in the current month."""

    def __init__(self, runtime, entry_id, slug, profile) -> None:
        super().__init__(
            runtime,
            entry_id,
            slug,
            profile,
            "month_benefit_remaining",
            "이번 달 남은 혜택",
            unit="원",
            icon="mdi:credit-card-clock",
        )

    @property
    def native_value(self) -> float | None:
        """Return the remaining benefit."""
        state = self._state
        return None if state is None else state.month_benefit_remaining


class BenefitRateSensor(CardBenefitEntity):
    """The percentage of the monthly benefit limit already used."""

    def __init__(self, runtime, entry_id, slug, profile) -> None:
        super().__init__(
            runtime,
            entry_id,
            slug,
            profile,
            "benefit_rate",
            "이번 달 혜택 소진율",
            unit="%",
            icon="mdi:percent",
        )

    @property
    def native_value(self) -> float | None:
        """Return the used percentage."""
        state = self._state
        return None if state is None else state.benefit_rate


class PreviousMonthSensor(CardBenefitEntity):
    """The qualifying spend of the previous month that picks the tier."""

    def __init__(self, runtime, entry_id, slug, profile) -> None:
        super().__init__(
            runtime,
            entry_id,
            slug,
            profile,
            "previous_month_spend",
            "전월 실적",
            unit="원",
            icon="mdi:calendar-month",
        )

    @property
    def native_value(self) -> float | None:
        """Return the previous month qualifying spend."""
        state = self._state
        return None if state is None else state.previous_month_spend

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the resolved tier attributes."""
        state = self._state
        attributes = dict(super().extra_state_attributes)
        if state is None:
            return attributes
        attributes.update(
            {
                "tier_min_spend": state.tier_min_spend,
                "tier_index": state.tier_index,
                "qualified": state.qualified,
                "assumed": state.previous_month_assumed,
                "reward": state.reward,
                "transit_type": self._profile.transit_type,
                "registered_month": self._profile.registered_month,
            }
        )
        return attributes


class LastTransactionSensor(CardBenefitEntity):
    """The last parsed transaction of the card."""

    def __init__(self, runtime, entry_id, slug, profile) -> None:
        super().__init__(
            runtime,
            entry_id,
            slug,
            profile,
            "last_transaction",
            "마지막 거래",
            icon="mdi:receipt-text",
        )

    @property
    def native_value(self) -> str | None:
        """Return the last merchant."""
        state = self._state
        if state is None:
            return None
        if state.last_transaction is None:
            return "대기"
        return state.last_transaction.get("merchant") or "대기"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the last transaction details."""
        state = self._state
        attributes = dict(super().extra_state_attributes)
        if state is not None and state.last_transaction is not None:
            attributes.update(state.last_transaction)
        return attributes


class UnparsedSensor(CardBenefitEntity):
    """The number of messages of this card that could not be parsed."""

    def __init__(self, runtime, entry_id, slug, profile) -> None:
        super().__init__(
            runtime,
            entry_id,
            slug,
            profile,
            "unparsed_count",
            "파싱 실패 알림",
            icon="mdi:alert-circle-outline",
        )

    @property
    def native_value(self) -> int | None:
        """Return the unparsed message count."""
        if self._state is None:
            return None
        return self._runtime.unparsed.get(self._slug, 0)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the last parse error for tuning the template."""
        attributes = dict(super().extra_state_attributes)
        error = self._runtime.last_errors.get(self._slug)
        if error:
            attributes["last_error"] = error
        return attributes


class ServiceRemainingSensor(CardBenefitEntity):
    """The remaining monthly benefit limit of one benefit service."""

    def __init__(self, runtime, entry_id, slug, profile, service_id: str) -> None:
        service = profile.service(service_id)
        name = _service_label(
            service_id, service.name if service is not None else None
        )
        rate = (
            max((area.rate for area in service.areas), default=0.0)
            if service is not None
            else 0.0
        )
        if rate > 0:
            name = f"{name} 남은 혜택한도 (최대 {rate * 100:g}% 적립)"
        else:
            name = f"{name} 남은 혜택한도"
        super().__init__(
            runtime,
            entry_id,
            slug,
            profile,
            f"{service_id}_remaining",
            name,
            unit="원",
            icon="mdi:credit-card-clock-outline",
        )
        self._service_id = service_id

    @property
    def _service_state(self) -> ServiceState | None:
        """Return the evaluated service."""
        state = self._state
        return None if state is None else state.services.get(self._service_id)

    @property
    def native_value(self) -> float | None:
        """Return the remaining limit."""
        service = self._service_state
        return None if service is None else service.remaining

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the service usage and the per-area detail."""
        service = self._service_state
        state = self._state
        attributes = dict(super().extra_state_attributes)
        if service is None or state is None:
            return attributes
        attributes.update(self._period_attributes(state))
        attributes.update(
            {
                "service": service.id,
                "service_name": service.name,
                "limit": service.limit,
                "used": service.used,
                "used_spend": service.used_spend,
                "manual_used": service.manual_used,
                "detected_used": service.detected_discount,
                "spendable": service.spendable,
                "next_reset": state.period_end.isoformat(),
                "areas": {
                    key: area.as_dict() for key, area in service.areas.items()
                },
            }
        )
        return attributes


class ServiceBenefitSensor(CardBenefitEntity):
    """The discount earned through one benefit service."""

    def __init__(self, runtime, entry_id, slug, profile, service_id: str) -> None:
        service = profile.service(service_id)
        label = _service_label(
            service_id, service.name if service is not None else None
        )
        super().__init__(
            runtime,
            entry_id,
            slug,
            profile,
            f"{service_id}_benefit",
            f"{label} 받은 혜택",
            unit="원",
            icon="mdi:credit-card-check-outline",
            state_class=SensorStateClass.TOTAL,
        )
        self._service_id = service_id

    @property
    def _service_state(self) -> ServiceState | None:
        """Return the evaluated service."""
        state = self._state
        return None if state is None else state.services.get(self._service_id)

    @property
    def native_value(self) -> float | None:
        """Return the discount earned in the service."""
        service = self._service_state
        return None if service is None else service.discount

    @property
    def last_reset(self) -> datetime | None:
        """Return the start of the current benefit period."""
        state = self._state
        if state is None:
            return None
        return datetime.combine(
            state.period_start, time.min, tzinfo=self._profile.timezone
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the service usage and per-area detail."""
        service = self._service_state
        state = self._state
        attributes = dict(super().extra_state_attributes)
        if service is None or state is None:
            return attributes
        attributes.update(self._period_attributes(state))
        attributes.update(
            {
                "service": service.id,
                "service_name": service.name,
                "limit": service.limit,
                "used": service.used,
                "used_spend": service.used_spend,
                "manual_used": service.manual_used,
                "detected_used": service.detected_discount,
                "manual_discount": service.manual_discount,
                "detected_discount": service.detected_discount,
                "remaining": service.remaining,
                "areas": {
                    key: area.as_dict() for key, area in service.areas.items()
                },
            }
        )
        return attributes


class AreaSpendableSensor(CardBenefitEntity):
    """How much can still be spent in one benefit area (detailed sensors)."""

    def __init__(
        self, runtime, entry_id, slug, profile, service_id: str, area_id: str
    ) -> None:
        service = profile.service(service_id)
        area = service.area(area_id) if service is not None else None
        label = _service_label(
            service_id, service.name if service is not None else None
        )
        if area is None:
            name = f"{label} {area_id} 남은 금액"
        elif area.fixed_amount is not None:
            name = f"{label} {area.fixed_amount:,.0f}원 할인 남은 금액"
        elif area.rate > 0:
            name = f"{label} {area.name} {area.rate * 100:g}% 적립 남은 금액"
        else:
            name = f"{label} {area.name} 남은 금액"
        super().__init__(
            runtime,
            entry_id,
            slug,
            profile,
            f"{service_id}_{area_id}_spendable",
            name,
            unit="원",
            icon="mdi:cash-multiple",
        )
        self._service_id = service_id
        self._area_id = area_id

    @property
    def _area_state(self):
        """Return the evaluated area."""
        state = self._state
        if state is None:
            return None
        service = state.services.get(self._service_id)
        return None if service is None else service.areas.get(self._area_id)

    @property
    def native_value(self) -> float | None:
        """Return the spendable amount."""
        area = self._area_state
        return None if area is None else area.spendable

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the area limits and count rules."""
        area = self._area_state
        state = self._state
        attributes = dict(super().extra_state_attributes)
        if area is None or state is None:
            return attributes
        attributes.update(self._period_attributes(state))
        attributes.update(area.as_dict())
        attributes["next_reset"] = state.period_end.isoformat()
        return attributes


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensors of every configured card."""
    runtime = entry.runtime_data

    # Each card is a config subentry, so its entities and device must be
    # registered under that subentry. Otherwise the device is attached only to
    # the hub entry and the card cannot be edited from its subentry.
    grouped: dict[str, list[SensorEntity]] = {}
    for slug, profile in runtime.profiles.items():
        subentry_id = runtime.subentry_ids.get(slug)
        if subentry_id is None:
            continue

        entities = grouped.setdefault(subentry_id, [])
        entities.extend(
            [
                MonthBenefitSensor(runtime, entry.entry_id, slug, profile),
                MonthLimitSensor(runtime, entry.entry_id, slug, profile),
                MonthRemainingSensor(runtime, entry.entry_id, slug, profile),
                BenefitRateSensor(runtime, entry.entry_id, slug, profile),
                PreviousMonthSensor(runtime, entry.entry_id, slug, profile),
                LastTransactionSensor(runtime, entry.entry_id, slug, profile),
                UnparsedSensor(runtime, entry.entry_id, slug, profile),
            ]
        )
        for service in profile.services:
            entities.extend(
                [
                    ServiceRemainingSensor(
                        runtime, entry.entry_id, slug, profile, service.id
                    ),
                    ServiceBenefitSensor(
                        runtime, entry.entry_id, slug, profile, service.id
                    ),
                ]
            )
        if runtime.detailed_sensors:
            for service in profile.services:
                for area in service.areas:
                    entities.append(
                        AreaSpendableSensor(
                            runtime,
                            entry.entry_id,
                            slug,
                            profile,
                            service.id,
                            area.id,
                        )
                    )

    for subentry_id, entities in grouped.items():
        async_add_entities(entities, config_subentry_id=subentry_id)
