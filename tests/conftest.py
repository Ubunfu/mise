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
        if path == "/households/shopping/items":
            return httpx.Response(200, json={"items": self.items})
        if path.startswith("/households/shopping/items/") and request.method in ("PUT", "DELETE"):
            iid = path.rsplit("/", 1)[-1]
            idx = next((n for n, x in enumerate(self.items) if x["id"] == iid), None)
            if idx is None:
                return httpx.Response(404, json={"detail": "nf"})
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
                c = {**i, "id": str(uuid.uuid4()), "checked": False, "display": str(i.get("quantity")),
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
def client(db, fake, off_fake):
    mealie = MealieClient("http://mealie", "service", transport=httpx.MockTransport(fake.handler))
    off = OpenFoodFacts(transport=httpx.MockTransport(off_fake.handler))
    app = create_app(Settings(mealie_url="http://mealie", mealie_token="service", db_path=":memory:"), db, mealie, off=off)
    c = CheckedClient(app)
    c.headers["Authorization"] = "Bearer tok-ryan"
    return c


def pkg(name, amount, of):
    """A food's default buy unit, the way the old single "usual package" was."""
    from mise.units import FoodUnit

    return FoodUnit(name, amount, of, buy=True, default_buy=True)
