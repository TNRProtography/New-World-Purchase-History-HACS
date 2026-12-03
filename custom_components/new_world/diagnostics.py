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
        "signs_in_with": "email and password" if coord.client.club is not None else "a line from the browser",
        "signed_itself_in": coord.client.sign_ins,
        "signed_in_since": coord.signed_in_at.isoformat() if coord.signed_in_at else None,
        "last_worked": coord.last_ok.isoformat() if coord.last_ok else None,
        "sign_in_has_lasted": coord.lasted(),
        "addresses": {k: _where(entry.data.get(k)) for k in (CONF_LIST_URL, CONF_ORDER_URL, CONF_TOKEN_URL)},
        "latest": [{k: o.get(k) for k in ("time", "source", "item_count", "store")} for o in orders[:5]],
    }
