"""Recipes added to a list from Mealie get trimmed to what you're short."""

import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from mise.app import create_app
from mise.config import Settings
from mise.mealie import MealieClient
from mise.sync import Syncer

from .conftest import BUTTER, CAN, CUMIN, CUP, EGGS, FLOUR, RECIPE, SALT, TBSP, TOMATOES
from .test_phase3 import stocked  # noqa: F401  (fixture)


@pytest.fixture
def mealie(fake):
    return MealieClient("http://mealie", "service", transport=httpx.MockTransport(fake.handler))


@pytest.fixture
def syncer(stock, mealie):
    s = Syncer(stock, mealie)
    s.run_once()  # first look: whatever is on the lists now stays
    return s


def ref(qty, scale=1.0, recipe_id=RECIPE["id"]):
    return {"id": str(uuid.uuid4()), "recipeId": recipe_id, "recipeQuantity": qty, "recipeScale": scale}


def from_recipe(food, qty, unit=None, scale=1.0, extra=0.0):
    """An item the way Mealie's "Add to shopping list" on a recipe makes it."""
    return {"id": str(uuid.uuid4()), "shoppingListId": "L1", "checked": False, "quantity": qty * scale + extra,
            "unit": unit, "unitId": (unit or {}).get("id"), "food": food, "foodId": food["id"], "note": "",
            "display": f"{qty} {food['name']}", "recipeReferences": [ref(qty, scale)]}


def by_food(fake):
    return {i["food"]["name"]: i for i in fake.items}


def add_recipe(fake, scale=1.0):
    fake.items += [
        from_recipe(FLOUR, 3, CUP, scale),
        from_recipe(EGGS, 2, None, scale),
        from_recipe(BUTTER, 4, TBSP, scale),
        from_recipe(SALT, 1, None, scale),
        from_recipe(CUMIN, 1, None, scale),
        from_recipe(TOMATOES, 1, CAN, scale),
    ]


def test_trims_what_you_have(stocked, fake, syncer):
    add_recipe(fake)
    result = syncer.run_once()
    items = by_food(fake)
    # Enough flour, eggs and cumin; salt is a staple: all off the list.
    assert set(items) == {"Butter", "Tomatoes"}
    # 20 g of butter against 4 tbsp (~57 g): cut to the ~2.6 tbsp short, rounded up.
    assert items["Butter"]["quantity"] == 3
    assert items["Butter"]["recipeReferences"][0]["recipeQuantity"] == 3
    # A can of tomatoes can't be compared with grams: left as Mealie added it.
    assert items["Tomatoes"]["quantity"] == 1
    assert "Flour" in result["trimmed"] and "Butter" in result["trimmed"]
    assert stocked.activity()[0]["kind"] == "trimmed"


def test_each_amount_only_once(stocked, fake, syncer):
    add_recipe(fake)
    syncer.run_once()
    # Someone puts the butter back up to 4 by hand: Mise leaves it.
    by_food(fake)["Butter"]["quantity"] = 4
    assert syncer.run_once()["trimmed"] is None
    assert by_food(fake)["Butter"]["quantity"] == 4


def test_recipe_added_again_is_trimmed_again(stocked, fake, syncer):
    fake.items.append(from_recipe(BUTTER, 4, TBSP))
    syncer.run_once()
    butter = by_food(fake)["Butter"]
    assert butter["quantity"] == 3
    # Mealie merges a second add into the same reference.
    butter["recipeReferences"][0]["recipeQuantity"] += 4
    butter["quantity"] += 4
    syncer.run_once()
    assert by_food(fake)["Butter"]["quantity"] == 6


def test_keeps_the_rest_of_a_merged_item(stocked, fake, syncer):
    # Two eggs from this recipe, merged into an item that already had 6 on it.
    fake.items.append(from_recipe(EGGS, 2, extra=6))
    syncer.run_once()
    eggs = by_food(fake)["Egg"]
    assert eggs["quantity"] == 6 and eggs["recipeReferences"] == []


def test_scaled_recipe(stocked, fake, syncer):
    # Tripled: 9 c of flour is more than the 2 lb bag (~7.6 c) on hand.
    fake.items.append(from_recipe(FLOUR, 3, CUP, scale=3))
    syncer.run_once()
    flour = by_food(fake)["Flour"]
    assert 1 <= flour["quantity"] < 9
    r = flour["recipeReferences"][0]
    assert r["recipeQuantity"] * r["recipeScale"] == flour["quantity"]


def test_whats_already_on_the_lists_stays(stocked, fake, stock, mealie):
    add_recipe(fake)
    s = Syncer(stock, mealie)
    assert s.run_once()["trimmed"] is None
    assert len(fake.items) == 6


def test_checked_and_loose_items_untouched(stocked, fake, syncer):
    done = from_recipe(EGGS, 2)
    done["checked"] = True
    loose = {"id": str(uuid.uuid4()), "checked": False, "quantity": 1, "food": None, "note": "candles",
             "recipeReferences": [ref(1)]}
    fake.items += [done, loose]
    syncer.run_once()
    assert done in fake.items and loose in fake.items


def test_can_be_turned_off(stocked, fake, stock, mealie):
    s = Syncer(stock, mealie, trim_lists=False)
    s.run_once()
    add_recipe(fake)
    assert s.run_once()["trimmed"] is None
    assert len(fake.items) == 6


def test_mise_shortfall_is_not_trimmed(stocked, fake, stock, mealie):
    """Mise's own shortfall ("1 egg" for a recipe wanting 2) must stay, though 1 egg is in stock."""
    stock.use(EGGS["id"], 11, "Ryan")  # 1 egg left; the recipe wants 2
    app = create_app(Settings(mealie_url="http://mealie", mealie_token="service", db_path=":memory:"),
                     stock.db, mealie, start_sync=False)
    watcher = Syncer(stock, mealie)
    watcher.run_once()
    c = TestClient(app)
    c.headers["Authorization"] = "Bearer tok-sam"  # anyone in the household
    r = c.post(f"/api/recipes/{RECIPE['slug']}/shortfall", json={})
    assert r.status_code == 200, r.text
    eggs = [i for i in fake.items if i["foodId"] == EGGS["id"]]
    assert eggs and eggs[0]["quantity"] == 1
    watcher.run_once()
    assert eggs[0] in fake.items
