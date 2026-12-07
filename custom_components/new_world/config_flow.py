"""The setup form. Add the integration once per person to see several people's shops."""

from __future__ import annotations

import uuid
from typing import Any

import aiohttp
import voluptuous as vol

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.util import dt as dt_util

from .api import (
    ClubPlus,
    CodeNeeded,
    NewWorldAuthError,
    NewWorldClient,
    NewWorldError,
    NewWorldSignInError,
    WrongCode,
    WrongPassword,
)
from .coordinator import check_minutes
from .prices_flow import PriceOptionsFlow, PriceSetupMixin
from .const import (
    CONF_CLUB,
    CONF_CODE,
    CONF_COOKIE,
    CONF_DEVICE,
    CONF_EMAIL,
    CONF_KIND,
    CONF_MINUTES,
    CONF_LIST_URL,
    CONF_NAME,
    CONF_ORDER_URL,
    CONF_PASSWORD,
    CONF_SINCE,
    CONF_TOKEN_URL,
    MIN_MINUTES,
    DEFAULT_CLUB_API,
    DEFAULT_CLUB_KEY_URL,
    DEFAULT_LIST_URL,
    DEFAULT_ORDER_URL,
    DEFAULT_SSO_URL,
    DEFAULT_TOKEN_URL,
    DOMAIN,
    KIND_PRICES,
)

_SECRET = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD))
_URL = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.URL))
_EMAIL = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.EMAIL, autocomplete="username")
)
_PASSWORD = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD, autocomplete="current-password")
)
# what belongs to one way of signing in, and is dropped when the person switches to the other
_PASSWORD_KEYS = (CONF_EMAIL, CONF_PASSWORD, CONF_CLUB)


def _who(d: dict[str, Any]) -> dict[Any, Any]:
    return {
        vol.Required(CONF_NAME, default=d.get(CONF_NAME, "")): selector.TextSelector(),
        vol.Required(CONF_SINCE, default=d.get(CONF_SINCE) or dt_util.now().date().isoformat()): selector.DateSelector(),
    }


def _password_schema(d: dict[str, Any], first_time: bool) -> vol.Schema:
    fields = _who(d) if first_time else {}
    fields[vol.Required(CONF_EMAIL, default=d.get(CONF_EMAIL, ""))] = _EMAIL
    fields[vol.Required(CONF_PASSWORD)] = _PASSWORD
    return vol.Schema(fields)


def _cookie_schema(d: dict[str, Any], first_time: bool) -> vol.Schema:
    fields = _who(d) if first_time else {}
    fields[vol.Required(CONF_COOKIE)] = _SECRET
    if first_time:
        if not DEFAULT_LIST_URL:
            fields[vol.Required(CONF_LIST_URL, default=d.get(CONF_LIST_URL, ""))] = _URL
        if not DEFAULT_ORDER_URL:
            fields[vol.Required(CONF_ORDER_URL, default=d.get(CONF_ORDER_URL, ""))] = _URL
        if not (DEFAULT_LIST_URL and DEFAULT_ORDER_URL):
            fields[vol.Optional(CONF_TOKEN_URL, default=d.get(CONF_TOKEN_URL) or DEFAULT_TOKEN_URL)] = _URL
    return vol.Schema(fields)


class NewWorldConfigFlow(PriceSetupMixin, ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._client: NewWorldClient | None = None
        self._pending: dict[str, Any] = {}      # the form's answers, held while Club+ waits for a code

    def _make(self, d: dict[str, Any]) -> NewWorldClient:
        session = async_create_clientsession(self.hass, cookie_jar=aiohttp.DummyCookieJar())
        club = None
        if d.get(CONF_EMAIL):
            # not "careful": the person is here and has just typed the password, so it is sent when they press Submit
            club = ClubPlus(
                session, d[CONF_EMAIL], d[CONF_PASSWORD], d[CONF_DEVICE], None, DEFAULT_CLUB_KEY_URL, DEFAULT_CLUB_API, careful=False
            )
        return NewWorldClient(
            session,
            "" if club else d[CONF_COOKIE],
            d.get(CONF_LIST_URL) or DEFAULT_LIST_URL,
            d.get(CONF_ORDER_URL) or DEFAULT_ORDER_URL,
            d.get(CONF_TOKEN_URL) or DEFAULT_TOKEN_URL,
            login=club,
            sso_url=DEFAULT_SSO_URL,
        )

    async def _try(self, d: dict[str, Any], client: NewWorldClient | None = None) -> tuple[dict | None, str, str]:
        """Sign in, list the shops and open one. Returns (what was found, error key, plain-English detail)."""
        with_password = bool(d.get(CONF_EMAIL))
        try:
            self._client = client or self._make(d)
            return await self._client.async_test(), "", ""
        except CodeNeeded:
            return None, "code_needed", ""
        except WrongPassword as err:
            return None, "wrong_password", str(err)
        except NewWorldAuthError as err:
            return None, "sign_in_failed" if with_password else "invalid_auth", str(err)
        except NewWorldError as err:
            return None, "cannot_connect", str(err)
        except ValueError as err:  # an address that isn't an address
            return None, "bad_address", str(err)

    async def _done(self, d: dict[str, Any], found: dict) -> ConfigFlowResult:
        """Keep the form's answers together with the sign-in as it stands after being tried.
        New World may have swapped part of it along the way, and the swapped one is the live one."""
        assert self._client is not None
        data = {k: v for k, v in d.items() if k != CONF_CODE}
        data[CONF_COOKIE] = self._client.cookie
        if self._client.club is not None:
            data[CONF_CLUB] = self._client.club
        customer = found.get("customer")
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            if customer and str(entry.unique_id or "").isdigit():
                await self.async_set_unique_id(customer)
                self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(entry, data=data)
        # one entry per New World customer, so the same person can't be added twice
        await self.async_set_unique_id(customer or d[CONF_NAME].strip().lower())
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=d[CONF_NAME].strip(), data=data)

    # ---- first time

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="user", menu_options=["password", "cookie", "prices"])

    async def async_step_password(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._password_step("password", user_input, {})

    async def async_step_cookie(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._cookie_step("cookie", user_input, {})

    # ---- signing in again

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        # say what went wrong with the old sign-in, and how long it had lasted
        problem = getattr(getattr(entry, "runtime_data", None), "last_problem", None)
        return self.async_show_menu(
            step_id="reauth_confirm",
            menu_options=["reauth_password", "reauth_cookie"],
            description_placeholders={"name": entry.title, "detail": f"What happened: {problem}" if problem else ""},
        )

    async def async_step_reauth_password(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._password_step("reauth_password", user_input, dict(self._get_reauth_entry().data))

    async def async_step_reauth_cookie(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._cookie_step("reauth_cookie", user_input, dict(self._get_reauth_entry().data))

    # ---- the forms themselves

    async def _password_step(self, step: str, user_input: dict[str, Any] | None, base: dict[str, Any]) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            d = {**base, **user_input}
            d[CONF_EMAIL] = d[CONF_EMAIL].strip()
            if not d.get(CONF_DEVICE):
                d[CONF_DEVICE] = str(uuid.uuid4())   # made once and kept, as the login page keeps one per browser
            d.pop(CONF_COOKIE, None)
            d.pop(CONF_CLUB, None)
            found, key, detail = await self._try(d)
            if found:
                return await self._done(d, found)
            if key == "code_needed":
                self._pending = d
                return await self.async_step_code()
            errors["base"] = key
        return self.async_show_form(
            step_id=step,
            data_schema=_password_schema({**base, **(user_input or {})}, first_time=step == "password"),
            errors=errors,
            description_placeholders={"detail": detail, "name": base.get(CONF_NAME, "")},
        )

    async def async_step_code(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Club+ asked for a verification code as well as the password."""
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None and self._client is not None:
            try:
                await self._client.async_finish_code(user_input[CONF_CODE])
            except WrongCode as err:
                errors["base"], detail = "wrong_code", str(err)
            except NewWorldAuthError as err:
                errors["base"], detail = "sign_in_failed", str(err)
            except NewWorldError as err:
                errors["base"], detail = "cannot_connect", str(err)
            else:
                found, key, detail = await self._try(self._pending, client=self._client)
                if found:
                    return await self._done(self._pending, found)
                errors["base"] = key
        return self.async_show_form(
            step_id="code",
            data_schema=vol.Schema({vol.Required(CONF_CODE): selector.TextSelector()}),
            errors=errors,
            description_placeholders={"detail": detail},
        )

    async def _cookie_step(self, step: str, user_input: dict[str, Any] | None, base: dict[str, Any]) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            d = {k: v for k, v in {**base, **user_input}.items() if k not in _PASSWORD_KEYS}
            found, key, detail = await self._try(d)
            if found:
                return await self._done(d, found)
            errors["base"] = key
        return self.async_show_form(
            step_id=step,
            data_schema=_cookie_schema({**base, **(user_input or {})}, first_time=step == "cookie"),
            errors=errors,
            description_placeholders={"detail": detail, "name": base.get(CONF_NAME, "")},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        if config_entry.data.get(CONF_KIND) == KIND_PRICES:
            return PriceOptionsFlow()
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
