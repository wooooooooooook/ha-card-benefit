"""Shared pytest configuration.

The Home Assistant pytest plugin is loaded only by the tests that need it
(``test_config_flow.py`` and ``test_storage.py``), so the parser, period and
engine tests run as plain unit tests without a running Home Assistant.
"""

from __future__ import annotations

import pytest

from custom_components.card_benefit import exchange


@pytest.fixture(autouse=True)
def reset_exchange_cache():
    """Keep every test on the built-in rates unless it sets its own table."""
    exchange.reset_cache()
    yield
    exchange.reset_cache()
