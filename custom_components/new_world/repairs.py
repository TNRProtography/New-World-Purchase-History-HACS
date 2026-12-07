"""Repairs: a product one of a watch list's stores no longer sells."""

from __future__ import annotations

from typing import Any

from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult

from .const import CONF_LISTS


class NotSoldFlow(RepairsFlow):
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        return self.async_show_menu(step_id="init", menu_options=["remove", "keep"])

    async def async_step_remove(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Stop looking for it at this store. It stays on the list at the other stores, and its history is kept."""
        d = self._data
        entry = self.hass.config_entries.async_get_entry(d["entry_id"])
        if entry:
            lists = {k: dict(v) for k, v in (entry.options.get(CONF_LISTS) or {}).items()}
            lst = lists.get(d["list_id"])
            if lst:
                excluded = {k: list(v) for k, v in (lst.get("excluded") or {}).items()}
                skip = excluded.setdefault(d["store_id"], [])
                if d["product_id"] not in skip:
                    skip.append(d["product_id"])
                lst["excluded"] = excluded
                self.hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_LISTS: lists})
        return self.async_create_entry(data={})

    async def async_step_keep(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Keep checking it every day; it may come back."""
        d = self._data
        entry = self.hass.config_entries.async_get_entry(d["entry_id"])
        coord = getattr(entry, "runtime_data", None) if entry else None
        if coord is not None and hasattr(coord, "async_keep"):
            await coord.async_keep(d["store_id"], d["product_id"])
        return self.async_create_entry(data={})


async def async_create_fix_flow(hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None) -> RepairsFlow:
    return NotSoldFlow(dict(data or {}))
