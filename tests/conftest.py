"""Shared pytest configuration.

The Home Assistant pytest plugin is loaded only by the tests that need it
(``test_config_flow.py`` and ``test_storage.py``), so the parser, period and
engine tests run as plain unit tests without a running Home Assistant.
"""
