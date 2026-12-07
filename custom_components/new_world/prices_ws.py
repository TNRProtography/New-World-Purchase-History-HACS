"""What the New World dashboard cards ask Home Assistant for, over its websocket connection."""

from __future__ import annotations

import copy
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .api import NewWorldError
from .const import CONF_LISTS, DOMAIN
from .prices import PriceCoordinator, pair, stats, watch_lists, watched
from .prices_api import describe_deal, product_page


def _tracker(hass: HomeAssistant) -> PriceCoordinator | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        coord = getattr(entry, "runtime_data", None)
        if isinstance(coord, PriceCoordinator):
            return coord
    return None


def _item_view(item: dict, club: bool) -> dict:
    """A product as a card shows it."""
    per = item.get("per") or "each"
    deal = (item.get("club_deal") or item.get("deal")) if club else item.get("deal")
    pay = item.get("club_price") if club and item.get("club_price") is not None else item.get("price")
    return {
        "product_id": item["product_id"],
        "name": item.get("name"),
        "brand": item.get("brand"),
        "size": item.get("size"),
        "per": per,
        "image": item.get("image"),
        "price": pay,
        "price_without_club": item.get("price"),
        "club_price": item.get("club_price"),
        "shelf": item.get("shelf"),
        "deal": describe_deal(deal, per),
        "deal_total": deal["total"] if deal else None,
        "unit_price": item.get("unit_price"),
        "club": club,
    }


@callback
def async_setup(hass: HomeAssistant) -> None:
    for handler in (ws_products, ws_history, ws_search, ws_add, ws_remove, ws_summary, ws_shops):
        websocket_api.async_register_command(hass, handler)


@websocket_api.websocket_command({vol.Required("type"): "new_world/products"})
@callback
def ws_products(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Every product on every watch list, at each of its stores, with today's price and 31-day figures."""
    coord = _tracker(hass)
    if coord is None:
        connection.send_result(msg["id"], {"lists": [], "products": []})
        return
    entry = coord.config_entry
    registry = er.async_get(hass)
    lists, products = [], []
    for lid, lst in watch_lists(entry).items():
        lists.append(
            {
                "id": lid,
                "name": lst.get("name"),
                "stores": [{"id": sid, "name": s.get("name"), "club": bool(s.get("club"))} for sid, s in lst.get("stores", {}).items()],
            }
        )
        for sid, pid in watched(lst):
            key = pair(sid, pid)
            info = lst.get("products", {}).get(pid, {})
            club = bool(lst.get("stores", {}).get(sid, {}).get("club"))
            now = coord.latest.get(key) or {"product_id": pid, **info}
            view = _item_view({**info, **now, "product_id": pid}, club)
            window = stats(coord.history.get(key, {}), 1 if club else 0)
            products.append(
                view
                | {
                    "list_id": lid,
                    "list": lst.get("name"),
                    "store_id": sid,
                    "store": coord.store(sid)["name"],
                    "sold_here": key not in coord.missing,
                    "lowest_31_days": window["low"] if window else None,
                    "average_31_days": window["average"] if window else None,
                    "highest_31_days": window["high"] if window else None,
                    "lowest_in_31_days": bool(window and view["price"] is not None and view["price"] <= window["low"]),
                    "checked": now.get("checked"),
                    "entity_id": registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{lid}_{sid}_{pid}"),
                    "product_page": product_page(pid),
                }
            )
    connection.send_result(msg["id"], {"lists": lists, "products": products})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "new_world/history",
        vol.Required("store_id"): str,
        vol.Required("product_id"): str,
        vol.Optional("days", default=31): vol.All(int, vol.Range(min=1, max=400)),
    }
)
@callback
def ws_history(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """A product's daily prices at one store: shelf price, and what you pay there."""
    coord = _tracker(hass)
    if coord is None:
        connection.send_result(msg["id"], {"points": []})
        return
    from datetime import timedelta

    from homeassistant.util import dt as dt_util

    club = coord.club_at(msg["store_id"])
    start = (dt_util.now().date() - timedelta(days=msg["days"] - 1)).isoformat()
    points = []
    for day, v in sorted(coord.history.get(pair(msg["store_id"], msg["product_id"]), {}).items()):
        if day < start or not isinstance(v, list):
            continue
        price = v[0] if v else None
        pay = v[1] if club and len(v) > 1 and v[1] is not None else price
        shelf = v[2] if len(v) > 2 and v[2] is not None else None
        points.append({"day": day, "shelf": shelf, "pay": pay})
    connection.send_result(msg["id"], {"club": club, "points": points})


@websocket_api.websocket_command(
    {vol.Required("type"): "new_world/search", vol.Required("list_id"): str, vol.Required("query"): str}
)
@websocket_api.async_response
async def ws_search(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Products at the list's first store matching some words or a product link."""
    coord = _tracker(hass)
    lst = watch_lists(coord.config_entry).get(msg["list_id"]) if coord else None
    if not coord or not lst or not lst.get("stores"):
        connection.send_error(msg["id"], "not_found", "That watch list doesn't exist.")
        return
    sid, s = next(iter(lst["stores"].items()))
    store = {"id": sid, "name": s.get("name") or sid, "island": s.get("island")}
    try:
        found = await coord.client.async_search(store, msg["query"])
    except NewWorldError as err:
        connection.send_error(msg["id"], "cannot_connect", f"Couldn't search New World: {err}")
        return
    coord.found.update({item["product_id"]: item for item in found})
    have = lst.get("products", {})
    connection.send_result(
        msg["id"],
        {
            "store": store["name"],
            "results": [_item_view(i, bool(s.get("club"))) | {"on_list": i["product_id"] in have} for i in found],
        },
    )


def _change(hass: HomeAssistant, coord: PriceCoordinator, list_id: str, change) -> bool:
    entry = coord.config_entry
    lists = copy.deepcopy(entry.options.get(CONF_LISTS) or {})
    if list_id not in lists:
        return False
    change(lists[list_id])
    hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_LISTS: lists})
    return True


@websocket_api.websocket_command(
    {vol.Required("type"): "new_world/add", vol.Required("list_id"): str, vol.Required("product_id"): str}
)
@callback
def ws_add(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Put a product found by a search on a watch list. It is followed at every one of the list's stores."""
    from .prices_flow import _product_entry

    coord = _tracker(hass)
    item = coord.found.get(msg["product_id"]) if coord else None
    if not coord or not item:
        connection.send_error(msg["id"], "not_found", "Search for the product first.")
        return

    def add(lst: dict) -> None:
        lst.setdefault("products", {})[item["product_id"]] = _product_entry(item)

    if not _change(hass, coord, msg["list_id"], add):
        connection.send_error(msg["id"], "not_found", "That watch list doesn't exist.")
        return
    connection.send_result(msg["id"], {"added": item["product_id"]})


@websocket_api.websocket_command(
    {vol.Required("type"): "new_world/remove", vol.Required("list_id"): str, vol.Required("product_id"): str}
)
@callback
def ws_remove(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Take a product off a watch list. Its price history is kept."""
    coord = _tracker(hass)
    pid = msg["product_id"]

    def drop(lst: dict) -> None:
        lst.get("products", {}).pop(pid, None)
        for skip in lst.get("excluded", {}).values():
            if pid in skip:
                skip.remove(pid)

    if not coord or not _change(hass, coord, msg["list_id"], drop):
        connection.send_error(msg["id"], "not_found", "That watch list doesn't exist.")
        return
    connection.send_result(msg["id"], {"removed": pid})


@websocket_api.websocket_command(
    {vol.Required("type"): "new_world/summary", vol.Optional("days", default=30): vol.All(int, vol.Range(min=1, max=365))}
)
@callback
def ws_summary(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Spent, and saved compared with the 31-day average price, over the last `days` days."""
    coord = _tracker(hass)
    if coord is None:
        # without the tracker there is nothing to compare with, but spending still counts
        from .coordinator import NewWorldCoordinator, _when
        from homeassistant.util import dt as dt_util
        from datetime import timedelta

        since = dt_util.utcnow() - timedelta(days=msg["days"])
        people: dict[str, float] = {}
        for entry in hass.config_entries.async_entries(DOMAIN):
            c = getattr(entry, "runtime_data", None)
            if isinstance(c, NewWorldCoordinator):
                people[entry.title] = round(
                    sum(o.get("total") or 0 for o in c.data or [] if (t := _when(o)) and t >= since), 2
                )
        connection.send_result(
            msg["id"],
            {"days": msg["days"], "spent": {"people": people, "total": round(sum(people.values()), 2)}, "saved": None},
        )
        return
    connection.send_result(
        msg["id"], {"days": msg["days"], "spent": coord.spent(msg["days"]), "saved": coord.saved(msg["days"])}
    )


@websocket_api.websocket_command({vol.Required("type"): "new_world/shops"})
@callback
def ws_shops(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]) -> None:
    """Each person's latest shop, with its items."""
    from .coordinator import NewWorldCoordinator, public

    people = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        c = getattr(entry, "runtime_data", None)
        if isinstance(c, NewWorldCoordinator) and c.data:
            o = public(c.data[0])
            people.append(
                {
                    "account": entry.title,
                    "time": o.get("time"),
                    "store": o.get("store"),
                    "source": o.get("source"),
                    "total": o.get("total"),
                    "items": [
                        {k: i.get(k) for k in ("name", "quantity", "unit", "price", "image", "product_id")}
                        for i in o.get("items") or []
                    ],
                }
            )
    connection.send_result(msg["id"], {"people": people})
