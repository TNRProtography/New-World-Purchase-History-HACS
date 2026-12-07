"""Looks up New World's shelf prices the way its website does for a visitor who isn't signed in.
No Home Assistant imports here. Kept apart from api.py, which reads people's own shops."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import parse_qs, urlparse

import aiohttp

from .api import NewWorldAuthError, NewWorldError, _check_blocked, _jwt_expiry, _said, shape
from .const import (
    GUEST_TOKEN_URL,
    IMAGE_URL,
    PRICE_BATCH,
    PRICE_PAUSE_SECONDS,
    PRODUCT_PAGE,
    PRODUCTS_URL,
    SEARCH_RESULTS,
    SITE,
    STORES_URL,
    USER_AGENT,
)

# "https://www.newworld.co.nz/shop/product/5046503_ea_000nw?name=..." or "5046503-EA-000"
_PRODUCT_ID = re.compile(r"(?<![0-9])(\d{3,})[_-]([a-z]{1,4})[_-](\d{3})(?:nw)?(?![0-9])", re.I)


def product_id_from(text: str) -> str | None:
    """The product id in a pasted product page address, or the id itself."""
    m = _PRODUCT_ID.search(text or "")
    return f"{m.group(1)}-{m.group(2).upper()}-{m.group(3)}" if m else None


def name_from(text: str) -> str | None:
    """The product name some product page addresses carry after "?name="."""
    try:
        got = parse_qs(urlparse((text or "").strip()).query).get("name")
    except ValueError:
        return None
    return got[0].replace("-", " ").strip().capitalize() if got and got[0].strip() else None


def product_page(product_id: str) -> str:
    return PRODUCT_PAGE.format(slug=product_id.strip().lower().replace("-", "_") + "nw")


def image_for(product_id: str) -> str | None:
    code = (product_id or "").split("-", 1)[0]
    return IMAGE_URL.format(code=code) if code.isdigit() else None


def _dollars(v: Any) -> float | None:
    """Prices arrive in cents (249 is $2.49)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return round(v / 100, 2)


def _number(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v))
    except (TypeError, ValueError):
        return None


def money(v: float | None) -> str:
    return f"${v:,.2f}" if v is not None else "?"


def _deal(promo: dict) -> dict | None:
    """One promotion as a price: how many you buy, what you pay for them, and what that is each.
    "2 for $5" arrives as threshold 2 and reward value 500. A plain special is threshold 1."""
    if not isinstance(promo, dict):
        return None
    total = _dollars(promo.get("rewardValue"))
    kind = str(promo.get("rewardType") or "NEW_PRICE").upper()
    if total is None or total <= 0 or kind != "NEW_PRICE":
        return None
    n = _number(promo.get("threshold")) or 1
    n = int(n) if n >= 1 and float(n).is_integer() else 1
    return {
        "quantity": n,
        "total": total,
        "each": round(total / n, 2),
        "club": bool(promo.get("cardDependencyFlag")),
        "description": promo.get("description") if isinstance(promo.get("description"), str) else None,
    }


def describe_deal(deal: dict | None, per: str) -> str | None:
    if not deal:
        return None
    who = "Club+ " if deal["club"] else ""
    if deal["quantity"] > 1:
        return (
            f"{who}{deal['quantity']} for {money(deal['total'])}: you pay {money(deal['total'])} "
            f"for {deal['quantity']}, {money(deal['each'])} each"
        )
    return f"{who}special {money(deal['total'])}{' per kg' if per == 'kg' else ''}"


def parse_product(p: dict) -> dict | None:
    """One product at one store, in the shape the tracker keeps."""
    if not isinstance(p, dict):
        return None
    pid = str(p.get("productId") or p.get("productID") or "").strip()
    if not pid:
        return None
    single = p.get("singlePrice") if isinstance(p.get("singlePrice"), dict) else {}
    shelf = _dollars(single.get("price"))
    sale = str(p.get("saleType") or "").upper()
    size = p.get("displayName") if isinstance(p.get("displayName"), str) else None
    per = "kg" if sale == "WEIGHT" or (size or "").strip().lower() == "kg" else "each"
    comp = single.get("comparativePrice") if isinstance(single.get("comparativePrice"), dict) else {}
    unit_price = None
    if (pu := _dollars(comp.get("pricePerUnit"))) is not None:
        measure = comp.get("measureDescription") or comp.get("unitQuantityUom")
        unit_price = f"{money(pu)} per {measure}" if measure else money(pu)

    deals = [d for d in map(_deal, p.get("promotions") or []) if d]
    open_deals = [d for d in deals if not d["club"]]
    best_open = min(open_deals, key=lambda d: d["each"], default=None)
    best_any = min(deals, key=lambda d: d["each"], default=None)
    # what someone without Club+ pays for one, and what a Club+ member pays for one
    price = min((x for x in (shelf, best_open and best_open["each"]) if x is not None), default=None)
    club = min((x for x in (price, best_any and best_any["each"]) if x is not None), default=None)
    deal = best_open if best_open and price is not None and best_open["each"] <= price else None
    # a members-only deal, when it beats what everyone pays (otherwise members get the same deal as everyone)
    club_deal = best_any if best_any and best_any["club"] and club is not None and best_any["each"] <= club else None
    avail = p.get("availability")
    return {
        "product_id": pid,
        "name": p.get("name") if isinstance(p.get("name"), str) else None,
        "brand": p.get("brand") if isinstance(p.get("brand"), str) else None,
        "size": size,
        "per": per,
        "shelf": shelf,
        "price": price,
        "club_price": club,
        "deal": deal,
        "club_deal": club_deal,
        "unit_price": unit_price,
        "availability": [a for a in avail if isinstance(a, str)] if isinstance(avail, list) else None,
        "image": image_for(pid),
    }


def find_products(data: Any) -> list[dict]:
    raw = data.get("products") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        raise NewWorldError(f"prices: no products in the answer, which looks like {shape(data)}")
    return [x for x in map(parse_product, raw) if x]


def parse_store(s: dict) -> dict | None:
    if not isinstance(s, dict) or not s.get("id") or not s.get("name"):
        return None
    addr = s.get("physicalAddress") if isinstance(s.get("physicalAddress"), dict) else {}
    region = str(s.get("region") or "").upper()
    return {
        "id": str(s["id"]),
        "name": str(s["name"]).strip(),
        "island": region if region in ("NI", "SI") else None,
        "city": addr.get("cityName") or addr.get("regionName"),
    }


def _search_body(store_id: str, query: str, filters: str, size: int, sort: str) -> dict:
    """What the website sends when it lists products at one store."""
    where = f"stores:{store_id}" + (f" AND ({filters})" if filters else "")
    return {
        "algoliaQuery": {
            "attributesToHighlight": [],
            "attributesToRetrieve": ["productID", "Type", "sponsored", "category0NI", "category1NI", "category2NI"],
            "facets": [],
            "filters": where,
            "hitsPerPage": size,
            "maxValuesPerFacet": 20,
            "page": 0,
            "query": query,
            "analyticsTags": ["fs#WEB:desktop"],
        },
        "algoliaFacetQueries": [],
        "storeId": store_id,
        "hitsPerPage": size,
        "page": 0,
        "sortOrder": sort,
        "tobaccoQuery": False,
        "precisionMedia": {
            "adDomain": "CATEGORY_PAGE",
            "adPositions": [],
            "publishImpressionEvent": False,
            "disableAds": True,
        },
    }


class PriceClient:
    """Asks New World for prices as a visitor would. If New World won't let a visitor in, it can borrow a key
    from one of the signed-in accounts (borrow), which is the same key the website uses for that person."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        borrow: Callable[[], Awaitable[str | None]] | None = None,
        pause: float = PRICE_PAUSE_SECONDS,
    ) -> None:
        self._session = session
        self._borrow = borrow
        self._pause = pause
        self._cookies: dict[str, str] = {}
        self._token: str | None = None
        self._token_exp = 0.0
        self.borrowed = False          # the last key came from a signed-in account
        self._last = 0.0

    async def _wait(self) -> None:
        gap = self._last + self._pause - time.monotonic()
        if gap > 0:
            await asyncio.sleep(gap)
        self._last = time.monotonic()

    async def _send(
        self, method: str, url: str, body: dict | None = None, token: str | None = None, store: dict | None = None
    ) -> tuple[int, str]:
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-NZ,en;q=0.9",
            "Origin": SITE,
            "Referer": SITE + "/",
        }
        cookies = dict(self._cookies)
        if store:
            # the website remembers the chosen store in these
            cookies.update(
                {"eCom_STORE_ID": store["id"], "STORE_ID_V2": f"{store['id']}|False"}
                | ({"Region": store["island"]} if store.get("island") else {})
            )
        if cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        if token:
            headers["Authorization"] = f"Bearer {token}"
            headers["access_token"] = token
        await self._wait()
        try:
            async with self._session.request(
                method, url, headers=headers, json=body, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                for name, morsel in resp.cookies.items():
                    if morsel.value:
                        self._cookies[name] = morsel.value
                return resp.status, await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise NewWorldError(f"couldn't reach New World ({type(err).__name__})") from err

    async def _guest(self) -> str:
        status, text = await self._send("POST", GUEST_TOKEN_URL, body={})
        _check_blocked(status, text, "asking for a visitor's key")
        if status >= 400:
            raise NewWorldAuthError(f"asking for a visitor's key: New World answered {status}")
        try:
            data = json.loads(text)
        except ValueError as err:
            raise NewWorldAuthError("asking for a visitor's key: the answer wasn't data") from err
        token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(token, str) or not token:
            raise NewWorldAuthError("New World gave no visitor's key")
        return token

    async def _key(self) -> str:
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        try:
            token, self.borrowed = await self._guest(), False
        except NewWorldError as err:
            token = await self._borrow() if self._borrow else None
            if not token:
                raise NewWorldAuthError(f"{err}, and no signed-in account could lend a key") from err
            self.borrowed = True
        self._token = token
        self._token_exp = _jwt_expiry(token) or time.time() + 25 * 60
        return token

    async def _json(self, method: str, url: str, what: str, body: dict | None = None, store: dict | None = None) -> Any:
        status, text = 0, ""
        for attempt in range(2):
            status, text = await self._send(method, url, body, await self._key(), store)
            _check_blocked(status, text, what)
            if status in (401, 403) and not attempt:
                self._token = None        # a stale key: fetch a new one and try once more
                continue
            break
        if status >= 400:
            try:
                why = _said(json.loads(text))
            except ValueError:
                why = ""
            raise NewWorldError(f"{what}: New World answered {status}{', it said “' + why + '”' if why else ''}")
        try:
            return json.loads(text)
        except ValueError as err:
            raise NewWorldError(f"{what}: the answer wasn't data (it began “{text.strip()[:30]}”)") from err

    async def async_stores(self) -> list[dict]:
        data = await self._json("GET", STORES_URL, "store list")
        raw = data.get("stores") if isinstance(data, dict) else data
        if not isinstance(raw, list):
            raise NewWorldError(f"store list: no stores in the answer, which looks like {shape(data)}")
        stores = [s for s in map(parse_store, raw) if s]
        if not stores:
            raise NewWorldError("store list: the answer had no stores in it")
        return sorted(stores, key=lambda s: s["name"].lower())

    async def async_prices(self, store: dict, product_ids: list[str]) -> dict[str, dict]:
        """Today's prices at one store. A product the store doesn't sell is left out of the answer."""
        found: dict[str, dict] = {}
        wanted = list(dict.fromkeys(product_ids))
        for start in range(0, len(wanted), PRICE_BATCH):
            chunk = wanted[start : start + PRICE_BATCH]
            filters = " OR ".join(f'productID:"{pid}"' for pid in chunk)
            body = _search_body(store["id"], "", filters, len(chunk), "PRICE_ASC")
            data = await self._json("POST", PRODUCTS_URL, f"prices at {store['name']}", body, store)
            for item in find_products(data):
                if item["product_id"] in chunk:
                    found[item["product_id"]] = item
        return found

    async def async_search(self, store: dict, query: str) -> list[dict]:
        """Products at one store matching some words, most popular first where the site allows it."""
        query = " ".join((query or "").split())[:80]
        if pid := product_id_from(query):
            return list((await self.async_prices(store, [pid])).values())
        island = store.get("island") or "NI"
        last: NewWorldError | None = None
        for sort in (f"{island}_POPULARITY_ASC", "PRICE_ASC"):
            try:
                data = await self._json(
                    "POST", PRODUCTS_URL, "search", _search_body(store["id"], query, "", SEARCH_RESULTS, sort), store
                )
            except NewWorldAuthError:
                raise
            except NewWorldError as err:
                last = err
                continue
            return find_products(data)[:SEARCH_RESULTS]
        assert last is not None
        raise last


def one_line(item: dict) -> str:
    """A product as one line of text: name, size, today's price, and any deal."""
    bits = [item.get("name") or item["product_id"]]
    if item.get("size"):
        bits.append(item["size"])
    bits.append(money(item.get("price")) + (" per kg" if item.get("per") == "kg" else ""))
    if deal := describe_deal(item.get("deal"), item.get("per") or "each"):
        bits.append(deal)
    if item.get("club_price") is not None and item.get("price") is not None and item["club_price"] < item["price"]:
        bits.append(f"Club+ {money(item['club_price'])}")
    return " · ".join(bits)
