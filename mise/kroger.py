"""Every call Mise makes to Kroger's public API lives here (developer.kroger.com).

What that API allows: finding stores and products, and *adding* items to a signed-in
person's cart. It can't read the cart, remove from it, pick a pickup time or check
out, so those last steps happen in Kroger's own app or website.

Two kinds of sign-in: Mise's own (client credentials) for stores and products, and one
Kroger account for the household (authorization code) for the cart.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from .db import Database
from .stock import StockError

log = logging.getLogger("mise.kroger")

API_URL = "https://api.kroger.com/v1"
CART_URL = "https://www.kroger.com/cart"
CALLBACK_PATH = "/api/kroger/callback"
PRODUCT_SCOPE = "product.compact"
CART_SCOPE = "cart.basic:write"
SIGN_IN_SECONDS = 15 * 60
SEARCH_CACHE_SECONDS = 10 * 60
MAX_IDS = 50
"""Most products one lookup may ask for."""


class KrogerError(StockError):
    """Shown to the person as-is (a 400, like other stock errors)."""

    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status
        """Kroger's HTTP status; 0 when there wasn't one."""


def upc_from_barcode(code: str) -> str | None:
    """A scanned 13-digit barcode as Kroger writes it: no check digit, padded back to 13 digits."""
    return code[:12].zfill(13) if re.fullmatch(r"\d{13}", code or "") else None


GRAMS_PER_POUND = 453.592

# What one weighs in grams, for when Kroger doesn't say. Mostly the FDA's typical medium sizes:
# https://www.fda.gov/food/food-labeling-nutrition/nutrition-information-raw-vegetables (and raw fruits).
# The first match wins, so the special cases come first; None means don't guess.
_PRODUCE_GRAMS: list[tuple[str, float | None]] = [
    (r"green onions?|scallions?|pearl|grape tomato|cherry tomato|cut|chopped|sliced|diced|shredded|baby|mini", None),
    (r"sweet potato(es)?|yams?", 130),
    (r"potato(es)?", 148),
    (r"onions?", 148),
    (r"tomato(es)?", 148),
    (r"bell peppers?", 148),
    (r"carrots?", 78),
    (r"cucumbers?", 297),
    (r"zucchini|yellow squash|summer squash", 196),
    (r"cabbages?", 1008),
    (r"cauliflower", 594),
    (r"grapefruits?", 308),
    (r"tangerines?|mandarins?|clementines?", 109),
    (r"oranges?", 154),
    (r"apples?", 242),
    (r"bananas?", 126),
    (r"nectarines?", 140),
    (r"peach(es)?", 147),
    (r"pears?", 166),
    (r"plums?", 75),
    (r"kiwis?|kiwifruits?", 74),
    (r"lemons?", 58),
    (r"limes?", 67),
]


def _typical_pounds(p: dict) -> float | None:
    """The usual weight of one piece of loose produce."""
    if not any("produce" in str(c).lower() for c in p.get("categories") or []):
        return None
    name = (p.get("description") or "").lower()
    grams = next((g for pattern, g in _PRODUCE_GRAMS if re.search(rf"\b({pattern})\b", name)), None)
    return grams / GRAMS_PER_POUND if grams else None


def _by_weight(p: dict, item: dict, price: float | None, estimate: float | None) -> dict[str, Any]:
    """How a product priced by the pound works out for one of them.

    Such a product has the price of a pound, but the cart counts pieces: 1 onion, 1 pack of chicken.
    Kroger's "per unit estimate" is what one costs at its average weight.
    """
    estimated = bool(price and estimate and abs(estimate - price) >= 0.01)
    if not estimated and str(item.get("soldBy") or "").upper() != "WEIGHT":
        return {"by_weight": False, "each_price": price, "each_pounds": None}
    a_pound = bool(re.fullmatch(r"(1(\.0+)?\s*)?(lbs?|pounds?)\.?", (item.get("size") or "").strip().lower()))
    if estimated:
        pounds = estimate / price if a_pound else None  # type: ignore[operator]
        return {"by_weight": True, "each_price": estimate, "each_pounds": round(pounds, 3) if pounds else None}
    pounds = _typical_pounds(p) if a_pound else None
    return {"by_weight": True, "each_price": round(price * pounds, 2) if price and pounds else None,
            "each_pounds": round(pounds, 3) if pounds else None}


def product_view(p: dict) -> dict[str, Any]:
    """The parts of a Kroger product the Shop screen shows."""
    item = (p.get("items") or [{}])[0]
    price = item.get("price") or {}
    regular, promo = price.get("regular") or None, price.get("promo") or None
    stock_level = (item.get("inventory") or {}).get("stockLevel")
    return {
        "upc": p.get("upc") or p.get("productId") or "",
        "description": p.get("description") or "",
        "brand": p.get("brand") or "",
        "size": item.get("size") or "",
        "price": promo or regular,
        "regular_price": regular,
        **_by_weight(p, item, promo or regular,
                     price.get("promoPerUnitEstimate" if promo else "regularPerUnitEstimate") or None),
        "image": _image(p),
        "available": bool((item.get("fulfillment") or {}).get("curbside", True))
        and stock_level != "TEMPORARILY_OUT_OF_STOCK",
    }


def _image(p: dict) -> str | None:
    images = p.get("images") or []
    front = next((i for i in images if i.get("perspective") == "front"), images[0] if images else {})
    urls = {s.get("size"): s.get("url") for s in front.get("sizes") or []}
    url = next((urls[s] for s in ("small", "thumbnail", "medium", "large") if urls.get(s)), None)
    return url if url and url.startswith("https://") else None


def store_view(loc: dict) -> dict[str, str]:
    a = loc.get("address") or {}
    region = " ".join(x for x in (a.get("state"), a.get("zipCode")) if x)
    return {
        "id": loc.get("locationId") or "",
        "name": loc.get("name") or loc.get("chain") or "Kroger",
        "address": ", ".join(x for x in (a.get("addressLine1"), a.get("city"), region) if x),
    }


class Kroger:
    """The household's Kroger connection. Its tokens and chosen store are kept in Mise's database."""

    def __init__(
        self,
        db: Database,
        client_id: str,
        client_secret: str,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 20,
    ):
        self.db = db
        self.client_id = client_id
        self.client_secret = client_secret
        self.client = httpx.Client(headers={"Accept": "application/json"}, transport=transport, timeout=timeout)
        self._token_lock = threading.RLock()
        self._app_token: tuple[str, float] | None = None
        self._pending: dict[str, dict] = {}
        """Sign-ins started but not finished, by their state value."""
        self._searches: dict[tuple[str, str], tuple[float, list[dict]]] = {}

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    # ---- saved state --------------------------------------------------------

    def _load(self, key: str) -> dict | None:
        rows = self.db.query("SELECT value FROM kroger_state WHERE key = ?", (key,))
        return json.loads(rows[0]["value"]) if rows else None

    def _save(self, key: str, value: dict | None) -> None:
        with self.db.tx() as conn:
            if value is None:
                conn.execute("DELETE FROM kroger_state WHERE key = ?", (key,))
            else:
                conn.execute("INSERT OR REPLACE INTO kroger_state (key, value) VALUES (?, ?)", (key, json.dumps(value)))

    @property
    def store(self) -> dict | None:
        return self._load("store")

    def status(self) -> dict[str, Any]:
        account = self._load("account") if self.configured else None
        return {
            "configured": self.configured,
            "connected": account is not None,
            "connected_by": (account or {}).get("user"),
            "store": self.store,
            "callback_path": CALLBACK_PATH,
            "cart_url": CART_URL,
        }

    # ---- requests -------------------------------------------------------------

    def _need_setup(self) -> None:
        if not self.configured:
            raise KrogerError("Kroger isn't set up: add KROGER_CLIENT_ID and KROGER_CLIENT_SECRET to Mise's settings")

    def _token_request(self, form: dict[str, str]) -> dict:
        self._need_setup()
        try:
            r = self.client.post(f"{API_URL}/connect/oauth2/token", data=form,
                                 auth=(self.client_id, self.client_secret))
        except httpx.TransportError as e:
            raise KrogerError(f"couldn't reach Kroger ({e})") from e
        if r.status_code == 401:
            raise KrogerError("Kroger didn't accept KROGER_CLIENT_ID and KROGER_CLIENT_SECRET", 401)
        if r.status_code >= 400:
            raise KrogerError(f"Kroger sign-in failed: {_reason(r)}", r.status_code)
        data = r.json()
        data["expires_at"] = time.time() + float(data.get("expires_in") or 1800) - 60
        return data

    def _app(self, rejected: str | None = None) -> str:
        """Mise's own token, for stores and products. ``rejected`` is one Kroger just refused."""
        with self._token_lock:
            if not self._app_token or self._app_token[1] <= time.time() or self._app_token[0] == rejected:
                data = self._token_request({"grant_type": "client_credentials", "scope": PRODUCT_SCOPE})
                self._app_token = (data["access_token"], data["expires_at"])
            return self._app_token[0]

    def _get(self, path: str, params: dict) -> list[dict]:
        token = self._app()
        for attempt in (1, 2):
            try:
                r = self.client.get(f"{API_URL}{path}", params=params, headers={"Authorization": f"Bearer {token}"})
            except httpx.TransportError as e:
                raise KrogerError(f"couldn't reach Kroger ({e})") from e
            if r.status_code != 401 or attempt == 2:
                break
            token = self._app(rejected=token)
        if r.status_code >= 400:
            raise _error(r)
        return r.json().get("data") or []

    # ---- stores and products --------------------------------------------------

    def stores(self, zip_code: str) -> list[dict]:
        if not re.fullmatch(r"\d{5}", zip_code.strip()):
            raise KrogerError("type a 5-digit ZIP code")
        found = self._get("/locations", {"filter.zipCode.near": zip_code.strip(),
                                        "filter.radiusInMiles": 25, "filter.limit": 10})
        return [store_view(x) for x in found if x.get("locationId")]

    def set_store(self, store_id: str) -> dict:
        found = self._get("/locations", {"filter.locationId": store_id}) if re.fullmatch(r"\w{8}", store_id) else []
        store = next((store_view(x) for x in found if x.get("locationId") == store_id), None)
        if store is None:
            raise KrogerError("Kroger doesn't know that store; search for it again")
        self._save("store", store)
        return store

    def _store_id(self) -> str:
        store = self.store
        if not store:
            raise KrogerError("pick your Kroger store first")
        return store["id"]

    def search(self, term: str) -> list[dict]:
        """Products for a search, ones you can pick up first. Kroger takes 3 letters to 8 words."""
        term = " ".join(term.split()[:8])
        if len(term) < 3:
            return []
        store = self._store_id()
        key = (store, term.lower())
        hit = self._searches.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        found = self._get("/products", {"filter.term": term, "filter.locationId": store, "filter.limit": 20})
        products = sorted((product_view(p) for p in found), key=lambda p: not p["available"])
        now = time.monotonic()
        self._searches = {k: v for k, v in self._searches.items() if v[0] > now}
        self._searches[key] = (now + SEARCH_CACHE_SECONDS, products)
        return products

    def products(self, upcs: list[str]) -> dict[str, dict]:
        """Products by UPC, with today's price at your store. Ones Kroger doesn't know are left out."""
        out: dict[str, dict] = {}
        upcs = list(dict.fromkeys(upcs))
        for i in range(0, len(upcs), MAX_IDS):
            found = self._get("/products", {"filter.productId": ",".join(upcs[i:i + MAX_IDS]),
                                            "filter.locationId": self._store_id(), "filter.limit": MAX_IDS})
            out.update({v["upc"]: v for v in map(product_view, found)})
        return out

    # ---- signing in -------------------------------------------------------------

    def start_sign_in(self, origin: str, user: str) -> str:
        """Kroger's sign-in page, which comes back to ``origin`` + CALLBACK_PATH.

        Kroger only returns to addresses registered for the app, so a made-up origin goes nowhere.
        """
        self._need_setup()
        if not re.fullmatch(r"https?://[\w.\-]+(:\d+)?|https?://\[[0-9a-fA-F:]+\](:\d+)?", origin):
            raise KrogerError("couldn't tell what address you opened Mise at")
        now = time.monotonic()
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        redirect = origin + CALLBACK_PATH
        with self._token_lock:
            self._pending = {k: v for k, v in self._pending.items() if v["until"] > now}
            self._pending[state] = {"redirect": redirect, "verifier": verifier, "user": user,
                                    "until": now + SIGN_IN_SECONDS}
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return f"{API_URL}/connect/oauth2/authorize?" + urlencode({
            "scope": CART_SCOPE, "response_type": "code", "client_id": self.client_id, "redirect_uri": redirect,
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
        })

    def finish_sign_in(self, state: str, code: str) -> None:
        with self._token_lock:
            pending = self._pending.pop(state, None)
        if not pending or pending["until"] < time.monotonic() or not code:
            raise KrogerError("that Kroger sign-in has expired; start again from Mise")
        with self._token_lock:
            data = self._token_request({"grant_type": "authorization_code", "code": code,
                                        "redirect_uri": pending["redirect"], "code_verifier": pending["verifier"]})
            self._save_account(data, pending["user"])

    def _save_account(self, data: dict, user: str, old_refresh: str | None = None) -> None:
        self._save("account", {"access_token": data["access_token"], "expires_at": data["expires_at"],
                               "refresh_token": data.get("refresh_token") or old_refresh, "user": user})

    def disconnect(self) -> None:
        with self._token_lock:
            self._save("account", None)

    def _account_token(self, rejected: str | None = None) -> str:
        """The household's token. One renewal at a time: Kroger's refresh tokens work only once."""
        with self._token_lock:
            account = self._load("account")
            if not account:
                raise KrogerError("connect your Kroger account first")
            if account["expires_at"] > time.time() and account["access_token"] != rejected:
                return account["access_token"]
            try:
                if not account.get("refresh_token"):
                    raise KrogerError("no refresh token", 400)
                data = self._token_request({"grant_type": "refresh_token", "refresh_token": account["refresh_token"]})
            except KrogerError as e:
                if e.status != 400:
                    raise
                self._save("account", None)
                raise KrogerError("your Kroger sign-in has expired; connect Kroger again") from e
            self._save_account(data, account["user"], account["refresh_token"])
            return data["access_token"]

    # ---- cart ---------------------------------------------------------------------

    def add_to_cart(self, quantities: dict[str, int]) -> None:
        """Add {upc: how many} to the cart for pickup. Adding twice doubles up: Kroger never replaces."""
        items = [{"upc": u, "quantity": q, "modality": "PICKUP"} for u, q in quantities.items()]
        token = self._account_token()
        for attempt in (1, 2):
            try:
                r = self.client.put(f"{API_URL}/cart/add", json={"items": items},
                                    headers={"Authorization": f"Bearer {token}"})
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                raise KrogerError(f"couldn't reach Kroger, so nothing was added ({e})") from e
            except httpx.TransportError as e:
                raise KrogerError(_UNSURE) from e
            if r.status_code != 401 or attempt == 2:
                break
            token = self._account_token(rejected=token)
        if r.status_code >= 500:
            raise KrogerError(_UNSURE, r.status_code)
        if r.status_code >= 400:
            raise _error(r)


_UNSURE = ("Kroger didn't confirm, so these may or may not be in your cart. "
           "Check the cart in Kroger's app before sending them again")


def _reason(r: httpx.Response) -> str:
    try:
        data = r.json()
    except ValueError:
        return f"error {r.status_code}"
    err = data.get("errors") if isinstance(data, dict) else None
    if isinstance(err, list):
        err = err[0] if err else None
    if not isinstance(err, dict):
        err = data if isinstance(data, dict) else {}
    return str(err.get("reason") or err.get("error_description") or err.get("error") or f"error {r.status_code}")[:200]


def _error(r: httpx.Response) -> KrogerError:
    log.warning("Kroger returned %s for %s: %s", r.status_code, r.request.url.path, _reason(r))
    if r.status_code == 429:
        return KrogerError("Kroger's daily limit for this app is used up; try again tomorrow", 429)
    if r.status_code in (401, 403):
        return KrogerError(f"Kroger refused ({_reason(r)}). Check that your Kroger developer app has the Products, "
                           "Locations and Cart APIs, then connect Kroger again", r.status_code)
    return KrogerError(f"Kroger said no: {_reason(r)}", r.status_code)
