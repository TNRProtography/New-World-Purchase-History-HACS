"""Talks to New World's website the way a signed-in browser does. No Home Assistant imports here."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import time
from datetime import datetime
from typing import Any
from urllib.parse import quote

import aiohttp
from yarl import URL

from .const import (
    CLUB_BANNER,
    CLUB_CHANNEL,
    DEFAULT_CLUB_API,
    DEFAULT_CLUB_KEY_URL,
    DEFAULT_SSO_URL,
    DEFAULT_TOKEN_URL,
    IMAGE_URL,
    MAX_PAGES,
    PASSWORD_EVERY_MINUTES,
    PASSWORD_HOLD_MINUTES,
    USER_AGENT,
)

TIME_KEYS = ("orderTimestamp", "orderDate", "orderedAt", "timestamp", "createdAt", "date")
TOKEN_KEYS = ("access_token", "accessToken")


class NewWorldError(Exception):
    """Something went wrong that signing in again would not fix."""


class NewWorldAuthError(NewWorldError):
    """New World no longer accepts the sign-in."""


class NewWorldSignInError(NewWorldAuthError):
    """Signing in with the email and password can't go on without the person. Trying again by itself won't help."""


class WrongPassword(NewWorldSignInError):
    """Club+ says the email or password is wrong."""


class CodeNeeded(NewWorldSignInError):
    """Club+ wants a verification code as well as the password."""


class WrongCode(NewWorldSignInError):
    """Club+ didn't accept the verification code."""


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


def _check_blocked(status: int, text: str, what: str, who: str = "New World") -> None:
    """A web page instead of data on a refusal is the site's robot check, not a problem with the sign-in."""
    if status in (403, 429, 503) and text.lstrip()[:1] == "<":
        raise NewWorldError(
            f"{what}: {who}'s site turned the request away ({status}) with a web page, "
            "which usually means it will only talk to a real browser"
        )


def _said(data: Any) -> str:
    """The reason a refusal gave, if it gave one: an error code or a short message, never a key."""
    for key in ("code", "errorCode", "faultstring", "statusMessage", "message", "error"):
        v = _find(data, (key,))
        if isinstance(v, str) and v:
            return " ".join(v.split())[:80]
    return ""


class ClubPlus:
    """Signs in to Club+ (the login New World, PAK'nSAVE and Four Square share) with an email and password,
    making the same requests its own login page makes, and hands out the one-time code that New World swaps
    for a signed-in session. The password is sent to Club+ and nowhere else."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
        device_id: str,
        tokens: dict | None = None,
        key_url: str = DEFAULT_CLUB_KEY_URL,
        api: str = DEFAULT_CLUB_API,
        careful: bool = True,
    ) -> None:
        self._session = session
        self._email = (email or "").strip()
        self._password = password or ""
        self._device = device_id
        self._key_url = key_url
        self._api = api.rstrip("/")
        self._site = URL(key_url).origin()
        # Unattended (careful) the password is never sent twice in a short while, whatever goes wrong.
        # In the setup form the person is there and has just typed it, so it is sent when they press Submit.
        self._careful = careful
        t = tokens or {}
        self._access: str | None = t.get("access") or None
        self._refresh: str | None = t.get("refresh") or None
        self._pw_at = float(t.get("pw_at") or 0)      # when the password was last sent
        self._hold = float(t.get("hold") or 0)        # don't send it again before this
        # Set, unattended, once Club+ has turned the password down or asked for a code: from then on the
        # password is not sent again until the person has signed in afresh.
        self._stuck: str | None = t.get("stuck") or None
        self._key: str | None = None                  # the login page's short-lived pass
        self._key_exp = 0.0
        self._cookies: dict[str, dict[str, str]] = {}
        self._half: str | None = None                 # set while Club+ is waiting for a code
        self._phv: str | None = None

    @property
    def device(self) -> str:
        return self._device

    @property
    def tokens(self) -> dict:
        """The Club+ sign-in as it stands now, to keep between restarts. Treat it like a password."""
        return {
            "access": self._access,
            "refresh": self._refresh,
            "pw_at": self._pw_at,
            "hold": self._hold,
            "stuck": self._stuck,
        }

    async def _ask(
        self, what: str, method: str, url: str, body: dict | None = None, bearer: str | None = None, device: bool = False
    ) -> tuple[int, Any]:
        u = URL(url, encoded=True)
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-NZ,en;q=0.9",
            "Referer": f"{self._site}/",
        }
        if u.origin() != self._site:
            headers["Origin"] = str(self._site)
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        if device:
            headers["x-device-id"] = self._device
        jar = self._cookies.setdefault(u.host or "", {})
        if jar:
            headers["Cookie"] = cookie_line(jar)
        try:
            async with self._session.request(
                method, u, headers=headers, json=body, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=30)
            ) as resp:
                for name, morsel in resp.cookies.items():
                    if morsel.value:
                        jar[name] = morsel.value
                    else:
                        jar.pop(name, None)
                status, text = resp.status, await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise NewWorldError(f"{what}: couldn't reach {u.host} ({type(err).__name__})") from err
        _check_blocked(status, text, what, "Club+")
        try:
            return status, json.loads(text) if text.strip() else None
        except ValueError:
            return status, None

    async def _pass(self, fresh: bool = False) -> str:
        """The short-lived pass Club+'s login page is handed before anyone has signed in."""
        if not fresh and self._key and time.time() < self._key_exp - 60:
            return self._key
        what = "getting ready to sign in to Club+"
        status, data = await self._ask(what, "GET", self._key_url)
        token = _find(data, TOKEN_KEYS) if status == 200 else None
        if not isinstance(token, str) or not token:
            raise NewWorldError(f"{what}: its login page answered {status} and gave no pass")
        try:
            life = float(_find(data, ("expires_in",)) or 900)
        except (TypeError, ValueError):
            life = 900.0
        self._key, self._key_exp = token, time.time() + max(60.0, min(life, 900.0))  # the page itself renews every 15 minutes
        return token

    async def _password_login(self) -> None:
        if self._careful and self._stuck:
            raise NewWorldSignInError(self._stuck)
        try:
            await self._send_password()
        except NewWorldSignInError as err:
            if self._careful:
                self._stuck = str(err)
            raise

    async def _send_password(self) -> None:
        if not (self._email and self._password):
            raise NewWorldSignInError("no email and password are saved for this account")
        now = time.time()
        if self._careful and now < self._hold:
            raise NewWorldError(
                "Club+ said there had been too many sign-in attempts, so the password is not being sent again for a while"
            )
        if self._careful and now - self._pw_at < PASSWORD_EVERY_MINUTES * 60:
            raise NewWorldError(
                "the password was sent to Club+ a short while ago and the sign-in has stopped working again, "
                "so it is not being sent again yet"
            )
        what = "signing in to Club+"
        status, data = 0, None
        for attempt in (0, 1):
            self._pw_at = time.time()
            status, data = await self._ask(
                what,
                "POST",
                f"{self._api}/user/login",
                {"email": self._email, "password": self._password, "source": CLUB_CHANNEL},
                bearer=await self._pass(fresh=bool(attempt)),
                device=True,
            )
            # The pass can be turned away at the door, before the password is looked at: fetch a new pass, try once more.
            if status == 401 and attempt == 0 and isinstance(data, dict) and "fault" in data:
                continue
            break
        said = _said(data)
        if status == 401:
            if said == "INVALID_EMAIL_OR_PASSWORD":
                raise WrongPassword("Club+ says the email or password is wrong")
            raise NewWorldSignInError(f"Club+ refused the sign-in (401{', ' + said if said else ''})")
        if status in (403, 429):
            self._hold = time.time() + PASSWORD_HOLD_MINUTES * 60
            raise NewWorldError("Club+ says there have been too many sign-in attempts. Wait a while before trying again")
        if status != 200 or not isinstance(data, dict):
            raise NewWorldError(f"{what}: it answered {status}{', ' + said if said else ''}")
        access = data.get("access_token")
        if data.get("isTFARequired"):
            self._access = self._refresh = None
            self._half, self._phv = access, data.get("phvToken")
            raise CodeNeeded("Club+ wants a verification code as well as the password")
        if not data.get("isEmailVerified") and (data.get("verifyEmailToken") or not data.get("refresh_token")):
            raise NewWorldSignInError(
                "Club+ wants this email address confirmed before it will sign in. Sign in once at newworld.co.nz, "
                "do what it asks, then try again here"
            )
        if not isinstance(access, str) or not access:
            raise NewWorldError(f"{what}: no sign-in came back. The answer looks like {shape(data)}")
        self._access, self._refresh = access, data.get("refresh_token") or None

    @property
    def waiting_for_code(self) -> bool:
        return bool(self._half)

    async def async_finish_code(self, code: str) -> None:
        """Give Club+ the verification code it sent, to finish a sign-in that asked for one."""
        if not self._half:
            raise NewWorldSignInError("Club+ isn't waiting for a code any more. Start the sign-in again")
        if not self._phv:
            what = "asking Club+ to send a code"
            status, data = await self._ask(what, "POST", f"{self._api}/user/tfa/send-code", bearer=self._half, device=True)
            self._phv = _find(data, ("phvToken",)) if status == 200 else None
            if not self._phv:
                raise NewWorldError(f"{what}: it answered {status}")
        status, data = await self._ask(
            "giving Club+ the code",
            "POST",
            f"{self._api}/user/tfa/login",
            {"code": re.sub(r"\s", "", code or ""), "phvToken": self._phv},
            bearer=self._half,
            device=True,
        )
        if status == 410:
            self._half = self._phv = None
            raise NewWorldSignInError("that code has expired or been locked. Start the sign-in again to get a new one")
        if status != 200 or not isinstance(data, dict) or not data.get("access_token"):
            raise WrongCode("Club+ didn't accept that code")
        self._access, self._refresh = data["access_token"], data.get("refresh_token") or None
        self._half = self._phv = None

    async def _renew(self) -> bool:
        """Swap the long-lived half of the Club+ sign-in for a fresh one, as the login page does. No password involved."""
        if not self._refresh:
            return False
        what = "renewing the Club+ sign-in"
        status, data = 0, None
        for attempt in (0, 1):
            status, data = await self._ask(
                what,
                "POST",
                f"{self._api}/user/login/refresh",
                {"refreshToken": self._refresh},
                bearer=await self._pass(fresh=bool(attempt)),
            )
            # a pass turned away at the door says nothing about the sign-in itself: fetch a new pass, try once more
            if not (status == 401 and attempt == 0 and isinstance(data, dict) and "fault" in data):
                break
        if status == 200 and isinstance(data, dict) and data.get("access_token"):
            self._access, self._refresh = data["access_token"], data.get("refresh_token") or self._refresh
            return True
        if status in (400, 401, 403, 404):
            self._access = self._refresh = None
            return False
        raise NewWorldError(f"{what}: it answered {status}")

    async def async_code(self) -> str:
        """A one-time code New World will swap for a signed-in session. Uses the saved Club+ sign-in while it
        lasts, renews it when it has gone stale, and only falls back to the password when neither works."""
        used_password = False
        what = "asking Club+ for a code"
        for _ in range(3):
            if not self._access and not await self._renew():
                if used_password:
                    break
                await self._password_login()
                used_password = True
            status, data = await self._ask(
                what, "POST", f"{self._api}/user/token/secure", {"banner": CLUB_BANNER, "source": CLUB_CHANNEL}, bearer=self._access
            )
            if status == 200:
                code = _find(data, ("secure_token",))
                if not code:
                    raise NewWorldError(f"{what}: none came back. The answer looks like {shape(data)}")
                return str(code)
            if status == 401:
                self._access = None        # gone stale: renew it (or sign in) and ask again
                continue
            raise NewWorldError(f"{what}: it answered {status}{', ' + _said(data) if _said(data) else ''}")
        raise NewWorldAuthError("Club+ kept turning away the sign-in it had only just given")


class NewWorldClient:
    """One signed-in person."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        cookie: str,
        list_url: str,
        order_url: str,
        token_url: str = DEFAULT_TOKEN_URL,
        login: ClubPlus | None = None,
        sso_url: str = DEFAULT_SSO_URL,
    ) -> None:
        self._session = session
        self._cookies = parse_cookie(cookie)
        self._login = login                # set when this person signs in with an email and password
        if not self._cookies and not login:
            raise NewWorldAuthError("what was pasted has no sign-in line in it")
        self._sso_url = (sso_url or DEFAULT_SSO_URL).strip()
        # New World's own page sends two "fingerprints" when it signs in: a code that stands for the browser it
        # is running in, and that browser's name. Home Assistant is not a browser, so it sends a fixed code of its
        # own, made from the account's device id. New World then sees one and the same device every time.
        self._prints: dict[str, str] | None = None
        if login:
            mark = hashlib.sha256(f"new_world:{login.device}".encode()).hexdigest()[:32]
            self._prints = {"fingerprintUser": mark, "fingerprintGuest": USER_AGENT}
        self.sign_ins = 0                  # times this has signed itself in since Home Assistant started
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

    @property
    def club(self) -> dict | None:
        """The Club+ sign-in as it stands now, or None for a person who signs in with a browser's sign-in line."""
        return self._login.tokens if self._login else None

    async def async_finish_code(self, code: str) -> None:
        """Pass on the verification code Club+ asked for during a sign-in."""
        if not self._login:
            raise NewWorldSignInError("no Club+ sign-in is under way. Start again")
        await self._login.async_finish_code(code)

    async def async_sign_in(self) -> None:
        """Start a fresh New World session from the Club+ sign-in, as the website does when its login page hands back."""
        if not self._login:
            raise NewWorldAuthError("no email and password are saved, so Home Assistant can't sign in again by itself")
        code = await self._login.async_code()
        self._cookies, self._token, self._last_refusal = {}, None, ""
        self._replaced.clear()
        try:
            # arrive as a visitor first, as a browser has by the time the login page hands back
            method = self._token_methods[0]
            await self._get(self._token_url, bearer=False, method=method, body=self._prints if method == "POST" else None)
        except NewWorldError:
            pass
        what = "finishing the sign-in at New World"
        # what New World's own page sends when Club+ hands back: the code (it calls it "key"), and the fingerprints
        body = {"key": code, "forceNewSession": False, **(self._prints or {})}
        status, text = await self._get(self._sso_url, bearer=False, method="POST", body=body)
        _check_blocked(status, text, what)
        try:
            said = json.loads(text)
        except ValueError:
            said = None
        inner = said.get("statusCode") if isinstance(said, dict) else None
        if 409 in (status, inner):
            raise NewWorldError(f"{what}: New World says this account is still being set up. Try again in a little while")
        if status >= 400 or (isinstance(inner, int) and inner != 200):
            why = _said(said) or " ".join(text.split())[:80]
            raise NewWorldAuthError(
                f"{what}: New World didn't accept the code from Club+ ({inner or status}){', it said “' + why + '”' if why else ''}"
            )
        self._replaced.clear()
        self.sign_ins += 1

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

    async def _get(self, url: str, bearer: bool, method: str = "GET", body: dict | None = None) -> tuple[int, str]:
        u = URL(url, encoded=True)
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-NZ,en;q=0.9",
            "Referer": f"{self._site}/shop/my-account/myorders",
        }
        if self._takes_cookies(u):
            headers["Cookie"] = cookie_line(self._cookies)
        if not self._same_site(u) or body is not None:
            headers["Origin"] = str(self._site)   # a browser names the page it is on when it sends something
        if bearer:
            headers["Authorization"] = f"Bearer {await self._bearer()}"
        try:
            async with self._session.request(
                method, u, headers=headers, json=body, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=30)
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
            # a person signed in through Club+ sends the same fingerprints here as when signing in, as the page does
            body = self._prints if method == "POST" else None
            status, text = await self._get(self._token_url, bearer=False, method=method, body=body)
            if status != 405:
                self._token_methods.sort(key=lambda m: m != method)  # remember which way worked
                break
        _check_blocked(status, text, "asking for a key")
        if status in (401, 403) or 300 <= status < 400:  # a redirect here means "go and sign in"
            self._token = None
            self._last_refusal = " ".join(text.split())[:120] if text.lstrip()[:1] in ("{", "[") else ""
            raise NewWorldAuthError(f"New World refused the sign-in when asked for a key ({status}). {self._why()}")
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
        """Fetch one address. A person who signs in with an email and password is signed in again, once,
        if New World has ended the session; anyone else gets the refusal passed up."""
        fresh = False
        if self._login and not self._cookies:
            await self.async_sign_in()
            fresh = True
        try:
            return await self._json_once(url, what)
        except NewWorldSignInError:
            raise
        except NewWorldAuthError:
            if not self._login or fresh:
                raise
        await self.async_sign_in()
        return await self._json_once(url, what)

    async def _json_once(self, url: str, what: str) -> Any:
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
