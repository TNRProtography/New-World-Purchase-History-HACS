"""Checks each account for new shops and keeps what it finds."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from datetime import date, datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import NewWorldAuthError, NewWorldClient, NewWorldError, NewWorldSignInError
from .const import (
    CONF_COOKIE,
    CONF_EMAIL,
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
    REFUSALS_BEFORE_ASKING,
    REFUSED_FOR_MINUTES,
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
        self._refused = 0                            # checks in a row that New World refused
        self._refused_since: datetime | None = None
        self.signed_in_at: datetime | None = None    # first check that worked with this sign-in
        self.last_ok: datetime | None = None         # latest check that worked

    @staticmethod
    def cookie_mark(cookie: str) -> str:
        return hashlib.sha256(cookie.encode()).hexdigest()[:16]

    def mark(self) -> str:
        """Ties what is kept to the sign-in in the settings, so that a new sign-in starts clean."""
        d = self.config_entry.data
        cookie, email = d.get(CONF_COOKIE) or "", d.get(CONF_EMAIL) or ""
        return self.cookie_mark(f"{cookie}|{email}" if email else cookie)

    def _sign_in_now(self) -> tuple[str, str]:
        return self.client.cookie, json.dumps(self.client.club, sort_keys=True)

    async def async_load(self) -> tuple[str, dict | None] | None:
        """Read what was kept. Returns the sign-in as it last stood (New World's part and the Club+ part),
        if it still belongs to the sign-in in the settings."""
        saved = await self._store.async_load() or {}
        self.orders = saved.get("orders", {})
        self._primed = bool(saved.get("primed"))
        if saved.get("cookie_from") == self.mark() and "cookie_now" in saved:
            self._refused = int(saved.get("refused") or 0)
            self._refused_since = dt_util.parse_datetime(saved.get("refused_since") or "")
            self.signed_in_at = dt_util.parse_datetime(saved.get("signed_in_at") or "")
            self.last_ok = dt_util.parse_datetime(saved.get("last_ok") or "")
            return saved.get("cookie_now") or "", saved.get("club_now")
        return None

    def lasted(self) -> str | None:
        """How long this sign-in has kept working, in words."""
        if not (self.signed_in_at and self.last_ok):
            return None
        days, rest = divmod(int((self.last_ok - self.signed_in_at).total_seconds() // 60), 1440)
        hours, minutes = divmod(rest, 60)
        said = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((days, "day"), (hours, "hour")) if n]
        if not days and (minutes or not hours):
            said.append(f"{minutes} minute{'' if minutes == 1 else 's'}")
        return " ".join(said)

    async def _async_save(self) -> None:
        await self._store.async_save(
            {
                "orders": self.orders,
                "primed": self._primed,
                "cookie_from": self.mark(),
                "cookie_now": self.client.cookie,
                "club_now": self.client.club,
                "refused": self._refused,
                "refused_since": self._refused_since.isoformat() if self._refused_since else None,
                "signed_in_at": self.signed_in_at.isoformat() if self.signed_in_at else None,
                "last_ok": self.last_ok.isoformat() if self.last_ok else None,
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
        before = self._sign_in_now()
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
        except NewWorldSignInError as err:
            # The email and password themselves were turned down, or Club+ wants a code. Only the person can
            # fix that, and trying again would mean sending the password again, so ask straight away.
            said = str(err).rstrip(".") + "."
            if lasted := self.lasted():
                said += f" This sign-in had worked for {lasted}."
            self.last_problem = said
            await self._async_save()
            raise ConfigEntryAuthFailed(said) from err
        except NewWorldAuthError as err:
            now = dt_util.utcnow()
            self._refused += 1
            self._refused_since = self._refused_since or now
            said = str(err).rstrip(".") + "."
            if lasted := self.lasted():
                said += f" This sign-in had worked for {lasted}."
            self.last_problem = said
            await self._async_save()
            # One refusal can be a bad moment at New World's end, and a fresh sign-in is a chore to fetch,
            # so the saved one is only given up on once it has been refused several times over a while.
            if self._refused >= REFUSALS_BEFORE_ASKING and now - self._refused_since >= timedelta(minutes=REFUSED_FOR_MINUTES):
                raise ConfigEntryAuthFailed(said) from err
            raise UpdateFailed(f"{said} Trying again before asking for a new sign-in.") from err
        except NewWorldError as err:
            self.last_problem = str(err)
            if self._sign_in_now() != before:
                await self._async_save()   # the sign-in was renewed before the check failed: don't lose it
            raise UpdateFailed(str(err)) from err

        now = dt_util.utcnow()
        self._refused, self._refused_since = 0, None
        self.signed_in_at = self.signed_in_at or now
        self.last_ok = now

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
