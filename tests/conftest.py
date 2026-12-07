"""Run with: pip install pytest-homeassistant-custom-component, then pytest (from the repository's top folder)."""

import pytest

pytest_plugins = ["pytest_homeassistant_custom_component"]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    """The tracker waits between requests to be gentle on New World; no need against the stand-in."""
    from custom_components.new_world.prices_api import PriceClient

    async def go(self):
        return None

    monkeypatch.setattr(PriceClient, "_wait", go)
