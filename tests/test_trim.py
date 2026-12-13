"""Recipes added to a list from Mealie get trimmed to what you're short."""

import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from mise.app import create_app
from mise.config import Settings
from mise.mealie import MealieClient
from mise.stock import FoodSettings
from mise.sync import Syncer

from mise import trim

from .conftest import BUTTER, CAN, CUMIN, CUP, EGGS, FLOUR, RECIPE, SALT, TBSP, TOMATOES, food, pkg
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


# ---- one food on several items --------------------------------------------------

def sugar(stock, cups_on_hand):
    s = food("Sugar")
    stock.save_settings(FoodSettings(s["id"], "Sugar", "quantity", "ml"), "Ryan")
    if cups_on_hand:
        stock.add(s["id"], cups_on_hand * 236.588, "Ryan")
    return s


def sugars(fake):
    return [i for i in fake.items if i["food"]["name"] == "Sugar"]


def test_same_food_in_two_units_is_checked_together(stocked, stock, fake, syncer):
    s = sugar(stock, 1)
    # 1 cup for the cake and 2 tbsp for the topping: each fits in 1 cup, together they don't.
    fake.items += [from_recipe(s, 1, CUP), from_recipe(s, 2, TBSP)]
    result = syncer.run_once()
    left = sugars(fake)
    assert len(left) == 1
    assert left[0]["unit"] == CUP
    assert left[0]["quantity"] == 0.25  # 2 tbsp = 1/8 cup, rounded up the way you'd write it
    r = left[0]["recipeReferences"][0]
    assert r["recipeQuantity"] * r["recipeScale"] == 0.25
    assert "Combined" in result["trimmed"] and "Sugar" in result["trimmed"]


def test_same_food_in_two_units_all_covered(stocked, stock, fake, syncer):
    s = sugar(stock, 2)
    fake.items += [from_recipe(s, 1, CUP), from_recipe(s, 2, TBSP)]
    syncer.run_once()
    assert sugars(fake) == []


def test_same_food_none_on_hand_becomes_one_item(stocked, stock, fake, syncer):
    s = sugar(stock, 0)
    fake.items += [from_recipe(s, 1, CUP), from_recipe(s, 4, TBSP)]
    syncer.run_once()
    left = sugars(fake)
    assert len(left) == 1 and left[0]["quantity"] == 1.5 and left[0]["unit"] == CUP


def test_same_food_with_an_unconvertible_part_is_left_alone(stocked, stock, fake, syncer):
    s = sugar(stock, 1)
    fake.items += [from_recipe(s, 1, CUP), from_recipe(s, 1, CAN)]
    syncer.run_once()
    left = sugars(fake)
    assert len(left) == 2 and {i["quantity"] for i in left} == {1}
    # And it stays left alone on the next pass.
    assert syncer.run_once()["trimmed"] is None


# ---- flagging units that don't convert ----------------------------------------------


def test_unconvertible_unit_is_flagged_loudly(stocked, stock, fake, syncer):
    s = sugar(stock, 1)
    can = from_recipe(s, 1, CAN)
    can["note"] = "the big one"
    fake.items.append(can)
    syncer.run_once()
    item = sugars(fake)[0]
    assert item["quantity"] == 1
    assert item["note"].startswith("⚠ Mise can't convert can for Sugar") and item["note"].endswith("· the big one")
    problems = trim.unit_problems(stock)
    assert [(p["food_name"], p["units"], p["items"]) for p in problems] == [("Sugar", ["can"], 1)]
    ev = stock.activity(limit=5)
    flagged = [e for e in ev if e["kind"] == "unit_problem"]
    assert len(flagged) == 1 and "Sugar" in flagged[0]["summary"] and "can" in flagged[0]["summary"]
    # Said once, not on every pass.
    syncer.run_once()
    assert sum(e["kind"] == "unit_problem" for e in stock.activity(limit=20)) == 1


def test_fixing_the_units_clears_the_flag_and_trims(stocked, stock, fake, syncer):
    s = sugar(stock, 1)
    fake.items.append(from_recipe(s, 1, CAN))
    syncer.run_once()
    assert trim.unit_problems(stock)
    # Ryan adds "1 can = 2 cups" to sugar's units: 2 cups needed, 1 on hand.
    stock.save_settings(FoodSettings(s["id"], "Sugar", "quantity", "ml", units=[pkg("can", 2, "cup")]), "Ryan")
    syncer.run_once()
    item = sugars(fake)[0]
    assert item["note"] == ""
    assert item["quantity"] == 0.5  # 1 cup short of a 2-cup can
    assert trim.unit_problems(stock) == []


def test_group_with_one_bad_unit_warns_only_that_item(stocked, stock, fake, syncer):
    s = sugar(stock, 1)
    fake.items += [from_recipe(s, 1, CUP), from_recipe(s, 1, CAN)]
    syncer.run_once()
    by_unit = {i["unit"]["name"]: i for i in sugars(fake)}
    assert by_unit["cup"]["note"] == "" and by_unit["can"]["note"].startswith("⚠")
    assert trim.unit_problems(stock)[0]["items"] == 2
    stock.save_settings(FoodSettings(s["id"], "Sugar", "quantity", "ml", units=[pkg("can", 2, "cup")]), "Ryan")
    syncer.run_once()
    # 1 cup + 2 cups against 1 cup on hand: one item, 2 cups short.
    left = sugars(fake)
    assert len(left) == 1 and left[0]["unit"] == CUP and left[0]["quantity"] == 2 and left[0]["note"] == ""


def test_flag_goes_when_the_item_does(stocked, stock, fake, syncer):
    s = sugar(stock, 1)
    fake.items.append(from_recipe(s, 1, CAN))
    syncer.run_once()
    fake.items.clear()
    syncer.run_once()
    assert trim.unit_problems(stock) == []


def test_same_food_keeps_what_was_there_before(stocked, stock, fake, syncer):
    s = sugar(stock, 1)
    tbsp = from_recipe(s, 2, TBSP, extra=3)  # 3 tbsp already on the list by hand
    fake.items += [from_recipe(s, 1, CUP), tbsp]
    syncer.run_once()
    left = {i["unit"]["name"]: i for i in sugars(fake)}
    assert left["tablespoon"]["quantity"] == 3 and left["tablespoon"]["recipeReferences"] == []
    assert left["cup"]["quantity"] == 0.25
