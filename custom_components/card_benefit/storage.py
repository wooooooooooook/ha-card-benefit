"""Persist parsed transactions with Home Assistant storage."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN, STORAGE_VERSION
from .models import Transaction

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
            try:
                transactions.append(Transaction.from_dict(item))
            except (KeyError, TypeError, ValueError):
                continue
        return transactions

    def set_transactions(self, slug: str, transactions: list[Transaction]) -> None:
        """Store the transactions of a card."""
        entry = self.data["cards"].setdefault(slug, {})
        entry["transactions"] = [transaction.to_dict() for transaction in transactions]

    def has_fingerprint(self, value: str) -> bool:
        """Return True when a notification was already processed."""
        return value in self.data["fingerprints"]

    def add_fingerprint(self, value: str) -> None:
        """Remember a processed notification, keeping the list bounded."""
        fingerprints = self.data["fingerprints"]
        fingerprints.append(value)
        del fingerprints[:-FINGERPRINT_LIMIT]
