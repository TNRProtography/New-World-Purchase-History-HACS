"""Talks to New World's website the way a signed-in browser does. No Home Assistant imports here."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from typing import Any
from urllib.parse import quote

import aiohttp
from yarl import URL

from .const import DEFAULT_TOKEN_URL, IMAGE_URL, USER_AGENT

TIME_KEYS = ("orderTimestamp", "orderDate", "orderedAt", "timestamp", "createdAt", "date")
TOKEN_KEYS = ("access_token", "accessToken")


class NewWorldError(Exception):
    """Something went wrong that signing in again would not fix."""


class NewWorldAuthError(NewWorldError):
    """New World no longer accepts the sign-in."""


def parse_cookie(text: str) -> dict[str, str]:
    """Turn the browser's "a=1; b=2" line into a dict. A leading "cookie:" is fine."""
    text = re.sub(r"^\s*cookie\s*:\s*", "", text or "", flags=re.I).strip()
    out: dict[str, str] = {}
    for part in text.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


def cookie_line(cookies: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items())


def order_template(url: str) -> str:
    """Swap the order number in a copied address for a placeholder."""
    new, n = re.subn(r"([?&]orderId=)[^&#]*", r"\1{order_id}", url.strip(), count=1)
    if not n:
        raise NewWorldError("the single-order address has no “orderId=” in it")
    return new


def customer_number(order_id: str) -> str | None:
    m = re.search(r"customer/(\d+)", order_id or "")
    return m.group(1) if m else None


def short_id(order_id: str) -> str:
    return (order_id or "").rstrip("/").rsplit("/", 1)[-1]


def _find(data: Any, keys: tuple[str, ...]) -> Any:
    """First value stored under any of these keys, anywhere in the data."""
    if isinstance(data, dict):
        for k in keys:
            if isinstance(data.get(k), (str, int, float)) and data.get(k) != "":
                return data[k]
        for v in data.values():
            r = _find(v, keys)
            if r is not None:
                return r
    elif isinstance(data, list):
        for v in data:
            r = _find(v, keys)
            if r is not None:
                return r
    return None


def shape(data: Any, depth: int = 2) -> str:
    """The names of the fields in an answer (never the values), to report when it isn't what we expect."""
    if isinstance(data, dict):
        if depth == 0:
            return "{…}"
        return "{" + ", ".join(f"{k}: {shape(v, depth - 1)}" for k, v in list(data.items())[:12]) + "}"
    if isinstance(data, list):
        return f"[{len(data)} × {shape(data[0], depth - 1) if data else 'nothing'}]"
    return type(data).__name__


def _money(v: Any) -> float | None:
    """Prices arrive in cents (249 is $2.49)."""
    return round(v / 100, 2) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def summarise(d: dict) -> dict:
    s = d.get("summary") if isinstance(d.get("summary"), dict) else d
    store = s.get("store") if isinstance(s.get("store"), dict) else {}
    when = next((s[k] for k in TIME_KEYS if isinstance(s.get(k), str) and s[k]), None)
    return {
        "order_id": s["orderId"],
        "id": short_id(s["orderId"]),
        "time": when,
        "source": s.get("source"),
        "total": _money(s.get("amount")),
        "store": store.get("name") or (s.get("store") if isinstance(s.get("store"), str) else None),
        "store_id": store.get("id"),
        "region": store.get("region"),
    }


def find_orders(data: Any) -> list[dict]:
    """Every order mentioned in an answer, whatever it is wrapped in. An order is anything with an orderId."""
    found: dict[str, dict] = {}

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            s = x.get("summary") if isinstance(x.get("summary"), dict) else x
            if isinstance(s.get("orderId"), str) and s["orderId"]:
                found.setdefault(s["orderId"], summarise(x))
                return
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(data)
    return list(found.values())


def parse_item(p: dict) -> dict:
    pid = str(p.get("productId") or "")
    code = pid.split("-", 1)[0]
    sale = str(p.get("sale_type") or p.get("saleType") or "").upper()
    cats = [c for c in (p.get("categories") or []) if isinstance(c, str)]
    return {
        "name": p.get("name"),
        "brand": p.get("brand"),
        "quantity": p.get("quantity"),
        "unit": {"UNITS": "each", "WEIGHT": "kg", "KG": "kg"}.get(sale, sale.lower() or None),
        "sale_type": sale or None,
        "price": _money(p.get("price")),
        "category": cats[0] if cats else None,
        "categories": list(dict.fromkeys(cats)),
        "barcode": p.get("gtin"),
        "product_id": pid or None,
        "image": IMAGE_URL.format(code=code) if code.isdigit() else None,
    }


def parse_order(detail: dict, listed: dict | None = None) -> dict:
    """One shop, in the shape the rest of the integration keeps."""
    base = dict(listed or {})
    if isinstance(detail, dict) and isinstance(detail.get("summary"), dict) and detail["summary"].get("orderId"):
        got = summarise(detail)
        base = {**base, **{k: v for k, v in got.items() if v is not None}}
    products = detail.get("products") if isinstance(detail, dict) else None
    items = [parse_item(p) for p in products if isinstance(p, dict)] if isinstance(products, list) else []
    return {**base, "items": items, "item_count": len(items), "has_items": isinstance(products, list)}


def _jwt_expiry(token: str) -> float | None:
    try:
        body = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return float(data["exp"])
    except (IndexError, KeyError, ValueError, TypeError):
        return None


def _check_blocked(status: int, text: str, what: str) -> None:
    """A web page instead of data on a refusal is the site's robot check, not a problem with the sign-in."""
    if status in (403, 429, 503) and text.lstrip()[:1] == "<":
        raise NewWorldError(
            f"{what}: New World's site turned the request away ({status}) with a web page, "
            "which usually means it will only talk to a real browser"
        )


class NewWorldClient:
    """One signed-in person."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        cookie: str,
        list_url: str,
        order_url: str,
        token_url: str = DEFAULT_TOKEN_URL,
    ) -> None:
        self._session = session
        self._cookies = parse_cookie(cookie)
        self._list_url = list_url.strip()
        self._order_tpl = order_template(order_url)
        self._encode_slash = "%2F" in order_url.upper()
        self._token_url = (token_url or DEFAULT_TOKEN_URL).strip()
        self._site = URL(self._token_url).origin()
        self._token: str | None = None
        self._token_exp = 0.0

    @property
    def cookie(self) -> str:
        """The sign-in as it stands now (New World may refresh it as we go)."""
        return cookie_line(self._cookies)

    def _same_site(self, url: URL) -> bool:
        return url.origin() == self._site

    async def _get(self, url: str, bearer: bool) -> tuple[int, str]:
        u = URL(url, encoded=True)
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-NZ,en;q=0.9",
            "Referer": f"{self._site}/shop/my-account/myorders",
        }
        if self._same_site(u):
            headers["Cookie"] = cookie_line(self._cookies)
        else:
            headers["Origin"] = str(self._site)
        if bearer:
            headers["Authorization"] = f"Bearer {await self._bearer()}"
        try:
            async with self._session.get(
                u, headers=headers, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                if self._same_site(u):
                    for name, morsel in resp.cookies.items():
                        if morsel.value:
                            self._cookies[name] = morsel.value
                        else:
                            self._cookies.pop(name, None)
                return resp.status, await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise NewWorldError(f"couldn't reach {u.host} ({type(err).__name__})") from err

    async def _bearer(self) -> str:
        if self._token and time.time() < self._token_exp - 30:
            return self._token
        status, text = await self._get(self._token_url, bearer=False)
        _check_blocked(status, text, "asking for a key")
        if status in (401, 403) or 300 <= status < 400:  # a redirect here means "go and sign in"
            raise NewWorldAuthError(f"New World refused the sign-in when asked for a key ({status})")
        if status >= 400:
            raise NewWorldError(f"asking for a key: New World answered {status}")
        try:
            token = _find(json.loads(text), TOKEN_KEYS)
        except ValueError:
            token = None
        if not isinstance(token, str) or not token:
            raise NewWorldAuthError("New World gave no key for this sign-in, so it has probably expired")
        self._token = token
        self._token_exp = _jwt_expiry(token) or time.time() + 300
        return token

    async def _json(self, url: str, what: str) -> Any:
        """Fetch one address, trying the ways a browser might be let in."""
        same = self._same_site(URL(url, encoded=True))
        # On the website itself the cookie may be enough; elsewhere a key is needed, and a stale one is replaced once.
        tries = [False, True] if same else [True, True]
        status = 0
        for n, use_key in enumerate(tries):
            if n and not same:
                self._token = None
            status, text = await self._get(url, bearer=use_key)
            _check_blocked(status, text, what)
            if status in (401, 403):
                continue
            if status >= 300:
                raise NewWorldError(f"{what}: New World answered {status}")
            try:
                return json.loads(text)
            except ValueError as err:
                raise NewWorldError(f"{what}: the answer wasn't data (it began “{text.strip()[:30]}”)") from err
        raise NewWorldAuthError(f"{what}: New World refused the sign-in ({status})")

    async def async_list_orders(self, strict: bool = False) -> list[dict]:
        data = await self._json(self._list_url, "orders list")
        found = find_orders(data)
        if strict and not found:
            raise NewWorldError(f"orders list: no orders found in the answer, which looks like {shape(data)}")
        return found

    async def async_get_order(self, order_id: str, listed: dict | None = None) -> dict:
        value = quote(order_id, safe="" if self._encode_slash else "/")
        data = await self._json(self._order_tpl.replace("{order_id}", value), "one order")
        return parse_order(data, listed)

    async def async_test(self) -> dict:
        """Used by the setup form: prove the whole chain works and say what was found."""
        listed = await self.async_list_orders(strict=True)
        first = await self.async_get_order(listed[0]["order_id"], listed[0])
        if not first["has_items"]:
            raise NewWorldError("one order: the answer had no list of products in it")
        return {"count": len(listed), "customer": customer_number(listed[0]["order_id"]), "sample": first}
