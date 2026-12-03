"""What Home Assistant's "Download diagnostics" includes. Nothing here can sign in or identify an order."""

from __future__ import annotations

from typing import Any

from yarl import URL

from homeassistant.core import HomeAssistant

from .const import CONF_LIST_URL, CONF_ORDER_URL, CONF_TOKEN_URL


def _where(url: str | None) -> str | None:
    """Host and path of an address, without the part after the question mark."""
    if not url:
        return None
    u = URL(url, encoded=True)
    return f"{u.host}{u.path}"


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry) -> dict[str, Any]:
    coord = entry.runtime_data
    orders = coord.data or []
    return {
        "since": coord.since().date().isoformat(),
        "shops_kept": len(orders),
        "problem": coord.last_problem,
        "addresses": {k: _where(entry.data.get(k)) for k in (CONF_LIST_URL, CONF_ORDER_URL, CONF_TOKEN_URL)},
        "latest": [{k: o.get(k) for k in ("time", "source", "item_count", "store")} for o in orders[:5]],
    }
