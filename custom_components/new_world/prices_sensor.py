"""What the price tracker shows: a price for each product at each of its watch list's stores."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, EVENT_ORDER
from .prices import PriceCoordinator, pair, stats, watch_lists, watched
from .prices_api import describe_deal, product_page


def build_sensors(coord: PriceCoordinator) -> list[SensorEntity]:
    """One price for each product at each of its list's stores, and the cheapest store on lists with several."""
    entities: list[SensorEntity] = []
    for lid, lst in watch_lists(coord.config_entry).items():
        entities.extend(ProductPrice(coord, lid, sid, pid) for sid, pid in watched(lst))
        if len(lst.get("stores", {})) > 1:
            entities.extend(Cheapest(coord, lid, pid) for pid in lst.get("products", {}))
    return entities


async def async_setup_prices(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coord: PriceCoordinator = entry.runtime_data
    # Products added or removed later are added or taken away here without reloading the tracker. Sensors
    # no longer on any list go (their history stays in the recorder unless it was deleted).
    coord.async_register("sensor", lambda: build_sensors(coord), async_add_entities)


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


def _window(window: dict | None, value: float | None, prefix: str = "") -> dict[str, Any]:
    return {
        f"{prefix}lowest_31_days": window["low"] if window else None,
        f"{prefix}lowest_31_days_on": window["low_on"] if window else None,
        f"{prefix}highest_31_days": window["high"] if window else None,
        f"{prefix}average_31_days": window["average"] if window else None,
        f"{prefix}lowest_in_31_days": bool(window and value is not None and value <= window["low"]),
    }


class ProductPrice(_Base):
    """The price of one of something at one store today, without Club+. A deal such as "2 for $5" counts as
    $2.50. Where the list tracks Club+ prices at this store, the Club+ price and its figures are attributes."""

    _unrecorded_attributes = frozenset({"image", "product_page", "last_checked"})

    def __init__(self, coord: PriceCoordinator, list_id: str, store_id: str, product_id: str) -> None:
        super().__init__(coord, list_id, product_id)
        self.store_id = store_id
        self.key = pair(store_id, product_id)
        store = coord.store(store_id)["name"]
        short = store.removeprefix("New World ").strip() or store
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{list_id}_{store_id}_{product_id}"
        self._attr_name = f"{self._label()} {short}"

    @property
    def _now(self) -> dict | None:
        return self.coordinator.latest.get(self.key)

    @property
    def club(self) -> bool:
        lst = watch_lists(self.coordinator.config_entry).get(self.list_id, {})
        return bool(lst.get("stores", {}).get(self.store_id, {}).get("club"))

    @property
    def native_value(self) -> float | None:
        return (self._now or {}).get("price")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        now = self._now or {}
        coord = self.coordinator
        deal = now.get("deal")
        per = now.get("per") or "each"
        points = coord.history.get(self.key, {})
        window = stats(points, 0)
        missing = coord.missing.get(self.key)
        out: dict[str, Any] = {
            "product_id": self.product_id,
            "store": coord.store(self.store_id)["name"],
            "per": per,
            "size": now.get("size") or self._info.get("size"),
            "brand": now.get("brand") or self._info.get("brand"),
            "shelf_price": now.get("shelf"),
            "on_special": bool(deal),
            "deal": describe_deal(deal, per),
            "deal_quantity": deal["quantity"] if deal else None,
            "you_pay_for_deal": deal["total"] if deal else None,
            "unit_price": now.get("unit_price"),
        }
        if self.club:
            club_deal = now.get("club_deal") or deal
            club = now.get("club_price")
            out |= {
                "club_price": club,
                "club_deal": describe_deal(club_deal, per),
                "club_you_pay_for_deal": club_deal["total"] if club_deal else None,
                "club_saves": round(now["price"] - club, 2) if club is not None and now.get("price") is not None else None,
            }
        out |= {"sold_here": not missing, "not_sold_since": missing}
        out |= _window(window, self.native_value)
        out["days_of_history"] = window["days"] if window else 0
        if self.club:
            out |= _window(stats(points, 1), now.get("club_price"), "club_")
        out |= {
            "last_checked": now.get("checked"),
            "image": now.get("image") or self._info.get("image"),
            "product_page": product_page(self.product_id),
        }
        # a Club+ member is taken to have paid the Club+ price
        out.update(coord.compare(self.key, self.product_id, 1 if self.club else 0))
        return out


class Cheapest(_Base):
    """The lowest price for one of something across the watch list's stores, and which store has it."""

    _attr_icon = "mdi:tag-check-outline"
    _unrecorded_attributes = frozenset({"stores", "image"})

    def __init__(self, coord: PriceCoordinator, list_id: str, product_id: str) -> None:
        super().__init__(coord, list_id, product_id)
        self._attr_unique_id = f"{coord.config_entry.entry_id}_{list_id}_{product_id}_cheapest"
        self._attr_name = f"{self._label()} cheapest"

    def _rows(self, club: bool = False) -> list[dict]:
        """The list's stores with a price today, cheapest first. club: only stores with Club+ prices tracked,
        at their Club+ price."""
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
            if club and not lst.get("stores", {}).get(sid, {}).get("club"):
                continue
            price = now.get("club_price" if club else "price")
            if price is not None:
                rows.append({"store": coord.store(sid)["name"], "price": price, "key": key})
        return sorted(rows, key=lambda r: r["price"])

    @staticmethod
    def _daily(coord: PriceCoordinator, rows: list[dict], which: int) -> dict[str, list]:
        """The lowest of the list's stores on each day."""
        daily: dict[str, list] = {}
        for r in rows:
            for day, v in coord.history.get(r["key"], {}).items():
                if isinstance(v, list) and len(v) > which and v[which] is not None:
                    best = daily.get(day, [None])[0]
                    daily[day] = [v[which] if best is None else min(best, v[which])]
        return daily

    @property
    def native_value(self) -> float | None:
        rows = self._rows()
        return rows[0]["price"] if rows else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        coord = self.coordinator
        rows, club = self._rows(), self._rows(club=True)
        out: dict[str, Any] = {
            "product_id": self.product_id,
            "store": rows[0]["store"] if rows else None,
            "stores": [{k: r[k] for k in ("store", "price")} for r in rows],
        }
        if club:
            out |= {"club_price": club[0]["price"], "club_store": club[0]["store"]}
        out |= _window(stats(self._daily(coord, rows, 0), 0), self.native_value)
        if club:
            out |= _window(stats(self._daily(coord, club, 1), 0), club[0]["price"], "club_")
        out |= {
            "image": self._info.get("image"),
            "checked": dt_util.as_local(coord.last_check).isoformat() if coord.last_check else None,
        }
        return out
