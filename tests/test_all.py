"""Checks that accounts still work as before, and that the price tracker works against a stand-in New World."""

import json
import re
from datetime import timedelta

import pytest
from homeassistant import config_entries, data_entry_flow
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.new_world.const import (
    DEFAULT_LIST_URL,
    DOMAIN,
    GUEST_TOKEN_URL,
    PRODUCTS_URL,
    STORES_URL,
)
from custom_components.new_world.prices_api import parse_product, product_id_from

MILK = "5000001-EA-000"
CHOC = "5000002-EA-000"
MINCE = "5000003-KGM-000"

STORES = {
    "stores": [
        {"id": "s-grey", "name": "New World Greymouth", "region": "SI", "physicalAddress": {"cityName": "Greymouth"}},
        {"id": "s-hok", "name": "New World Hokitika", "region": "SI", "physicalAddress": {"cityName": "Hokitika"}},
        {"id": "s-alb", "name": "New World Albany", "region": "NI", "physicalAddress": {"cityName": "Auckland"}},
    ]
}


def product(pid, name, price, size="ea", promos=None, sale="UNITS"):
    return {
        "productId": pid,
        "name": name,
        "brand": "Brand",
        "displayName": size,
        "saleType": sale,
        "singlePrice": {"price": price, "comparativePrice": {"pricePerUnit": price, "measureDescription": "1L"}},
        "promotions": promos,
        "availability": ["IN_STORE", "ONLINE"],
    }


CATALOG = {
    "s-grey": {
        MILK: product(MILK, "Blue Milk", 479, "2L"),
        CHOC: product(CHOC, "Chocolate Block", 549, "250g",
                      [{"rewardType": "NEW_PRICE", "rewardValue": 399, "threshold": 1, "cardDependencyFlag": True}]),
        MINCE: product(MINCE, "Beef Mince", 1899, "kg", sale="WEIGHT"),
    },
    "s-hok": {
        MILK: product(MILK, "Blue Milk", 499, "2L",
                      [{"rewardType": "NEW_PRICE", "rewardValue": 800, "threshold": 2, "cardDependencyFlag": False}]),
        MINCE: product(MINCE, "Beef Mince", 1799, "kg", sale="WEIGHT"),
    },
}


def stand_in(aioclient_mock, catalog=CATALOG, calls=None):
    aioclient_mock.post(GUEST_TOKEN_URL, json={"access_token": "guest.key.x"})
    aioclient_mock.get(STORES_URL, json=STORES)

    async def products(method, url, data):
        if calls is not None:
            calls.append(data)
        store = data["storeId"]
        shop = catalog.get(store, {})
        filters = data["algoliaQuery"]["filters"]
        query = data["algoliaQuery"]["query"].lower()
        ids = re.findall(r'productID:"([^"]+)"', filters)
        if ids:
            found = [shop[i] for i in ids if i in shop]
        else:
            found = [p for p in shop.values() if query and query in p["name"].lower()]
        return AiohttpClientMockResponse("POST", url, json={"products": found, "totalHits": len(found)})

    aioclient_mock.post(PRODUCTS_URL, side_effect=products)


# ---------------------------------------------------------------- pure parsing


def test_deals():
    milk = parse_product(CATALOG["s-hok"][MILK])
    assert milk["shelf"] == 4.99 and milk["price"] == 4.00 and milk["club_price"] == 4.00
    assert milk["deal"] == {"quantity": 2, "total": 8.0, "each": 4.0, "club": False, "description": None}
    choc = parse_product(CATALOG["s-grey"][CHOC])
    assert choc["price"] == 5.49 and choc["club_price"] == 3.99 and choc["deal"] is None and choc["club_deal"]["club"]
    mince = parse_product(CATALOG["s-grey"][MINCE])
    assert mince["per"] == "kg" and mince["price"] == 18.99


def test_links():
    assert product_id_from("https://www.newworld.co.nz/shop/product/5046503_ea_000nw?name=red-capsicum") == "5046503-EA-000"
    assert product_id_from("5046503-EA-000") == "5046503-EA-000"
    assert product_id_from("https://www.newworld.co.nz/shop/product/5001234_kgm_000nw") == "5001234-KGM-000"
    assert product_id_from("hello") is None


# ---------------------------------------------------------------- accounts, as before


ORDER_ID = "customer/123/orders/11-STORE-NW-1"


def account_stand_in(aioclient_mock, paid=9.58, qty=2):
    aioclient_mock.post(GUEST_TOKEN_URL, json={"access_token": "person.key.x"})
    aioclient_mock.get(
        DEFAULT_LIST_URL,
        json={"orders": [{"orderId": ORDER_ID, "orderDate": (dt_util.now() - timedelta(days=1)).isoformat(),
                          "source": "IN_STORE", "amount": 958, "store": {"name": "New World Greymouth", "id": "s-grey"}}]},
    )
    aioclient_mock.get(
        re.compile(r"/v1/edge/order/instore\?orderId="),
        json={"summary": {"orderId": ORDER_ID}, "products": [
            {"productId": MILK, "name": "Blue Milk", "quantity": qty, "sale_type": "UNITS", "price": int(paid * 100)}
        ]},
    )


async def test_account_menu_and_cookie_setup(hass, aioclient_mock):
    account_stand_in(aioclient_mock)
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert r["type"] == data_entry_flow.FlowResultType.MENU
    assert r["menu_options"] == ["password", "cookie", "prices"]
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "cookie"})
    assert r["type"] == data_entry_flow.FlowResultType.FORM
    r = await hass.config_entries.flow.async_configure(
        r["flow_id"], {"name": "Dean", "since": "2026-01-01", "cookie": "a=b; c=d"}
    )
    assert r["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY, r
    assert r["title"] == "Dean" and r["result"].unique_id == "123"
    await hass.async_block_till_done()
    assert hass.states.get("sensor.new_world_dean_shops_kept").state == "1"
    assert hass.states.get("sensor.new_world_dean_last_shop").attributes["store"] == "New World Greymouth"
    # the account's own options form is unchanged
    r = await hass.config_entries.options.async_init(r["result"].entry_id)
    assert r["step_id"] == "init" and {str(k) for k in r["data_schema"].schema} == {"since", "minutes"}
    # its actions still work and see only accounts
    got = await hass.services.async_call(DOMAIN, "get_orders", {}, blocking=True, return_response=True)
    assert len(got["orders"]) == 1


# ---------------------------------------------------------------- the price tracker


async def test_tracker_setup_form(hass, aioclient_mock):
    stand_in(aioclient_mock)
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "prices"})
    assert r["step_id"] == "prices"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["step_id"] == "prices_list"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"name": "Basics", "store": "s-grey", "club": True})
    # straight on to adding products
    assert r["step_id"] == "search"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"query": "chocolate"})
    assert r["step_id"] == "results"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"products": [CHOC]})
    assert r["step_id"] == "search" and "Chocolate Block" in r["description_placeholders"]["added"]
    # a pasted link works in the same box (one result: ticked already)
    r = await hass.config_entries.flow.async_configure(
        r["flow_id"], {"query": "https://www.newworld.co.nz/shop/product/5000001_ea_000nw?name=blue-milk"}
    )
    assert r["step_id"] == "results"
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"products": [MILK]})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {})
    assert r["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    lists = r["result"].options["lists"]
    (lst,) = lists.values()
    assert lst["stores"] == {"s-grey": {"name": "New World Greymouth", "island": "SI", "club": True}}
    assert set(lst["products"]) == {CHOC, MILK}
    await hass.async_block_till_done()
    # only one tracker
    r = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "prices"})
    assert r["type"] == data_entry_flow.FlowResultType.ABORT and r["reason"] == "tracker_exists"


def tracker_entry(products=(MILK, CHOC, MINCE), stores=("s-grey", "s-hok")):
    names = {"s-grey": "New World Greymouth", "s-hok": "New World Hokitika"}
    return MockConfigEntry(
        domain=DOMAIN,
        title="Price tracker",
        unique_id="price_tracker",
        data={"kind": "prices"},
        options={"lists": {"l1": {
            "name": "Basics",
            "stores": {s: {"name": names[s], "island": "SI", "club": s == "s-grey"} for s in stores},
            "products": {p: {"name": {MILK: "Blue Milk", CHOC: "Chocolate Block", MINCE: "Beef Mince"}[p], "size": None,
                             "brand": None, "image": None} for p in products},
            "excluded": {},
        }}},
    )


async def test_tracker_sensors_and_not_sold(hass, aioclient_mock):
    stand_in(aioclient_mock)
    entry = tracker_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    reg = er.async_get(hass)
    ents = {e.unique_id: e.entity_id for e in er.async_entries_for_config_entry(reg, entry.entry_id)}
    eid = lambda uid: ents[f"{entry.entry_id}_{uid}"]  # noqa: E731

    hok_milk = hass.states.get(eid(f"l1_s-hok_{MILK}"))
    assert float(hok_milk.state) == 4.0
    a = hok_milk.attributes
    assert a["deal"] == "2 for $8.00: you pay $8.00 for 2, $4.00 each"
    assert a["you_pay_for_deal"] == 8.0 and a["shelf_price"] == 4.99 and a["lowest_in_31_days"] is True
    assert a["unit_of_measurement"] == "NZD" and a["state_class"] == "measurement"

    # Club+ is part of the same sensor, not a sensor of its own
    grey_choc = hass.states.get(eid(f"l1_s-grey_{CHOC}"))
    # Greymouth tracks Club+, so the Club+ price is the main number
    assert float(grey_choc.state) == 3.99
    ca = grey_choc.attributes
    assert ca["price_is"] == "Club+ price" and ca["price_without_club"] == 5.49
    assert "Club+" in ca["deal"] and ca["club_saves"] == 1.5
    assert ca["lowest_31_days"] == 3.99 and ca["lowest_in_31_days"] is True
    assert not any(u.endswith("_club") for u in ents)
    # Hokitika doesn't track Club+ prices
    assert hok_milk.attributes["price_is"] == "price without Club+" and "club_saves" not in hok_milk.attributes

    cheapest = hass.states.get(eid(f"l1_{MILK}_cheapest"))
    assert float(cheapest.state) == 4.0 and cheapest.attributes["store"] == "New World Hokitika"
    assert "club_store" not in cheapest.attributes
    mince = hass.states.get(eid(f"l1_{MINCE}_cheapest"))
    assert float(mince.state) == 17.99

    # chocolate isn't sold at Hokitika: a Repairs notice, the sensor has no price
    iid = f"not_sold_l1_s-hok_{CHOC}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, iid)
    assert hass.states.get(eid(f"l1_s-hok_{CHOC}")).state == "unavailable"

    # "stop following it at this store"
    from custom_components.new_world.repairs import async_create_fix_flow

    issue = ir.async_get(hass).async_get_issue(DOMAIN, iid)
    flow = await async_create_fix_flow(hass, iid, issue.data)
    flow.hass = hass
    r = await flow.async_step_remove()
    assert r["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["lists"]["l1"]["excluded"] == {"s-hok": [CHOC]}
    assert not ir.async_get(hass).async_get_issue(DOMAIN, iid)
    assert not reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_l1_s-hok_{CHOC}")


async def test_tracker_does_not_ask_again_after_restart(hass, aioclient_mock):
    calls = []
    stand_in(aioclient_mock, calls=calls)
    entry = tracker_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    n = len(calls)
    assert n == 2   # one request per store
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(calls) == n
    await hass.services.async_call(DOMAIN, "check_prices", {}, blocking=True)
    assert len(calls) == n + 2


async def test_tracker_options_search_paste_remove(hass, aioclient_mock):
    calls = []
    stand_in(aioclient_mock, calls=calls)
    entry = tracker_entry(products=(MILK,), stores=("s-grey",))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    r = await hass.config_entries.options.async_init(entry.entry_id)
    # only one list: straight into it
    assert r["type"] == data_entry_flow.FlowResultType.MENU and r["step_id"] == "list"
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "search"})
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"query": "chocolate"})
    assert r["step_id"] == "results"
    assert "Chocolate Block" in r["description_placeholders"]["results"]
    assert r["description_placeholders"]["results"].startswith("**1.**")
    (choice,) = r["data_schema"].schema["products"].config["options"]
    assert choice["label"].startswith("1. Chocolate Block")
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"products": [CHOC]})
    assert r["step_id"] == "search"
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"query": "nothing like this"})
    assert r["errors"] == {"base": "nothing_found"}
    r = await hass.config_entries.options.async_configure(
        r["flow_id"], {"query": "https://www.newworld.co.nz/shop/product/5000003_kgm_000nw?name=beef-mince"}
    )
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"products": [MINCE]})
    r = await hass.config_entries.options.async_configure(r["flow_id"], {})
    assert r["step_id"] == "list"
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "add_store"})
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"stores": ["s-hok"], "club": False})
    assert "save" in r["menu_options"]   # saving straight from the list
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "save"})
    assert r["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    lst = entry.options["lists"]["l1"]
    assert set(lst["products"]) == {MILK, CHOC, MINCE} and set(lst["stores"]) == {"s-grey", "s-hok"}
    assert lst["products"][MINCE]["name"] == "Beef Mince"
    reg = er.async_get(hass)
    ents = {e.unique_id: e.entity_id for e in er.async_entries_for_config_entry(reg, entry.entry_id)}
    assert float(hass.states.get(ents[f"{entry.entry_id}_l1_s-hok_{MINCE}"]).state) == 17.99

    # remove the milk and delete its history
    coord = entry.runtime_data
    assert f"s-grey|{MILK}" in coord.history
    r = await hass.config_entries.options.async_init(entry.entry_id)
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "remove_products"})
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"products": [MILK], "history": "delete"})
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "top"})
    r = await hass.config_entries.options.async_configure(r["flow_id"], {"next_step_id": "save"})
    await hass.async_block_till_done()
    coord = entry.runtime_data
    assert f"s-grey|{MILK}" not in coord.history
    assert not reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_l1_s-grey_{MILK}")


async def test_purchase_compared(hass, aioclient_mock):
    account_stand_in(aioclient_mock, paid=9.58, qty=2)
    stand_in(aioclient_mock)
    acct = MockConfigEntry(domain=DOMAIN, title="Dean", unique_id="123",
                           data={"name": "Dean", "since": "2026-01-01", "cookie": "a=b"})
    acct.add_to_hass(hass)
    assert await hass.config_entries.async_setup(acct.entry_id)
    entry = tracker_entry(products=(MILK,), stores=("s-grey",))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = entry.runtime_data
    yesterday = (dt_util.now().date() - timedelta(days=1)).isoformat()
    coord.history[f"s-grey|{MILK}"][yesterday] = [4.29, 4.29]
    coord.async_update_listeners()
    await hass.async_block_till_done()
    reg = er.async_get(hass)
    eid = reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_l1_s-grey_{MILK}")
    a = hass.states.get(eid).attributes
    assert a["last_paid_each"] == 4.79 and a["last_bought_by"] == "Dean"
    assert a["lowest_31_days_when_bought"] == 4.29
    assert a["paid_over_lowest"] == 0.5
    assert a["lowest_31_days"] == 4.29 and a["lowest_in_31_days"] is False


async def test_visitor_turned_away_borrows_account_key(hass, aioclient_mock):
    async def token(method, url, data):
        if data == {}:   # the tracker, as a visitor
            return AiohttpClientMockResponse("POST", url, status=403, text="<html>Just a moment</html>")
        return AiohttpClientMockResponse("POST", url, json={"access_token": "person.key.x"})

    aioclient_mock.post(GUEST_TOKEN_URL, side_effect=token)
    account_stand_in(aioclient_mock)   # its own token mock comes after, and isn't reached
    stand_in(aioclient_mock)
    acct = MockConfigEntry(domain=DOMAIN, title="Dean", unique_id="123",
                           data={"name": "Dean", "since": "2026-01-01", "cookie": "a=b"})
    acct.add_to_hass(hass)
    assert await hass.config_entries.async_setup(acct.entry_id)
    entry = tracker_entry(products=(MILK,), stores=("s-grey",))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.client.borrowed is True
    assert entry.runtime_data.latest[f"s-grey|{MILK}"]["price"] == 4.79


async def test_keep_watching_and_failed_check(hass, aioclient_mock):
    stand_in(aioclient_mock)
    entry = tracker_entry(products=(CHOC,), stores=("s-grey", "s-hok"))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    iid = f"not_sold_l1_s-hok_{CHOC}"
    from custom_components.new_world.repairs import async_create_fix_flow

    flow = await async_create_fix_flow(hass, iid, ir.async_get(hass).async_get_issue(DOMAIN, iid).data)
    flow.hass = hass
    await flow.async_step_keep()
    ir.async_delete_issue(hass, DOMAIN, iid)   # what Repairs does once the flow finishes
    coord = entry.runtime_data
    # New World goes away: the last prices stay on show
    aioclient_mock.clear_requests()
    aioclient_mock.post(GUEST_TOKEN_URL, status=500, text="oops")
    aioclient_mock.post(PRODUCTS_URL, status=503, text="{}")
    await coord.async_check_now()
    await hass.async_block_till_done()
    assert coord.last_problem
    reg = er.async_get(hass)
    eid = reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_l1_s-grey_{CHOC}")
    assert float(hass.states.get(eid).state) == 3.99
    assert not ir.async_get(hass).async_get_issue(DOMAIN, iid)   # kept: not asked again


async def test_controls_on_the_list_page(hass, aioclient_mock):
    stand_in(aioclient_mock)
    entry = tracker_entry(products=(MILK,), stores=("s-grey",))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    reg = er.async_get(hass)
    eid = lambda d, k: reg.async_get_entity_id(d, DOMAIN, f"{entry.entry_id}_l1_{k}")  # noqa: E731
    find, results, add = eid("text", "find"), eid("select", "results"), eid("button", "add")
    pick, remove = eid("select", "remove_pick"), eid("button", "remove")
    assert all((find, results, add, pick, remove))
    # all on the watch list's own page
    from homeassistant.helpers import device_registry as dr
    dev = dr.async_get(hass).async_get_device({(DOMAIN, f"{entry.entry_id}_l1")})
    assert {reg.async_get(e).device_id for e in (find, results, add)} == {dev.id}
    assert hass.states.get(results).state == "Search for a product first"

    # pressing Add before searching says what to do
    from homeassistant.exceptions import HomeAssistantError
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("button", "press", {"entity_id": add}, blocking=True)

    await hass.services.async_call("text", "set_value", {"entity_id": find, "value": "chocolate"}, blocking=True)
    assert hass.states.get(find).state == ""   # the box stays empty, so searches don't fill Activity
    st = hass.states.get(results)
    assert st.state.startswith("1. Chocolate Block") and st.attributes["entity_picture"]
    # adding doesn't reload the tracker: the other entities never go unavailable
    changes = []
    from homeassistant.core import callback

    @callback
    def changed(e):
        # Activity only lists changes of state, not of attributes
        old, new = e.data["old_state"], e.data["new_state"]
        if not old or not new or old.state != new.state:
            changes.append(e.data["entity_id"])

    hass.bus.async_listen("state_changed", changed)
    await hass.services.async_call("button", "press", {"entity_id": add}, blocking=True)
    await hass.async_block_till_done()
    assert set(entry.options["lists"]["l1"]["products"]) == {MILK, CHOC}
    milk = reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_l1_s-grey_{MILK}")
    assert milk not in changes and find not in changes and pick not in changes
    # its price shows straight away, and the results now say it's on the list
    sensor = reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_l1_s-grey_{CHOC}")
    assert float(hass.states.get(sensor).state) == 3.99
    assert hass.states.get(results).state.endswith("(on this list)")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("button", "press", {"entity_id": add}, blocking=True)

    # nothing found
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("text", "set_value", {"entity_id": find, "value": "zzz"}, blocking=True)

    # remove the milk
    assert hass.states.get(pick).state == "Pick a product to remove"
    await hass.services.async_call("select", "select_option", {"entity_id": pick, "option": "Blue Milk"}, blocking=True)
    await hass.services.async_call("button", "press", {"entity_id": remove}, blocking=True)
    await hass.async_block_till_done()
    assert set(entry.options["lists"]["l1"]["products"]) == {CHOC}
    assert not reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_l1_s-grey_{MILK}")
    assert reg.async_get_entity_id("text", DOMAIN, f"{entry.entry_id}_l1_find")   # controls stay


async def test_old_club_sensors_go(hass, aioclient_mock):
    """Sensors from 0.3.x that showed only the Club+ price are taken away; the main ones keep their ids."""
    stand_in(aioclient_mock)
    entry = tracker_entry(products=(CHOC,), stores=("s-grey",))
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    old = reg.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_l1_s-grey_{CHOC}_club", config_entry=entry)
    main = reg.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_l1_s-grey_{CHOC}", config_entry=entry,
                                   suggested_object_id="choc_kept_id")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert not reg.async_get(old.entity_id)
    assert float(hass.states.get(main.entity_id).state) == 3.99


async def test_list_rename_and_delete_follow_without_reload(hass, aioclient_mock):
    stand_in(aioclient_mock)
    entry = tracker_entry(products=(MILK,), stores=("s-grey",))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    from homeassistant.helpers import device_registry as dr
    devs = dr.async_get(hass)
    lists = {**entry.options["lists"]}
    lists["l1"] = {**lists["l1"], "name": "Treats"}
    lists["l2"] = {"name": "Other", "stores": {"s-hok": {"name": "New World Hokitika", "island": "SI", "club": False}},
                   "products": {MINCE: {"name": "Beef Mince"}}, "excluded": {}}
    hass.config_entries.async_update_entry(entry, options={"lists": lists})
    await hass.async_block_till_done()
    assert devs.async_get_device({(DOMAIN, f"{entry.entry_id}_l1")}).name == "Watch list: Treats"
    reg = er.async_get(hass)
    mince = reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_l2_s-hok_{MINCE}")
    assert float(hass.states.get(mince).state) == 17.99
    assert reg.async_get_entity_id("text", DOMAIN, f"{entry.entry_id}_l2_find")
    lists = {k: v for k, v in lists.items() if k != "l2"}
    hass.config_entries.async_update_entry(entry, options={"lists": lists})
    await hass.async_block_till_done()
    assert not devs.async_get_device({(DOMAIN, f"{entry.entry_id}_l2")})
    assert not reg.async_get_entity_id("text", DOMAIN, f"{entry.entry_id}_l2_find")


# ---------------------------------------------------------------- what the dashboard cards ask for


async def test_cards_websocket(hass, aioclient_mock, hass_ws_client):
    account_stand_in(aioclient_mock, paid=9.58, qty=2)
    stand_in(aioclient_mock)
    acct = MockConfigEntry(domain=DOMAIN, title="Dean", unique_id="123",
                           data={"name": "Dean", "since": "2026-01-01", "cookie": "a=b"})
    acct.add_to_hass(hass)
    assert await hass.config_entries.async_setup(acct.entry_id)
    entry = tracker_entry(products=(MILK, CHOC), stores=("s-grey", "s-hok"))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coord = entry.runtime_data
    # milk cost 5.29 on average over the month before the shop
    for back in range(2, 6):
        day = (dt_util.now().date() - timedelta(days=back)).isoformat()
        coord.history[f"s-grey|{MILK}"][day] = [5.29, 5.29, 5.29]
    ws = await hass_ws_client(hass)

    await ws.send_json({"id": 1, "type": "new_world/products"})
    r = (await ws.receive_json())["result"]
    assert [x["name"] for x in r["lists"]] == ["Basics"]
    by = {(p["store_id"], p["product_id"]): p for p in r["products"]}
    choc = by[("s-grey", CHOC)]
    assert choc["price"] == 3.99 and choc["price_without_club"] == 5.49 and choc["club"] is True
    assert "Club+" in choc["deal"] and choc["entity_id"].startswith("sensor.")
    assert by[("s-hok", CHOC)]["sold_here"] is False
    hok_milk = by[("s-hok", MILK)]
    assert hok_milk["price"] == 4.0 and hok_milk["deal_total"] == 8.0 and hok_milk["shelf"] == 4.99

    await ws.send_json({"id": 2, "type": "new_world/history", "store_id": "s-grey", "product_id": CHOC, "days": 31})
    r = (await ws.receive_json())["result"]
    assert r["club"] is True and r["points"][-1]["pay"] == 3.99 and r["points"][-1]["shelf"] == 5.49

    await ws.send_json({"id": 3, "type": "new_world/search", "list_id": "l1", "query": "mince"})
    r = (await ws.receive_json())["result"]
    assert r["store"] == "New World Greymouth"
    assert [(x["product_id"], x["on_list"]) for x in r["results"]] == [(MINCE, False)]

    await ws.send_json({"id": 4, "type": "new_world/add", "list_id": "l1", "product_id": MINCE})
    assert (await ws.receive_json())["success"]
    await hass.async_block_till_done()
    assert MINCE in entry.options["lists"]["l1"]["products"]
    reg = er.async_get(hass)
    assert reg.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_l1_s-grey_{MINCE}")

    # only things found by a search can be added
    await ws.send_json({"id": 5, "type": "new_world/add", "list_id": "l1", "product_id": "nope"})
    assert (await ws.receive_json())["error"]["code"] == "not_found"

    await ws.send_json({"id": 6, "type": "new_world/remove", "list_id": "l1", "product_id": MINCE})
    assert (await ws.receive_json())["success"]
    await hass.async_block_till_done()
    assert MINCE not in entry.options["lists"]["l1"]["products"]
    assert f"s-grey|{MINCE}" in coord.history  # history kept

    await ws.send_json({"id": 7, "type": "new_world/summary", "days": 30})
    r = (await ws.receive_json())["result"]
    assert r["spent"]["people"] == {"Dean": 9.58} and r["spent"]["total"] == 9.58
    # 2 milk at 4.79 against a 5.29 average: 1.00 saved
    assert r["saved"]["total"] == 1.0 and r["saved"]["people"] == {"Dean": 1.0}

    await ws.send_json({"id": 8, "type": "new_world/shops"})
    r = (await ws.receive_json())["result"]
    shop = r["people"][0]
    assert shop["account"] == "Dean" and shop["total"] == 9.58 and shop["items"][0]["name"] == "Blue Milk"


async def test_cards_script_served(hass, aioclient_mock, hass_client):
    from homeassistant.setup import async_setup_component

    from custom_components.new_world.const import CARDS_URL

    assert await async_setup_component(hass, "http", {})
    stand_in(aioclient_mock)
    entry = tracker_entry(products=(MILK,), stores=("s-grey",))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client()
    resp = await client.get(CARDS_URL)
    assert resp.status == 200
    assert "new-world-product-card" in await resp.text()
