"""Putting one food on the shopping list from the pantry or a recipe."""

import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from mise.app import create_app
from mise.config import Settings
from mise.mealie import MealieClient
from mise.sync import Syncer

from .conftest import BUTTER, CUMIN, EGGS, FLOUR, RECIPE, SALT, TBSP, TOMATOES
from .test_phase3 import stocked  # noqa: F401  (fixture)

SLUG = RECIPE["slug"]


def posted(fake):
    assert len(fake.posted) == 1
    return fake.posted[-1]


def test_pantry_counted_food_goes_on_as_its_usual_size(client, fake, stocked):
    r = client.post(f"/api/foods/{FLOUR['id']}/shopping-list", json={})
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "Added Flour (1 × 2 lb bag) to the shopping list"
    [item] = posted(fake)
    assert item == {"shoppingListId": fake.lists[0]["id"], "foodId": FLOUR["id"], "quantity": 1, "note": "2 lb bag"}


def test_pantry_counted_food_without_a_size(client, fake, stocked):
    client.post(f"/api/foods/{EGGS['id']}/shopping-list", json={})
    [item] = posted(fake)
    assert item["quantity"] == 1 and item["note"] == ""


@pytest.mark.parametrize("food", [CUMIN, SALT, TOMATOES])
def test_pantry_have_dont_and_staples_go_on_with_no_amount(client, fake, stocked, food):
    r = client.post(f"/api/foods/{food['id']}/shopping-list", json={})
    assert r.json()["message"] == f"Added {food['name']} to the shopping list"
    [item] = posted(fake)
    assert item["quantity"] == 0 and item["note"] == "" and "unitId" not in item


def test_recipe_food_in_the_recipes_amount_even_when_you_have_it(client, fake, stocked):
    # Plenty of eggs in stock; the recipe wants 2.
    r = client.post(f"/api/recipes/{SLUG}/shopping-list", json={"food_id": EGGS["id"]})
    assert r.json()["message"] == "Added Egg (2) to the shopping list"
    [item] = posted(fake)
    assert item["quantity"] == 2 and "unitId" not in item and "recipeReferences" not in item


def test_recipe_amounts_add_up_and_scale(client, fake, stocked):
    # Butter is in the recipe twice, 2 tbsp each; 8 servings doubles the recipe's 4.
    r = client.post(f"/api/recipes/{SLUG}/shopping-list", json={"food_id": BUTTER["id"], "servings": 8})
    assert r.json()["message"] == "Added Butter (8 tbsp) to the shopping list"
    [item] = posted(fake)
    assert item["quantity"] == 8 and item["unitId"] == TBSP["id"]


def test_recipe_food_with_no_amount(client, fake, stocked):
    recipe_cumin = client.post(f"/api/recipes/{SLUG}/shopping-list", json={"food_id": CUMIN["id"]})
    assert recipe_cumin.json()["message"] == "Added Cumin (1) to the shopping list"


def test_recipe_ingredient_not_linked_to_a_food(client, fake):
    r = client.post(f"/api/recipes/{SLUG}/shopping-list", json={"text": "a pinch of love"})
    assert r.status_code == 200
    [item] = posted(fake)
    assert item["note"] == "a pinch of love" and item["quantity"] == 0 and "foodId" not in item


def test_food_not_in_recipe(client, fake):
    r = client.post(f"/api/recipes/{SLUG}/shopping-list", json={"food_id": str(uuid.uuid4())})
    assert r.status_code == 400
    assert not fake.posted


def test_uses_the_list_you_picked(client, fake):
    fake.lists.append({"id": "second", "name": "Costco"})
    r = client.post(f"/api/foods/{CUMIN['id']}/shopping-list", json={})
    assert r.status_code == 400 and "pick which shopping list" in r.json()["detail"]
    client.post(f"/api/foods/{CUMIN['id']}/shopping-list", json={"shopping_list_id": "second"})
    client.post(f"/api/recipes/{SLUG}/shopping-list", json={"food_id": EGGS["id"], "shopping_list_id": "second"})
    assert [p[0]["shoppingListId"] for p in fake.posted] == ["second", "second"]


def test_never_trimmed(stocked, fake, stock):
    """You asked for it, so it stays, though stock covers it."""
    mealie = MealieClient("http://mealie", "service", transport=httpx.MockTransport(fake.handler))
    app = create_app(Settings(mealie_url="http://mealie", mealie_token="service", db_path=":memory:"),
                     stock.db, mealie, start_sync=False)
    watcher = Syncer(stock, mealie)
    watcher.run_once()
    c = TestClient(app)
    c.headers["Authorization"] = "Bearer tok-ryan"
    c.post(f"/api/recipes/{SLUG}/shopping-list", json={"food_id": EGGS["id"]})
    c.post(f"/api/foods/{FLOUR['id']}/shopping-list", json={})
    before = [dict(i) for i in fake.items]
    assert len(before) == 2
    assert watcher.run_once()["trimmed"] is None
    assert fake.items == before


def test_what_is_on_the_list(client, fake, stocked):
    """Unchecked items, however they got there, by food; unlinked ones by their text."""
    client.post(f"/api/foods/{FLOUR['id']}/shopping-list", json={})
    fake.items += [
        {"id": "x1", "checked": False, "foodId": EGGS["id"], "food": EGGS, "display": "2 Egg", "note": ""},
        {"id": "x2", "checked": True, "foodId": BUTTER["id"], "food": BUTTER, "display": "1 Butter", "note": ""},
        {"id": "x3", "checked": False, "foodId": None, "food": None, "display": "maple syrup", "note": "maple syrup "},
    ]
    r = client.get("/api/shopping-list")
    assert r.status_code == 200
    body = r.json()
    assert set(body["foods"]) == {FLOUR["id"], EGGS["id"]}
    assert body["foods"][EGGS["id"]] == ["2 Egg"]
    assert body["notes"] == ["maple syrup"]
