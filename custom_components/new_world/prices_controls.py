"""Controls on each watch list's own page: find a product (words or a link), pick it from the results, and add
it with a button. And pick a product to take off the list."""

from __future__ import annotations

import copy
from collections.abc import Callable

from homeassistant.components.button import ButtonEntity
from homeassistant.components.select import SelectEntity
from homeassistant.components.text import TextEntity, TextMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import NewWorldError
from .const import CONF_LISTS, DOMAIN
from .prices import PriceCoordinator, watch_lists
from .prices_api import one_line
from .prices_sensor import list_device

PICK_FIRST = "Search for a product first"
NOTHING_TO_REMOVE = "No products on this list"
CHOOSE_ONE = "Pick a product to remove"


def _state(hass: HomeAssistant, key: str) -> dict:
    """What has been searched for and picked on one list's page. Kept while Home Assistant runs, so that
    adding a product (which reloads the tracker) doesn't wipe the search results."""
    return hass.data.setdefault(f"{DOMAIN}_picks", {}).setdefault(
        key, {"query": "", "found": [], "chosen": None, "remove": None}
    )


def _signal(key: str) -> str:
    return f"{DOMAIN}_picks_{key}"


def cleanup(hass: HomeAssistant, entry: ConfigEntry, domain: str, keep: set[str]) -> None:
    """Take away this kind of control for lists that no longer exist."""
    registry = er.async_get(hass)
    for ent in er.async_entries_for_config_entry(registry, entry.entry_id):
        if ent.domain == domain and ent.unique_id not in keep:
            registry.async_remove(ent.entity_id)


async def _setup(
    hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback, domain: str, kinds: list[Callable]
) -> None:
    coord: PriceCoordinator = entry.runtime_data
    entities = [kind(coord, lid) for lid in watch_lists(entry) for kind in kinds]
    cleanup(hass, entry, domain, {e.unique_id for e in entities})
    add(entities)


async def setup_text(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    await _setup(hass, entry, add, "text", [FindProduct])


async def setup_select(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    await _setup(hass, entry, add, "select", [SearchResults, ProductToRemove])


async def setup_button(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    await _setup(hass, entry, add, "button", [AddProduct, RemoveProduct])


class _Control(Entity):
    _attr_has_entity_name = True

    def __init__(self, coord: PriceCoordinator, list_id: str, key: str, name: str, icon: str) -> None:
        self.coord = coord
        self.list_id = list_id
        entry = coord.config_entry
        self.pick_key = f"{entry.entry_id}_{list_id}"
        self._attr_unique_id = f"{entry.entry_id}_{list_id}_{key}"
        self._attr_name = name
        self._attr_icon = icon
        self._attr_device_info = list_device(entry, list_id)

    @property
    def picks(self) -> dict:
        return _state(self.hass, self.pick_key)

    def _list(self) -> dict:
        return watch_lists(self.coord.config_entry).get(self.list_id, {})

    def _store(self) -> dict:
        sid, s = next(iter(self._list().get("stores", {}).items()))
        return {"id": sid, "name": s.get("name") or sid, "island": s.get("island")}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, _signal(self.pick_key), self._changed_elsewhere))

    @callback
    def _changed_elsewhere(self) -> None:
        self.async_write_ha_state()

    @callback
    def _changed(self) -> None:
        async_dispatcher_send(self.hass, _signal(self.pick_key))

    def _save(self, change: Callable[[dict], None]) -> None:
        """Change this list and save it. The tracker then reloads and looks up any new product's price."""
        entry = self.coord.config_entry
        lists = copy.deepcopy(entry.options.get(CONF_LISTS) or {})
        if self.list_id not in lists:
            raise HomeAssistantError("This watch list no longer exists.")
        change(lists[self.list_id])
        self.hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_LISTS: lists})


class FindProduct(_Control, TextEntity):
    """Type some words, or paste a product page's address, and press Enter."""

    _attr_mode = TextMode.TEXT
    _attr_native_max = 255

    def __init__(self, coord: PriceCoordinator, list_id: str) -> None:
        super().__init__(coord, list_id, "find", "Find a product", "mdi:magnify")

    @property
    def native_value(self) -> str:
        return self.picks["query"]

    async def async_set_value(self, value: str) -> None:
        query = " ".join((value or "").split())
        picks = self.picks
        picks["query"] = query
        if not query:
            picks["found"], picks["chosen"] = [], None
            self._changed()
            return
        store = self._store()
        try:
            found = await self.coord.client.async_search(store, query)
        except NewWorldError as err:
            raise HomeAssistantError(f"Couldn't search New World: {err}") from err
        picks["found"] = found
        picks["chosen"] = found[0]["product_id"] if found else None
        self._changed()
        if not found:
            raise HomeAssistantError(f"Nothing at {store['name']} matched “{query}”. Try other words.")


class SearchResults(_Control, SelectEntity):
    """What the search found. The first is picked already."""

    def __init__(self, coord: PriceCoordinator, list_id: str) -> None:
        super().__init__(coord, list_id, "results", "Search results", "mdi:format-list-bulleted")

    def _labels(self) -> list[tuple[str, str]]:
        have = self._list().get("products", {})
        return [
            (i["product_id"], f"{n}. {one_line(i)}" + (" (on this list)" if i["product_id"] in have else ""))
            for n, i in enumerate(self.picks["found"], 1)
        ]

    @property
    def options(self) -> list[str]:
        return [label for _, label in self._labels()] or [PICK_FIRST]

    @property
    def current_option(self) -> str | None:
        chosen = self.picks["chosen"]
        return next((label for pid, label in self._labels() if pid == chosen), PICK_FIRST if not self.picks["found"] else None)

    @property
    def entity_picture(self) -> str | None:
        chosen = self.picks["chosen"]
        return next((i.get("image") for i in self.picks["found"] if i["product_id"] == chosen), None)

    async def async_select_option(self, option: str) -> None:
        for pid, label in self._labels():
            if label == option:
                self.picks["chosen"] = pid
                self._changed()
                return


class AddProduct(_Control, ButtonEntity):
    """Put the picked search result on the list, at every one of its stores."""

    def __init__(self, coord: PriceCoordinator, list_id: str) -> None:
        super().__init__(coord, list_id, "add", "Add to watch list", "mdi:playlist-plus")

    async def async_press(self) -> None:
        from .prices_flow import _product_entry

        chosen = self.picks["chosen"]
        item = next((i for i in self.picks["found"] if i["product_id"] == chosen), None)
        if not item:
            raise HomeAssistantError("Search for a product and pick it from the search results first.")
        if chosen in self._list().get("products", {}):
            raise HomeAssistantError(f"{item.get('name') or chosen} is already on this list.")

        def add(lst: dict) -> None:
            lst.setdefault("products", {})[chosen] = _product_entry(item)

        self._save(add)


class ProductToRemove(_Control, SelectEntity):
    """The products on the list, to pick one to take off."""

    def __init__(self, coord: PriceCoordinator, list_id: str) -> None:
        super().__init__(coord, list_id, "remove_pick", "Product to remove", "mdi:playlist-minus")

    def _labels(self) -> list[tuple[str, str]]:
        out, seen = [], set()
        for pid, p in self._list().get("products", {}).items():
            label = f"{p.get('name') or pid}{' ' + p['size'] if p.get('size') else ''}"
            if label in seen:
                label = f"{label} ({pid})"
            seen.add(label)
            out.append((pid, label))
        return out

    @property
    def options(self) -> list[str]:
        labels = [label for _, label in self._labels()]
        return [CHOOSE_ONE, *labels] if labels else [NOTHING_TO_REMOVE]

    @property
    def current_option(self) -> str | None:
        chosen = self.picks["remove"]
        found = next((label for pid, label in self._labels() if pid == chosen), None)
        return found or self.options[0]

    async def async_select_option(self, option: str) -> None:
        self.picks["remove"] = next((pid for pid, label in self._labels() if label == option), None)
        self._changed()


class RemoveProduct(_Control, ButtonEntity):
    """Take the picked product off the list. Its price history is kept."""

    def __init__(self, coord: PriceCoordinator, list_id: str) -> None:
        super().__init__(coord, list_id, "remove", "Remove from watch list", "mdi:delete-outline")

    async def async_press(self) -> None:
        chosen = self.picks["remove"]
        if not chosen or chosen not in self._list().get("products", {}):
            raise HomeAssistantError("Pick a product in “Product to remove” first.")

        def drop(lst: dict) -> None:
            lst.get("products", {}).pop(chosen, None)
            for skip in lst.get("excluded", {}).values():
                if chosen in skip:
                    skip.remove(chosen)

        self.picks["remove"] = None
        self._save(drop)
