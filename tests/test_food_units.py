"""Per-food units: bought by the box, counted in sticks, cooked with in cups and tablespoons."""

import sqlite3
import uuid

import pytest

from mise import barcodes, putaway
from mise.check import check_recipe, shortfall_items
from mise.cooking import deduct_recipe
from mise.db import MIGRATIONS, Database
from mise.stock import FoodSettings, StockError, StockService
from mise.units import FoodUnit, amount_in_base, pluralize, unit_phrase

from .conftest import BUTTER, CUP, EGGS, FLOUR, RECIPE, TBSP, food, ing

STICK = {"id": str(uuid.uuid4()), "name": "stick", "pluralName": "sticks"}


def butter(stock, **kw):
    """Butter the way Ryan described it: 1 lb boxes of 4 sticks, each stick ½ cup."""
    units = [FoodUnit("box", 4, "stick", buy=True, default_buy=True), FoodUnit("stick", 0.5, "cup", recipe=True)]
    return stock.save_settings(
        FoodSettings(BUTTER["id"], "Butter", "quantity", units=units, count_unit="stick", **kw), "Ryan"
    )


def sticks(stock):
    s = stock.settings(BUTTER["id"])
    return stock.food_stock(BUTTER["id"]).quantity / s.conversions.count_value


def test_chain_box_stick_cup_tbsp(stock):
    s = butter(stock)
    conv = s.conversions
    assert s.base_unit == "ml"  # a stick is half a cup, so butter is kept by volume underneath
    assert amount_in_base("1 box", conv) / conv.count_value == pytest.approx(4)
    assert amount_in_base("8 tbsp", conv) / conv.count_value == pytest.approx(1, rel=1e-4)
    assert amount_in_base("1 cup", conv) / conv.count_value == pytest.approx(2)
    # A bare number is in what it's counted in.
    assert amount_in_base("3", conv) / conv.count_value == pytest.approx(3)
    # Grams come from the built-in density, for barcodes: 454 g is a box.
    assert amount_in_base("454 g", conv) / conv.count_value == pytest.approx(4, rel=0.01)


def test_stock_shows_in_count_unit(stock):
    butter(stock)
    ev = stock.add(BUTTER["id"], stock.amount_from_text(BUTTER["id"], "Butter", "2 boxes"), "Ryan")
    assert ev["summary"] == "Added 8 sticks Butter"
    stock.use(BUTTER["id"], stock.amount_from_text(BUTTER["id"], "Butter", "1 1/2 sticks"), "Ryan")
    fs = stock.food_stock(BUTTER["id"])
    assert fs.display == "6.5 sticks"
    assert fs.stepper and fs.count_unit == "stick"


def test_recipe_in_tablespoons_deducts_sticks(stock):
    butter(stock)
    stock.add(BUTTER["id"], stock.amount_from_text(BUTTER["id"], "Butter", "1 box"), "Ryan")
    recipe = {**RECIPE, "recipeIngredient": [ing(4, TBSP, BUTTER), ing(1, STICK, BUTTER)]}
    line = check_recipe(recipe, stock).lines[0]
    assert line.status == "enough"
    deduct_recipe(stock, recipe, "Ryan")
    assert sticks(stock) == pytest.approx(2.5)


def test_shortfall_is_whole_default_buy_units(stock):
    butter(stock)
    stock.add(BUTTER["id"], stock.amount_from_text(BUTTER["id"], "Butter", "1 stick"), "Ryan")
    recipe = {**RECIPE, "recipeIngredient": [ing(3, CUP, BUTTER)]}  # 6 sticks, have 1
    items = shortfall_items(check_recipe(recipe, stock), stock, "L1")
    assert items[0]["quantity"] == 2 and items[0]["note"] == "box"


def test_put_away_reads_the_buy_unit_from_the_note(stock):
    butter(stock)
    item = {"id": "i1", "quantity": 2, "unit": None, "note": "box", "food": {"id": BUTTER["id"], "name": "Butter"}}
    status, amount, text = putaway.suggest(item, stock)
    assert text == "2 boxes"
    assert amount / stock.settings(BUTTER["id"]).conversions.count_value == pytest.approx(8)
    # Typed corrections understand the food's own units too.
    putaway.record_checked(stock, item)
    putaway.apply(stock, "Sam", [{"item_id": "i1", "amount_text": "1 box"}])
    assert sticks(stock) == pytest.approx(4)


def test_starter_set_for_common_foods(stock):
    s = stock.settings(EGGS["id"], "Egg")  # not set up yet
    assert s.count_unit == "egg" and s.package_label == "dozen"
    s.tracking = "quantity"
    stock.save_settings(s, "Ryan")
    stock.add(EGGS["id"], stock.amount_from_text(EGGS["id"], "Egg", "1 dozen"), "Ryan")
    assert stock.food_stock(EGGS["id"]).display == "12 eggs"
    # A recipe's "2 eggs" with no unit takes two.
    line = check_recipe({**RECIPE, "recipeIngredient": [ing(2, None, EGGS)]}, stock).lines[0]
    assert line.status == "enough" and line.need_base == 2


def test_apply_starter_converts_existing_stock(stock):
    # Butter set up the old way, in grams, with a pound in stock.
    stock.save_settings(FoodSettings(BUTTER["id"], "Butter", "quantity", "g"), "Ryan")
    stock.add(BUTTER["id"], 454, "Ryan")
    s = stock.settings(BUTTER["id"])
    assert s.to_dict()["starter"]["summary"] == "bought by the box, counted in sticks"
    assert not s.to_dict()["uses_starter"]
    s = stock.apply_starter(BUTTER["id"], "Butter", "Ryan")
    assert s.count_unit == "stick" and s.base_unit == "ml" and s.to_dict()["uses_starter"]
    assert stock.food_stock(BUTTER["id"]).display == "4 sticks"


def test_changing_count_unit_keeps_stock(stock):
    butter(stock)
    stock.add(BUTTER["id"], stock.amount_from_text(BUTTER["id"], "Butter", "1 box"), "Ryan")
    s = stock.settings(BUTTER["id"])
    s.count_unit = "cup"
    stock.save_settings(s, "Ryan")
    assert stock.food_stock(BUTTER["id"]).display == "2 cups"


def test_units_must_lead_somewhere(stock):
    bad = [FoodUnit("crate", 6, "flagon")]
    with pytest.raises(StockError, match="crate"):
        stock.save_settings(FoodSettings(BUTTER["id"], "Butter", "quantity", "g", units=bad), "Ryan")
    with pytest.raises(StockError, match="two units"):
        stock.save_settings(
            FoodSettings(BUTTER["id"], "Butter", "quantity", "g",
                         units=[FoodUnit("box", 1, "lb"), FoodUnit("Box", 2, "lb")]), "Ryan")


def test_recipe_units_are_learned(stock):
    butter(stock)
    garlic = food("Garlic")
    stock.save_settings(FoodSettings(garlic["id"], "Garlic", "quantity", "g", grams_per_piece=None), "Ryan")
    clove = {"id": "c", "name": "clove"}
    recipe = {**RECIPE, "recipeIngredient": [ing(2, TBSP, BUTTER), ing(1, STICK, BUTTER), ing(3, clove, garlic)]}
    check_recipe(recipe, stock)
    check_recipe({**recipe, "id": "other"}, stock)
    units = {u["name"]: u for u in stock.recipe_units(BUTTER["id"])}
    assert units["tablespoon"]["recipes"] == 2 and units["tablespoon"]["relation"] == "1 stick = 8 tablespoons"
    assert units["stick"]["converts"]
    garlic_units = stock.recipe_units(garlic["id"], "Garlic")
    # Garlic counted in grams with no grams per clove: Mise says what it needs.
    assert garlic_units[0]["name"] == "clove" and garlic_units[0]["converts"]  # 5 g per clove built in


def test_barcode_matches_existing_buy_unit(stock):
    butter(stock)
    with stock.db.tx() as conn:
        conn.execute("INSERT INTO barcode (code, product_name) VALUES ('5000000000011', 'Butter 1 lb')")
    row = barcodes.remember(stock, "5000000000011", BUTTER["id"], "Butter", "454 g", "Ryan")
    assert row["unit_name"] == "box"
    barcodes.add_scanned(stock, "Ryan", "5000000000011", BUTTER["id"], "Butter", 2)
    assert sticks(stock) == pytest.approx(8)


def test_barcode_adds_a_new_buy_unit(stock):
    butter(stock)
    with stock.db.tx() as conn:
        conn.execute("INSERT INTO barcode (code, product_name) VALUES ('5000000000012', 'Butter 8 oz')")
    row = barcodes.remember(stock, "5000000000012", BUTTER["id"], "Butter", "2", "Ryan")  # "how many sticks?" → 2
    assert row["unit_name"] == "2-pack"
    s = stock.settings(BUTTER["id"])
    assert [u.name for u in s.units if u.buy] == ["box", "2-pack"] and s.package_label == "box"


def test_migration_moves_packages_and_overrides(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path, isolation_level=None)
    for i, sql in enumerate(MIGRATIONS[:3], start=1):
        conn.executescript("BEGIN;" + sql + f"PRAGMA user_version = {i}; COMMIT;")
    conn.executescript(f"""
        INSERT INTO food_settings (food_id, food_name, tracking, base_unit, package_amount, package_label)
            VALUES ('{FLOUR["id"]}', 'Flour', 'quantity', 'g', 907.18, '2 lb bag');
        INSERT INTO food_settings (food_id, food_name, tracking, base_unit, package_amount, package_label, unit_overrides)
            VALUES ('eggs', 'Egg', 'quantity', 'piece', 12, '12', '{{"carton": 12}}');
        INSERT INTO stock_item (food_id, quantity) VALUES ('{FLOUR["id"]}', 500);
        INSERT INTO barcode (code, food_id, package_text) VALUES ('9', '{FLOUR["id"]}', '');
    """)
    conn.close()

    stock = StockService(Database(path))
    flour = stock.settings(FLOUR["id"])
    assert flour.package_label == "2 lb bag" and flour.package_amount == pytest.approx(907.18)
    assert flour.count_unit is None and stock.food_stock(FLOUR["id"]).display == "500 g"  # nothing moved
    eggs = stock.settings("eggs")
    assert {u.name for u in eggs.units} == {"12-pack", "carton"} and eggs.package_label == "12-pack"
    assert barcodes.known(stock, "9")["unit_name"] == "2 lb bag"


def test_settings_api_round_trip(client):
    body = {
        "tracking": "quantity",
        "count_unit": "stick",
        "units": [
            {"name": "box", "amount": 4, "of": "stick", "buy": True, "default_buy": True},
            {"name": "stick", "amount": 0.5, "of": "cup", "recipe": True},
        ],
        "min_text": "2",
    }
    r = client.put(f"/api/foods/{BUTTER['id']}/settings", json=body)
    assert r.status_code == 200, r.text
    s = r.json()["settings"]
    assert s["count_label"] == "sticks" and s["min_text"] == "2 sticks"
    assert {u["name"]: u["relation"] for u in s["units"]} == {"box": "1 box = 4 sticks", "stick": None}
    r = client.post(f"/api/foods/{BUTTER['id']}/add", json={"amount_text": "1 box"})
    assert r.json()["stock"]["display"] == "4 sticks"
    data = client.get(f"/api/foods/{BUTTER['id']}").json()
    assert "cup" in data["unit_choices"]


def test_starter_api(client):
    client.put(f"/api/foods/{FLOUR['id']}/settings", json={"tracking": "quantity", "base_unit": "g"})
    r = client.post(f"/api/foods/{FLOUR['id']}/starter")
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["count_unit"] == "cup" and r.json()["settings"]["package_label"] == "5 lb bag"


def test_words():
    assert pluralize("box") == "boxes" and pluralize("loaf") == "loaves" and pluralize("potato") == "potatoes"
    assert pluralize("half gallon") == "half gallons" and pluralize("head of lettuce") == "heads of lettuce"
    assert unit_phrase(2, "5 lb bag") == "2 × 5 lb bag" and unit_phrase(1, "stick") == "1 stick"
    assert unit_phrase(2.5, "stick") == "2.5 sticks"


def test_home_assistant_low_list_uses_the_count_unit(stock):
    from mise.homeassistant import HomeAssistantBridge

    butter(stock)
    s = stock.settings(BUTTER["id"], "Butter")
    s.min_amount = stock.amount_from_text(BUTTER["id"], "Butter", "6 sticks")
    stock.save_settings(s, "Ryan")
    stock.add(BUTTER["id"], stock.amount_from_text(BUTTER["id"], "Butter", "1 box"), "Ryan")
    ha = HomeAssistantBridge(stock, host="mqtt", client=object(), food_names=lambda: {BUTTER["id"]: "Butter"})
    item = ha.snapshot()["low_or_out"]["attributes"]["items"][0]
    assert item["have"] == "4 sticks" and item["low_below"] == "6 sticks"
