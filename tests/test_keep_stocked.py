"""Foods wanted only when a recipe needs them: out of Low / Out and Home Assistant, still short on recipes."""

from mise.check import check_recipe, shortfall_items
from mise.db import Database
from mise.stock import FoodSettings, StockService

from .conftest import BUTTER, CUMIN, FLOUR, RECIPE, TOMATOES
from .test_homeassistant import bridge, pantry  # noqa: F401  (fixtures)


def test_new_and_existing_foods_are_kept_stocked(client, stock):
    client.post(f"/api/foods/{CUMIN['id']}/add", json={})
    s = client.get(f"/api/foods/{CUMIN['id']}").json()["settings"]
    assert s["keep_stocked"] is True
    assert stock.settings(BUTTER["id"], "Butter").keep_stocked  # no record yet


def test_migration_keeps_old_foods_stocked(tmp_path):
    import sqlite3

    from mise.db import MIGRATIONS

    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    for i, sql in enumerate(MIGRATIONS[:-1], start=1):
        conn.executescript("BEGIN;" + sql + f"PRAGMA user_version = {i}; COMMIT;")
    conn.execute("INSERT INTO food_settings (food_id, food_name) VALUES ('f1', 'Saffron')")
    conn.commit()
    conn.close()
    assert StockService(Database(path)).settings("f1").keep_stocked is True


def test_only_when_needed_leaves_low_out(client):
    client.put(f"/api/foods/{TOMATOES['id']}/settings", json={"tracking": "presence"})
    client.put(f"/api/foods/{FLOUR['id']}/settings", json={"tracking": "quantity", "count_unit": "cup", "min_text": "2"})
    client.post(f"/api/foods/{FLOUR['id']}/add", json={"amount_text": "1"})
    r = client.put(f"/api/foods/{TOMATOES['id']}/keep-stocked", json={"keep_stocked": False})
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["keep_stocked"] is False
    client.put(f"/api/foods/{FLOUR['id']}/keep-stocked", json={"keep_stocked": False})
    foods = {f["food_name"]: f for f in client.get("/api/pantry").json()["foods"]}
    # Still out and low (the pantry shows it quietly), but flagged so Low / Out skips it.
    assert foods["Tomatoes"]["status"] == "out" and foods["Tomatoes"]["keep_stocked"] is False
    assert foods["Flour"]["status"] == "low" and foods["Flour"]["keep_stocked"] is False


def test_saving_settings_keeps_the_choice(client):
    client.put(f"/api/foods/{FLOUR['id']}/keep-stocked", json={"keep_stocked": False})
    client.put(f"/api/foods/{FLOUR['id']}/settings", json={"tracking": "quantity", "count_unit": "cup"})
    assert client.get(f"/api/foods/{FLOUR['id']}").json()["settings"]["keep_stocked"] is False
    client.put(f"/api/foods/{FLOUR['id']}/settings",
               json={"tracking": "quantity", "count_unit": "cup", "keep_stocked": True})
    assert client.get(f"/api/foods/{FLOUR['id']}").json()["settings"]["keep_stocked"] is True


def test_keep_stocked_touches_nothing_else(stock):
    stock.save_settings(FoodSettings(FLOUR["id"], "Flour", "quantity", "g", min_amount=500), "Ryan")
    stock.add(FLOUR["id"], 300, "Ryan")
    stock.set_keep_stocked(FLOUR["id"], "Flour", False, "Ryan")
    s = stock.settings(FLOUR["id"], "Flour")
    assert not s.keep_stocked and s.tracking == "quantity" and s.min_amount == 500
    assert stock.food_stock(FLOUR["id"], "Flour").quantity == 300
    assert stock.activity(limit=1)[0]["summary"] == "Flour: only when a recipe needs it"


def test_recipes_still_show_it_short(stock):
    stock.save_settings(FoodSettings(FLOUR["id"], "Flour", "quantity", "g"), "Ryan")
    stock.add(FLOUR["id"], 120, "Ryan")
    stock.set_keep_stocked(FLOUR["id"], "Flour", False, "Ryan")
    c = check_recipe(RECIPE, stock, household_slug="home")
    flour = next(line for line in c.lines if line.food_name == "Flour")
    assert flour.status == "short"
    assert any(i["foodId"] == FLOUR["id"] for i in shortfall_items(c, stock, "L"))


def test_home_assistant_skips_it(bridge, pantry):  # noqa: F811
    bridge._dirty.clear()
    pantry.set_keep_stocked(CUMIN["id"], "Cumin", False, "Ryan")
    assert bridge._dirty.is_set()  # the change wakes the bridge
    bridge.publish_all()
    s = bridge.client.last("mise/state")["low_or_out"]
    assert s["attributes"]["names"] == ["Flour"] and s["count"] == 1
