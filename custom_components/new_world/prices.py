"""The price tracker: looks up the watch lists' prices once a day and keeps a daily history of them."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from collections.abc import Callable

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import NewWorldError
from .const import (
    CONF_LISTS,
    DOMAIN,
    HISTORY_DAYS,
    PRICE_CHECK_HOURS,
    PRICE_RETRY_MINUTES,
    STATS_DAYS,
    STORES_REFRESH_DAYS,
)
from .prices_api import PriceClient

_LOGGER = logging.getLogger(__name__)


def watch_lists(entry: ConfigEntry) -> dict[str, dict]:
    lists = entry.options.get(CONF_LISTS)
    return lists if isinstance(lists, dict) else {}


def pair(store_id: str, product_id: str) -> str:
    return f"{store_id}|{product_id}"


def watched(list_: dict) -> list[tuple[str, str]]:
    """(store, product) pairs a list follows: every product at every store, minus those removed from a store."""
    out = []
    for sid in list_.get("stores", {}):
        skip = set(list_.get("excluded", {}).get(sid, []))
        out.extend((sid, pid) for pid in list_.get("products", {}) if pid not in skip)
    return out


def issue_id(list_id: str, store_id: str, product_id: str) -> str:
    return f"not_sold_{list_id}_{store_id}_{product_id}"


def stats(points: dict[str, list], which: int, until: date | None = None, days: int = STATS_DAYS) -> dict | None:
    """Lowest, highest and average over the days up to and including `until` (today by default).
    which: 0 for the price anyone pays, 1 for the Club+ price, 2 for the shelf price (no specials)."""
    until = until or dt_util.now().date()
    start = (until - timedelta(days=days - 1)).isoformat()
    got = [
        (d, v[which]) for d, v in sorted(points.items())
        if start <= d <= until.isoformat() and isinstance(v, list) and len(v) > which and v[which] is not None
    ]
    if not got:
        return None
    low = min(got, key=lambda x: (x[1], x[0]))
    return {
        "low": low[1],
        "low_on": low[0],
        "high": max(v for _, v in got),
        "average": round(sum(v for _, v in got) / len(got), 2),
        "days": len(got),
    }


class PriceCoordinator(DataUpdateCoordinator[dict]):
    """One for the whole price tracker."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: PriceClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} prices",
            update_interval=timedelta(hours=PRICE_CHECK_HOURS),
        )
        self.client = client
        self._store: Store = Store(hass, 1, f"{DOMAIN}.prices.{entry.entry_id}")
        self.latest: dict[str, dict] = {}        # "store|product" -> the last answer for it
        self.history: dict[str, dict[str, list]] = {}   # "store|product" -> {"2026-12-07": [price, club price]}
        self.missing: dict[str, str] = {}        # "store|product" -> first day it wasn't sold
        self.kept: set[str] = set()              # missing ones the person chose to keep watching
        self.stores: list[dict] = []
        self._stores_at: datetime | None = None
        self.last_check: datetime | None = None
        self.last_problem: str | None = None
        self._force = False
        # for each kind of entity: what makes them, and how to add more without reloading
        self._makers: dict[str, tuple[Callable[[], list], Callable[[list], None]]] = {}
        self._live: dict[str, set[str]] = {}
        self.found: dict[str, dict] = {}         # products the cards' searches found, to add by id

    # ---- entities follow the watch lists without reloading

    @callback
    def async_register(self, domain: str, make: Callable[[], list], add: Callable[[list], None]) -> None:
        self._makers[domain] = (make, add)
        self.async_sync(domain)

    @callback
    def async_sync(self, only: str | None = None) -> None:
        """Add entities for what is new on the watch lists and take away those for what has gone. Done in
        place, so that adding a product doesn't reload everything (which would fill Activity with changes)."""
        registry = er.async_get(self.hass)
        mine = er.async_entries_for_config_entry(registry, self.config_entry.entry_id)
        for domain, (make, add) in self._makers.items():
            if only and domain != only:
                continue
            entities = make()
            keep = {e.unique_id for e in entities}
            for ent in mine:
                if ent.domain == domain and ent.unique_id not in keep:
                    registry.async_remove(ent.entity_id)
            live = self._live.get(domain, set()) & keep
            if new := [e for e in entities if e.unique_id not in live]:
                add(new)
            self._live[domain] = keep

    @callback
    def async_sync_devices(self) -> None:
        """A watch list's device follows its name, and goes when the list does."""
        entry = self.config_entry
        lists = watch_lists(entry)
        registry = dr.async_get(self.hass)
        for dev in dr.async_entries_for_config_entry(registry, entry.entry_id):
            lid = next(
                (i[1].removeprefix(f"{entry.entry_id}_") for i in dev.identifiers if i[0] == DOMAIN), None
            )
            if lid not in lists:
                registry.async_remove_device(dev.id)
            elif dev.name != (name := f"Watch list: {lists[lid].get('name') or lid}"):
                registry.async_update_device(dev.id, name=name)

    # ---- what is kept

    async def async_load(self) -> None:
        saved = await self._store.async_load() or {}
        self.latest = saved.get("latest") or {}
        self.history = saved.get("history") or {}
        self.missing = saved.get("missing") or {}
        self.kept = set(saved.get("kept") or [])
        self.stores = saved.get("stores") or []
        self._stores_at = dt_util.parse_datetime(saved.get("stores_at") or "")
        self.last_check = dt_util.parse_datetime(saved.get("last_check") or "")

    async def async_save(self) -> None:
        await self._store.async_save(
            {
                "latest": self.latest,
                "history": self.history,
                "missing": self.missing,
                "kept": sorted(self.kept),
                "stores": self.stores,
                "stores_at": self._stores_at.isoformat() if self._stores_at else None,
                "last_check": self.last_check.isoformat() if self.last_check else None,
            }
        )

    async def async_remove(self) -> None:
        await self._store.async_remove()

    # ---- stores

    async def async_get_stores(self, fresh: bool = False) -> list[dict]:
        old = not self._stores_at or dt_util.utcnow() - self._stores_at > timedelta(days=STORES_REFRESH_DAYS)
        if fresh or old or not self.stores:
            try:
                self.stores = await self.client.async_stores()
                self._stores_at = dt_util.utcnow()
                await self.async_save()
            except NewWorldError:
                if not self.stores:
                    raise
        return self.stores

    def store(self, store_id: str) -> dict:
        for lst in watch_lists(self.config_entry).values():
            if s := lst.get("stores", {}).get(store_id):
                return {"id": store_id, "name": s.get("name") or store_id, "island": s.get("island")}
        found = next((s for s in self.stores if s["id"] == store_id), None)
        return found or {"id": store_id, "name": store_id, "island": None}

    # ---- checking

    def pairs(self) -> set[str]:
        return {pair(s, p) for lst in watch_lists(self.config_entry).values() for s, p in watched(lst)}

    async def async_check_now(self) -> None:
        self._force = True
        await self.async_refresh()

    async def _async_update_data(self) -> dict:
        force, self._force = self._force, False
        recent = self.last_check and dt_util.utcnow() - self.last_check < timedelta(hours=PRICE_CHECK_HOURS - 4)
        wanted = self.pairs()
        unchecked = any(p not in self.latest and p not in self.missing for p in wanted)
        if recent and not force and not unchecked:
            # checked earlier today (Home Assistant was restarted, say): no need to ask again
            self._issues()
            return self._data()
        only_new = recent and not force   # a product or store was just added: look up just those
        by_store: dict[str, list[str]] = {}
        for p in sorted(wanted):
            if only_new and (p in self.latest or p in self.missing):
                continue
            sid, pid = p.split("|", 1)
            by_store.setdefault(sid, []).append(pid)
        today = dt_util.now().date().isoformat()
        try:
            for sid, pids in by_store.items():
                got = await self.client.async_prices(self.store(sid), pids)
                for pid in pids:
                    key = pair(sid, pid)
                    if item := got.get(pid):
                        self.latest[key] = {**item, "checked": dt_util.utcnow().isoformat()}
                        self.history.setdefault(key, {})[today] = [item["price"], item["club_price"], item["shelf"]]
                        self.missing.pop(key, None)
                        self.kept.discard(key)
                    else:
                        self.missing.setdefault(key, today)
        except NewWorldError as err:
            self.last_problem = str(err)
            self.update_interval = timedelta(minutes=PRICE_RETRY_MINUTES)
            await self.async_save()
            if self.data is None and (self.latest or not wanted):
                # don't hold up starting: show what was found last time, and try again soon
                _LOGGER.warning("Couldn't check New World prices: %s", err)
                return self._data()
            raise UpdateFailed(str(err)) from err
        self.last_problem = None
        self.update_interval = timedelta(hours=PRICE_CHECK_HOURS)
        if not only_new:
            self.last_check = dt_util.utcnow()
        self._trim()
        await self.async_save()
        self._issues()
        return self._data()

    def _data(self) -> dict:
        return {"checked": self.last_check.isoformat() if self.last_check else None}

    def _trim(self) -> None:
        cutoff = (dt_util.now().date() - timedelta(days=HISTORY_DAYS)).isoformat()
        for key, points in list(self.history.items()):
            self.history[key] = {d: v for d, v in points.items() if d >= cutoff}

    def _issues(self) -> None:
        """A Repairs notice for each product a list's store no longer sells, unless the person chose to keep it."""
        want: set[str] = set()
        for lid, lst in watch_lists(self.config_entry).items():
            for sid, pid in watched(lst):
                key = pair(sid, pid)
                if key not in self.missing or key in self.kept:
                    continue
                iid = issue_id(lid, sid, pid)
                want.add(iid)
                info = lst.get("products", {}).get(pid, {})
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    iid,
                    is_fixable=True,
                    is_persistent=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="not_sold",
                    translation_placeholders={
                        "product": info.get("name") or pid,
                        "store": self.store(sid)["name"],
                        "list": lst.get("name") or "",
                        "since": self.missing[key],
                    },
                    data={"entry_id": self.config_entry.entry_id, "list_id": lid, "store_id": sid, "product_id": pid},
                )
        registry = ir.async_get(self.hass)
        for (domain, iid) in list(registry.issues):
            if domain == DOMAIN and iid.startswith("not_sold_") and iid not in want:
                ir.async_delete_issue(self.hass, DOMAIN, iid)

    async def async_keep(self, store_id: str, product_id: str) -> None:
        self.kept.add(pair(store_id, product_id))
        await self.async_save()
        self.async_update_listeners()

    async def async_forget(self, keys: set[str]) -> None:
        """Delete the integration's own history of these (store, product) pairs."""
        for key in keys:
            for table in (self.latest, self.history, self.missing):
                table.pop(key, None)
            self.kept.discard(key)
        await self.async_save()

    # ---- what the sensors show

    def purchase(self, product_id: str) -> dict | None:
        """The latest time anyone bought this product, from the accounts' shops."""
        from .coordinator import NewWorldCoordinator, _when

        best: tuple[datetime, dict] | None = None
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            coord = getattr(entry, "runtime_data", None)
            if not isinstance(coord, NewWorldCoordinator):
                continue
            for order in coord.data or []:
                when = _when(order)
                if not when or (best and when <= best[0]):
                    continue
                for item in order.get("items") or []:
                    if item.get("product_id") == product_id and item.get("price") is not None:
                        best = (when, {"order": order, "item": item, "account": entry.title})
                        break
        if not best:
            return None
        when, got = best
        item, order = got["item"], got["order"]
        qty = item.get("quantity")
        # The price on a shop's line is taken to be for the whole line (3 of them, or 1.276 kg), so each is
        # that divided by the quantity. Not yet checked against a real receipt with more than one of something.
        each = round(item["price"] / qty, 2) if isinstance(qty, (int, float)) and qty > 0 else item["price"]
        return {
            "when": when,
            "day": dt_util.as_local(when).date(),
            "store_id": order.get("store_id"),
            "store": order.get("store"),
            "account": got["account"],
            "paid": item["price"],
            "quantity": qty,
            "paid_each": each,
        }

    def club_at(self, store_id: str) -> bool:
        """Whether any watch list tracks Club+ prices at this store (then what you pay there is the Club+ price)."""
        return any(
            lst.get("stores", {}).get(store_id, {}).get("club") for lst in watch_lists(self.config_entry).values()
        )

    def _shops(self, days: int) -> list[tuple[str, dict]]:
        """(person, shop) for every account's shops in the last `days` days."""
        from .coordinator import NewWorldCoordinator, _when

        since = dt_util.utcnow() - timedelta(days=days)
        out = []
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            coord = getattr(entry, "runtime_data", None)
            if isinstance(coord, NewWorldCoordinator):
                out.extend((entry.title, o) for o in coord.data or [] if (t := _when(o)) and t >= since)
        return out

    def spent(self, days: int = 30) -> dict:
        """What each person spent in the last `days` days, and everyone together."""
        people: dict[str, float] = {}
        for who, order in self._shops(days):
            people[who] = round(people.get(who, 0) + (order.get("total") or 0), 2)
        return {"people": people, "total": round(sum(people.values()), 2)}

    def saved(self, days: int = 30) -> dict:
        """For tracked products bought in the last `days` days: how much less than the average price over the
        31 days before was paid, times how many. Negative when more than usual was paid."""
        from .coordinator import _when

        people: dict[str, float] = {}
        items = 0
        for who, order in self._shops(days):
            day = dt_util.as_local(_when(order)).date()
            for item in order.get("items") or []:
                pid, paid = item.get("product_id"), item.get("price")
                if not pid or paid is None:
                    continue
                key = pair(order.get("store_id") or "", pid)
                if key not in self.history:
                    key = next((k for k in self.history if k.endswith(f"|{pid}")), "")
                if not key:
                    continue
                which = 1 if self.club_at(key.split("|", 1)[0]) else 0
                then = stats(self.history[key], which, until=day)
                if not then:
                    continue
                qty = item.get("quantity")
                qty = qty if isinstance(qty, (int, float)) and qty > 0 else 1
                each = paid / qty
                people[who] = round(people.get(who, 0) + (then["average"] - each) * qty, 2)
                items += 1
        return {"people": people, "total": round(sum(people.values()), 2), "items": items}

    def compare(self, key: str, product_id: str, which: int) -> dict:
        """How the latest purchase of a product compares with this store's prices in the 31 days before it."""
        bought = self.purchase(product_id)
        if not bought:
            return {}
        out: dict[str, Any] = {
            "last_bought": bought["when"].isoformat(),
            "last_bought_at": bought["store"],
            "last_bought_by": bought["account"],
            "last_paid": bought["paid"],
            "last_quantity": bought["quantity"],
            "last_paid_each": bought["paid_each"],
        }
        then = stats(self.history.get(key, {}), which, until=bought["day"])
        if then:
            out |= {
                "lowest_31_days_when_bought": then["low"],
                "average_31_days_when_bought": then["average"],
                "paid_over_lowest": round(bought["paid_each"] - then["low"], 2),
                "paid_over_lowest_percent": round((bought["paid_each"] / then["low"] - 1) * 100, 1) if then["low"] else None,
            }
        return out


def make_client(hass: HomeAssistant) -> PriceClient:
    """A price client with its own connection. If New World won't let a visitor in, it borrows the key of
    whichever signed-in account is working, the same key the website uses for that person."""
    import aiohttp

    from homeassistant.helpers.aiohttp_client import async_create_clientsession

    from .coordinator import NewWorldCoordinator

    async def borrow() -> str | None:
        for entry in hass.config_entries.async_entries(DOMAIN):
            coord = getattr(entry, "runtime_data", None)
            if isinstance(coord, NewWorldCoordinator) and coord.last_update_success:
                try:
                    return await coord.client._bearer()
                except NewWorldError:
                    continue
        return None

    return PriceClient(async_create_clientsession(hass, cookie_jar=aiohttp.DummyCookieJar()), borrow=borrow)
