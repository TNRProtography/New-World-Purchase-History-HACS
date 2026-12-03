"""Checks each account for new shops and keeps what it finds."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import date, datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import NewWorldAuthError, NewWorldClient, NewWorldError
from .const import (
    CONF_COOKIE,
    CONF_HOURS,
    CONF_MINUTES,
    CONF_SINCE,
    DEFAULT_MINUTES,
    DOMAIN,
    EVENT_ORDER,
    GIVE_UP_AFTER,
    MAX_NEW_PER_REFRESH,
    MAX_STORED,
    MIN_MINUTES,
)

_LOGGER = logging.getLogger(__name__)


def _when(order: dict) -> datetime | None:
    t = dt_util.parse_datetime(order.get("time") or "")
    return dt_util.as_utc(t) if t else None


def check_minutes(entry: ConfigEntry) -> int:
    """How often to look for new shops."""
    o = entry.options
    minutes = o[CONF_MINUTES] if CONF_MINUTES in o else o[CONF_HOURS] * 60 if CONF_HOURS in o else DEFAULT_MINUTES
    try:
        return max(MIN_MINUTES, int(minutes))
    except (TypeError, ValueError):
        return DEFAULT_MINUTES


def public(order: dict) -> dict:
    """An order as other things see it: everything kept, minus the long id that holds the customer number."""
    return {k: v for k, v in order.items() if k not in ("order_id", "has_items")}


class NewWorldCoordinator(DataUpdateCoordinator[list[dict]]):
    """One per signed-in person."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: NewWorldClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=timedelta(minutes=check_minutes(entry)),
        )
        self.client = client
        self._store: Store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
        self.orders: dict[str, dict] = {}
        self._primed = False
        self._fails: dict[str, int] = {}
        self.last_problem: str | None = None

    @staticmethod
    def cookie_mark(cookie: str) -> str:
        return hashlib.sha256(cookie.encode()).hexdigest()[:16]

    async def async_load(self) -> str | None:
        """Read what was kept. Returns the refreshed sign-in if it still belongs to the one in the settings."""
        saved = await self._store.async_load() or {}
        self.orders = saved.get("orders", {})
        self._primed = bool(saved.get("primed"))
        if saved.get("cookie_from") == self.cookie_mark(self.config_entry.data[CONF_COOKIE]):
            return saved.get("cookie_now")
        return None

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "orders": self.orders,
                "primed": self._primed,
                "cookie_from": self.cookie_mark(self.config_entry.data[CONF_COOKIE]),
                "cookie_now": self.client.cookie,
            }
        )

    def since(self) -> datetime:
        entry = self.config_entry
        raw = entry.options.get(CONF_SINCE) or entry.data.get(CONF_SINCE)
        try:
            day = date.fromisoformat(str(raw))
        except (TypeError, ValueError):
            day = dt_util.now().date()
        return dt_util.as_utc(dt_util.start_of_local_day(day))

    def sorted_orders(self) -> list[dict]:
        epoch = datetime.fromtimestamp(0, tz=dt_util.UTC)
        return sorted(self.orders.values(), key=lambda o: _when(o) or epoch, reverse=True)

    async def _async_update_data(self) -> list[dict]:
        try:
            since = self.since()
            listed = await self.client.async_list_orders(since=since, known=set(self.orders))
            fresh = [o for o in listed if o["order_id"] not in self.orders and not ((t := _when(o)) and t < since)]
            fresh.sort(key=lambda o: _when(o) or dt_util.utcnow())
            added: list[dict] = []
            for n, listed_order in enumerate(fresh[:MAX_NEW_PER_REFRESH]):
                oid = listed_order["order_id"]
                if n:
                    await asyncio.sleep(1)
                try:
                    order = await self.client.async_get_order(oid, listed_order)
                except NewWorldAuthError:
                    raise
                except NewWorldError as err:
                    self._fails[oid] = self._fails.get(oid, 0) + 1
                    self.last_problem = str(err)
                    _LOGGER.warning("Couldn't get the items for a shop (%s): %s", listed_order["id"], err)
                    if self._fails[oid] < GIVE_UP_AFTER:
                        continue
                    order = {**listed_order, "items": [], "item_count": 0, "has_items": False}
                self._fails.pop(oid, None) if order.get("has_items") else None
                if (t := _when(order)) and t < since:
                    # the list gave no date, and the shop turned out to be older than the start date
                    order = {"order_id": oid, "id": order["id"], "time": order.get("time"), "skipped": True}
                    self.orders[oid] = order
                    continue
                self.orders[oid] = order
                added.append(order)
        except NewWorldAuthError as err:
            self.last_problem = str(err)
            raise ConfigEntryAuthFailed(str(err)) from err
        except NewWorldError as err:
            self.last_problem = str(err)
            raise UpdateFailed(str(err)) from err

        if len(self.orders) > MAX_STORED:
            keep = {o["order_id"] for o in self.sorted_orders()[:MAX_STORED]}
            self.orders = {k: v for k, v in self.orders.items() if k in keep}
        backfill = not self._primed
        self._primed = True
        await self._async_save()
        for order in added:
            self.hass.bus.async_fire(
                EVENT_ORDER,
                {
                    "account": self.config_entry.title,
                    "entry_id": self.config_entry.entry_id,
                    "backfill": backfill,
                    "order": public(order),
                },
            )
        if not self._fails:
            self.last_problem = None
        return [o for o in self.sorted_orders() if not o.get("skipped")]
