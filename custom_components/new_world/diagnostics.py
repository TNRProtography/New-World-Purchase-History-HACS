"""What Home Assistant's "Download diagnostics" includes. Nothing here can sign in or identify an order."""

from __future__ import annotations

from typing import Any

from yarl import URL

from homeassistant.core import HomeAssistant

from .const import CONF_KIND, CONF_LIST_URL, CONF_ORDER_URL, CONF_TOKEN_URL, KIND_PRICES


def _where(url: str | None) -> str | None:
    """Host and path of an address, without the part after the question mark."""
    if not url:
        return None
    u = URL(url, encoded=True)
    return f"{u.host}{u.path}"


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry) -> dict[str, Any]:
    if entry.data.get(CONF_KIND) == KIND_PRICES:
        return _prices(entry)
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


def _prices(entry) -> dict[str, Any]:
    """The price tracker: counts and the last problem, nothing about any person."""
    coord = entry.runtime_data
    lists = entry.options.get("lists") or {}
    return {
        "watch_lists": [
            {"products": len(lst.get("products", {})), "stores": len(lst.get("stores", {}))} for lst in lists.values()
        ],
        "last_check": coord.last_check.isoformat() if coord.last_check else None,
        "problem": coord.last_problem,
        "borrowed_a_key": coord.client.borrowed,
        "prices_known": len(coord.latest),
        "not_sold": len(coord.missing),
        "stores_known": len(coord.stores),
    }
