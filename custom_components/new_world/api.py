"""Talks to New World's website the way a signed-in browser does. No Home Assistant imports here."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from datetime import datetime
from typing import Any
from urllib.parse import quote

import aiohttp
from yarl import URL

from .const import DEFAULT_TOKEN_URL, IMAGE_URL, MAX_PAGES, USER_AGENT

TIME_KEYS = ("orderTimestamp", "orderDate", "orderedAt", "timestamp", "createdAt", "date")
TOKEN_KEYS = ("access_token", "accessToken")


class NewWorldError(Exception):
    """Something went wrong that signing in again would not fix."""


class NewWorldAuthError(NewWorldError):
    """New World no longer accepts the sign-in."""


_CURL_COOKIE = (
    # what "Copy as cURL" produces, in its bash and Windows forms, with the cookie as -b or as a header
    re.compile(r"""(?:-b|--cookie)\s+\$?'([^']*)'"""),
    re.compile(r"""-H\s+\$?'cookie:\s*([^']*)'""", re.I),
    re.compile(r"""(?:-b|--cookie)\s+\^"(.*?)\^"(?=\s|$)"""),
    re.compile(r"""-H\s+\^"cookie:\s*(.*?)\^"(?=\s|$)""", re.I),
    re.compile(r"""(?:-b|--cookie)\s+"((?:[^"\\]|\\.)*)\""""),
)


def parse_cookie(text: str) -> dict[str, str]:
    """Turn what was pasted into cookies. Accepts the cookie value by itself, a "cookie: ..." line,
    or a whole "Copy as cURL" paste, from which only the cookie is taken."""
    text = (text or "").strip()
    for n, pattern in enumerate(_CURL_COOKIE):
        m = pattern.search(text)
        if m:
            text = re.sub(r"\^(.)", r"\1", m.group(1)) if n in (2, 3) else m.group(1)
            break
    text = re.sub(r"^\s*cookie\s*:\s*", "", text, flags=re.I).strip()
    out: dict[str, str] = {}
    for part in text.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


def cookie_line(cookies: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items())


def _time(order: dict) -> datetime | None:
    try:
        t = datetime.fromisoformat(order.get("time") or "")
    except ValueError:
        return None
    return t if t.tzinfo else None


def page_url(url: str, page: int) -> str | None:
    """The same list address for another page, or None if the address has no page number in it."""
    new, n = re.subn(r"([?&]page=)\d+", rf"\g<1>{page}", url, count=1)
    return new if n else None


def page_size(url: str) -> int:
    m = re.search(r"[?&]size=(\d+)", url)
    return int(m.group(1)) if m else 20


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
    qty = p.get("quantity")
    if sale == "WEIGHT" and isinstance(qty, (int, float)) and not isinstance(qty, bool):
        qty = round(qty / 1000, 3)  # weighed items arrive in grams (1276 is 1.276 kg)
    return {
        "name": p.get("name"),
        "brand": p.get("brand"),
        "quantity": qty,
        "unit": {"UNITS": "each", "WEIGHT": "kg"}.get(sale, sale.lower() or None),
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


def _jwt_claims(token: str) -> dict:
    try:
        body = token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return data if isinstance(data, dict) else {}
    except (IndexError, ValueError, TypeError):
        return {}


def _jwt_expiry(token: str) -> float | None:
    try:
        return float(_jwt_claims(token)["exp"])
    except (KeyError, ValueError, TypeError):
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
        if not self._cookies:
            raise NewWorldAuthError("what was pasted has no sign-in line in it")
        self._list_url = list_url.strip()
        self._order_tpl = order_template(order_url)
        self._encode_slash = "%2F" in order_url.upper()
        self._token_url = (token_url or DEFAULT_TOKEN_URL).strip()
        self._site = URL(self._token_url).origin()
        # the website's own cookies also go to its sister hosts (api-prod.newworld.co.nz), as a browser sends them
        self._family = (self._site.host or "").removeprefix("www.")
        self._replaced: set[str] = set()   # names of cookies New World has swapped since setup (never their values)
        self._last_refusal = ""
        self._token: str | None = None
        self._token_exp = 0.0
        self._token_methods = ["POST", "GET"]  # the site answers POST; GET is kept in case that changes

    @property
    def cookie(self) -> str:
        """The sign-in as it stands now (New World may refresh it as we go)."""
        return cookie_line(self._cookies)

    def _same_site(self, url: URL) -> bool:
        return url.origin() == self._site

    def _takes_cookies(self, url: URL) -> bool:
        host = url.host or ""
        return self._same_site(url) or host == self._family or host.endswith("." + self._family)

    def _why(self) -> str:
        """Facts about the last refusal that are safe to show and help work out the cause. No values of keys or cookies."""
        claims = sorted(_jwt_claims(self._token or ""))
        parts = [
            f"New World said “{self._last_refusal}”" if self._last_refusal else "",
            f"the key has these fields: {', '.join(claims)}" if claims else "no key was in hand",
            f"{len(self._cookies)} cookies were sent",
            f"New World swapped these cookies along the way: {', '.join(sorted(self._replaced))}" if self._replaced else "New World swapped no cookies",
        ]
        return "; ".join(x for x in parts if x)

    async def _get(self, url: str, bearer: bool, method: str = "GET") -> tuple[int, str]:
        u = URL(url, encoded=True)
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-NZ,en;q=0.9",
            "Referer": f"{self._site}/shop/my-account/myorders",
        }
        if self._takes_cookies(u):
            headers["Cookie"] = cookie_line(self._cookies)
        if not self._same_site(u):
            headers["Origin"] = str(self._site)
        if bearer:
            headers["Authorization"] = f"Bearer {await self._bearer()}"
        try:
            async with self._session.request(
                method, u, headers=headers, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                if self._takes_cookies(u):
                    for name, morsel in resp.cookies.items():
                        if self._cookies.get(name) != morsel.value:
                            self._replaced.add(name)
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
        status, text = 0, ""
        for method in list(self._token_methods):
            status, text = await self._get(self._token_url, bearer=False, method=method)
            if status != 405:
                self._token_methods.sort(key=lambda m: m != method)  # remember which way worked
                break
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
                self._last_refusal = " ".join(text.split())[:120]
                continue
            if status >= 300:
                raise NewWorldError(f"{what}: New World answered {status}")
            try:
                return json.loads(text)
            except ValueError as err:
                raise NewWorldError(f"{what}: the answer wasn't data (it began “{text.strip()[:30]}”)") from err
        raise NewWorldAuthError(f"{what}: New World refused the sign-in ({status}). {self._why()}")

    async def async_list_orders(
        self, strict: bool = False, since: datetime | None = None, known: set[str] | None = None
    ) -> list[dict]:
        """The shops New World lists, newest first. Goes back a page at a time only while there is a reason to:
        the page was full, held something not seen before, and hasn't yet reached the start date."""
        found: dict[str, dict] = {}
        size = page_size(self._list_url)
        for page in range(1, MAX_PAGES + 1):
            url = self._list_url if page == 1 else page_url(self._list_url, page)
            if not url:
                break
            data = await self._json(url, "orders list")
            got = find_orders(data)
            if strict and page == 1 and not got:
                raise NewWorldError(f"orders list: no orders found in the answer, which looks like {shape(data)}")
            fresh = [o for o in got if o["order_id"] not in found]
            for o in fresh:
                found[o["order_id"]] = o
            if since is None or len(got) < size or not fresh:
                break
            if known is not None and all(o["order_id"] in known for o in fresh):
                break
            times = [t for t in map(_time, got) if t]
            if times and min(times) < since:
                break
        return list(found.values())

    async def async_get_order(self, order_id: str, listed: dict | None = None) -> dict:
        value = quote(order_id, safe="" if self._encode_slash else "/")
        data = await self._json(self._order_tpl.replace("{order_id}", value), "one order")
        return parse_order(data, listed)

    async def async_test(self) -> dict:
        """Used by the setup form: prove the whole chain works and say what was found."""
        listed = await self.async_list_orders(strict=True)
        pick = next((o for o in listed if str(o.get("source") or "").upper() == "IN_STORE"), listed[0])
        first = await self.async_get_order(pick["order_id"], pick)
        if not first["has_items"]:
            raise NewWorldError("one order: the answer had no list of products in it")
        return {"count": len(listed), "customer": customer_number(listed[0]["order_id"]), "sample": first}
