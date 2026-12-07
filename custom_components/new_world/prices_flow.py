"""The price tracker's forms: setting it up, and its Configure screens for the watch lists."""

from __future__ import annotations

import copy
import uuid
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlowResult, OptionsFlow
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from .api import NewWorldError
from .const import CONF_KIND, CONF_LISTS, DOMAIN, KIND_PRICES, PRICE_TRACKER_ID
from .prices import PriceCoordinator, make_client, pair, watched
from .prices_api import PriceClient, describe_deal, money, name_from, product_id_from

KEEP = "keep"
DELETE = "delete"


def _store_choices(stores: list[dict], leave_out: set[str] | None = None) -> list[selector.SelectOptionDict]:
    leave_out = leave_out or set()
    return [
        selector.SelectOptionDict(
            value=s["id"],
            label=s["name"] + (f" ({s['city']})" if s.get("city") and s["city"].lower() not in s["name"].lower() else "")
            + (" · North Island" if s.get("island") == "NI" else " · South Island" if s.get("island") == "SI" else ""),
        )
        for s in stores
        if s["id"] not in leave_out
    ]


def _select(options: list, multiple: bool = False, dropdown: bool = True) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options,
            multiple=multiple,
            mode=selector.SelectSelectorMode.DROPDOWN if dropdown else selector.SelectSelectorMode.LIST,
        )
    )


_HISTORY = selector.SelectSelector(
    selector.SelectSelectorConfig(options=[KEEP, DELETE], mode=selector.SelectSelectorMode.LIST, translation_key="history")
)


def _store_entry(store: dict, club: bool) -> dict:
    return {"name": store["name"], "island": store.get("island"), "club": bool(club)}


def _product_entry(item: dict) -> dict:
    return {k: item.get(k) for k in ("name", "brand", "size", "image")}


def _line(item: dict) -> str:
    """One search result as text: name, size, today's price, and any deal."""
    bits = [item.get("name") or item["product_id"]]
    if item.get("size"):
        bits.append(item["size"])
    price = money(item.get("price")) + (" per kg" if item.get("per") == "kg" else "")
    bits.append(price)
    if deal := describe_deal(item.get("deal"), item.get("per") or "each"):
        bits.append(deal)
    if item.get("club_price") is not None and item.get("price") is not None and item["club_price"] < item["price"]:
        bits.append(f"Club+ {money(item['club_price'])}")
    return " · ".join(bits)


def _picture_list(items: list[dict]) -> str:
    """The search results with their pictures, for the text above the choices."""
    rows = []
    for n, item in enumerate(items, 1):
        pic = f"<img src=\"{item['image']}\" width=\"48\" height=\"48\"> " if item.get("image") else ""
        rows.append(f"**{n}.** {pic}**{item.get('name') or item['product_id']}** · {' · '.join(_line(item).split(' · ')[1:])}")
    return "\n\n---\n\n".join(rows)


class PriceSetupMixin:
    """The setup form's steps for adding the price tracker. Mixed into the integration's own setup form."""

    _price_client: PriceClient | None = None
    _price_stores: list[dict] | None = None

    async def async_step_prices(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if any(e.unique_id == PRICE_TRACKER_ID for e in self._async_current_entries(include_ignore=False)):
            return self.async_abort(reason="tracker_exists")
        await self.async_set_unique_id(PRICE_TRACKER_ID)
        errors: dict[str, str] = {}
        detail = ""
        if user_input is not None:
            try:
                self._price_client = self._price_client or make_client(self.hass)
                self._price_stores = await self._price_client.async_stores()
            except NewWorldError as err:
                errors["base"], detail = "cannot_connect", str(err)
            else:
                return await self.async_step_prices_list()
        return self.async_show_form(
            step_id="prices", data_schema=vol.Schema({}), errors=errors, description_placeholders={"detail": detail}
        )

    async def async_step_prices_list(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        stores = self._price_stores or []
        if user_input is not None:
            store = next(s for s in stores if s["id"] == user_input["store"])
            lid = uuid.uuid4().hex[:8]
            lists = {
                lid: {
                    "name": user_input["name"].strip() or "Watch list",
                    "stores": {store["id"]: _store_entry(store, user_input.get("club", False))},
                    "products": {},
                    "excluded": {},
                }
            }
            return self.async_create_entry(
                title="Price tracker", data={CONF_KIND: KIND_PRICES}, options={CONF_LISTS: lists}
            )
        return self.async_show_form(
            step_id="prices_list",
            data_schema=vol.Schema(
                {
                    vol.Required("name", default="Weekly basics"): selector.TextSelector(),
                    vol.Required("store"): _select(_store_choices(stores)),
                    vol.Optional("club", default=True): selector.BooleanSelector(),
                }
            ),
        )


class PriceOptionsFlow(OptionsFlow):
    """Configure: the watch lists. Changes are held until "Save and close"."""

    def __init__(self) -> None:
        self._lists: dict[str, dict] | None = None
        self._list: str | None = None
        self._found: list[dict] = []
        self._forget: set[str] = set()      # (store|product) pairs whose kept history is to be deleted
        self._forget_entities: set[str] = set()   # ...and whose sensors' recorded history is to be deleted

    # ---- helpers

    @property
    def _coord(self) -> PriceCoordinator | None:
        coord = getattr(self.config_entry, "runtime_data", None)
        return coord if isinstance(coord, PriceCoordinator) else None

    def _start(self) -> None:
        if self._lists is None:
            self._lists = copy.deepcopy(self.config_entry.options.get(CONF_LISTS) or {})

    @property
    def _cur(self) -> dict:
        assert self._lists is not None and self._list is not None
        return self._lists[self._list]

    def _first_store(self) -> dict:
        sid, s = next(iter(self._cur["stores"].items()))
        return {"id": sid, "name": s["name"], "island": s.get("island")}

    def _still_watched(self) -> set[str]:
        return {pair(s, p) for lst in (self._lists or {}).values() for s, p in watched(lst)}

    def _drop(self, before: set[str], history: str) -> None:
        """After something was taken off: note which histories to delete, if asked to."""
        if history == DELETE:
            self._forget |= {k for k in before if k not in self._still_watched()}
            self._forget_entities |= before

    async def _stores(self) -> list[dict]:
        coord = self._coord
        return await coord.async_get_stores() if coord else []

    # ---- the top

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        self._start()
        if self._coord is None:
            return self.async_abort(reason="not_running")
        return await self.async_step_top()

    async def async_step_top(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._lists is not None
        menu = ["new_list"] + (["pick_list"] if self._lists else []) + ["check_now", "save"]
        names = ", ".join(lst["name"] for lst in self._lists.values()) or "none yet"
        return self.async_show_menu(step_id="top", menu_options=menu, description_placeholders={"lists": names})

    async def async_step_check_now(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._coord:
            self.hass.async_create_task(self._coord.async_check_now())
        return await self.async_step_top()

    async def async_step_new_list(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        detail = ""
        try:
            stores = await self._stores()
        except NewWorldError as err:
            return self.async_abort(reason="cannot_connect", description_placeholders={"detail": str(err)})
        if user_input is not None:
            store = next(s for s in stores if s["id"] == user_input["store"])
            lid = uuid.uuid4().hex[:8]
            assert self._lists is not None
            self._lists[lid] = {
                "name": user_input["name"].strip() or "Watch list",
                "stores": {store["id"]: _store_entry(store, user_input.get("club", False))},
                "products": {},
                "excluded": {},
            }
            self._list = lid
            return await self.async_step_list()
        return self.async_show_form(
            step_id="new_list",
            data_schema=vol.Schema(
                {
                    vol.Required("name"): selector.TextSelector(),
                    vol.Required("store"): _select(_store_choices(stores)),
                    vol.Optional("club", default=True): selector.BooleanSelector(),
                }
            ),
            errors=errors,
            description_placeholders={"detail": detail},
        )

    async def async_step_pick_list(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._lists is not None
        if user_input is not None:
            self._list = user_input["list"]
            return await self.async_step_list()
        choices = [
            selector.SelectOptionDict(
                value=lid, label=f"{lst['name']} ({len(lst['products'])} products, {len(lst['stores'])} stores)"
            )
            for lid, lst in self._lists.items()
        ]
        return self.async_show_form(
            step_id="pick_list", data_schema=vol.Schema({vol.Required("list"): _select(choices, dropdown=False)})
        )

    async def async_step_save(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        coord = self._coord
        if coord and self._forget_entities:
            await self._clear_recorded(self._forget_entities)
        if coord and self._forget:
            await coord.async_forget(self._forget)
        return self.async_create_entry(data={**self.config_entry.options, CONF_LISTS: self._lists or {}})

    async def _clear_recorded(self, keys: set[str]) -> None:
        """Delete the recorder's history of the sensors that showed these (store, product) pairs."""
        entry_id = self.config_entry.entry_id
        registry = er.async_get(self.hass)
        ids = []
        for ent in er.async_entries_for_config_entry(registry, entry_id):
            uid = ent.unique_id or ""
            for key in keys:
                sid, pid = key.split("|", 1)
                if f"_{sid}_{pid}" in uid and uid.startswith(entry_id) and not self._still_has(uid):
                    ids.append(ent.entity_id)
        if not ids:
            return
        try:
            from homeassistant.components.recorder import get_instance

            get_instance(self.hass).async_clear_statistics(ids)
            await self.hass.services.async_call(
                "recorder", "purge_entities", {"entity_id": ids, "keep_days": 0}, blocking=False
            )
        except Exception:  # noqa: BLE001 - the recorder may not be running; the sensors still go
            pass

    def _still_has(self, unique_id: str) -> bool:
        """Whether a sensor will still be there after saving (the same product may be on two lists)."""
        entry_id = self.config_entry.entry_id
        for lid, lst in (self._lists or {}).items():
            for sid, pid in watched(lst):
                if unique_id.startswith(f"{entry_id}_{lid}_{sid}_{pid}"):
                    return True
        return False

    # ---- one list

    async def async_step_list(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        lst = self._cur
        menu = ["search", "paste"]
        if lst["products"]:
            menu.append("remove_products")
        menu += ["add_store", "store_settings", "rename_list", "delete_list", "top", "save"]
        products = "\n".join(
            f"- {p.get('name') or pid}{' ' + p['size'] if p.get('size') else ''}" for pid, p in lst["products"].items()
        ) or "No products yet."
        stores = ", ".join(
            s["name"] + (" (with Club+ price)" if s.get("club") else "") for s in lst["stores"].values()
        )
        return self.async_show_menu(
            step_id="list",
            menu_options=menu,
            description_placeholders={"name": lst["name"], "stores": stores, "products": products},
        )

    def _add(self, items: list[dict]) -> None:
        for item in items:
            self._cur["products"][item["product_id"]] = _product_entry(item)

    async def async_step_search(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        detail = ""
        store = self._first_store()
        if user_input is not None:
            try:
                self._found = await self._coord.client.async_search(store, user_input["query"])  # type: ignore[union-attr]
            except NewWorldError as err:
                errors["base"], detail = "cannot_connect", str(err)
            else:
                if self._found:
                    return await self.async_step_results()
                errors["base"] = "nothing_found"
        return self.async_show_form(
            step_id="search",
            data_schema=vol.Schema({vol.Required("query"): selector.TextSelector()}),
            errors=errors,
            description_placeholders={"store": store["name"], "detail": detail},
        )

    async def async_step_results(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            picked = set(user_input.get("products") or [])
            self._add([i for i in self._found if i["product_id"] in picked])
            return await self.async_step_list()
        have = self._cur["products"]
        choices = [
            selector.SelectOptionDict(
                value=i["product_id"],
                label=f"{n}. {_line(i)}" + (" (already on this list)" if i["product_id"] in have else ""),
            )
            for n, i in enumerate(self._found, 1)
        ]
        return self.async_show_form(
            step_id="results",
            data_schema=vol.Schema({vol.Optional("products", default=[]): _select(choices, multiple=True, dropdown=False)}),
            description_placeholders={"store": self._first_store()["name"], "results": _picture_list(self._found)},
        )

    async def async_step_paste(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        detail = ""
        store = self._first_store()
        if user_input is not None:
            pid = product_id_from(user_input["url"])
            if not pid:
                errors["base"] = "bad_link"
            else:
                try:
                    got = await self._coord.client.async_prices(store, [pid])  # type: ignore[union-attr]
                except NewWorldError as err:
                    errors["base"], detail = "cannot_connect", str(err)
                else:
                    from .prices_api import image_for

                    item = got.get(pid) or {
                        "product_id": pid,
                        "name": name_from(user_input["url"]) or pid,
                        "image": image_for(pid),
                    }
                    self._add([item])
                    return await self.async_step_list()
        return self.async_show_form(
            step_id="paste",
            data_schema=vol.Schema({vol.Required("url"): selector.TextSelector()}),
            errors=errors,
            description_placeholders={"store": store["name"], "detail": detail},
        )

    async def async_step_remove_products(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        lst = self._cur
        if user_input is not None:
            gone = set(user_input.get("products") or [])
            before = {pair(s, p) for s, p in watched(lst) if p in gone}
            for pid in gone:
                lst["products"].pop(pid, None)
                for skip in lst["excluded"].values():
                    if pid in skip:
                        skip.remove(pid)
            self._drop(before, user_input.get("history", KEEP))
            return await self.async_step_list()
        choices = [
            selector.SelectOptionDict(value=pid, label=f"{p.get('name') or pid}{' ' + p['size'] if p.get('size') else ''}")
            for pid, p in lst["products"].items()
        ]
        return self.async_show_form(
            step_id="remove_products",
            data_schema=vol.Schema(
                {
                    vol.Optional("products", default=[]): _select(choices, multiple=True, dropdown=False),
                    vol.Required("history", default=KEEP): _HISTORY,
                }
            ),
        )

    async def async_step_add_store(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        lst = self._cur
        try:
            stores = await self._stores()
        except NewWorldError as err:
            return self.async_abort(reason="cannot_connect", description_placeholders={"detail": str(err)})
        if user_input is not None:
            for sid in user_input.get("stores") or []:
                store = next(s for s in stores if s["id"] == sid)
                lst["stores"][sid] = _store_entry(store, user_input.get("club", False))
            return await self.async_step_list()
        return self.async_show_form(
            step_id="add_store",
            data_schema=vol.Schema(
                {
                    vol.Optional("stores", default=[]): _select(_store_choices(stores, set(lst["stores"])), multiple=True),
                    vol.Optional("club", default=True): selector.BooleanSelector(),
                }
            ),
            description_placeholders={"name": lst["name"]},
        )

    async def async_step_store_settings(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        lst = self._cur
        errors: dict[str, str] = {}
        if user_input is not None:
            gone = set(user_input.get("remove") or [])
            if gone >= set(lst["stores"]):
                errors["base"] = "last_store"
            else:
                for sid, s in lst["stores"].items():
                    s["club"] = sid in set(user_input.get("club") or [])
                before = {pair(s, p) for s, p in watched(lst) if s in gone}
                for sid in gone:
                    lst["stores"].pop(sid, None)
                    lst["excluded"].pop(sid, None)
                self._drop(before, user_input.get("history", KEEP))
                return await self.async_step_list()
        choices = [selector.SelectOptionDict(value=sid, label=s["name"]) for sid, s in lst["stores"].items()]
        return self.async_show_form(
            step_id="store_settings",
            data_schema=vol.Schema(
                {
                    vol.Optional("club", default=[sid for sid, s in lst["stores"].items() if s.get("club")]): _select(
                        choices, multiple=True, dropdown=False
                    ),
                    vol.Optional("remove", default=[]): _select(choices, multiple=True, dropdown=False),
                    vol.Required("history", default=KEEP): _HISTORY,
                }
            ),
            errors=errors,
            description_placeholders={"name": lst["name"]},
        )

    async def async_step_rename_list(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._cur["name"] = user_input["name"].strip() or self._cur["name"]
            return await self.async_step_list()
        return self.async_show_form(
            step_id="rename_list",
            data_schema=vol.Schema({vol.Required("name", default=self._cur["name"]): selector.TextSelector()}),
        )

    async def async_step_delete_list(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            if user_input.get("confirm"):
                assert self._lists is not None and self._list is not None
                before = set(pair(s, p) for s, p in watched(self._cur))
                self._lists.pop(self._list)
                self._list = None
                self._drop(before, user_input.get("history", KEEP))
                return await self.async_step_top()
            return await self.async_step_list()
        return self.async_show_form(
            step_id="delete_list",
            data_schema=vol.Schema(
                {
                    vol.Required("confirm", default=False): selector.BooleanSelector(),
                    vol.Required("history", default=KEEP): _HISTORY,
                }
            ),
            description_placeholders={"name": self._cur["name"]},
        )
