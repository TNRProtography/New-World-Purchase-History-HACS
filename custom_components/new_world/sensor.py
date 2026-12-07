"""What each account shows in Home Assistant."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import CONF_KIND, DOMAIN, KIND_PRICES
from .coordinator import NewWorldCoordinator, _when, public


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    if entry.data.get(CONF_KIND) == KIND_PRICES:
        from .prices_sensor import async_setup_prices

        await async_setup_prices(hass, entry, async_add_entities)
        return
    coord: NewWorldCoordinator = entry.runtime_data
    async_add_entities([LastShop(coord), ShopsKept(coord), Spent30Days(coord)])


class _Base(CoordinatorEntity[NewWorldCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coord: NewWorldCoordinator, key: str, name: str, icon: str) -> None:
        super().__init__(coord)
        entry = coord.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_name = name
        self._attr_icon = icon
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=f"New World {entry.title}",
            manufacturer="New World (unofficial)",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def available(self) -> bool:
        # what was found earlier is still true when one check fails
        return self.coordinator.data is not None

    @property
    def orders(self) -> list[dict]:
        return self.coordinator.data or []


class LastShop(_Base):
    """When the latest shop was, with everything in it."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    # the item list can be long: keep it out of the history database
    _unrecorded_attributes = frozenset({"items"})

    def __init__(self, coord: NewWorldCoordinator) -> None:
        super().__init__(coord, "last_shop", "Last shop", "mdi:cart-check")

    @property
    def native_value(self) -> datetime | None:
        return _when(self.orders[0]) if self.orders else None

    @property
    def extra_state_attributes(self) -> dict:
        if not self.orders:
            return {}
        o = public(self.orders[0])
        return {
            "store": o.get("store"),
            "source": o.get("source"),
            "total": o.get("total"),
            "item_count": o.get("item_count"),
            "id": o.get("id"),
            "items": o.get("items", []),
        }


class ShopsKept(_Base):
    """How many shops are stored, with a short list of the latest."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"shops"})

    def __init__(self, coord: NewWorldCoordinator) -> None:
        super().__init__(coord, "shops_kept", "Shops kept", "mdi:receipt-text-outline")

    @property
    def native_value(self) -> int:
        return len(self.orders)

    @property
    def extra_state_attributes(self) -> dict:
        return {
            "since": self.coordinator.since().date().isoformat(),
            "problem": self.coordinator.last_problem,
            "signs_in_with": "email and password" if self.coordinator.client.club is not None else "a line from the browser",
            "signed_itself_in": self.coordinator.client.sign_ins,
            "signed_in_since": self.coordinator.signed_in_at.isoformat() if self.coordinator.signed_in_at else None,
            "last_worked": self.coordinator.last_ok.isoformat() if self.coordinator.last_ok else None,
            "sign_in_has_lasted": self.coordinator.lasted(),
            "shops": [
                {k: o.get(k) for k in ("id", "time", "store", "source", "total", "item_count")}
                for o in self.orders[:20]
            ],
        }


class Spent30Days(_Base):
    """Total of the shops in the last 30 days."""

    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_native_unit_of_measurement = "NZD"
    _attr_suggested_display_precision = 2

    def __init__(self, coord: NewWorldCoordinator) -> None:
        super().__init__(coord, "spent_30_days", "Spent in 30 days", "mdi:cash-register")

    @property
    def native_value(self) -> float:
        cutoff = dt_util.utcnow() - timedelta(days=30)
        return round(sum(o.get("total") or 0 for o in self.orders if (t := _when(o)) and t >= cutoff), 2)
