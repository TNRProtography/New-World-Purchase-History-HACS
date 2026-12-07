"""New World shopping (unofficial): your own shops, online and in store, in Home Assistant."""

from __future__ import annotations

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .api import ClubPlus, NewWorldClient
from .const import (
    CONF_CLUB,
    CONF_COOKIE,
    CONF_DEVICE,
    CONF_EMAIL,
    CONF_KIND,
    CONF_LIST_URL,
    CONF_ORDER_URL,
    CONF_PASSWORD,
    CONF_TOKEN_URL,
    DEFAULT_CLUB_API,
    DEFAULT_CLUB_KEY_URL,
    DEFAULT_LIST_URL,
    DEFAULT_ORDER_URL,
    DEFAULT_SSO_URL,
    DEFAULT_TOKEN_URL,
    DOMAIN,
    CARDS_FILE,
    CARDS_URL,
    KIND_PRICES,
    SERVICE_CHECK_PRICES,
    SERVICE_GET_ORDERS,
    SERVICE_REFRESH,
)
from .coordinator import NewWorldCoordinator, _when, public

PLATFORMS = [Platform.SENSOR]
# the price tracker also has controls on each watch list's page for adding and removing products
PRICE_PLATFORMS = [Platform.SENSOR, Platform.TEXT, Platform.SELECT, Platform.BUTTON]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type NewWorldConfigEntry = ConfigEntry[NewWorldCoordinator]


def _coordinators(hass: HomeAssistant, account: str | None) -> list[NewWorldCoordinator]:
    out = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        coord = getattr(entry, "runtime_data", None)
        if isinstance(coord, NewWorldCoordinator) and (not account or entry.title.lower() == account.lower()):
            out.append(coord)
    return out


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async def get_orders(call: ServiceCall) -> ServiceResponse:
        since = call.data.get("since")
        since = dt_util.as_utc(since) if since else None
        rows = []
        for coord in _coordinators(hass, call.data.get("account")):
            for order in coord.data or []:
                when = _when(order)
                if since and when and when < since:
                    continue
                rows.append((when, {"account": coord.config_entry.title, **public(order)}))
        rows.sort(key=lambda r: r[0] or dt_util.utcnow(), reverse=True)
        return {"orders": [r[1] for r in rows[: call.data.get("limit", 20)]]}

    async def refresh(call: ServiceCall) -> None:
        for coord in _coordinators(hass, call.data.get("account")):
            await coord.async_refresh()

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_ORDERS,
        get_orders,
        schema=vol.Schema(
            {
                vol.Optional("account"): cv.string,
                vol.Optional("since"): cv.datetime,
                vol.Optional("limit", default=20): vol.All(vol.Coerce(int), vol.Range(min=1, max=200)),
            }
        ),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_REFRESH, refresh, schema=vol.Schema({vol.Optional("account"): cv.string})
    )

    async def check_prices(call: ServiceCall) -> None:
        from .prices import PriceCoordinator

        for entry in hass.config_entries.async_entries(DOMAIN):
            coord = getattr(entry, "runtime_data", None)
            if isinstance(coord, PriceCoordinator):
                await coord.async_check_now()

    hass.services.async_register(DOMAIN, SERVICE_CHECK_PRICES, check_prices, schema=vol.Schema({}))

    # the dashboard cards: what they ask for, and the cards themselves, which Home Assistant loads by itself
    from .prices_ws import async_setup as async_setup_ws

    async_setup_ws(hass)
    await _async_register_cards(hass)
    return True


async def _async_register_cards(hass: HomeAssistant) -> None:
    """Serve the cards' file and have every dashboard load it. The version in the address makes browsers
    fetch the new file after an update instead of keeping an old one."""
    from pathlib import Path

    if hass.http is None:
        return
    from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL, add_extra_js_url
    from homeassistant.components.http import StaticPathConfig
    from homeassistant.loader import async_get_integration

    path = Path(__file__).parent / "frontend" / CARDS_FILE
    version = (await async_get_integration(hass, DOMAIN)).version
    await hass.http.async_register_static_paths([StaticPathConfig(CARDS_URL, str(path), False)])
    if DATA_EXTRA_MODULE_URL in hass.data:
        add_extra_js_url(hass, f"{CARDS_URL}?v={version}")


async def _async_setup_prices(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """The price tracker: a separate entry that needs no sign-in."""
    from .prices import PriceCoordinator, make_client

    coordinator = PriceCoordinator(hass, entry, make_client(hass))
    await coordinator.async_load()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_prices_changed))
    await hass.config_entries.async_forward_entry_setups(entry, PRICE_PLATFORMS)
    return True


async def _async_prices_changed(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The watch lists changed: add and take away entities in place, then look up any new product's price."""
    coordinator = entry.runtime_data
    coordinator.async_sync()
    coordinator.async_sync_devices()
    await coordinator.async_refresh()


async def async_setup_entry(hass: HomeAssistant, entry: NewWorldConfigEntry) -> bool:
    if entry.data.get(CONF_KIND) == KIND_PRICES:
        return await _async_setup_prices(hass, entry)
    # Its own connection with no shared cookie jar: each person's sign-in is kept apart from everyone else's.
    session = async_create_clientsession(hass, cookie_jar=aiohttp.DummyCookieJar())
    data = entry.data

    def make(cookie: str, club: dict | None) -> NewWorldClient:
        login = None
        if data.get(CONF_EMAIL):
            # Signs in again by itself when New World ends the session. "careful": with nobody watching,
            # the password is never sent twice in a short while, whatever goes wrong.
            login = ClubPlus(
                session,
                data[CONF_EMAIL],
                data.get(CONF_PASSWORD, ""),
                data.get(CONF_DEVICE, ""),
                club,
                DEFAULT_CLUB_KEY_URL,
                DEFAULT_CLUB_API,
                careful=True,
            )
        return NewWorldClient(
            session,
            cookie,
            data.get(CONF_LIST_URL) or DEFAULT_LIST_URL,
            data.get(CONF_ORDER_URL) or DEFAULT_ORDER_URL,
            data.get(CONF_TOKEN_URL) or DEFAULT_TOKEN_URL,
            login=login,
            sso_url=DEFAULT_SSO_URL,
        )

    coordinator = NewWorldCoordinator(hass, entry, make(data.get(CONF_COOKIE) or "", data.get(CONF_CLUB)))
    kept = await coordinator.async_load()
    if kept:
        coordinator.client = make(*kept)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload(hass: HomeAssistant, entry: NewWorldConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: NewWorldConfigEntry) -> bool:
    if entry.data.get(CONF_KIND) == KIND_PRICES:
        return await hass.config_entries.async_unload_platforms(entry, PRICE_PLATFORMS)
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """When the price tracker is deleted, so is its kept price history and its Repairs notices."""
    if entry.data.get(CONF_KIND) != KIND_PRICES:
        return
    from homeassistant.helpers import issue_registry as ir
    from homeassistant.helpers.storage import Store

    await Store(hass, 1, f"{DOMAIN}.prices.{entry.entry_id}").async_remove()
    for domain, issue in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue.startswith("not_sold_"):
            ir.async_delete_issue(hass, DOMAIN, issue)
