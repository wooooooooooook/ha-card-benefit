"""The Card Benefit integration.

The integration listens to the Home Assistant Companion "last notification"
sensor, parses Korean card usage messages, keeps a ledger, and recomputes every
benefit rule so sensors show how much can still be spent per benefit area.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import (
    Event,
    HomeAssistant,
    ServiceCall,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from . import (
    builder,
    categories,
    engine,
    exchange,
    parser,
    periods,
    presets,
    ui_data,
)
from .const import (
    CONF_DETAILED_SENSORS,
    CONF_DETECT_KEYWORDS,
    CONF_EXCLUDE_KEYWORDS,
    CONF_FX_MARKUP_PCT,
    CONF_KEEP_DAYS,
    CONF_MAX_TRANSACTIONS,
    CONF_PACKAGE_ALLOWLIST,
    CONF_SOURCE_ENTITY,
    CONF_TEMPLATE,
    CONF_TEMPLATE_ID,
    DEFAULT_KEEP_DAYS,
    DEFAULT_MAX_TRANSACTIONS,
    DOMAIN,
    EVENT_LIMIT_REACHED,
    EVENT_TRANSACTION,
    PLATFORMS,
    SUBENTRY_TYPE_CARD,
    TAG_NO_BENEFIT,
    UNPARSED_LOG_LIMIT,
    VERSION,
)
from .models import CardProfile, Transaction
from .profile import build_profile, matches_card
from .registry import CardBenefitRegistry, CardLookup
from .storage import CardBenefitStore, fingerprint

_LOGGER = logging.getLogger(__name__)

CARD_SCHEMA = vol.Schema({vol.Required("card"): cv.string})

CHANNELS = ["offline", "app", "smart_order", "inapp", "auto_pay"]
# "offline" is a channel the owner can pick as explicitly as the others, so it
# is stored as a tag and beats the channel inferred from the merchant.
CHANNEL_TAGS = frozenset(CHANNELS)
FLAG_TAGS = frozenset({"interest_free", "point_use", "promo", TAG_NO_BENEFIT})

PARSE_MESSAGE_SCHEMA = CARD_SCHEMA.extend(
    {
        vol.Required("message"): cv.string,
        vol.Optional("posted_at"): cv.datetime,
        vol.Optional("save", default=True): cv.boolean,
    }
)

TAG_TRANSACTION_SCHEMA = CARD_SCHEMA.extend(
    {
        vol.Required("transaction_id"): cv.string,
        vol.Required("tags"): vol.All(cv.ensure_list, [cv.string]),
    }
)

REMOVE_TRANSACTION_SCHEMA = CARD_SCHEMA.extend(
    {vol.Required("transaction_id"): cv.string}
)

UPDATE_TRANSACTION_SCHEMA = CARD_SCHEMA.extend(
    {
        vol.Required("transaction_id"): cv.string,
        vol.Optional("amount"): vol.Coerce(float),
        vol.Optional("krw_amount"): vol.Coerce(float),
        vol.Optional("at"): cv.datetime,
        vol.Optional("channel"): vol.In(CHANNELS),
        vol.Optional("tags"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("categories"): vol.All(cv.ensure_list, [cv.string]),
        # 해외 결제 혜택 확정: 실제 혜택 금액을 저장하고, 원하면 그 금액으로
        # 청구 원화 금액을 역계산하거나 반대로 사용금액에서 혜택을 확정한다.
        vol.Optional("confirmed_benefit"): vol.Any(None, vol.Coerce(float)),
        vol.Optional("recalculate_krw"): cv.boolean,
        vol.Optional("confirm_benefit_from_krw"): cv.boolean,
        vol.Optional("reset_benefit_confirmation"): cv.boolean,
    }
)

# ``None`` is a meaningful value for confirmed_benefit (해제), so a value that
# was not sent at all is marked by this sentinel instead of by None.
_UNSET: Any = object()

ADJUST_SPEND_SCHEMA = CARD_SCHEMA.extend(
    {
        vol.Required("amount"): vol.Coerce(float),
        vol.Optional("month"): cv.string,
        vol.Optional("reason"): cv.string,
    }
)

QUOTE_SCHEMA = CARD_SCHEMA.extend(
    {
        vol.Required("amount"): vol.Coerce(float),
        vol.Required("merchant"): cv.string,
        vol.Optional("at"): cv.datetime,
        # Without a channel the quote infers one, exactly as a stored
        # transaction does.
        vol.Optional("channel"): vol.In(CHANNELS),
        # A purchase abroad keeps its own currency; without one it is a won
        # purchase at home.
        vol.Optional("currency"): cv.string,
        vol.Optional("foreign"): cv.boolean,
        vol.Optional("krw_amount"): vol.Coerce(float),
        vol.Optional("markup_pct"): vol.Coerce(float),
        vol.Optional("no_benefit"): cv.boolean,
    }
)

# The panel's own quote call. It carries the same choices as the service, so a
# field the service accepts is never missing from the panel.
QUOTE_FIELDS = {
    vol.Required("card"): cv.string,
    vol.Required("merchant"): cv.string,
    vol.Required("amount"): vol.Coerce(float),
    vol.Optional("channel"): vol.In(CHANNELS),
    vol.Optional("currency"): cv.string,
    vol.Optional("foreign"): cv.boolean,
    vol.Optional("krw_amount"): vol.Coerce(float),
    vol.Optional("markup_pct"): vol.Coerce(float),
    vol.Optional("no_benefit"): cv.boolean,
    vol.Optional("at"): cv.string,
}

TEST_TEMPLATE_SCHEMA = vol.Schema(
    {
        vol.Optional("card"): cv.string,
        vol.Required("message"): cv.string,
        vol.Optional("template"): cv.string,
    }
)

ADD_TRANSACTION_SCHEMA = CARD_SCHEMA.extend(
    {
        vol.Required("merchant"): cv.string,
        vol.Required("amount"): vol.Coerce(float),
        vol.Optional("at"): cv.datetime,
        vol.Optional("channel"): vol.In(CHANNELS),
        vol.Optional("tags"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("categories"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("kind"): cv.string,
        vol.Optional("installment_months"): vol.Coerce(int),
        vol.Optional("currency"): cv.string,
        vol.Optional("krw_amount"): vol.Coerce(float),
        vol.Optional("memo"): cv.string,
    }
)


def _benefit_value(value: Any) -> float | None:
    """Return a confirmed benefit as whole won, or None to clear it."""
    if value is None:
        return None
    amount = float(value)
    if amount < 0:
        raise HomeAssistantError("Benefit must not be negative")
    return float(int(round(amount)))


def _parse_post_time(value: Any) -> datetime | None:
    """Return the notification time as a datetime.

    The Companion app reports ``post_time`` as an epoch in milliseconds, while
    a service call or a restored sensor may carry an ISO string. Handing a
    number to a string parser raises and the notification is lost, so both
    shapes are accepted here.
    """
    if isinstance(value, datetime):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds > 10_000_000_000:  # milliseconds, not seconds
            seconds /= 1000
        try:
            return datetime.fromtimestamp(seconds, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        return dt_util.parse_datetime(value)
    return None


def _transaction_id(
    slug: str, parsed: parser.ParsedMessage, occurred_at: datetime
) -> str:
    """Return a deterministic id so repeated notifications do not duplicate."""
    payload = "|".join(
        [
            slug,
            occurred_at.isoformat(),
            str(parsed.amount),
            parsed.merchant or "",
            parsed.raw,
        ]
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _parse_month(value: str | None) -> date | None:
    """Parse a ``YYYY-MM`` month into its first day."""
    if not value:
        return None
    match = value.strip()[:7]
    try:
        year, month = match.split("-", 1)
        return date(int(year), int(month), 1)
    except (TypeError, ValueError):
        return None


CARD_MESSAGE_HINTS = ("승인", "취소", "결제", "이용내역", "이용금액", "청구")


def _looks_like_card_message(message: str) -> bool:
    """Return True for a message that reads like a card approval.

    The notification sensor sees every SMS of the allow-listed app, so the
    panel's log would otherwise fill with ads and delivery notices and push a
    real missed approval out of the buffer. Only a message that names a card
    action and carries an amount is worth keeping.
    """
    text = message or ""
    if not any(hint in text for hint in CARD_MESSAGE_HINTS):
        return False
    return any(char.isdigit() for char in text)


def _keywords(value: Any) -> list[str]:
    """Normalize a comma separated string or a list of keywords."""
    if not value:
        return []
    if isinstance(value, str):
        items = value.replace(";", ",").split(",")
    else:
        try:
            items = list(value)
        except TypeError:
            return []
    return [str(item).strip() for item in items if str(item).strip()]


class CardBenefitRuntime(CardLookup):
    """Runtime state shared by the entities and the services.

    A runtime belongs to one config entry (one notification hub), but a limit
    group can span hubs.  When the entry is set up it joins the registry, and
    the group lookups below read the other hubs' cards through it.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        registry: CardBenefitRegistry | None = None,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self._registry = registry
        self.store = CardBenefitStore(hass, entry.entry_id)
        self.profiles: dict[str, CardProfile] = {}
        self.subentry_ids: dict[str, str] = {}
        self.states: dict[str, engine.CardState] = {}
        self.unparsed: dict[str, int] = {}
        # Notifications that matched no card at all; the panel shows them next
        # to the parse errors so a missed approval can be added by hand.
        self.no_match = 0
        self.last_errors: dict[str, str] = {}
        # The category mappings a card was configured with, kept apart from the
        # mappings learned at runtime so learning can be rebuilt from scratch.
        self._base_category_overrides: dict[str, dict[str, list[str]]] = {}
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[Callable[[], None]] = []
        self._limit_flags: dict[str, bool] = {}

    async def async_setup(self) -> None:
        """Load the ledger and start listening for notifications."""
        await self.store.async_load()
        self.profiles = {}
        self.subentry_ids = {}
        self._base_category_overrides = {}
        for subentry in self.entry.subentries.values():
            if subentry.subentry_type != SUBENTRY_TYPE_CARD:
                continue
            slug = str(subentry.data["slug"])
            profile = build_profile(subentry)
            self._base_category_overrides[slug] = {
                category: list(keywords)
                for category, keywords in profile.category_overrides.items()
            }
            self.profiles[slug] = profile
            self.subentry_ids[slug] = subentry.subentry_id

        # Learned mappings are merged after every profile exists, so a card
        # group shares what any of its cards learned, including the cards of
        # the other hubs that already joined the registry.
        if self._registry is not None:
            self._registry.async_refresh_categories()
        else:
            for profile in self.profiles.values():
                self.merge_learned_categories(profile)

        self.async_recompute(notify=False)

        source = self._option(CONF_SOURCE_ENTITY)
        if isinstance(source, str) and source:
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, [source], self._async_source_changed
                )
            )
        else:
            _LOGGER.warning(
                "No notification sensor configured for %s; only services are active",
                self.entry.title,
            )

        self._unsubs.append(
            async_track_time_change(
                self.hass, self._async_midnight, hour=0, minute=0, second=30
            )
        )

        # Exchange rates are optional: they are fetched in the background so a
        # slow or offline provider never delays setting up the entry.
        create_task = getattr(self.hass, "async_create_task", None)
        if callable(create_task):
            create_task(self._async_refresh_exchange_rates())
        self._unsubs.append(
            async_track_time_interval(
                self.hass,
                self._async_refresh_exchange_rates,
                exchange.REFRESH_INTERVAL,
                name=f"{DOMAIN}_exchange_rates",
            )
        )

    @callback
    def async_shutdown(self) -> None:
        """Stop listening for changes."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    def _option(self, key: str) -> Any:
        """Return a config option, falling back to the entry data."""
        if key in self.entry.options:
            return self.entry.options[key]
        return self.entry.data.get(key)

    @property
    def keep_days(self) -> int:
        """Return how many days of transactions are kept."""
        value = self._option(CONF_KEEP_DAYS)
        return int(value) if isinstance(value, (int, float)) else DEFAULT_KEEP_DAYS

    @property
    def max_transactions(self) -> int:
        """Return the maximum number of transactions kept per card."""
        value = self._option(CONF_MAX_TRANSACTIONS)
        return (
            int(value)
            if isinstance(value, (int, float))
            else DEFAULT_MAX_TRANSACTIONS
        )

    @property
    def allowlist(self) -> set[str] | None:
        """Return the allowed notification packages, if configured."""
        value = self._option(CONF_PACKAGE_ALLOWLIST)
        if not value:
            return None
        if isinstance(value, str):
            return {item.strip() for item in value.split(",") if item.strip()}
        return {str(item) for item in value}

    @property
    def detailed_sensors(self) -> bool:
        """Return whether per-area sensors should be created."""
        return bool(self._option(CONF_DETAILED_SENSORS))

    def group_members(self, profile: CardProfile) -> list[str]:
        """Return the cards sharing limits with the given card.

        Cards of another hub that were configured with the same group belong
        to the group too, so the registry answers when this entry joined it.
        """
        if self._registry is not None:
            return self._registry.group_members(profile.slug)
        return ui_data.group_members(self.profiles, profile.slug)

    def primary_slug(self, slug: str) -> str:
        """Return the card whose rules are used for a shared limit group."""
        if self._registry is not None:
            return self._registry.primary_slug(slug)
        return ui_data.primary_slug(self.profiles, slug)

    def is_primary(self, slug: str) -> bool:
        """Return True when the card stands for its group, across hubs."""
        if self._registry is not None:
            return self._registry.is_primary(slug)
        return self.primary_slug(slug) == slug

    def learned_category_overrides(self, slug: str) -> dict[str, list[str]]:
        """Return the merchant mappings learned by the card's whole group."""
        if self._registry is not None:
            return self._registry.category_overrides(slug)
        return self.store.category_overrides(slug)

    def state(self, slug: str) -> engine.CardState | None:
        """Return the evaluated state of a card."""
        if self._registry is not None:
            return self._registry.state(slug)
        return self.states.get(self.primary_slug(slug))

    def ledger(self, slug: str) -> list[Transaction]:
        """Return the transactions of a card, wherever its hub is."""
        return self.store_for(slug).transactions(slug)

    def subentry(self, slug: str) -> ConfigSubentry | None:
        """Return the config subentry that owns a card."""
        subentry_id = self.subentry_ids.get(slug)
        if subentry_id is None:
            runtime = self.runtime_for(slug)
            if runtime is not self:
                return runtime.subentry(slug)
            return None
        return self.entry.subentries.get(subentry_id)

    async def async_set_rules(
        self,
        slug: str,
        rules: dict[str, Any],
        settings: dict[str, Any] | None = None,
    ) -> bool:
        """Replace the advanced rules of a card and reload the entry."""
        runtime = self.runtime_for(slug)
        if runtime is not self:
            return await runtime.async_set_rules(slug, rules, settings)

        subentry = self.subentry(slug)
        if subentry is None:
            return False

        data = dict(subentry.data)
        data.update(presets.merge_advanced(rules))

        if settings is not None:
            template_id = str(
                settings.get(
                    CONF_TEMPLATE_ID,
                    data.get(CONF_TEMPLATE_ID, presets.TEMPLATE_SHINHAN),
                )
                or presets.TEMPLATE_SHINHAN
            ).strip()
            if template_id not in presets.TEMPLATES:
                raise HomeAssistantError(f"Unknown template: {template_id}")

            template = str(
                settings.get(CONF_TEMPLATE, data.get(CONF_TEMPLATE, "")) or ""
            ).strip()
            if template:
                validation = parser.validate_template(template)
                if not validation["valid"]:
                    raise HomeAssistantError(
                        f"Invalid template: {validation['error']}"
                    )

            detect = _keywords(
                settings.get(
                    CONF_DETECT_KEYWORDS, data.get(CONF_DETECT_KEYWORDS)
                )
            )
            if not detect:
                detect = presets.detect_keywords(str(data.get("brand") or ""))

            data[CONF_TEMPLATE_ID] = template_id
            data[CONF_TEMPLATE] = template
            data[CONF_DETECT_KEYWORDS] = detect
            data[CONF_EXCLUDE_KEYWORDS] = _keywords(
                settings.get(
                    CONF_EXCLUDE_KEYWORDS, data.get(CONF_EXCLUDE_KEYWORDS)
                )
            )

            if CONF_FX_MARKUP_PCT in settings:
                raw = settings.get(CONF_FX_MARKUP_PCT)
                if raw in (None, ""):
                    data.pop(CONF_FX_MARKUP_PCT, None)
                else:
                    try:
                        markup = float(raw)
                    except (TypeError, ValueError) as err:
                        raise HomeAssistantError(
                            "fx_markup_pct must be a number"
                        ) from err
                    if not 0 <= markup <= exchange.MAX_MARKUP_PCT:
                        raise HomeAssistantError(
                            "fx_markup_pct must be between 0 and "
                            f"{exchange.MAX_MARKUP_PCT:g}"
                        )
                    data[CONF_FX_MARKUP_PCT] = markup

        try:
            # Build first so invalid tiers, services or areas are rejected
            # before Home Assistant stores and reloads the card.
            builder.build_profile(data, dt_util.DEFAULT_TIME_ZONE)
        except (AttributeError, KeyError, TypeError, ValueError) as err:
            raise HomeAssistantError(f"Invalid rules: {err}") from err

        return self.hass.config_entries.async_update_subentry(
            self.entry, subentry, data=data
        )

    def _period(self, profile: CardProfile) -> periods.Period:
        """Return the current benefit period in card time."""
        tz = profile.timezone or dt_util.DEFAULT_TIME_ZONE
        return periods.current_period(
            dt_util.utcnow(),
            tz,
            reset_basis=profile.reset_basis,
            billing_day=profile.billing_day,
        )

    def _service_usage(self, slug: str) -> dict[str, float]:
        """Return the manual usage offsets of a card's current period."""
        profile = self.profile_for(slug)
        if profile is None:
            return {}
        return self.store_for(slug).usage(slug, self._period(profile).key)

    def _group_usage(self, profile: CardProfile) -> dict[str, float]:
        """Return the combined manual usage offsets of a card group."""
        usage: dict[str, float] = {}
        for member in self.group_members(profile):
            for service_id, amount in self._service_usage(member).items():
                usage[service_id] = usage.get(service_id, 0.0) + amount
        return usage

    def _service_benefit(self, slug: str) -> dict[str, float]:
        """Return the manual benefit offsets of a card's current period."""
        profile = self.profile_for(slug)
        if profile is None:
            return {}
        return self.store_for(slug).benefit(slug, self._period(profile).key)

    def _group_benefit(self, profile: CardProfile) -> dict[str, float]:
        """Return the combined manual benefit offsets of a card group."""
        benefit: dict[str, float] = {}
        for member in self.group_members(profile):
            for service_id, amount in self._service_benefit(member).items():
                benefit[service_id] = benefit.get(service_id, 0.0) + amount
        return benefit

    def merge_learned_categories(self, profile: CardProfile) -> None:
        """Rebuild a card profile's categories from its rules and the store.

        The configured rules are the base, so a merchant moved to another
        category in the panel does not stay mapped to the old one. Mappings
        learned by any card of the same group apply to all that group's cards,
        across hubs too.
        """
        base = self._base_category_overrides.get(
            profile.slug, profile.category_overrides
        )
        merged: dict[str, list[str]] = {
            category: list(keywords) for category, keywords in base.items()
        }
        for member in self.group_members(profile):
            store = self.store_for(member)
            for category, keywords in store.category_overrides(member).items():
                values = merged.setdefault(category, [])
                folded = {item.casefold() for item in values}
                for keyword in keywords:
                    if keyword.casefold() not in folded:
                        values.append(keyword)
                        folded.add(keyword.casefold())
        profile.category_overrides = merged

    def _learn_categories(
        self, slug: str, merchant: str, chosen: tuple[str, ...]
    ) -> None:
        """Remember a manually chosen category for the merchant.

        An empty choice forgets the merchant, so clearing every category also
        removes the mapping that was learned for it before.  The mapping is
        kept with the card that paid, and merged into every card of its group.
        """
        store = self.store_for(slug)
        if chosen:
            for category in chosen:
                store.learn_category(slug, category, merchant)
        else:
            store.forget_category(slug, merchant)

        if self._registry is not None:
            self._registry.async_refresh_categories(slug)
            return
        profile = self.profiles.get(slug)
        if profile is None:
            return
        for member in self.group_members(profile):
            self.merge_learned_categories(self.profiles[member])

    def benefit_index(self, slug: str) -> dict[str, dict[str, Any]]:
        """Return the evaluated benefit of every ledger transaction.

        Transactions of earlier benefit periods are evaluated against their
        own period, so an old transaction still shows the benefit it earned
        and a manual category change is reflected on the row.
        """
        profile = self.profile_for(self.primary_slug(slug))
        if profile is None:
            return {}
        tz = profile.timezone or dt_util.DEFAULT_TIME_ZONE
        ledger: list[Transaction] = []
        for member in self.group_members(profile):
            ledger.extend(self.ledger(member))

        by_period: dict[str, tuple[periods.Period, list[Transaction]]] = {}
        for transaction in ledger:
            period = periods.current_period(
                transaction.occurred_at,
                tz,
                reset_basis=profile.reset_basis,
                billing_day=profile.billing_day,
            )
            by_period.setdefault(period.key, (period, []))[1].append(
                transaction
            )

        current_key = periods.current_period(
            dt_util.utcnow(),
            tz,
            reset_basis=profile.reset_basis,
            billing_day=profile.billing_day,
        ).key
        current = self.state(profile.slug)

        index: dict[str, dict[str, Any]] = {}
        for key, (period, _items) in by_period.items():
            if key == current_key and current is not None:
                state = current
            else:
                usage, benefit = self._period_offsets(profile, key)
                try:
                    state = engine.evaluate(
                        profile,
                        ledger,
                        datetime.combine(period.end, time(12), tzinfo=tz),
                        manual_usage=usage,
                        manual_benefit=benefit,
                    )
                except Exception:  # noqa: BLE001 - never break the panel
                    _LOGGER.exception(
                        "Failed to evaluate benefits of %s for %s",
                        profile.slug,
                        key,
                    )
                    continue
            for item in state.discounts:
                index[str(item.get("transaction_id"))] = item
        return index

    def _period_offsets(
        self, profile: CardProfile, period_key: str
    ) -> tuple[dict[str, float], dict[str, float]]:
        """Return the combined manual usage and benefit offsets of a period."""
        usage: dict[str, float] = {}
        benefit: dict[str, float] = {}
        for member in self.group_members(profile):
            store = self.store_for(member)
            for service_id, amount in store.usage(member, period_key).items():
                usage[service_id] = usage.get(service_id, 0.0) + amount
            for service_id, amount in store.benefit(member, period_key).items():
                benefit[service_id] = benefit.get(service_id, 0.0) + amount
        return usage, benefit

    async def async_set_service_benefit(
        self, slug: str, service_id: str, amount: float
    ) -> None:
        """Correct the benefit limit consumed by one service.

        The entered value is the actual benefit consumed, including the
        detected discount. The difference is stored as a signed offset so
        entering the detected amount again does not count it twice.
        """
        profile = self.profile_for(slug)
        if profile is None:
            raise HomeAssistantError(f"Unknown card: {slug}")
        store = self.store_for(slug)
        period = self._period(profile)
        state = self.state(slug)
        detected = 0.0
        if state is not None:
            service = state.services.get(service_id)
            if service is not None:
                detected = service.detected_discount
        offset = float(amount) - detected
        store.set_benefit(slug, period.key, service_id, offset)
        touched = {store}
        if len(self.group_members(profile)) > 1:
            for member in self.group_members(profile):
                if member == slug:
                    continue
                other = self.store_for(member)
                other.set_benefit(member, period.key, service_id, 0)
                touched.add(other)
        self.async_recompute()
        for item in touched:
            item.async_save()

    async def async_set_service_benefit_offset(
        self,
        slug: str,
        service_id: str,
        amount: float | None = None,
        *,
        reset: bool = False,
    ) -> dict[str, Any]:
        """Correct the benefit offset of one service from the panel.

        The panel enters the correction itself (혜택 보정), while the number
        entity enters the actual total. Both end up as the same signed offset,
        so the two ways of correcting never count the same benefit twice. A
        reset stores zero and brings the service back to the detected amount.
        """
        profile = self.profile_for(slug)
        if profile is None:
            raise HomeAssistantError(f"Unknown card: {slug}")
        if profile.service(service_id) is None:
            raise HomeAssistantError(f"Unknown service: {service_id}")

        offset = 0.0 if reset or amount is None else float(round(float(amount)))
        store = self.store_for(slug)
        period = self._period(profile)
        store.set_benefit(slug, period.key, service_id, offset)

        touched = {store}
        if len(self.group_members(profile)) > 1:
            # A shared limit has one correction: the screen's card keeps it
            # and the other members stay without one.
            for member in self.group_members(profile):
                if member == slug:
                    continue
                other = self.store_for(member)
                other.set_benefit(member, period.key, service_id, 0)
                touched.add(other)
        self.async_recompute()
        for item in touched:
            item.async_save()

        state = self.state(slug)
        service = None if state is None else state.services.get(service_id)
        return {
            "updated": True,
            "service": service_id,
            "manual_discount": 0.0 if service is None else service.manual_discount,
            "detected_discount": 0.0 if service is None else service.detected_discount,
            "discount": 0.0 if service is None else service.discount,
            "remaining": 0.0 if service is None else service.remaining,
            "limit": 0.0 if service is None else service.limit,
        }

    async def async_set_service_usage(
        self, slug: str, service_id: str, amount: float
    ) -> None:
        """Correct the actual used total of a service limit.

        The entered value includes detected transactions. The difference
        from the detected usage is stored as an offset, so entering the
        detected total again does not count it twice.
        """
        profile = self.profile_for(slug)
        if profile is None:
            raise HomeAssistantError(f"Unknown card: {slug}")
        store = self.store_for(slug)
        period = self._period(profile)
        state = self.state(slug)
        detected = 0.0
        if state is not None:
            service = state.services.get(service_id)
            if service is not None:
                detected = max(0.0, service.used - service.manual_used)
        offset = max(0.0, float(amount) - detected)
        store.set_usage(slug, period.key, service_id, offset)
        touched = {store}
        if len(self.group_members(profile)) > 1:
            # A number is only created for the group's primary card, so its
            # value is the whole group's actual total. Clear the other
            # members' offsets to avoid counting their usage twice.
            for member in self.group_members(profile):
                if member == slug:
                    continue
                other = self.store_for(member)
                other.set_usage(member, period.key, service_id, 0)
                touched.add(other)
        self.async_recompute()
        for item in touched:
            item.async_save()

    def _write_ledger(self, slug: str, transactions: list[Transaction]) -> None:
        """Trim and store the transactions of a card."""
        cutoff = dt_util.utcnow() - timedelta(days=self.keep_days)
        kept = [
            transaction
            for transaction in transactions
            # A manual spend correction can point at an older month than the
            # keep window; it is small and must not vanish with the trimming.
            if transaction.manual or transaction.occurred_at >= cutoff
        ]
        self.store_for(slug).set_transactions(slug, kept[-self.max_transactions :])

    @callback
    def async_add_listener(self, update_callback: Callable[[], None]) -> Callable[[], None]:
        """Register an entity update callback."""
        self._listeners.append(update_callback)

        @callback
        def remove_listener() -> None:
            if update_callback in self._listeners:
                self._listeners.remove(update_callback)

        return remove_listener

    @callback
    def async_recompute(self, *, notify: bool = True) -> None:
        """Recompute every benefit rule from the stored ledger.

        A shared limit group can span hubs, so once this entry joined the
        registry the recompute runs once for every hub: a transaction of one
        hub then updates the sensors of the hub whose card shares its group.
        """
        if self._registry is not None:
            self._registry.async_recompute(notify=notify)
            return
        self._async_recompute_local(notify=notify)

    @callback
    def async_notify_listeners(self) -> None:
        """Write the recomputed state to every entity of this hub."""
        for listener in list(self._listeners):
            listener()

    @callback
    def _async_recompute_local(self, *, notify: bool = True) -> None:
        """Recompute the benefit rules of this hub's own card groups."""
        now = dt_util.utcnow()
        reached: list[dict[str, Any]] = []

        for slug, profile in self.profiles.items():
            if self.primary_slug(slug) != slug:
                continue

            members = self.group_members(profile)
            transactions = self.store.transactions(slug)
            if len(members) > 1:
                # Family cards share the limits, so the combined ledger is
                # evaluated for the primary card as well.
                transactions = [
                    transaction
                    for member in members
                    for transaction in self.store.transactions(member)
                ]

            try:
                state = engine.evaluate(
                    profile,
                    transactions,
                    now,
                    manual_usage=self._group_usage(profile),
                    manual_benefit=self._group_benefit(profile),
                )
            except Exception:  # noqa: BLE001 - never break the recorder
                _LOGGER.exception("Failed to evaluate benefits for %s", slug)
                continue

            self.states[slug] = state
            reached.extend(self._limit_events(slug, state))

        if notify:
            self.async_notify_listeners()

        for payload in reached:
            self.hass.bus.async_fire(EVENT_LIMIT_REACHED, payload)

    def _limit_events(
        self, slug: str, state: engine.CardState
    ) -> list[dict[str, Any]]:
        """Return limit-reached events for services that just ran out."""
        events: list[dict[str, Any]] = []
        for service_id, service_state in state.services.items():
            key = f"{slug}:{service_id}"
            is_reached = service_state.limit > 0 and service_state.remaining <= 0
            if is_reached and not self._limit_flags.get(key):
                self._limit_flags[key] = True
                events.append(
                    {
                        "card": slug,
                        "service": service_id,
                        "service_name": service_state.name,
                        "limit": service_state.limit,
                        "month_key": state.month_key,
                    }
                )
            elif not is_reached:
                self._limit_flags[key] = False
        return events

    @callback
    def _async_source_changed(self, event: Event) -> None:
        """Handle a new companion notification."""
        new_state = event.data.get("new_state")
        if new_state is None:
            return

        allowlist = self.allowlist
        package = new_state.attributes.get("package")
        if allowlist and package and package not in allowlist:
            return

        message = (
            new_state.attributes.get("android.text")
            or new_state.attributes.get("android.bigText")
            or new_state.state
            or ""
        )
        title = new_state.attributes.get("android.title") or ""
        post_time = new_state.attributes.get("post_time")
        if not post_time:
            post_time = new_state.last_updated.isoformat()

        self.hass.async_create_task(
            self.async_handle_notification(
                message,
                title=title,
                post_time=post_time,
                package=package if isinstance(package, str) else None,
            )
        )

    async def _async_midnight(self, now: datetime) -> None:
        """Recompute at midnight so month and Plan Day roll over."""
        self.async_recompute()
        self.store.async_save()

    async def _async_refresh_exchange_rates(self, now: datetime | None = None) -> None:
        """Refresh the cached rates and reprice what used the fallback.

        A transaction parsed before any rate was fetched was priced with the
        built-in fallback. Once a real table is in use it is replaced, since
        the stored rate is what the limits and the previous-month spend use.
        Rates that already came from the API are left alone: a later refresh
        must not change how a past transaction was valued. A won charge the
        owner typed in after the 전표 was bought is final and never repriced.
        """
        try:
            await exchange.async_refresh(self.hass)
        except Exception:  # noqa: BLE001 - rates are optional, never fatal
            _LOGGER.debug("Exchange rate refresh failed", exc_info=True)
        if exchange.current_table().source == exchange.SOURCE_FALLBACK:
            # No fetched table has ever arrived; the fallback price stands.
            return

        touched: set[CardBenefitStore] = set()
        for slug in self.profiles:
            store = self.store_for(slug)
            profile = self.profiles[slug]
            transactions = store.transactions(slug)
            changed = False
            for transaction in transactions:
                if not transaction.foreign:
                    continue
                if transaction.exchange_rate_source not in (
                    None,
                    exchange.SOURCE_FALLBACK,
                ):
                    continue
                conversion = exchange.convert(
                    transaction.amount,
                    transaction.currency,
                    markup_pct=profile.fx_markup_pct,
                )
                if conversion.krw_amount is None:
                    continue
                if (
                    transaction.krw_amount == conversion.krw_amount
                    and transaction.exchange_rate == conversion.rate
                    and transaction.fx_markup_pct == conversion.markup_pct
                ):
                    continue
                transaction.krw_amount = conversion.krw_amount
                transaction.exchange_rate = conversion.rate
                transaction.exchange_rate_source = conversion.source
                transaction.krw_base_amount = conversion.base_krw_amount
                transaction.fx_markup_pct = conversion.markup_pct
                changed = True
            if changed:
                store.set_transactions(slug, transactions)
                touched.add(store)

        if touched:
            self.async_recompute()
            for store in touched:
                store.async_save()

    async def async_handle_notification(
        self,
        message: str,
        *,
        title: str = "",
        post_time: str | int | float | datetime | None = None,
        package: str | None = None,
    ) -> bool:
        """Parse a notification and store the resulting transactions."""
        if not message:
            return False

        value = fingerprint(post_time, title, message)
        if self.store.has_fingerprint(value):
            return False

        posted_at = _parse_post_time(post_time)
        if posted_at is None:
            posted_at = dt_util.utcnow()
        # A timestamp without an offset is card local time; the parser
        # interprets it in the card timezone rather than assuming UTC.

        handled = False
        for slug, profile in self.profiles.items():
            if not matches_card(profile, message):
                continue
            handled = True
            await self._async_parse_and_store(
                slug, message, posted_at, title=title, package=package
            )

        # A notification no card recognised is kept in the panel's log: it is
        # exactly the kind of approval the user has to add by hand.
        if not handled and _looks_like_card_message(message):
            self.no_match += 1
            self._record_unparsed(
                "no_match",
                message,
                None,
                title=title,
                posted_at=posted_at,
                package=package,
            )

        # The fingerprint is recorded only once the message has been handled.
        # Recording it first would mark a notification as seen even when
        # parsing raised, so the sender's retry would be skipped and the
        # transaction would be lost for good.
        self.store.add_fingerprint(value)
        self.store.async_save()
        return handled

    def _record_unparsed(
        self,
        reason: str,
        message: str,
        card: str | None,
        *,
        title: str = "",
        posted_at: datetime | None = None,
        package: str | None = None,
    ) -> dict[str, Any]:
        """Keep a notification that was ignored or failed to parse.

        The buffer lives with the hub's store so the panel can still show the
        original text after a Home Assistant restart.
        """
        moment = posted_at.isoformat() if posted_at else ""
        ident = hashlib.sha1(
            f"{reason}|{card or ''}|{moment}|{message}".encode()
        ).hexdigest()[:16]
        entry = {
            "id": ident,
            "reason": reason,
            "card": card,
            "raw": message,
            "title": title or "",
            "package": package or "",
            "posted_at": moment or None,
            "recorded_at": dt_util.utcnow().isoformat(),
        }
        self.store.add_unparsed_log(entry)
        self.store.async_save()
        return entry

    def unparsed_logs(self) -> list[dict[str, Any]]:
        """Return this hub's ignored notifications, newest first."""
        return list(reversed(self.store.unparsed_logs()))

    def async_clear_unparsed_logs(self) -> None:
        """Forget the ignored notifications of this hub."""
        self.store.clear_unparsed_logs()
        self.store.async_save()

    async def _async_parse_and_store(
        self,
        slug: str,
        message: str,
        posted_at: datetime,
        *,
        save: bool = True,
        title: str = "",
        package: str | None = None,
    ) -> parser.ParsedMessage:
        """Parse a message for one card and append the transaction."""
        profile = self.profile_for(slug)
        if profile is None:
            return parser.ParsedMessage(raw=message, matched=False)
        parsed = parser.parse_message(
            message,
            template_id=profile.template_id,
            template=profile.template,
            overrides=profile.category_overrides,
            posted_at=posted_at,
            tz=profile.timezone or dt_util.DEFAULT_TIME_ZONE,
            markup_pct=profile.fx_markup_pct,
        )

        if not parsed.matched:
            # The card was recognised by its detect keywords but no template
            # read the message: keep the text so the panel can show it and the
            # user can fix the pattern or add the row by hand.
            if save and parsed.error:
                self.unparsed[slug] = self.unparsed.get(slug, 0) + 1
                self.last_errors[slug] = f"{parsed.error}: {message[:160]}"
                self._record_unparsed(
                    "no_match",
                    message,
                    slug,
                    title=title,
                    posted_at=posted_at,
                    package=package,
                )
                self.async_recompute()
            return parsed

        if parsed.error is not None:
            if save:
                # A preview must not change what the panel reports as failures.
                self.unparsed[slug] = self.unparsed.get(slug, 0) + 1
                self.last_errors[slug] = f"{parsed.error}: {message[:160]}"
                self._record_unparsed(
                    "parse_error",
                    message,
                    slug,
                    title=title,
                    posted_at=parsed.occurred_at or posted_at,
                    package=package,
                )
            self.async_recompute()
            return parsed

        occurred_at = parsed.occurred_at or posted_at
        transaction = Transaction(
            id=_transaction_id(slug, parsed, occurred_at),
            occurred_at=occurred_at,
            amount=parsed.amount,
            merchant=parsed.merchant or "",
            card_slug=slug,
            brand=parsed.brand,
            card_ref=parsed.card_ref,
            kind=parsed.kind,
            installment_months=parsed.installment_months,
            currency=parsed.currency,
            foreign=parsed.foreign,
            krw_amount=parsed.krw_amount,
            exchange_rate=parsed.exchange_rate,
            exchange_rate_source=parsed.exchange_rate_source,
            krw_base_amount=parsed.krw_base_amount,
            fx_markup_pct=parsed.fx_markup_pct,
            country=parsed.country,
            cancelled=parsed.cancelled,
            is_cancellation=parsed.cancelled,
            cumulative=parsed.cumulative,
            categories=parsed.categories,
            # The channel the message itself implies is stored with the row, so
            # the panel and the ledger agree on how it was counted. A channel
            # the owner picks later replaces it through the edit path.
            tags=(
                {parsed.channel}
                if parsed.channel and parsed.channel != "offline"
                else set()
            ),
            raw=parsed.raw,
        )

        if save:
            store = self.store_for(slug)
            transactions = store.transactions(slug)
            if all(item.id != transaction.id for item in transactions):
                transactions.append(transaction)
                self._write_ledger(slug, transactions)
                self.async_recompute()
                store.async_save()
                self.hass.bus.async_fire(
                    EVENT_TRANSACTION,
                    {"card": slug, "transaction": transaction.to_dict()},
                )

        return parsed

    async def async_parse_message(
        self,
        slug: str,
        message: str,
        *,
        posted_at: datetime | None = None,
        save: bool = True,
    ) -> parser.ParsedMessage:
        """Parse and optionally store a message, used by the services."""
        return await self._async_parse_and_store(
            slug, message, posted_at or dt_util.utcnow(), save=save
        )

    async def async_add_manual_transaction(
        self,
        slug: str,
        *,
        amount: float,
        merchant: str,
        occurred_at: datetime | None = None,
        channel: str | None = None,
        tags: Iterable[str] | None = None,
        category_ids: Iterable[str] | None = None,
        kind: str | None = None,
        installment_months: int | None = None,
        currency: str = "KRW",
        krw_amount: float | None = None,
        memo: str | None = None,
    ) -> Transaction:
        """Add a transaction the user typed in, for a missed notification.

        The entry is marked manual so the keep-days trimming does not drop a
        back-filled purchase, and a chosen category is learned for the merchant
        exactly as it is when a stored row is edited. A foreign amount is
        priced in won with the card's markup; a given ``krw_amount`` is the
        real charge and is kept as it is.
        """
        profile = self.profile_for(slug)
        if profile is None:
            raise HomeAssistantError(f"Unknown card: {slug}")

        name = (merchant or "").strip()
        if not name:
            raise HomeAssistantError("Merchant is required")
        if amount <= 0:
            raise HomeAssistantError("Amount must be greater than zero")

        tz = profile.timezone or dt_util.DEFAULT_TIME_ZONE
        at = occurred_at or dt_util.utcnow()
        if at.tzinfo is None:
            at = at.replace(tzinfo=tz)
        else:
            # The panel sends the chosen wall-clock time as a UTC instant.
            # Store it in the card timezone so storage never holds a UTC row.
            at = at.astimezone(tz)

        if category_ids is None:
            chosen = categories.resolve(name, profile.category_overrides)
        else:
            chosen = tuple(
                dict.fromkeys(
                    str(item).strip() for item in category_ids if str(item).strip()
                )
            )

        tag_set = {str(tag) for tag in (tags or ())}
        if channel and channel in CHANNELS:
            tag_set.add(channel)

        code = (currency or "KRW").strip().upper() or "KRW"
        foreign = code != exchange.BASE_CURRENCY
        conversion = (
            exchange.convert(
                float(amount), code, markup_pct=profile.fx_markup_pct
            )
            if foreign
            else None
        )
        if foreign and krw_amount is not None:
            # The real won charge read from the card app is final.
            conversion = exchange.Conversion(
                float(krw_amount),
                conversion.rate if conversion else None,
                exchange.SOURCE_MANUAL,
                conversion.base_krw_amount if conversion else None,
                conversion.markup_pct if conversion else profile.fx_markup_pct,
            )

        transaction = Transaction(
            id=f"manual-{slug}-{uuid4().hex[:12]}",
            occurred_at=at,
            amount=float(amount),
            merchant=name,
            card_slug=slug,
            kind=(kind or None),
            installment_months=installment_months,
            currency=code,
            foreign=foreign,
            krw_amount=conversion.krw_amount if conversion else None,
            exchange_rate=conversion.rate if conversion else None,
            exchange_rate_source=conversion.source if conversion else None,
            krw_base_amount=conversion.base_krw_amount if conversion else None,
            fx_markup_pct=conversion.markup_pct if conversion else None,
            categories=chosen,
            tags=tag_set,
            raw=(memo or "").strip(),
            manual=True,
        )

        store = self.store_for(slug)
        transactions = store.transactions(slug)
        transactions.append(transaction)
        self._write_ledger(slug, transactions)

        touched = {store}
        if chosen:
            self._learn_categories(slug, name, chosen)
            touched |= self._apply_category_to_group(slug, name, chosen)

        self.async_recompute()
        for item in touched:
            item.async_save()
        self.hass.bus.async_fire(
            EVENT_TRANSACTION,
            {"card": slug, "transaction": transaction.to_dict(), "manual": True},
        )
        return transaction

    def _locate_transaction(
        self, slug: str, transaction_id: str
    ) -> tuple[CardBenefitRuntime, str] | None:
        """Return the hub and card that hold a transaction of the group."""
        profile = self.profile_for(slug)
        if profile is None:
            return None
        for member in self.group_members(profile):
            for transaction in self.ledger(member):
                if transaction.id == transaction_id:
                    return self.runtime_for(member), member
        return None

    async def async_remove_transaction(self, slug: str, transaction_id: str) -> bool:
        """Remove a transaction from the ledger of the card that paid."""
        located = self._locate_transaction(slug, transaction_id)
        if located is None:
            return False
        owner, owner_slug = located
        transactions = owner.store.transactions(owner_slug)
        owner.store.set_transactions(
            owner_slug,
            [item for item in transactions if item.id != transaction_id],
        )
        self.async_recompute()
        owner.store.async_save()
        return True

    async def async_update_transaction(
        self,
        slug: str,
        transaction_id: str,
        *,
        channel: str | None = None,
        tags: Iterable[str] | None = None,
        categories: Iterable[str] | None = None,
        amount: float | None = None,
        krw_amount: float | None = None,
        occurred_at: datetime | None = None,
        confirmed_benefit: float | None | object = _UNSET,
        recalculate_krw: bool = False,
        confirm_benefit_from_krw: bool = False,
        reset_benefit_confirmation: bool = False,
    ) -> dict[str, Any] | bool:
        """Replace the editable fields of a transaction.

        The panel edits a group screen, so the transaction can belong to a
        card of the other hub; the edit is stored with the card that paid and
        the whole group is recomputed afterwards. ``amount`` corrects a won
        purchase, ``krw_amount`` the real won charge of a foreign one after
        the 전표 was bought (it then stops following the exchange rate).

        A foreign charge is only an estimate until the card app shows the
        billed amount and the benefit it paid. ``confirmed_benefit`` stores
        that real benefit, ``recalculate_krw`` derives the won charge from it,
        ``confirm_benefit_from_krw`` freezes the predicted benefit of a given
        charge, and ``reset_benefit_confirmation`` goes back to the estimate.
        """
        located = self._locate_transaction(slug, transaction_id)
        if located is None:
            return False
        owner, owner_slug = located
        transactions = owner.store.transactions(owner_slug)
        target = next(
            (
                transaction
                for transaction in transactions
                if transaction.id == transaction_id
            ),
            None,
        )
        if target is None:
            return False

        profile = self.profile_for(self.primary_slug(slug)) or self.profile_for(slug)
        if occurred_at is not None:
            tz = profile.timezone or dt_util.DEFAULT_TIME_ZONE
            if occurred_at.tzinfo is None:
                occurred_at = occurred_at.replace(tzinfo=tz)
            else:
                occurred_at = occurred_at.astimezone(tz)
            target.occurred_at = occurred_at

        if amount is not None:
            value = float(amount)
            if value <= 0:
                raise HomeAssistantError("Amount must be greater than zero")
            target.amount = value
            if target.foreign:
                # Keep the stored rate (and markup) and re-derive the won
                # value, unless the won charge was read from the card app.
                if (
                    target.krw_amount is not None
                    and target.exchange_rate
                    and target.exchange_rate_source != exchange.SOURCE_MANUAL
                ):
                    base = target.amount * target.exchange_rate
                    markup = target.fx_markup_pct or 0.0
                    target.krw_base_amount = float(round(base))
                    target.krw_amount = float(round(base * (1 + markup / 100)))
            else:
                target.exchange_rate = None
                target.exchange_rate_source = None
                target.krw_base_amount = None
                target.fx_markup_pct = None

        if krw_amount is not None:
            value = float(krw_amount)
            if value <= 0:
                raise HomeAssistantError("Amount must be greater than zero")
            target.krw_amount = value
            # The charge read from the card app is the bill; a rate must not
            # overwrite it on the next refresh.
            target.exchange_rate_source = exchange.SOURCE_MANUAL

        merged = set(target.tags) - CHANNEL_TAGS - FLAG_TAGS
        if tags is not None:
            merged.update(set(tags) & FLAG_TAGS)
        else:
            merged.update(set(target.tags) & FLAG_TAGS)
        if channel is not None:
            if channel in CHANNEL_TAGS:
                merged.add(channel)
        else:
            merged.update(set(target.tags) & CHANNEL_TAGS)
        target.tags = merged

        chosen: tuple[str, ...] | None = None
        if categories is not None:
            chosen = tuple(dict.fromkeys(str(item) for item in categories))
            target.categories = chosen
            for other in transactions:
                if other is target:
                    continue
                if other.merchant.casefold() != target.merchant.casefold():
                    continue
                if "adjustment" in other.tags:
                    continue
                other.categories = chosen

        notes: dict[str, Any] = {}
        if occurred_at is not None:
            notes["occurred_at"] = target.occurred_at.isoformat()
        warning: str | None = None
        rate_info: dict[str, Any] | None = None
        wants_benefit = (
            confirmed_benefit is not _UNSET
            or recalculate_krw
            or confirm_benefit_from_krw
            or reset_benefit_confirmation
        )

        if reset_benefit_confirmation:
            # Back to the estimate: the benefit follows the rate again.
            target.confirmed_benefit = None
        elif confirmed_benefit is not _UNSET:
            target.confirmed_benefit = _benefit_value(confirmed_benefit)

        rate = 0.0
        if wants_benefit and profile is not None:
            rate_info = self._transaction_rate_info(slug, target)
            if rate_info is not None and not rate_info.get("no_benefit"):
                rate = float(rate_info.get("rate") or 0.0)

            if confirm_benefit_from_krw:
                # The charge is what the owner knows; the benefit of that
                # charge is computed once by the engine (so the per-transaction
                # cap, the service limit and the monthly cap apply) and stored
                # as the confirmed amount.
                previous = target.confirmed_benefit
                target.confirmed_benefit = None
                predicted = self._predicted_benefit(profile, target)
                if predicted is None:
                    target.confirmed_benefit = previous
                    warning = (
                        "한도나 적용 영역이 없어 확정할 혜택을 계산하지 못했습니다."
                    )
                else:
                    target.confirmed_benefit = float(predicted)
            elif recalculate_krw and target.confirmed_benefit is not None:
                # The real benefit is what the owner knows; the charge it
                # came from is derived with the rate the card applied.
                if rate <= 0:
                    warning = (
                        "혜택 제외로 표시된 거래는 사용금액을 역계산하지 않습니다."
                        if rate_info is not None and rate_info.get("no_benefit")
                        else "적용 영역이 없어 사용금액을 역계산하지 못했습니다."
                    )
                else:
                    won = float(round(target.confirmed_benefit / rate))
                    if won <= 0:
                        warning = "확정 혜택이 0원이라 금액을 역계산하지 않았습니다."
                    else:
                        target.krw_amount = won
                        # A charge derived this way is a hand-entered value too,
                        # so a rate refresh must not overwrite it.
                        target.exchange_rate_source = exchange.SOURCE_MANUAL
                        if target.amount and target.amount > 0:
                            markup = target.fx_markup_pct or 0.0
                            target.exchange_rate = round(
                                won / (target.amount * (1 + markup / 100)), 4
                            )
                            target.krw_base_amount = float(
                                round(target.amount * target.exchange_rate)
                            )

        owner.store.set_transactions(owner_slug, transactions)

        touched = {owner.store}
        if chosen is not None and target.merchant and "adjustment" not in target.tags:
            self._learn_categories(owner_slug, target.merchant, chosen)
            touched |= self._apply_category_to_group(
                owner_slug, target.merchant, chosen
            )

        self.async_recompute()
        for store in touched:
            store.async_save()

        if wants_benefit:
            notes.update(
                {
                    "confirmed_benefit": target.confirmed_benefit,
                    "benefit_confirmed": target.confirmed_benefit is not None,
                    "applied_rate": rate,
                    "benefit": self._applied_benefit(slug, target.id),
                    "krw_amount": target.krw_amount,
                    "exchange_rate": target.exchange_rate,
                }
            )
            if warning is not None:
                notes["warning"] = warning
        return {"updated": True, **notes}

    def _predicted_benefit(
        self, profile: CardProfile, transaction: Transaction
    ) -> float | None:
        """Return the discount the engine estimates for one transaction.

        The transaction's own confirmation is ignored, so the prediction is
        the rate-based amount of its current charge. ``None`` means the
        purchase earns nothing (no area, no limit left), which is different
        from a predicted zero once the caps are applied.
        """
        ledger = self._group_ledger(profile)
        edited = {transaction.id: transaction}
        ledger = [edited.get(item.id, item) for item in ledger]
        if not any(item.id == transaction.id for item in ledger):
            ledger.append(transaction)
        state = engine.evaluate(
            profile,
            ledger,
            dt_util.utcnow(),
            group_transactions=(
                ledger if len(self.group_members(profile)) > 1 else None
            ),
            manual_usage=self._group_usage(profile),
            manual_benefit=self._group_benefit(profile),
        )
        entry = next(
            (
                item
                for item in state.discounts
                if item.get("transaction_id") == transaction.id
            ),
            None,
        )
        if entry is not None:
            return float(entry["discount"])
        # No entry means the purchase earns nothing right now: no matching
        # area, no limit left, or a zero-rate area.
        return None

    def _applied_benefit(self, slug: str, transaction_id: str) -> float:
        """Return the discount the current state applies to one transaction."""
        state = self.state(slug)
        if state is None:
            return 0.0
        entry = next(
            (
                item
                for item in state.discounts
                if item.get("transaction_id") == transaction_id
            ),
            None,
        )
        return 0.0 if entry is None else float(entry["discount"])

    def _apply_category_to_group(
        self, slug: str, merchant: str, chosen: tuple[str, ...]
    ) -> set[CardBenefitStore]:
        """Apply a chosen category to the same merchant in the card group."""
        touched: set[CardBenefitStore] = set()
        profile = self.profile_for(slug)
        if profile is None or not profile.group:
            return touched

        folded = merchant.casefold().strip()
        if not folded:
            return touched
        for member in self.group_members(profile):
            if member == slug:
                continue
            store = self.store_for(member)
            items = store.transactions(member)
            changed = False
            for other in items:
                if other.merchant.casefold().strip() != folded:
                    continue
                if "adjustment" in other.tags:
                    continue
                if other.categories == chosen:
                    continue
                other.categories = chosen
                changed = True
            if changed:
                store.set_transactions(member, items)
                touched.add(store)
        return touched

    async def async_tag_transaction(
        self, slug: str, transaction_id: str, tags: Iterable[str]
    ) -> bool:
        """Tag a transaction (channel, interest-free, promotion, ...).

        A channel given here is the owner's choice, so it replaces the channel
        inferred from the merchant instead of being added next to it.
        """
        located = self._locate_transaction(slug, transaction_id)
        if located is None:
            return False
        owner, owner_slug = located
        transactions = owner.store.transactions(owner_slug)
        given = {str(tag) for tag in tags}
        chosen_channels = given & CHANNEL_TAGS
        for transaction in transactions:
            if transaction.id == transaction_id:
                if chosen_channels:
                    transaction.tags = (
                        transaction.tags - CHANNEL_TAGS
                    ) | chosen_channels
                transaction.tags.update(given - CHANNEL_TAGS)
                owner.store.set_transactions(owner_slug, transactions)
                self.async_recompute()
                owner.store.async_save()
                return True
        return False

    def _group_ledger(self, profile: CardProfile) -> list[Transaction]:
        """Return the stored transactions of every card of a group.

        The group is evaluated once for the card whose rules represent it, so
        its own hub's ledger is not enough: a family card of another hub may
        hold the transactions that consumed the shared limit.
        """
        ledger: list[Transaction] = []
        for member in self.group_members(profile):
            ledger.extend(self.ledger(member))
        return ledger

    def _transaction_rate_info(
        self, slug: str, transaction: Transaction
    ) -> dict[str, Any] | None:
        """Return the area and rate the engine applies to one transaction."""
        profile = self.profile_for(self.primary_slug(slug)) or self.profile_for(slug)
        if profile is None:
            return None
        ledger = self._group_ledger(profile)
        # The engine leaves the transaction itself out of the baseline, so the
        # stored copy of an edited row does not matter here.
        if not any(item.id == transaction.id for item in ledger):
            ledger.append(transaction)
        return engine.transaction_rate(
            profile,
            ledger,
            transaction,
            dt_util.utcnow(),
            group_transactions=ledger if len(self.group_members(profile)) > 1 else None,
            manual_usage=self._group_usage(profile),
            manual_benefit=self._group_benefit(profile),
        )

    async def async_adjust_spend(
        self, slug: str, amount: float, month: str | None = None, reason: str | None = None
    ) -> Transaction:
        """Add a manual previous-month spend correction.

        Transit card usage and spend before the integration existed are not
        visible in SMS messages, so they can be added here. Correction entries
        are kept in the ledger and never earn a discount.
        """
        start = _parse_month(month) if month else None
        if start is None:
            start = periods.previous_month_bounds(
                dt_util.utcnow(), dt_util.DEFAULT_TIME_ZONE
            )[0]

        occurred_at = datetime.combine(
            start.replace(day=15), time(hour=12), tzinfo=dt_util.DEFAULT_TIME_ZONE
        )
        transaction = Transaction(
            id=f"adjustment-{slug}-{start.isoformat()}-{amount}-{reason or ''}",
            occurred_at=occurred_at,
            amount=float(amount),
            merchant=reason or "수동 실적 보정",
            card_slug=slug,
            tags={"adjustment"},
            manual=True,
        )

        store = self.store_for(slug)
        transactions = [
            item
            for item in store.transactions(slug)
            if item.id != transaction.id
        ]
        transactions.append(transaction)
        self._write_ledger(slug, transactions)
        self.async_recompute()
        store.async_save()
        return transaction

    async def async_reset_spend_adjustment(
        self, slug: str, month: str | None = None
    ) -> int:
        """Remove the previous-month spend corrections of one month.

        A correction is a ledger row tagged ``adjustment``, so clearing them
        is the undo of ``async_adjust_spend``: the previous-month spend goes
        back to what the notifications themselves add up to. ``month`` is
        ``YYYY-MM`` and defaults to the previous month, like the correction
        itself. Returns how many rows were removed.
        """
        profile = self.profile_for(self.primary_slug(slug)) or self.profile_for(slug)
        if profile is None:
            raise HomeAssistantError(f"Unknown card: {slug}")
        tz = profile.timezone or dt_util.DEFAULT_TIME_ZONE
        start = _parse_month(month) if month else None
        if start is None:
            start = periods.previous_month_bounds(dt_util.utcnow(), tz)[0]
        target_month = periods.month_key(start)

        removed = 0
        touched: set[CardBenefitStore] = set()
        for member in self.group_members(profile):
            store = self.store_for(member)
            items = store.transactions(member)
            kept = [
                item
                for item in items
                if not (
                    "adjustment" in item.tags
                    and periods.month_key(periods.local_date(item.occurred_at, tz))
                    == target_month
                )
            ]
            if len(kept) == len(items):
                continue
            removed += len(items) - len(kept)
            store.set_transactions(member, kept)
            touched.add(store)

        self.async_recompute()
        for store in touched:
            store.async_save()
        return removed

    def async_quote(self, slug: str, amount: float, merchant: str, **kwargs: Any) -> dict[str, Any]:
        """Quote a hypothetical purchase against the current limits.

        A purchase abroad is quoted with its own currency, so the overseas area
        and its rate are the ones the purchase would really earn.
        """
        profile = self.profile_for(slug)
        if profile is None:
            raise HomeAssistantError(f"Unknown card: {slug}")
        channel = kwargs.get("channel")
        tz = profile.timezone or dt_util.DEFAULT_TIME_ZONE
        at = kwargs.get("at") or dt_util.utcnow()
        if at.tzinfo is None:
            at = at.replace(tzinfo=tz)
        else:
            at = at.astimezone(tz)

        currency = str(kwargs.get("currency") or "KRW").strip().upper() or "KRW"
        foreign = bool(kwargs.get("foreign")) or currency != "KRW"
        krw_amount = kwargs.get("krw_amount")
        conversion: exchange.Conversion | None = None
        if foreign:
            conversion = exchange.convert(
                float(amount),
                currency,
                markup_pct=(
                    kwargs.get("markup_pct")
                    if kwargs.get("markup_pct") is not None
                    else profile.fx_markup_pct
                ),
            )
            if krw_amount is not None:
                conversion = exchange.Conversion(
                    float(krw_amount),
                    conversion.rate,
                    exchange.SOURCE_MANUAL,
                    conversion.base_krw_amount,
                    conversion.markup_pct,
                )

        member_slugs = self.group_members(profile)
        ledger: list[Transaction] = []
        for member in member_slugs:
            ledger.extend(self.ledger(member))

        # A given channel is an explicit choice; without one the candidate is
        # judged with the channel its merchant implies, like a stored row.
        tags = {channel} if channel in CHANNELS else set()
        if kwargs.get("no_benefit"):
            tags.add(TAG_NO_BENEFIT)
        candidate = Transaction(
            id=f"quote-{slug}",
            occurred_at=at,
            amount=float(amount),
            merchant=merchant,
            card_slug=slug,
            currency=currency,
            foreign=foreign,
            krw_amount=conversion.krw_amount if conversion else None,
            exchange_rate=conversion.rate if conversion else None,
            exchange_rate_source=conversion.source if conversion else None,
            krw_base_amount=conversion.base_krw_amount if conversion else None,
            fx_markup_pct=conversion.markup_pct if conversion else None,
            categories=categories.with_overseas(
                categories.resolve(merchant, profile.category_overrides),
                currency=currency,
                foreign=foreign,
                merchant=merchant,
                overrides=profile.category_overrides,
            ),
            tags=tags,
            raw="",
        )

        return engine.quote(
            profile,
            ledger if len(member_slugs) > 1 else self.ledger(slug),
            candidate,
            dt_util.utcnow(),
            group_transactions=ledger if len(member_slugs) > 1 else None,
            manual_usage=self._group_usage(profile),
            manual_benefit=self._group_benefit(profile),
            conversion=conversion,
        )


async def _async_setup_panel(hass: HomeAssistant) -> None:
    """Register the transaction panel once."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("panel") or "frontend" not in hass.config.components:
        return
    data["panel"] = True

    if "http" in hass.config.components:
        from homeassistant.components.http import StaticPathConfig

        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    "/card_benefit",
                    str(Path(__file__).parent / "frontend"),
                    cache_headers=False,
                )
            ]
        )

    from homeassistant.components import frontend

    frontend.async_register_built_in_panel(
        hass,
        component_name="custom",
        sidebar_title="카드 혜택",
        sidebar_icon="mdi:credit-card",
        frontend_url_path="card-benefit",
        config={
            "_panel_custom": {
                "name": "card-benefit-panel",
                "module_url": f"/card_benefit/panel.js?v={VERSION}",
                "embed_iframe": False,
                "trust_external": False,
            }
        },
        require_admin=False,
    )


def _async_setup_websocket(hass: HomeAssistant) -> None:
    """Register the panel WebSocket commands once."""
    data = hass.data.setdefault(DOMAIN, {})
    if data.get("websocket"):
        return
    data["websocket"] = True
    websocket_api.async_register_command(hass, _ws_cards)
    websocket_api.async_register_command(hass, _ws_overview)
    websocket_api.async_register_command(hass, _ws_transactions)
    websocket_api.async_register_command(hass, _ws_update_transaction)
    websocket_api.async_register_command(hass, _ws_set_service_benefit)
    websocket_api.async_register_command(hass, _ws_reset_spend_adjustment)
    websocket_api.async_register_command(hass, _ws_parse_message)
    websocket_api.async_register_command(hass, _ws_preview_message)
    websocket_api.async_register_command(hass, _ws_add_transaction)
    websocket_api.async_register_command(hass, _ws_remove_transaction)
    websocket_api.async_register_command(hass, _ws_quote)
    websocket_api.async_register_command(hass, _ws_unparsed_logs)
    websocket_api.async_register_command(hass, _ws_clear_unparsed_logs)
    websocket_api.async_register_command(hass, _ws_rules)
    websocket_api.async_register_command(hass, _ws_update_rules)


def _runtimes(hass: HomeAssistant) -> list[CardBenefitRuntime]:
    """Return the runtime of every set-up hub."""
    runtimes: list[CardBenefitRuntime] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        runtime = getattr(entry, "runtime_data", None)
        if runtime is not None:
            runtimes.append(runtime)
    return runtimes


def _merged_profiles(
    runtimes: Iterable[CardBenefitRuntime],
) -> dict[str, CardProfile]:
    """Return the cards of every hub as one collection."""
    profiles: dict[str, CardProfile] = {}
    for runtime in runtimes:
        for slug, profile in runtime.profiles.items():
            profiles.setdefault(slug, profile)
    return profiles


def _owner(
    runtimes: Iterable[CardBenefitRuntime], slug: str
) -> CardBenefitRuntime | None:
    """Return the hub that owns a card."""
    for runtime in runtimes:
        if slug in runtime.profiles:
            return runtime
    return None


@websocket_api.websocket_command({vol.Required("type"): "card_benefit/cards"})
@websocket_api.async_response
async def _ws_cards(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """Return the configured cards, shared groups and editable labels."""
    cards: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    labels: dict[str, str] = {
        category: categories.display_name(category)
        for category in categories.CATEGORY_NAMES
    }

    runtimes = _runtimes(hass)
    profiles = _merged_profiles(runtimes)
    order = [slug for runtime in runtimes for slug in runtime.profiles]

    for screen in ui_data.screen_entries(profiles, order=order):
        owner = _owner(runtimes, screen["slug"])
        entry_id = None if owner is None else owner.entry.entry_id
        groups.append({**screen, "entry": entry_id})
    for slug, profile in profiles.items():
        cards.append(
            {
                "slug": slug,
                "name": profile.name,
                "brand": profile.brand,
                "group": (profile.group or "").strip(),
                "primary": ui_data.is_primary(profiles, slug),
            }
        )
        for service in profile.services:
            for area in service.areas:
                for category in area.categories:
                    labels.setdefault(category, categories.display_name(category))
        for category in profile.category_overrides:
            labels.setdefault(category, categories.display_name(category))

    connection.send_result(
        msg["id"],
        {
            "cards": cards,
            "groups": groups,
            # Every category list in the panel follows the Korean label order.
            "categories": [
                {"id": key, "name": value}
                for key, value in categories.sorted_names(labels)
            ],
            "channels": CHANNELS,
            "flags": sorted(FLAG_TAGS),
        },
    )


@websocket_api.websocket_command({vol.Required("type"): "card_benefit/overview"})
@websocket_api.async_response
async def _ws_overview(
    hass: HomeAssistant, connection, msg: dict[str, Any]
) -> None:
    """Return the evaluated status of one screen per card or shared group."""
    cards: list[dict[str, Any]] = []
    runtimes = _runtimes(hass)
    profiles = _merged_profiles(runtimes)
    order = [slug for runtime in runtimes for slug in runtime.profiles]

    for slug in order:
        profile = profiles[slug]
        # Family cards share one evaluated state, so the group is shown once,
        # through the card whose rules represent it.
        if not ui_data.is_primary(profiles, slug):
            continue
        runtime = _owner(runtimes, slug)
        if runtime is None:
            continue
        state = runtime.state(slug)
        if state is None:
            continue
        data = state.as_dict()
        members = ui_data.group_members(profiles, slug)
        member_rows = [
            {
                "slug": member,
                "name": profiles[member].name,
                "ledger_count": len(runtime.ledger(member)),
            }
            for member in members
        ]
        ledger = [
            transaction
            for member in members
            for transaction in runtime.ledger(member)
        ]
        manual_usage = runtime._group_usage(profile)
        for service_id, service_data in data["services"].items():
            if service_data.get("manual_discount", 0) <= 0:
                continue
            suggestion = engine.suggest_assignments(
                profile,
                ledger,
                dt_util.utcnow(),
                service_id,
                service_data["discount"],
                manual_usage=manual_usage,
            )
            service_data["suggestions"] = suggestion["suggestions"]
            service_data["suggestion_difference"] = (
                suggestion["suggestions"][0]["difference"]
                if suggestion["suggestions"]
                else suggestion["difference"]
            )
        last = data.get("last_transaction")
        if last is not None:
            benefit = next(
                (
                    item
                    for item in state.discounts
                    if item["transaction_id"] == last["id"]
                ),
                None,
            )
            if benefit is not None:
                last["benefit"] = float(benefit["discount"])
                last["benefit_area_name"] = benefit.get("area_name")
        unparsed = 0
        no_match = 0
        for member in members:
            member_runtime = _owner(runtimes, member)
            if member_runtime is not None:
                unparsed += member_runtime.unparsed.get(member, 0)
                no_match += member_runtime.no_match

        # The panel offers to classify the rows that earned no category yet,
        # so the count is taken over the period the card is evaluated in.
        tz = profile.timezone or dt_util.DEFAULT_TIME_ZONE
        period = periods.current_period(
            dt_util.utcnow(),
            tz,
            reset_basis=profile.reset_basis,
            billing_day=profile.billing_day,
        )
        uncategorized = 0
        for transaction in ledger:
            if "adjustment" in transaction.tags:
                continue
            if not transaction.counts_discount:
                continue
            if not period.contains(periods.local_date(transaction.occurred_at, tz)):
                continue
            if not engine.effective_categories(profile, transaction):
                uncategorized += 1

        data.update(
            {
                "slug": slug,
                "name": profile.name,
                "brand": profile.brand,
                "group": (profile.group or "").strip(),
                "shared": len(members) > 1,
                "members": member_rows,
                "ledger_count": len(ledger),
                "unparsed": unparsed,
                "unparsed_no_match": no_match,
                "uncategorized": uncategorized,
                "period_key": period.key,
            }
        )
        for member in members:
            member_runtime = _owner(runtimes, member)
            error = (
                None
                if member_runtime is None
                else member_runtime.last_errors.get(member)
            )
            if error:
                data["last_error"] = error
                data["last_error_card"] = profiles[member].name
                break
        cards.append(data)
    connection.send_result(msg["id"], {"cards": cards})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/transactions",
        vol.Required("card"): cv.string,
        vol.Optional("month"): cv.string,
    }
)
@websocket_api.async_response
async def _ws_transactions(
    hass: HomeAssistant, connection, msg: dict[str, Any]
) -> None:
    """Return the ledger of a card or its shared group, newest first.

    ``month`` (``YYYY-MM``) narrows the rows to one calendar month in card
    time and defaults to the current month; the answer also lists the months
    that hold rows so the panel can move between them.
    """
    try:
        runtime = _resolve(hass, msg["card"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return

    profiles = _merged_profiles(_runtimes(hass))
    profile = profiles[msg["card"]]
    members = ui_data.group_members(profiles, msg["card"])
    tz = profile.timezone or dt_util.DEFAULT_TIME_ZONE
    transactions = sorted(
        (
            transaction
            for member in members
            for transaction in runtime.ledger(member)
        ),
        key=lambda transaction: (transaction.occurred_at, transaction.id),
        reverse=True,
    )

    def month_of(transaction: Transaction) -> str:
        return periods.month_key(periods.local_date(transaction.occurred_at, tz))

    current = periods.month_key(periods.local_date(dt_util.utcnow(), tz))
    months = {month_of(transaction) for transaction in transactions}
    months.add(current)
    available = sorted(months, reverse=True)
    requested = str(msg.get("month") or "").strip()[:7]
    month = requested or current
    visible = [
        transaction for transaction in transactions if month_of(transaction) == month
    ]

    try:
        benefits = runtime.benefit_index(msg["card"])
    except Exception:  # noqa: BLE001 - never break the panel
        _LOGGER.exception(
            "Failed to evaluate the transactions of %s", msg["card"]
        )
        benefits = {}
    items: list[dict[str, Any]] = []
    stats = {"count": len(visible), "uncategorized": 0, "zero_benefit": 0}
    for transaction in visible:
        data = transaction.to_dict()
        # A foreign charge is classified as overseas while it is evaluated, so
        # the editor shows the same category the benefit used.
        effective = engine.effective_categories(profile, transaction)
        data["categories"] = list(effective)
        owner = profiles.get(transaction.card_slug, profile)
        data["card_name"] = owner.name
        benefit = benefits.get(transaction.id)
        data["benefit"] = float(benefit["discount"]) if benefit else 0.0
        data["benefit_base"] = (
            float(benefit.get("eligible", 0.0)) if benefit else 0.0
        )
        # A confirmed benefit is the card's real amount; without one the row
        # still shows the estimate and the rate that produced it, so the panel
        # can turn a charge into a benefit and back.
        data["confirmed_benefit"] = transaction.confirmed_benefit
        data["benefit_confirmed"] = transaction.confirmed_benefit is not None
        data["applied_rate"] = float(benefit.get("rate", 0.0)) if benefit else 0.0
        if benefit:
            data["benefit_area"] = benefit.get("area")
            data["benefit_area_name"] = benefit.get("area_name")
            data["benefit_service"] = benefit.get("service")
        if "adjustment" not in transaction.tags:
            if not data["categories"]:
                stats["uncategorized"] += 1
            if not data["benefit"]:
                stats["zero_benefit"] += 1
        items.append(data)
    connection.send_result(
        msg["id"],
        {
            "transactions": items,
            "month": month,
            "months": available,
            "current_month": current,
            "stats": stats,
            "shared": len(members) > 1,
            "members": [
                {
                    "slug": member,
                    "name": profiles[member].name,
                }
                for member in members
            ],
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/rules",
        vol.Required("card"): cv.string,
    }
)
@websocket_api.async_response
async def _ws_rules(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """Return the editable advanced rules of a card."""
    try:
        runtime = _resolve(hass, msg["card"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return

    subentry = runtime.subentry(msg["card"])
    if subentry is None:
        connection.send_error(msg["id"], "not_found", "Card not found")
        return
    advanced = presets.advanced_from_data(dict(subentry.data))
    learned = runtime.learned_category_overrides(msg["card"])
    if learned:
        overrides = dict(advanced.get("category_overrides") or {})
        for category, keywords in learned.items():
            merged = list(overrides.get(category, []))
            for keyword in keywords:
                if keyword not in merged:
                    merged.append(keyword)
            overrides[category] = merged
        advanced["category_overrides"] = overrides
    profile = runtime.profiles[msg["card"]]

    connection.send_result(
        msg["id"],
        {
            "rules": advanced,
            "card": {
                "template_id": subentry.data.get(
                    CONF_TEMPLATE_ID, presets.TEMPLATE_SHINHAN
                ),
                "template": subentry.data.get(CONF_TEMPLATE) or "",
                "detect_keywords": list(
                    subentry.data.get(CONF_DETECT_KEYWORDS) or []
                ),
                "exclude_keywords": list(
                    subentry.data.get(CONF_EXCLUDE_KEYWORDS) or []
                ),
                "fx_markup_pct": profile.fx_markup_pct,
            },
            "templates": [
                {"id": key, "name": value.get("name", key)}
                for key, value in presets.TEMPLATES.items()
            ],
            "services": [
                {
                    "id": service.id,
                    "name": service.name,
                    "areas": [
                        {"id": area.id, "name": area.name}
                        for area in service.areas
                    ],
                }
                for service in profile.services
            ],
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/update_rules",
        vol.Required("card"): cv.string,
        vol.Required("rules"): dict,
        vol.Optional("settings"): dict,
    }
)
@websocket_api.async_response
async def _ws_update_rules(
    hass: HomeAssistant, connection, msg: dict[str, Any]
) -> None:
    """Replace the advanced rules of a card from the panel."""
    try:
        runtime = _resolve(hass, msg["card"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return

    try:
        updated = await runtime.async_set_rules(
            msg["card"], msg["rules"], msg.get("settings")
        )
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "invalid_rules", str(err))
        return
    if not updated:
        connection.send_error(msg["id"], "not_found", "Card not found")
        return
    connection.send_result(msg["id"], {"updated": True})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/update_transaction",
        vol.Required("card"): cv.string,
        vol.Required("transaction_id"): cv.string,
        vol.Optional("channel"): vol.In(CHANNELS),
        vol.Optional("tags"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("categories"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("amount"): vol.Coerce(float),
        vol.Optional("krw_amount"): vol.Coerce(float),
        vol.Optional("at"): cv.string,
        vol.Optional("confirmed_benefit"): vol.Any(None, vol.Coerce(float)),
        vol.Optional("recalculate_krw"): cv.boolean,
        vol.Optional("confirm_benefit_from_krw"): cv.boolean,
        vol.Optional("reset_benefit_confirmation"): cv.boolean,
    }
)
@websocket_api.async_response
async def _ws_update_transaction(
    hass: HomeAssistant, connection, msg: dict[str, Any]
) -> None:
    """Replace the editable fields of one transaction."""
    try:
        runtime = _resolve(hass, msg["card"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return

    try:
        updated = await runtime.async_update_transaction(
            msg["card"],
            msg["transaction_id"],
            channel=msg.get("channel"),
            tags=msg.get("tags"),
            categories=msg.get("categories"),
            amount=msg.get("amount"),
            krw_amount=msg.get("krw_amount"),
            occurred_at=_msg_datetime(msg.get("at")),
            confirmed_benefit=msg.get("confirmed_benefit", _UNSET),
            recalculate_krw=bool(msg.get("recalculate_krw")),
            confirm_benefit_from_krw=bool(msg.get("confirm_benefit_from_krw")),
            reset_benefit_confirmation=bool(msg.get("reset_benefit_confirmation")),
        )
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "invalid_transaction", str(err))
        return
    if not updated:
        connection.send_error(msg["id"], "not_found", "Transaction not found")
        return
    connection.send_result(msg["id"], updated)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/set_service_benefit",
        vol.Required("card"): cv.string,
        vol.Required("service"): cv.string,
        vol.Optional("amount"): vol.Coerce(float),
        vol.Optional("reset"): cv.boolean,
    }
)
@websocket_api.async_response
async def _ws_set_service_benefit(
    hass: HomeAssistant, connection, msg: dict[str, Any]
) -> None:
    """Correct or clear the benefit offset of one service from the panel."""
    try:
        runtime = _resolve(hass, msg["card"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return

    try:
        result = await runtime.async_set_service_benefit_offset(
            msg["card"],
            msg["service"],
            msg.get("amount"),
            reset=bool(msg.get("reset")),
        )
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "invalid_benefit", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/reset_spend_adjustment",
        vol.Required("card"): cv.string,
        vol.Optional("month"): cv.string,
    }
)
@websocket_api.async_response
async def _ws_reset_spend_adjustment(
    hass: HomeAssistant, connection, msg: dict[str, Any]
) -> None:
    """Clear the previous-month spend corrections of a card or group."""
    try:
        runtime = _resolve(hass, msg["card"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return

    try:
        removed = await runtime.async_reset_spend_adjustment(
            msg["card"], msg.get("month")
        )
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "invalid_month", str(err))
        return
    connection.send_result(
        msg["id"], {"removed": removed, "cleared": removed > 0}
    )


def _msg_datetime(value: Any) -> datetime | None:
    """Read a datetime from a WebSocket message or service data."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return dt_util.parse_datetime(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return _parse_post_time(value)
    return None


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/parse_message",
        vol.Required("card"): cv.string,
        vol.Required("message"): cv.string,
        vol.Optional("posted_at"): cv.string,
        vol.Optional("save", default=True): cv.boolean,
    }
)
@websocket_api.async_response
async def _ws_parse_message(
    hass: HomeAssistant, connection, msg: dict[str, Any]
) -> None:
    """Parse a pasted notification, optionally storing it."""
    try:
        runtime = _resolve(hass, msg["card"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return
    parsed = await runtime.async_parse_message(
        msg["card"],
        msg["message"],
        posted_at=_msg_datetime(msg.get("posted_at")),
        save=msg.get("save", True),
    )
    connection.send_result(
        msg["id"],
        {"saved": parsed.ok and msg.get("save", True), **parsed.as_dict()},
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/preview_message",
        vol.Required("card"): cv.string,
        vol.Required("message"): cv.string,
        vol.Optional("posted_at"): cv.string,
    }
)
@websocket_api.async_response
async def _ws_preview_message(
    hass: HomeAssistant, connection, msg: dict[str, Any]
) -> None:
    """Parse a notification without saving it and quote its benefit."""
    try:
        runtime = _resolve(hass, msg["card"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return
    posted_at = _msg_datetime(msg.get("posted_at")) or dt_util.utcnow()
    parsed = await runtime.async_parse_message(
        msg["card"], msg["message"], posted_at=posted_at, save=False
    )
    result: dict[str, Any] = {
        "parsed": parsed.as_dict(),
        "matched": parsed.matched,
        "ok": parsed.ok,
    }
    if parsed.matched and parsed.error is None and parsed.amount > 0:
        try:
            result["quote"] = runtime.async_quote(
                msg["card"],
                parsed.amount,
                parsed.merchant or "",
                channel=parsed.channel,
                at=parsed.occurred_at or posted_at,
                currency=parsed.currency,
                foreign=parsed.foreign,
            )
        except Exception:  # noqa: BLE001 - a quote must not hide the preview
            _LOGGER.exception("Failed to quote the preview of %s", msg["card"])
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/add_transaction",
        vol.Required("card"): cv.string,
        vol.Required("merchant"): cv.string,
        vol.Required("amount"): vol.Coerce(float),
        vol.Optional("at"): cv.string,
        vol.Optional("channel"): vol.In(CHANNELS),
        vol.Optional("tags"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("categories"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("kind"): cv.string,
        vol.Optional("installment_months"): vol.Coerce(int),
        vol.Optional("currency"): cv.string,
        vol.Optional("krw_amount"): vol.Coerce(float),
        vol.Optional("memo"): cv.string,
    }
)
@websocket_api.async_response
async def _ws_add_transaction(
    hass: HomeAssistant, connection, msg: dict[str, Any]
) -> None:
    """Add a missing transaction that the user typed in."""
    try:
        runtime = _resolve(hass, msg["card"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return
    try:
        transaction = await runtime.async_add_manual_transaction(
            msg["card"],
            amount=msg["amount"],
            merchant=msg["merchant"],
            occurred_at=_msg_datetime(msg.get("at")),
            channel=msg.get("channel"),
            tags=msg.get("tags"),
            category_ids=msg.get("categories"),
            kind=msg.get("kind"),
            installment_months=msg.get("installment_months"),
            currency=msg.get("currency") or "KRW",
            krw_amount=msg.get("krw_amount"),
            memo=msg.get("memo"),
        )
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "invalid_transaction", str(err))
        return
    connection.send_result(
        msg["id"], {"added": True, "transaction": transaction.to_dict()}
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/remove_transaction",
        vol.Required("card"): cv.string,
        vol.Required("transaction_id"): cv.string,
    }
)
@websocket_api.async_response
async def _ws_remove_transaction(
    hass: HomeAssistant, connection, msg: dict[str, Any]
) -> None:
    """Delete one transaction from the ledger of its card."""
    try:
        runtime = _resolve(hass, msg["card"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return
    removed = await runtime.async_remove_transaction(
        msg["card"], msg["transaction_id"]
    )
    if not removed:
        connection.send_error(msg["id"], "not_found", "Transaction not found")
        return
    connection.send_result(msg["id"], {"removed": True})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/quote",
        **QUOTE_FIELDS,
    }
)
@websocket_api.async_response
async def _ws_quote(hass: HomeAssistant, connection, msg: dict[str, Any]) -> None:
    """Return the expected discount of a purchase before paying."""
    try:
        runtime = _resolve(hass, msg["card"])
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "not_found", str(err))
        return
    try:
        result = runtime.async_quote(
            msg["card"],
            msg["amount"],
            msg["merchant"],
            channel=msg.get("channel"),
            at=_msg_datetime(msg.get("at")),
            currency=msg.get("currency"),
            foreign=msg.get("foreign"),
            krw_amount=msg.get("krw_amount"),
            markup_pct=msg.get("markup_pct"),
            no_benefit=msg.get("no_benefit"),
        )
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "invalid_quote", str(err))
        return
    connection.send_result(msg["id"], result)


def _log_runtimes(
    hass: HomeAssistant, card: str | None
) -> list[CardBenefitRuntime]:
    """Return the hubs whose logs belong to a card or to every hub."""
    runtimes = _runtimes(hass)
    if not card:
        return runtimes
    profiles = _merged_profiles(runtimes)
    if card not in profiles:
        return []
    owners: list[CardBenefitRuntime] = []
    for member in ui_data.group_members(profiles, card):
        runtime = _owner(runtimes, member)
        if runtime is not None and runtime not in owners:
            owners.append(runtime)
    return owners


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/unparsed_logs",
        vol.Optional("card"): cv.string,
    }
)
@websocket_api.async_response
async def _ws_unparsed_logs(
    hass: HomeAssistant, connection, msg: dict[str, Any]
) -> None:
    """Return the recent notifications that were not stored in a ledger."""
    runtimes = _runtimes(hass)
    profiles = _merged_profiles(runtimes)
    card = msg.get("card")
    members: set[str] | None = None
    if card:
        if card not in profiles:
            connection.send_error(msg["id"], "not_found", f"Unknown card: {card}")
            return
        members = set(ui_data.group_members(profiles, card))

    entries: list[dict[str, Any]] = []
    for runtime in _log_runtimes(hass, card):
        for entry in runtime.unparsed_logs():
            entry_card = entry.get("card")
            # A notification that matched no card cannot be attributed to a
            # group, so it is offered wherever the log is opened.
            if members is not None and entry_card and entry_card not in members:
                continue
            data = dict(entry)
            data["card_name"] = (
                profiles[entry_card].name if entry_card in profiles else None
            )
            entries.append(data)

    entries.sort(key=lambda item: str(item.get("recorded_at") or ""), reverse=True)
    entries = entries[:UNPARSED_LOG_LIMIT]
    connection.send_result(
        msg["id"],
        {
            "logs": entries,
            "count": len(entries),
            "no_match": sum(runtime.no_match for runtime in _log_runtimes(hass, card)),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "card_benefit/clear_unparsed_logs",
        vol.Optional("card"): cv.string,
    }
)
@websocket_api.async_response
async def _ws_clear_unparsed_logs(
    hass: HomeAssistant, connection, msg: dict[str, Any]
) -> None:
    """Clear the ignored-notification log of one screen or of every hub."""
    runtimes = _log_runtimes(hass, msg.get("card"))
    for runtime in runtimes:
        runtime.async_clear_unparsed_logs()
    connection.send_result(msg["id"], {"cleared": len(runtimes)})


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a card benefit config entry."""
    await _async_setup_panel(hass)
    _async_setup_websocket(hass)

    registry = _async_registry(hass)
    runtime = CardBenefitRuntime(hass, entry, registry)
    # Join the registry before loading, so a group that spans hubs is
    # evaluated with this entry's cards as soon as they exist.
    registry.async_register(runtime)
    try:
        await runtime.async_setup()
    except Exception:
        registry.async_unregister(runtime)
        raise
    await async_setup_services(hass)

    entry.runtime_data = runtime
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a card benefit config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        runtime: CardBenefitRuntime | None = getattr(entry, "runtime_data", None)
        if runtime is not None:
            runtime.async_shutdown()
            registry = hass.data.get(DOMAIN, {}).get("registry")
            if isinstance(registry, CardBenefitRegistry):
                # The remaining hubs take their groups back to their own cards.
                registry.async_unregister(runtime)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the stored ledger of a deleted config entry."""
    await CardBenefitStore(hass, entry.entry_id).async_remove()


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the integration when options or a card subentry change."""
    await hass.config_entries.async_reload(entry.entry_id)


def _async_registry(hass: HomeAssistant) -> CardBenefitRegistry:
    """Return the registry shared by every set-up hub."""
    data = hass.data.setdefault(DOMAIN, {})
    registry = data.get("registry")
    if not isinstance(registry, CardBenefitRegistry):
        registry = CardBenefitRegistry(hass)
        data["registry"] = registry
    return registry


def _resolve(hass: HomeAssistant, card: str) -> CardBenefitRuntime:
    """Return the runtime that owns a card slug."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        runtime = getattr(entry, "runtime_data", None)
        if runtime is not None and card in runtime.profiles:
            return runtime
    raise HomeAssistantError(f"Unknown card: {card}")


async def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration services once."""
    if hass.services.has_service(DOMAIN, "parse_message"):
        return

    async def _parse_message(call: ServiceCall) -> dict[str, Any]:
        runtime = _resolve(hass, call.data["card"])
        posted_at = call.data.get("posted_at")
        parsed = await runtime.async_parse_message(
            call.data["card"],
            call.data["message"],
            posted_at=posted_at,
            save=call.data.get("save", True),
        )
        return {"saved": parsed.ok, **parsed.as_dict()}

    async def _tag_transaction(call: ServiceCall) -> None:
        runtime = _resolve(hass, call.data["card"])
        if not await runtime.async_tag_transaction(
            call.data["card"], call.data["transaction_id"], call.data["tags"]
        ):
            raise HomeAssistantError("Transaction not found")

    async def _remove_transaction(call: ServiceCall) -> None:
        runtime = _resolve(hass, call.data["card"])
        if not await runtime.async_remove_transaction(
            call.data["card"], call.data["transaction_id"]
        ):
            raise HomeAssistantError("Transaction not found")

    async def _update_transaction(call: ServiceCall) -> None:
        runtime = _resolve(hass, call.data["card"])
        if not await runtime.async_update_transaction(
            call.data["card"],
            call.data["transaction_id"],
            amount=call.data.get("amount"),
            krw_amount=call.data.get("krw_amount"),
            occurred_at=call.data.get("at"),
            channel=call.data.get("channel"),
            tags=call.data.get("tags"),
            categories=call.data.get("categories"),
            confirmed_benefit=call.data.get("confirmed_benefit", _UNSET),
            recalculate_krw=bool(call.data.get("recalculate_krw")),
            confirm_benefit_from_krw=bool(
                call.data.get("confirm_benefit_from_krw")
            ),
            reset_benefit_confirmation=bool(
                call.data.get("reset_benefit_confirmation")
            ),
        ):
            raise HomeAssistantError("Transaction not found")

    async def _adjust_spend(call: ServiceCall) -> None:
        runtime = _resolve(hass, call.data["card"])
        await runtime.async_adjust_spend(
            call.data["card"],
            call.data["amount"],
            call.data.get("month"),
            call.data.get("reason"),
        )

    async def _add_transaction(call: ServiceCall) -> dict[str, Any]:
        runtime = _resolve(hass, call.data["card"])
        transaction = await runtime.async_add_manual_transaction(
            call.data["card"],
            amount=call.data["amount"],
            merchant=call.data["merchant"],
            occurred_at=call.data.get("at"),
            channel=call.data.get("channel"),
            tags=call.data.get("tags"),
            category_ids=call.data.get("categories"),
            kind=call.data.get("kind"),
            installment_months=call.data.get("installment_months"),
            currency=call.data.get("currency") or "KRW",
            krw_amount=call.data.get("krw_amount"),
            memo=call.data.get("memo"),
        )
        return {"added": True, "transaction": transaction.to_dict()}

    async def _quote(call: ServiceCall) -> dict[str, Any]:
        runtime = _resolve(hass, call.data["card"])
        return runtime.async_quote(
            call.data["card"],
            call.data["amount"],
            call.data["merchant"],
            channel=call.data.get("channel"),
            at=call.data.get("at"),
            currency=call.data.get("currency"),
            foreign=call.data.get("foreign"),
            krw_amount=call.data.get("krw_amount"),
            markup_pct=call.data.get("markup_pct"),
            no_benefit=call.data.get("no_benefit"),
        )

    async def _test_template(call: ServiceCall) -> dict[str, Any]:
        template = call.data.get("template")
        card = call.data.get("card")
        if template:
            validation = parser.validate_template(template)
        else:
            validation = {"valid": True, "error": None, "groups": []}

        if card:
            runtime = _resolve(hass, card)
            profile = runtime.profiles[card]
            result = parser.parse_message(
                call.data["message"],
                template=template,
                template_id=profile.template_id,
                overrides=profile.category_overrides,
                posted_at=dt_util.utcnow(),
                tz=dt_util.DEFAULT_TIME_ZONE,
                markup_pct=profile.fx_markup_pct,
            )
        else:
            result = parser.parse_message(
                call.data["message"],
                template=template,
                posted_at=dt_util.utcnow(),
                tz=dt_util.DEFAULT_TIME_ZONE,
            )

        return {"template": validation, "parsed": result.as_dict()}

    hass.services.async_register(
        DOMAIN,
        "parse_message",
        _parse_message,
        schema=PARSE_MESSAGE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, "tag_transaction", _tag_transaction, schema=TAG_TRANSACTION_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        "remove_transaction",
        _remove_transaction,
        schema=REMOVE_TRANSACTION_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN,
        "update_transaction",
        _update_transaction,
        schema=UPDATE_TRANSACTION_SCHEMA,
    )
    hass.services.async_register(
        DOMAIN, "adjust_spend", _adjust_spend, schema=ADJUST_SPEND_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        "add_transaction",
        _add_transaction,
        schema=ADD_TRANSACTION_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "quote",
        _quote,
        schema=QUOTE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "test_template",
        _test_template,
        schema=TEST_TEMPLATE_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
