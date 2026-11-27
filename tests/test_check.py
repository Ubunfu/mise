import pytest

from mise.check import check_recipe, shortfall_items
from mise.stock import FoodSettings

from .conftest import BUTTER, CAN, CUMIN, EGGS, FLOUR, RECIPE, SALT, TOMATOES, food, ing


def by_name(check):
    return {line.food_name: line for line in check.lines}


@pytest.fixture
def stocked(stock):
    stock.save_settings(FoodSettings(FLOUR["id"], "Flour", "quantity", "g", package_amount=907.18,
                                     package_label="2 lb bag"), "Ryan")
    stock.add(FLOUR["id"], 288, "Ryan")  # 2.4 cups at 120 g/cup
    stock.save_settings(FoodSettings(EGGS["id"], "Egg", "quantity", "piece"), "Ryan")
    stock.add(EGGS["id"], 6, "Ryan")
    stock.save_settings(FoodSettings(SALT["id"], "Salt", "staple"), "Ryan")
    stock.save_settings(FoodSettings(BUTTER["id"], "Butter", "quantity", "g"), "Ryan")
    stock.save_settings(FoodSettings(TOMATOES["id"], "Tomatoes", "quantity", "g"), "Ryan")
    stock.add(TOMATOES["id"], 800, "Ryan")
    return stock


def test_check(stocked):
    c = check_recipe(RECIPE, stocked, household_slug="home")
    lines = by_name(c)
    flour = lines["Flour"]
    assert flour.status == "short"
    assert flour.have_text == "2.4 c" and flour.need_text == "3 c" and flour.short_text == "0.6 c"
    # Butter listed twice: needs are summed.
    assert lines["Butter"].status == "missing"
    assert lines["Butter"].need_text == "4 tbsp"
    assert lines["Egg"].status == "enough"
    assert lines["Salt"].status == "staple"
    # "1 can" doesn't convert without a per-food override.
    assert lines["Tomatoes"].status == "cant_check"
    assert "usual package size" in lines["Tomatoes"].reason
    # Unknown to Mise: falls back to Mealie's on-hand flag.
    assert lines["Cumin"].status == "enough" and lines["Cumin"].source == "mealie"
    assert lines["a pinch of love"].status == "cant_check"
    assert not c.ready


def test_scaling(stocked):
    c = check_recipe(RECIPE, stocked, servings=2, household_slug="home")
    assert c.scale == 0.5
    assert by_name(c)["Flour"].status == "enough"


def test_shortfall_items(stocked):
    c = check_recipe(RECIPE, stocked, household_slug="home")
    items = {i["foodId"]: i for i in shortfall_items(c, stocked, "list-1")}
    assert set(items) == {FLOUR["id"], BUTTER["id"]}
    # 0.6 c of flour becomes one 2 lb bag.
    assert items[FLOUR["id"]]["quantity"] == 1 and items[FLOUR["id"]]["note"] == "2 lb bag"
    # Butter has no package size, so the short amount goes in the recipe's unit.
    assert items[BUTTER["id"]]["quantity"] == 4 and items[BUTTER["id"]]["unitId"]
    assert all(i["shoppingListId"] == "list-1" for i in items.values())


def test_presence_missing_goes_on_list(stock):
    c = check_recipe(RECIPE, stock, household_slug="home")
    names = {line.food_name for line in c.lines if line.status == "missing"}
    assert "Cumin" not in names
    assert {"Flour", "Butter", "Egg", "Salt", "Tomatoes"} <= names


def test_can_of_a_food_counted_in_pieces(stock):
    # Biscuits counted in pieces, one piece being one 462 g can: "1 can" is one piece.
    biscuit = food("Biscuit")
    stock.save_settings(FoodSettings(biscuit["id"], "Biscuit", "quantity", "piece", grams_per_piece=462), "Ryan")
    stock.add(biscuit["id"], 1, "Ryan")
    recipe = {**RECIPE, "recipeIngredient": [ing(2, CAN, biscuit)]}
    line = by_name(check_recipe(recipe, stock))["Biscuit"]
    assert line.status == "short"
    assert line.need_text == "2 can" and line.have_text == "1 can" and line.short_text == "1 can"


def test_can_uses_the_usual_package_size(stocked):
    # Tomatoes stored in grams: once the usual package (a 400 g can) is set, "1 can" checks.
    stocked.save_settings(FoodSettings(TOMATOES["id"], "Tomatoes", "quantity", "g", package_amount=400), "Ryan")
    line = by_name(check_recipe(RECIPE, stocked, household_slug="home"))["Tomatoes"]
    assert line.status == "enough"
    assert line.need_base == 400 and line.have_text == "2 can"
