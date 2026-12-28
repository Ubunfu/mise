from __future__ import annotations

import json
import uuid

import httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from mise.app import create_app
from mise.barcodes import OpenFoodFacts
from mise.config import Settings
from mise.db import Database
from mise.kroger import Kroger
from mise.mealie import MealieClient
from mise.stock import StockService

CUP = {"id": str(uuid.uuid4()), "name": "cup", "pluralName": "cups", "abbreviation": "c"}
TBSP = {"id": str(uuid.uuid4()), "name": "tablespoon", "abbreviation": "tbsp"}
GRAM = {"id": str(uuid.uuid4()), "name": "gram", "abbreviation": "g"}
CAN = {"id": str(uuid.uuid4()), "name": "can"}


def food(name, on_hand=False):
    return {"id": str(uuid.uuid4()), "name": name, "householdsWithIngredientFood": ["home"] if on_hand else []}


FLOUR = food("Flour")
BUTTER = food("Butter")
EGGS = food("Egg")
SALT = food("Salt")
TOMATOES = food("Tomatoes")
CUMIN = food("Cumin", on_hand=True)


def ing(qty, unit, f, display=None):
    return {"quantity": qty, "unit": unit, "food": f, "display": display or f"{qty} {f['name'] if f else ''}"}


RECIPE = {
    "id": str(uuid.uuid4()),
    "slug": "test-bread",
    "name": "Test bread",
    "recipeServings": 4,
    "recipeIngredient": [
        ing(3, CUP, FLOUR),
        ing(2, TBSP, BUTTER),
        ing(2, TBSP, BUTTER, "2 tbsp butter, for the pan"),
        ing(2, None, EGGS),
        ing(1, None, SALT),
        ing(1, CAN, TOMATOES),
        ing(1, None, CUMIN),
        {"quantity": 0, "unit": None, "food": None, "display": "a pinch of love", "note": "a pinch of love"},
    ],
}


class FakeMealie:
    def __init__(self):
        self.tokens = {"tok-ryan": {"id": "u1", "fullName": "Ryan", "householdSlug": "home"},
                       "tok-sam": {"id": "u2", "fullName": "Sam", "householdSlug": "home"}}
        self.lists = [{"id": str(uuid.uuid4()), "name": "Groceries"}]
        self.posted: list = []
        self.foods = [FLOUR, BUTTER, EGGS, SALT, TOMATOES, CUMIN]  # a fresh list; tests may add to it
        self.timeline: list[dict] = []
        self.items: list[dict] = []
        self.units: list[dict] = []
        self.household_id = "hh-1"
        self.created_foods: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("authorization", "")[7:]
        if token not in self.tokens and token != "service":
            return httpx.Response(401, json={"detail": "bad token"})
        path = request.url.path.removeprefix("/api")
        if path == "/users/self":
            me = dict(self.tokens.get(token, {"id": "svc", "fullName": "Mise"}))
            me["householdId"] = self.household_id
            return httpx.Response(200, json=me)
        if path == "/recipes/timeline/events":
            assert 'event_type = "comment"' in request.url.params.get("queryFilter", "")
            items = sorted(self.timeline, key=lambda e: e["createdAt"], reverse=True)
            return httpx.Response(200, json={"items": items})
        if path == "/households/shopping/items" and request.method == "DELETE":
            gone = request.url.params.get_list("ids")
            self.items = [i for i in self.items if i["id"] not in gone]
            return httpx.Response(200, json={})
        if path == "/households/shopping/items":
            return httpx.Response(200, json={"items": self.items})
        if path == "/units":
            return httpx.Response(200, json={"items": self.units})
        if path.startswith("/households/shopping/items/") and request.method in ("GET", "PUT", "DELETE"):
            iid = path.rsplit("/", 1)[-1]
            idx = next((n for n, x in enumerate(self.items) if x["id"] == iid), None)
            if idx is None:
                return httpx.Response(404, json={"detail": "nf"})
            if request.method == "GET":
                return httpx.Response(200, json=self.items[idx])
            if request.method == "DELETE":
                self.items.pop(idx)
                return httpx.Response(200, json={})
            self.items[idx] = json.loads(request.content)
            return httpx.Response(200, json={})
        if path == f"/recipes/{RECIPE['id']}":
            return httpx.Response(200, json=RECIPE)
        if path == "/recipes":
            return httpx.Response(200, json={"items": [RECIPE]})
        if path == f"/recipes/{RECIPE['slug']}":
            return httpx.Response(200, json=RECIPE)
        if path.startswith("/recipes/"):
            return httpx.Response(404, json={"detail": "not found"})
        if path == "/foods" and request.method == "POST":
            body = json.loads(request.content)
            if any(f["name"] == body["name"] for f in self.foods):
                return httpx.Response(400, json={"detail": "duplicate"})
            f = {**food(body["name"]), "description": ""}
            self.foods.append(f)
            self.created_foods.append(f)
            return httpx.Response(201, json=f)
        if path == "/foods":
            return httpx.Response(200, json={"items": self.foods})
        if path.startswith("/foods/"):
            fid = path.split("/")[-1]
            f = next((x for x in self.foods if x["id"] == fid), None)
            return httpx.Response(200, json=f) if f else httpx.Response(404, json={"detail": "nf"})
        if path == "/households/shopping/lists":
            return httpx.Response(200, json={"items": self.lists})
        if path == "/households/shopping/items/create-bulk":
            items = json.loads(request.content)
            self.posted.append(items)
            created = []
            for i in items:
                c = {**i, "id": i.get("id") or str(uuid.uuid4()), "checked": i.get("checked", False),
                     "display": str(i.get("quantity")),
                     "recipeReferences": [{**r, "id": str(uuid.uuid4())} for r in i.get("recipeReferences", [])]}
                self.items.append(c)
                created.append(c)
            return httpx.Response(201, json={"createdItems": created, "updatedItems": []})
        return httpx.Response(404, json={"detail": f"unhandled {path}"})


class FakeOFF:
    """Open Food Facts, with a few products."""

    def __init__(self):
        self.products: dict[str, dict] = {}
        self.calls: list[str] = []
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("no route to host")
        assert request.headers["user-agent"].startswith("Mise/")
        code = request.url.path.rsplit("/", 1)[-1].removesuffix(".json")
        self.calls.append(code)
        p = self.products.get(code)
        if p is None:
            return httpx.Response(404, json={"code": code, "status": 0, "status_verbose": "product not found"})
        return httpx.Response(200, json={"code": code, "status": 1, "product": p})


class FakeKroger:
    """Kroger's API: one store, a few products, and carts that only take adds."""

    def __init__(self):
        self.products: dict[str, dict] = {}
        self.carts: list[list[dict]] = []
        self.cart_calls = 0
        self.cart_fails: int | str | None = None
        self.user_token = "user-1"
        self.refresh_ok = True
        self.refreshes: list[str] = []
        self.add("0001111000001", "Kroger Flour out of stock", "5 lb", 1.99, curbside=False)
        self.add("0001111000002", "Kroger Flour 5 lb", "5 lb", 3.49, promo=2.99)
        self.add("0001111000003", "Kroger Diced Tomatoes", "14.5 oz", 0.99)
        self.add("0001111000004", "Bounty Paper Towels", "6 ct", 12.99)

    def add(self, upc, description, size, price, promo=0, curbside=True, categories=(), **item):
        self.products[upc] = {
            "productId": upc, "upc": upc, "brand": description.split()[0], "description": description,
            "categories": list(categories),
            "images": [{"perspective": "front", "sizes": [{"size": "small", "url": f"https://img.example/{upc}"}]}],
            "items": [{"size": size, "price": {"regular": price, "promo": promo, **item.pop("estimates", {})}, **item,
                       "fulfillment": {"curbside": curbside}, "inventory": {"stockLevel": "HIGH"}}],
        }

    def _token(self, form: dict) -> httpx.Response:
        if form["grant_type"] == "client_credentials":
            return httpx.Response(200, json={"access_token": "app", "expires_in": 1800})
        if form["grant_type"] == "refresh_token":
            self.refreshes.append(form["refresh_token"])
            if not self.refresh_ok:
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "invalid refresh_token"})
        elif form.get("code") != "good-code" or not form.get("code_verifier"):
            return httpx.Response(400, json={"error": "invalid_request", "error_description": "invalid code"})
        n = len(self.refreshes) + 1
        self.user_token = f"user-{n}"
        return httpx.Response(200, json={"access_token": self.user_token, "refresh_token": f"refresh-{n}",
                                         "expires_in": 1800})

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v1")
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        params = request.url.params
        if path == "/connect/oauth2/token":
            return self._token(dict(httpx.QueryParams(request.content.decode())))
        if path == "/cart/add":
            if token != self.user_token:
                return httpx.Response(401, json={"code": "AUTH-1007", "reason": "Invalid token"})
            self.cart_calls += 1
            if self.cart_fails == "timeout":
                raise httpx.ReadTimeout("timed out")
            if self.cart_fails:
                return httpx.Response(self.cart_fails, json={"errors": {"code": "CART-1", "reason": "bad item"}})
            self.carts.append(json.loads(request.content)["items"])
            return httpx.Response(204)
        if token != "app":
            return httpx.Response(401, json={"reason": "Invalid token"})
        if path == "/locations":
            loc = {"locationId": "01400513", "chain": "KROGER", "name": "Kroger - Downtown",
                   "address": {"addressLine1": "100 Main St", "city": "Cincinnati", "state": "OH", "zipCode": "45202"}}
            wanted = params.get("filter.locationId")
            return httpx.Response(200, json={"data": [loc] if wanted in (None, "01400513") else []})
        if path == "/products":
            assert params["filter.locationId"] == "01400513"
            if ids := params.get("filter.productId"):
                found = [self.products[i] for i in ids.split(",") if i in self.products]
            else:
                words = params["filter.term"].lower().split()
                assert 1 <= len(words) <= 8 and len(params["filter.term"]) >= 3
                found = [p for p in self.products.values() if all(w in p["description"].lower() for w in words)]
            return httpx.Response(200, json={"data": found})
        return httpx.Response(404, json={"errors": {"reason": f"unhandled {path}"}})


def documented_route(app, method: str, path: str) -> APIRoute | None:
    """The route in the spec that serves this request, if any."""
    for route in app.routes:
        if isinstance(route, APIRoute) and method in route.methods and route.path_regex.match(path):
            return route if route.include_in_schema else None
    return None


class CheckedClient(TestClient):
    """A TestClient that checks every successful API response against the model in the spec.

    So the whole test suite keeps mise/schemas.py honest: a key the spec doesn't
    list, a missing one, or a wrong type fails the test that got it.
    """

    def request(self, method, url, *args, **kwargs):
        r = super().request(method, url, *args, **kwargs)
        route = documented_route(self.app, method.upper(), r.request.url.path)
        if r.status_code == 200 and route:
            model = (route.responses.get(200) or {}).get("model")
            assert model is not None, f"{method} {route.path} has no documented response model"
            model.model_validate_json(r.content)
        return r


@pytest.fixture
def off_fake():
    return FakeOFF()


@pytest.fixture
def db():
    return Database(":memory:")


@pytest.fixture
def stock(db):
    return StockService(db)


@pytest.fixture
def fake():
    return FakeMealie()


@pytest.fixture
def kroger_fake():
    return FakeKroger()


@pytest.fixture
def client(db, fake, off_fake, kroger_fake):
    mealie = MealieClient("http://mealie", "service", transport=httpx.MockTransport(fake.handler))
    off = OpenFoodFacts(transport=httpx.MockTransport(off_fake.handler))
    kroger = Kroger(db, "id", "secret", transport=httpx.MockTransport(kroger_fake.handler))
    app = create_app(Settings(mealie_url="http://mealie", mealie_token="service", db_path=":memory:"), db, mealie, off=off,
                     kroger=kroger)
    c = CheckedClient(app)
    c.headers["Authorization"] = "Bearer tok-ryan"
    return c


def pkg(name, amount, of):
    """A food's default buy unit, the way the old single "usual package" was."""
    from mise.units import FoodUnit

    return FoodUnit(name, amount, of, buy=True, default_buy=True)
