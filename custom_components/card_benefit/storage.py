"""Persist parsed transactions with Home Assistant storage."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN, STORAGE_VERSION, UNPARSED_LOG_LIMIT
from .models import Transaction
from .profile import KST

FINGERPRINT_LIMIT = 200


def fingerprint(post_time: str | None, title: str | None, message: str | None) -> str:
    """Return a stable fingerprint for a phone notification."""
    payload = json.dumps(
        [post_time or "", title or "", message or ""],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


class CardBenefitStore:
    """The integration ledger: transactions per card plus notification hashes."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._store = Store[dict[str, Any]](
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}"
        )
        self.data: dict[str, Any] = {
            "version": STORAGE_VERSION,
            "cards": {},
            "fingerprints": [],
            "usage": {},
            "benefit": {},
            "category_overrides": {},
            "unparsed_logs": [],
        }

    async def async_load(self) -> None:
        """Load the ledger from disk."""
        stored = await self._store.async_load()
        if not isinstance(stored, dict):
            return

        cards = stored.get("cards")
        if isinstance(cards, dict):
            self.data["cards"] = cards

        fingerprints = stored.get("fingerprints")
        if isinstance(fingerprints, list):
            self.data["fingerprints"] = [str(item) for item in fingerprints][
                -FINGERPRINT_LIMIT:
            ]

        usage = stored.get("usage")
        if isinstance(usage, dict):
            self.data["usage"] = usage

        benefit = stored.get("benefit")
        if isinstance(benefit, dict):
            self.data["benefit"] = benefit

        overrides = stored.get("category_overrides")
        if isinstance(overrides, dict):
            self.data["category_overrides"] = overrides

        logs = stored.get("unparsed_logs")
        if isinstance(logs, list):
            self.data["unparsed_logs"] = [
                dict(item) for item in logs if isinstance(item, dict)
            ][-UNPARSED_LOG_LIMIT:]

    def async_save(self) -> None:
        """Schedule a debounced save of the ledger."""
        self._store.async_delay_save(lambda: self.data, 1)

    async def async_remove(self) -> None:
        """Remove the stored ledger."""
        await self._store.async_remove()

    def transactions(self, slug: str) -> list[Transaction]:
        """Return the stored transactions of a card."""
        raw = self.data["cards"].get(slug)
        items = raw.get("transactions") if isinstance(raw, dict) else None
        if not isinstance(items, list):
            return []

        transactions: list[Transaction] = []
        for item in items:
            if not isinstance(item, dict):
                continue

            data = dict(item)
            occurred = data.get("occurred_at")
            if isinstance(occurred, str):
                try:
                    moment = datetime.fromisoformat(occurred)
                except ValueError:
                    pass
                else:
                    if (
                        moment.tzinfo is not None
                        and moment.utcoffset() == timedelta(0)
                    ):
                        if data.get("manual"):
                            # A manual row's UTC value is a real instant sent
                            # by the panel, so convert it to card time instead
                            # of relabelling the wall clock.
                            data["occurred_at"] = moment.astimezone(KST).isoformat()
                        else:
                            # Older versions attached the UTC notification
                            # offset to the Korean wall-clock time in the
                            # message. Keep that wall time and read it as KST.
                            data["occurred_at"] = moment.replace(
                                tzinfo=KST
                            ).isoformat()

            try:
                transactions.append(Transaction.from_dict(data))
            except (KeyError, TypeError, ValueError):
                continue
        return transactions

    def set_transactions(self, slug: str, transactions: list[Transaction]) -> None:
        """Store the transactions of a card."""
        entry = self.data["cards"].setdefault(slug, {})
        entry["transactions"] = [transaction.to_dict() for transaction in transactions]

    def usage(self, slug: str, period_key: str) -> dict[str, float]:
        """Return the manual service usage offsets of a period."""
        raw = self.data["usage"].get(slug)
        if not isinstance(raw, dict):
            return {}
        values = raw.get(period_key)
        if not isinstance(values, dict):
            return {}

        usage: dict[str, float] = {}
        for service_id, amount in values.items():
            if isinstance(amount, (int, float)):
                usage[str(service_id)] = float(amount)
        return usage

    def set_usage(
        self, slug: str, period_key: str, service_id: str, amount: float
    ) -> None:
        """Store a manual service usage offset, keeping recent periods."""
        slug_usage = self.data["usage"].setdefault(slug, {})
        values = slug_usage.setdefault(period_key, {})
        if amount > 0:
            values[service_id] = float(amount)
        else:
            values.pop(service_id, None)
        if not values:
            slug_usage.pop(period_key, None)
        for key in sorted(slug_usage)[:-13]:
            slug_usage.pop(key, None)

    def benefit(self, slug: str, period_key: str) -> dict[str, float]:
        """Return the manual service benefit offsets of a period."""
        raw = self.data["benefit"].get(slug)
        if not isinstance(raw, dict):
            return {}
        values = raw.get(period_key)
        if not isinstance(values, dict):
            return {}

        benefit: dict[str, float] = {}
        for service_id, amount in values.items():
            if isinstance(amount, (int, float)):
                benefit[str(service_id)] = float(amount)
        return benefit

    def set_benefit(
        self, slug: str, period_key: str, service_id: str, amount: float
    ) -> None:
        """Store a signed service benefit offset, keeping recent periods."""
        slug_benefit = self.data["benefit"].setdefault(slug, {})
        values = slug_benefit.setdefault(period_key, {})
        if amount:
            values[service_id] = float(amount)
        else:
            values.pop(service_id, None)
        if not values:
            slug_benefit.pop(period_key, None)
        for key in sorted(slug_benefit)[:-13]:
            slug_benefit.pop(key, None)

    def category_overrides(self, slug: str) -> dict[str, list[str]]:
        """Return the learned merchant-to-category mappings of a card."""
        raw = self.data["category_overrides"].get(slug)
        if not isinstance(raw, dict):
            return {}

        overrides: dict[str, list[str]] = {}
        for category, keywords in raw.items():
            if not isinstance(keywords, list):
                continue
            values = [str(item) for item in keywords if str(item).strip()]
            if values:
                overrides[str(category)] = values
        return overrides

    def learn_category(self, slug: str, category: str, merchant: str) -> None:
        """Map a merchant to a category, replacing its learned mappings."""
        keyword = merchant.strip()
        if not keyword:
            return
        self.forget_category(slug, keyword)
        if not category:
            return

        overrides = self.category_overrides(slug)
        values = [item for item in overrides.get(category, []) if item.strip()]
        values.append(keyword)
        overrides[category] = values
        self.data["category_overrides"][slug] = overrides

    def forget_category(self, slug: str, merchant: str) -> None:
        """Drop every learned mapping of a merchant, keeping other keywords."""
        keyword = merchant.strip()
        if not keyword:
            return
        raw = self.data["category_overrides"].get(slug)
        if not isinstance(raw, dict):
            return

        folded = keyword.casefold()
        overrides: dict[str, list[str]] = {}
        for category, keywords in raw.items():
            if not isinstance(keywords, list):
                continue
            remaining = [
                str(item)
                for item in keywords
                if str(item).strip() and str(item).casefold() != folded
            ]
            if remaining:
                overrides[str(category)] = remaining
        if overrides:
            self.data["category_overrides"][slug] = overrides
        else:
            self.data["category_overrides"].pop(slug, None)

    def unparsed_logs(self) -> list[dict[str, Any]]:
        """Return the recent notifications that were not stored in a ledger.

        They are kept oldest first so the newest entry is the last one; the
        panel shows them newest first.
        """
        raw = self.data.get("unparsed_logs")
        if not isinstance(raw, list):
            return []
        return [dict(item) for item in raw if isinstance(item, dict)]

    def add_unparsed_log(self, entry: dict[str, Any]) -> None:
        """Remember an unhandled notification, keeping the buffer bounded."""
        logs = self.unparsed_logs()
        ident = str(entry.get("id") or "")
        if ident:
            logs = [item for item in logs if str(item.get("id") or "") != ident]
        logs.append(dict(entry))
        self.data["unparsed_logs"] = logs[-UNPARSED_LOG_LIMIT:]

    def clear_unparsed_logs(self) -> None:
        """Drop the unhandled notification buffer."""
        self.data["unparsed_logs"] = []

    def has_fingerprint(self, value: str) -> bool:
        """Return True when a notification was already processed."""
        return value in self.data["fingerprints"]

    def add_fingerprint(self, value: str) -> None:
        """Remember a processed notification, keeping the list bounded."""
        fingerprints = self.data["fingerprints"]
        fingerprints.append(value)
        del fingerprints[:-FINGERPRINT_LIMIT]
