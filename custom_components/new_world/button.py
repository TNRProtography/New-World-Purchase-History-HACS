"""Price tracker controls on each watch list's page. Only the price tracker uses this platform."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    from .prices_controls import setup_button

    await setup_button(hass, entry, async_add_entities)
