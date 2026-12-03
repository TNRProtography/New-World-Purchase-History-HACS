"""The setup form. Add the integration once per person to see several people's shops."""

from __future__ import annotations

from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.util import dt as dt_util

from .api import NewWorldAuthError, NewWorldClient, NewWorldError, cookie_line, parse_cookie
from .coordinator import check_minutes
from .const import (
    CONF_COOKIE,
    CONF_MINUTES,
    CONF_LIST_URL,
    CONF_NAME,
    CONF_ORDER_URL,
    CONF_SINCE,
    CONF_TOKEN_URL,
    MIN_MINUTES,
    DEFAULT_LIST_URL,
    DEFAULT_ORDER_URL,
    DEFAULT_TOKEN_URL,
    DOMAIN,
)

_SECRET = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
_URL = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.URL))


def _schema(d: dict[str, Any]) -> vol.Schema:
    fields: dict[Any, Any] = {
        vol.Required(CONF_NAME, default=d.get(CONF_NAME, "")): selector.TextSelector(),
        vol.Required(CONF_SINCE, default=d.get(CONF_SINCE) or dt_util.now().date().isoformat()): selector.DateSelector(),
        vol.Required(CONF_COOKIE): _SECRET,
    }
    if not DEFAULT_LIST_URL:
        fields[vol.Required(CONF_LIST_URL, default=d.get(CONF_LIST_URL, ""))] = _URL
    if not DEFAULT_ORDER_URL:
        fields[vol.Required(CONF_ORDER_URL, default=d.get(CONF_ORDER_URL, ""))] = _URL
    if not (DEFAULT_LIST_URL and DEFAULT_ORDER_URL):
        fields[vol.Optional(CONF_TOKEN_URL, default=d.get(CONF_TOKEN_URL) or DEFAULT_TOKEN_URL)] = _URL
    return vol.Schema(fields)


class NewWorldConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def _try(self, d: dict[str, Any]) -> tuple[dict | None, str, str]:
        """Sign in, list the shops and open one. Returns (what was found, error key, plain-English detail)."""
        session = async_create_clientsession(self.hass, cookie_jar=aiohttp.DummyCookieJar())
        try:
            client = NewWorldClient(
                session,
                d[CONF_COOKIE],
                d.get(CONF_LIST_URL) or DEFAULT_LIST_URL,
                d.get(CONF_ORDER_URL) or DEFAULT_ORDER_URL,
                d.get(CONF_TOKEN_URL) or DEFAULT_TOKEN_URL,
            )
            return await client.async_test(), "", ""
        except NewWorldAuthError as err:
            return None, "invalid_auth", str(err)
        except NewWorldError as err:
            return None, "cannot_connect", str(err)
        except ValueError as err:  # an address that isn't an address
            return None, "bad_address", str(err)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            found, key, detail = await self._try(user_input)
            if found:
                # one entry per New World customer, so the same person can't be added twice
                await self.async_set_unique_id(found["customer"] or user_input[CONF_NAME].strip().lower())
                self._abort_if_unique_id_configured()
                # keep only the sign-in line, whatever else was pasted with it
                data = {**user_input, CONF_COOKIE: cookie_line(parse_cookie(user_input[CONF_COOKIE]))}
                return self.async_create_entry(title=user_input[CONF_NAME].strip(), data=data)
            errors["base"] = key
        return self.async_show_form(
            step_id="user",
            data_schema=_schema(user_input or {}),
            errors=errors,
            description_placeholders={"detail": detail},
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            data = {**entry.data, CONF_COOKIE: cookie_line(parse_cookie(user_input[CONF_COOKIE]))}
            found, key, detail = await self._try(data)
            if found:
                return self.async_update_reload_and_abort(entry, data=data)
            errors["base"] = key
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_COOKIE): _SECRET}),
            errors=errors,
            description_placeholders={"detail": detail, "name": entry.title},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return NewWorldOptionsFlow()


class NewWorldOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        entry = self.config_entry
        since = entry.options.get(CONF_SINCE) or entry.data.get(CONF_SINCE)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SINCE, default=since): selector.DateSelector(),
                    vol.Required(CONF_MINUTES, default=check_minutes(entry)): selector.NumberSelector(
                        selector.NumberSelectorConfig(min=MIN_MINUTES, max=1440, step=5, mode=selector.NumberSelectorMode.BOX)
                    ),
                }
            ),
        )
