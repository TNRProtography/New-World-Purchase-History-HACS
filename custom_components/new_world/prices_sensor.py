"""What the price tracker shows: a price for each product at each of its watch list's stores."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, EVENT_ORDER
from .prices import PriceCoordinator, pair, stats, watch_lists, watched
from .prices_api import describe_deal, product_page


async def async_setup_prices(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coord: PriceCoordinator = entry.runtime_data
    entities: list[SensorEntity] = []
    for lid, lst in watch_lists(entry).items():
        for sid, pid in watched(lst):
            entities.append(ProductPrice(coord, lid, sid, pid, club=False))
            if lst.get("stores", {}).get(sid, {}).get("club"):
                entities.append(ProductPrice(coord, lid, sid, pid, club=True))
        if len(lst.get("stores", {})) > 1:
            entities.extend(Cheapest(coord, lid, pid) for pid in lst.get("products", {}))
    # take away what is no longer on any list (its history stays in the recorder unless it was deleted)
    keep = {e.unique_id for e in entities}
    registry = er.async_get(hass)
    for ent in er.async_entries_for_config_entry(registry, entry.entry_id):
        if ent.domain == "sensor" and ent.unique_id not in keep:
            registry.async_remove(ent.entity_id)
    async_add_entities(entities)


def list_device(entry: ConfigEntry, list_id: str) -> DeviceInfo:
    """Each watch list shows in Home Assistant as a device of its own."""
    lst = watch_lists(entry).get(list_id, {})
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry.entry_id}_{list_id}")},
        name=f"Watch list: {lst.get('name') or list_id}",
        manufacturer="New World (unofficial)",
        model="Price watch list",
        entry_type=DeviceEntryType.SERVICE,
    )


class _Base(CoordinatorEntity[PriceCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = "NZD"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:tag-outline"

    def __init__(self, coord: PriceCoordinator, list_id: str, product_id: str) -> None:
        super().__init__(coord)
        self.list_id = list_id
        self.product_id = product_id
        entry = coord.config_entry
        lst = watch_lists(entry).get(list_id, {})
        self._info = lst.get("products", {}).get(product_id, {})
        self._attr_device_info = list_device(entry, list_id)
        self._attr_entity_picture = self._info.get("image")

    def _label(self) -> str:
        name = self._info.get("name") or self.product_id
        size = self._info.get("size")
        return f"{name} {size}" if size and size.lower() not in name.lower() else name

    @property
    def available(self) -> bool:
        # a price found earlier is still shown when one check fails
        return self.native_value is not None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # a new shop may be a purchase of this product: show how it compares
        self.async_on_remove(self.hass.bus.async_listen(EVENT_ORDER, self._on_order))

    @callback
    def _on_order(self, event) -> None:
        self.async_write_ha_state()


class ProductPrice(_Base):
    """The price of one of something at one store today. A deal such as "2 for $5" counts as $2.50."""

    _unrecorded_attributes = frozenset({"image", "product_page", "last_checked"})

    def __init__(self, coord: PriceCoordinator, list_id: str, store_id: str, product_id: str, club: bool) -> None:
        super().__init__(coord, list_id, product_id)
        self.store_id = store_id
        self.club = club
        self.key = pair(store_id, product_id)
        store = coord.store(store_id)["name"]
        short = store.removeprefix("New World ").strip() or store
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{list_id}_{store_id}_{product_id}{'_club' if club else ''}"
        self._attr_name = f"{self._label()} {short}{' Club+' if club else ''}"
        if club:
            self._attr_icon = "mdi:card-account-details-star-outline"

    @property
    def _now(self) -> dict | None:
        return self.coordinator.latest.get(self.key)

    @property
    def native_value(self) -> float | None:
        now = self._now
        return (now or {}).get("club_price" if self.club else "price")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        now = self._now or {}
        coord = self.coordinator
        which = 1 if self.club else 0
        deal = (now.get("club_deal") or now.get("deal")) if self.club else now.get("deal")
        per = now.get("per") or "each"
        window = stats(coord.history.get(self.key, {}), which)
        value = self.native_value
        missing = coord.missing.get(self.key)
        out: dict[str, Any] = {
            "product_id": self.product_id,
            "store": coord.store(self.store_id)["name"],
            "price_type": "Club+ price" if self.club else "price without Club+",
            "per": per,
            "size": now.get("size") or self._info.get("size"),
            "brand": now.get("brand") or self._info.get("brand"),
            "shelf_price": now.get("shelf"),
            "on_special": bool(deal),
            "deal": describe_deal(deal, per),
            "deal_quantity": deal["quantity"] if deal else None,
            "you_pay_for_deal": deal["total"] if deal else None,
            "unit_price": now.get("unit_price"),
            "sold_here": not missing,
            "not_sold_since": missing,
            "lowest_31_days": window["low"] if window else None,
            "lowest_31_days_on": window["low_on"] if window else None,
            "highest_31_days": window["high"] if window else None,
            "average_31_days": window["average"] if window else None,
            "days_of_history": window["days"] if window else 0,
            "lowest_in_31_days": bool(window and value is not None and value <= window["low"]),
            "last_checked": now.get("checked"),
            "image": now.get("image") or self._info.get("image"),
            "product_page": product_page(self.product_id),
        }
        out.update(coord.compare(self.key, self.product_id, which))
        return out


class Cheapest(_Base):
    """The lowest price for one of something across the watch list's stores, and which store has it."""

    _attr_icon = "mdi:tag-check-outline"
    _unrecorded_attributes = frozenset({"stores", "image"})

    def __init__(self, coord: PriceCoordinator, list_id: str, product_id: str) -> None:
        super().__init__(coord, list_id, product_id)
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{list_id}_{product_id}_cheapest"
        self._attr_name = f"{self._label()} cheapest"

    def _rows(self) -> list[dict]:
        coord = self.coordinator
        lst = watch_lists(coord.config_entry).get(self.list_id, {})
        rows = []
        for sid, pid in watched(lst):
            if pid != self.product_id:
                continue
            key = pair(sid, pid)
            now = coord.latest.get(key)
            if not now or key in coord.missing:
                continue
            club = bool(lst.get("stores", {}).get(sid, {}).get("club"))
            price = now.get("club_price") if club and now.get("club_price") is not None else now.get("price")
            if price is not None:
                rows.append({"store": coord.store(sid)["name"], "price": price, "club_price": club, "key": key})
        return sorted(rows, key=lambda r: r["price"])

    @property
    def native_value(self) -> float | None:
        rows = self._rows()
        return rows[0]["price"] if rows else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        rows = self._rows()
        coord = self.coordinator
        out: dict[str, Any] = {
            "product_id": self.product_id,
            "store": rows[0]["store"] if rows else None,
            "is_club_price": rows[0]["club_price"] if rows else None,
            "stores": [{k: r[k] for k in ("store", "price", "club_price")} for r in rows],
            "image": self._info.get("image"),
        }
        # the lowest of the list's stores on each day, over the last 31 days
        daily: dict[str, list] = {}
        for r in rows:
            which = 1 if r["club_price"] else 0
            for day, v in coord.history.get(r["key"], {}).items():
                if isinstance(v, list) and len(v) > which and v[which] is not None:
                    best = daily.get(day, [None])[0]
                    daily[day] = [v[which] if best is None else min(best, v[which])]
        window = stats(daily, 0)
        out |= {
            "lowest_31_days": window["low"] if window else None,
            "lowest_31_days_on": window["low_on"] if window else None,
            "highest_31_days": window["high"] if window else None,
            "average_31_days": window["average"] if window else None,
            "lowest_in_31_days": bool(window and rows and rows[0]["price"] <= window["low"]),
            "checked": dt_util.as_local(coord.last_check).isoformat() if coord.last_check else None,
        }
        return out
