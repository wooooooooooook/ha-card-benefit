"""Every active hub, merged so a limit group can span config entries.

One config entry is one notification hub: the companion sensor of one phone.
Cards of different hubs can still be configured with the same ``group`` (a
family card whose notifications arrive on the spouse's phone, for example), and
those cards share one benefit limit, one ledger and one panel screen.  A card's
runtime only knows the cards of its own entry, so group questions are answered
here, over every runtime that is currently set up.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from . import engine, periods, ui_data
from .const import EVENT_LIMIT_REACHED
from .models import CardProfile, Transaction

if TYPE_CHECKING:
    from . import CardBenefitRuntime
    from .storage import CardBenefitStore

_LOGGER = logging.getLogger(__name__)


class CardLookup:
    """Slug lookups that reach into the hub owning the card.

    Powering the runtime and the panel helpers with these lookups keeps the
    group logic in one place: a card of another hub is read from that hub's
    runtime and store instead of this runtime's own.
    """

    profiles: dict[str, CardProfile]
    store: CardBenefitStore
    _registry: CardBenefitRegistry | None = None

    def profile_for(self, slug: str) -> CardProfile | None:
        """Return the profile of a card, wherever its hub is."""
        profile = self.profiles.get(slug)
        if profile is None and self._registry is not None:
            profile = self._registry.profile(slug)
        return profile

    def runtime_for(self, slug: str) -> CardBenefitRuntime:
        """Return the runtime that owns a card, defaulting to this one."""
        if self._registry is not None:
            runtime = self._registry.runtime_for(slug)
            if runtime is not None:
                return runtime
        return self

    def store_for(self, slug: str) -> CardBenefitStore:
        """Return the ledger store that holds a card, defaulting to this one."""
        if self._registry is not None:
            store = self._registry.store(slug)
            if store is not None:
                return store
        return self.store


class CardBenefitRegistry:
    """The runtimes of every set-up hub, queried as one card collection."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.runtimes: list[CardBenefitRuntime] = []
        # States are kept for group leaders only: a shared limit has one
        # evaluated state, which every member card of the group shows.
        self.states: dict[str, engine.CardState] = {}
        self._limit_flags: dict[str, bool] = {}

    # -- registration ---------------------------------------------------

    @callback
    def async_register(self, runtime: CardBenefitRuntime) -> None:
        """Add a hub and merge the categories its cards may have learned."""
        if runtime not in self.runtimes:
            self.runtimes.append(runtime)
        self.async_refresh_categories()

    @callback
    def async_unregister(self, runtime: CardBenefitRuntime) -> None:
        """Remove a hub and bring the remaining groups back to their cards."""
        if runtime not in self.runtimes:
            return
        self.runtimes.remove(runtime)
        # Mappings the removed hub's cards learned must not stay applied to
        # the cards it shared a group with.
        self.async_refresh_categories()
        self.async_recompute()

    # -- card lookups ---------------------------------------------------

    @property
    def profiles(self) -> dict[str, CardProfile]:
        """Return the cards of every hub in configuration order."""
        merged: dict[str, CardProfile] = {}
        for runtime in self.runtimes:
            for slug, profile in runtime.profiles.items():
                merged.setdefault(slug, profile)
        return merged

    def ordered_slugs(self) -> list[str]:
        """Return every card slug, in the order the hubs were configured."""
        slugs: list[str] = []
        for runtime in self.runtimes:
            for slug in runtime.profiles:
                if slug not in slugs:
                    slugs.append(slug)
        return slugs

    def runtime_for(self, slug: str) -> CardBenefitRuntime | None:
        """Return the runtime that owns a card."""
        for runtime in self.runtimes:
            if slug in runtime.profiles:
                return runtime
        return None

    def profile(self, slug: str) -> CardProfile | None:
        """Return the profile of a card of any hub."""
        runtime = self.runtime_for(slug)
        return None if runtime is None else runtime.profiles.get(slug)

    def store(self, slug: str) -> CardBenefitStore | None:
        """Return the ledger store of a card of any hub."""
        runtime = self.runtime_for(slug)
        return None if runtime is None else runtime.store

    def group_members(self, slug: str) -> list[str]:
        """Return every card sharing the limit of the given card."""
        return ui_data.group_members(self.profiles, slug)

    def primary_slug(self, slug: str) -> str:
        """Return the card whose rules stand for the whole group."""
        return ui_data.primary_slug(self.profiles, slug)

    def is_primary(self, slug: str) -> bool:
        """Return True when the card stands for its group in the panel."""
        return self.primary_slug(slug) == slug

    def state(self, slug: str) -> engine.CardState | None:
        """Return the evaluated state shared by the card's group."""
        return self.states.get(self.primary_slug(slug))

    def ledger(self, slug: str) -> list[Transaction]:
        """Return the transactions of a card of any hub."""
        store = self.store(slug)
        return [] if store is None else store.transactions(slug)

    def group_ledger(self, slug: str) -> list[Transaction]:
        """Return the transactions of every card of a group."""
        return [
            transaction
            for member in self.group_members(slug)
            for transaction in self.ledger(member)
        ]

    def usage(self, slug: str, period_key: str) -> dict[str, float]:
        """Return the stored manual usage offsets of a card."""
        store = self.store(slug)
        return {} if store is None else store.usage(slug, period_key)

    def benefit(self, slug: str, period_key: str) -> dict[str, float]:
        """Return the stored manual benefit offsets of a card."""
        store = self.store(slug)
        return {} if store is None else store.benefit(slug, period_key)

    def category_overrides(self, slug: str) -> dict[str, list[str]]:
        """Return the mappings learned by any card of the card's group."""
        merged: dict[str, list[str]] = {}
        for member in self.group_members(slug):
            store = self.store(member)
            if store is None:
                continue
            for category, keywords in store.category_overrides(member).items():
                values = merged.setdefault(category, [])
                folded = {item.casefold() for item in values}
                for keyword in keywords:
                    if keyword.casefold() in folded:
                        continue
                    values.append(keyword)
                    folded.add(keyword.casefold())
        return merged

    # -- group offsets --------------------------------------------------

    @staticmethod
    def _period_key(profile: CardProfile) -> str:
        """Return the current benefit period of a card profile."""
        tz = profile.timezone or dt_util.DEFAULT_TIME_ZONE
        return periods.current_period(
            dt_util.utcnow(),
            tz,
            reset_basis=profile.reset_basis,
            billing_day=profile.billing_day,
        ).key

    def group_usage(self, slug: str) -> dict[str, float]:
        """Return the combined manual usage offsets of a card's group."""
        totals: dict[str, float] = {}
        for member in self.group_members(slug):
            profile = self.profile(member)
            if profile is None:
                continue
            for service_id, amount in self.usage(
                member, self._period_key(profile)
            ).items():
                totals[service_id] = totals.get(service_id, 0.0) + amount
        return totals

    def group_benefit(self, slug: str) -> dict[str, float]:
        """Return the combined manual benefit offsets of a card's group."""
        totals: dict[str, float] = {}
        for member in self.group_members(slug):
            profile = self.profile(member)
            if profile is None:
                continue
            for service_id, amount in self.benefit(
                member, self._period_key(profile)
            ).items():
                totals[service_id] = totals.get(service_id, 0.0) + amount
        return totals

    def period_offsets(
        self, slug: str, period_key: str
    ) -> tuple[dict[str, float], dict[str, float]]:
        """Return the combined offsets of a group for one benefit period."""
        usage: dict[str, float] = {}
        benefit: dict[str, float] = {}
        for member in self.group_members(slug):
            for service_id, amount in self.usage(member, period_key).items():
                usage[service_id] = usage.get(service_id, 0.0) + amount
            for service_id, amount in self.benefit(member, period_key).items():
                benefit[service_id] = benefit.get(service_id, 0.0) + amount
        return usage, benefit

    # -- learned categories ---------------------------------------------

    @callback
    def async_refresh_categories(self, slug: str | None = None) -> None:
        """Rebuild the learned category mappings of every card in a group.

        Learning is stored per card, but a group shares what any of its cards
        learned, so every member profile is merged again from every member's
        store.  Without a slug every profile of every hub is refreshed.
        """
        members = (
            list(self.profiles) if slug is None else self.group_members(slug)
        )
        for member in members:
            runtime = self.runtime_for(member)
            if runtime is None:
                continue
            profile = runtime.profiles.get(member)
            if profile is not None:
                runtime.merge_learned_categories(profile)

    # -- evaluation -----------------------------------------------------

    @callback
    def async_recompute(self, *, notify: bool = True) -> None:
        """Recompute every group of every hub from the combined ledgers."""
        profiles = self.profiles
        now = dt_util.utcnow()
        reached: list[dict[str, Any]] = []
        states: dict[str, engine.CardState] = {}

        for slug in self.ordered_slugs():
            profile = profiles[slug]
            if ui_data.primary_slug(profiles, slug) != slug:
                continue

            try:
                state = engine.evaluate(
                    profile,
                    self.group_ledger(slug),
                    now,
                    manual_usage=self.group_usage(slug),
                    manual_benefit=self.group_benefit(slug),
                )
            except Exception:  # noqa: BLE001 - never break the recorder
                _LOGGER.exception("Failed to evaluate benefits for %s", slug)
                continue

            states[slug] = state
            reached.extend(self._limit_events(slug, state))

        # Replacing the map also drops the states of cards whose hub was
        # unloaded, so the panel never shows a vanished card.
        self.states = states

        if notify:
            for runtime in list(self.runtimes):
                runtime.async_notify_listeners()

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
