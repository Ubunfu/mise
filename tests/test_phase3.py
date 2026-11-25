"""I Made This deductions and the put-away tray."""

import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from mise import putaway
from mise.app import create_app
from mise.config import Settings
from mise.mealie import MealieClient
from mise.stock import FoodSettings
from mise.sync import Syncer

from .conftest import BUTTER, CUMIN, EGGS, FLOUR, RECIPE, SALT, TBSP

LB = {"id": str(uuid.uuid4()), "name": "pound", "abbreviation": "lb"}


def now(offset_min=0):
    return (datetime.now(timezone.utc) + timedelta(minutes=offset_min)).isoformat()


@pytest.fixture
def mealie(fake):
    return MealieClient("http://mealie", "service", transport=httpx.MockTransport(fake.handler))


@pytest.fixture
def syncer(stock, mealie):
    s = Syncer(stock, mealie)
    s.run_once()  # first pass sets the "watching since" marks
    return s


@pytest.fixture
def stocked(stock):
    stock.save_settings(FoodSettings(FLOUR["id"], "Flour", "quantity", "g", package_amount=907.18,
                                     package_label="2 lb bag"), "Ryan")
    stock.add(FLOUR["id"], 907.18, "Ryan")
    stock.save_settings(FoodSettings(EGGS["id"], "Egg", "quantity", "piece"), "Ryan")
    stock.add(EGGS["id"], 12, "Ryan")
    stock.save_settings(FoodSettings(BUTTER["id"], "Butter", "quantity", "g"), "Ryan")
    stock.add(BUTTER["id"], 20, "Ryan")  # less than the 4 tbsp (~57 g) the recipe wants
    stock.save_settings(FoodSettings(SALT["id"], "Salt", "staple"), "Ryan")
    stock.add(CUMIN["id"], None, "Ryan", food_name="Cumin")
    return stock


def made(fake, user="u1", created=None, household="hh-1"):
    ev = {"id": str(uuid.uuid4()), "recipeId": RECIPE["id"], "userId": user, "eventType": "comment",
          "subject": "Ryan made this", "createdAt": created or now(), "householdId": household}
    fake.timeline.append(ev)
    return ev


def qty(stock, food):
    return stock.food_stock(food["id"]).quantity


# ---- I Made This ---------------------------------------------------------------

def test_i_made_this_deducts_once(stocked, fake, syncer, db):
    db.conn.execute("INSERT INTO person (id, name) VALUES ('u1', 'Ryan')")
    made(fake)
    result = syncer.run_once()
    assert len(result["cooked"]) == 1
    assert "Cooked Test bread" in result["cooked"][0]
    assert qty(stocked, FLOUR) == pytest.approx(907.18 - 360)  # 3 cups at 120 g
    assert qty(stocked, EGGS) == 10
    assert qty(stocked, BUTTER) == 0  # took what was there
    assert stocked.food_stock(CUMIN["id"]).have  # have/don't foods aren't used up
    assert stocked.activity()[0]["user"] == "Ryan"
    # A second pass doesn't deduct again.
    assert syncer.run_once()["cooked"] == []
    assert qty(stocked, EGGS) == 10


def test_undo_cooking_restores_everything(stocked, fake, syncer):
    made(fake)
    syncer.run_once()
    ev = stocked.activity()[0]
    stocked.undo(ev["id"], "Sam")
    assert qty(stocked, FLOUR) == pytest.approx(907.18)
    assert qty(stocked, EGGS) == 12
    assert qty(stocked, BUTTER) == 20


def test_history_before_mise_is_ignored(stocked, fake, stock, mealie):
    made(fake, created=now(-60 * 24))
    s = Syncer(stock, mealie)
    s.run_once()  # first run
    made(fake, created=now(-30))  # before Mise started watching
    assert s.run_once()["cooked"] == []
    assert qty(stocked, EGGS) == 12


def test_other_household_ignored(stocked, fake, syncer):
    made(fake, household="someone-else")
    assert syncer.run_once()["cooked"] == []


def test_unknown_cook_name(stocked, fake, syncer):
    made(fake, user="never-signed-in")
    syncer.run_once()
    assert stocked.activity()[0]["user"] == "Someone in Mealie"


# ---- put-away ------------------------------------------------------------------

def item(food, qty=1, unit=None, checked=True, note=""):
    return {"id": str(uuid.uuid4()), "shoppingListId": "L1", "checked": checked, "quantity": qty,
            "unit": unit, "food": food, "foodId": food["id"] if food else None, "note": note,
            "display": f"{qty} {food['name'] if food else note}"}


def test_existing_checked_items_not_imported(stocked, fake, stock, mealie):
    fake.items = [item(FLOUR)]
    s = Syncer(stock, mealie)
    s.run_once()
    assert putaway.pending(stock) == []


def test_check_off_fills_tray_and_confirm_adds(stocked, fake, syncer):
    flour = item(FLOUR, 1)  # one package, like a shortfall Mise added
    eggs = item(EGGS, 12)
    cumin = item(CUMIN)
    salt = item(SALT)
    loose = item(None, note="birthday candles")
    unchecked = item(BUTTER, checked=False)
    fake.items = [flour, eggs, cumin, salt, loose, unchecked]
    assert syncer.run_once()["new_put_away"] == 3
    tray = {p["food_name"]: p for p in putaway.pending(stocked)}
    assert set(tray) == {"Flour", "Egg", "Cumin"}
    assert tray["Flour"]["suggested_text"] == "2 lb bag"
    assert tray["Egg"]["suggested_amount"] == 12

    before = qty(stocked, FLOUR)
    ev = putaway.apply(stocked, "Sam", [
        {"item_id": flour["id"], "amount_text": "5 lb"},
        {"item_id": eggs["id"]},
        {"item_id": cumin["id"], "skip": True},
    ])
    assert qty(stocked, FLOUR) == pytest.approx(before + 5 * 453.592)
    assert qty(stocked, EGGS) == 24
    assert putaway.pending(stocked) == []
    # One Undo reverses the whole put-away.
    stocked.undo(ev["id"], "Sam")
    assert qty(stocked, EGGS) == 12


def test_unchecking_removes_from_tray(stocked, fake, syncer):
    eggs = item(EGGS, 6)
    fake.items = [eggs]
    syncer.run_once()
    eggs["checked"] = False
    syncer.run_once()
    assert putaway.pending(stocked) == []


def test_deleted_after_check_stays_in_tray(stocked, fake, syncer):
    fake.items = [item(EGGS, 6)]
    syncer.run_once()
    fake.items = []  # "delete checked items" in Mealie
    syncer.run_once()
    assert len(putaway.pending(stocked)) == 1


def test_unit_conversion_suggestion(stocked, fake, syncer):
    fake.items = [item(BUTTER, 2, TBSP)]
    syncer.run_once()
    (p,) = putaway.pending(stocked)
    assert p["suggested_text"] == "2 tbsp"
    assert p["suggested_amount"] == pytest.approx(2 * 14.7868 * 227 / 236.588, rel=1e-3)


def test_auto_apply_after_a_day(stocked, fake, syncer, db):
    fake.items = [item(EGGS, 6), item(CUMIN)]
    syncer.run_once()
    db.conn.execute("UPDATE put_away SET seen_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-25 hours')")
    result = syncer.run_once()
    assert "automatically" in result["auto_put_away"]
    assert qty(stocked, EGGS) == 18
    assert putaway.pending(stocked) == []


def test_no_default_waits_for_a_person(stocked, fake, syncer, db):
    stocked.save_settings(FoodSettings(BUTTER["id"], "Butter", "quantity", "g"), "Ryan")
    fake.items = [item(BUTTER, 1)]  # no unit, no package size
    syncer.run_once()
    db.conn.execute("UPDATE put_away SET seen_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now', '-25 hours')")
    syncer.run_once()
    (p,) = putaway.pending(stocked)
    assert p["needs_amount"]


# ---- API -----------------------------------------------------------------------

@pytest.fixture
def api(db, fake, mealie):
    app = create_app(Settings(db_path=":memory:", mealie_token="service"), db, mealie, start_sync=False)
    c = TestClient(app)
    c.headers["Authorization"] = "Bearer tok-ryan"
    return c


def test_api_flow(api, fake, db, stocked):
    api.get("/api/me")  # signing in records Ryan's name
    api.post("/api/sync")  # first pass
    made(fake, user="u1")
    eggs = item(EGGS, 6)
    fake.items = [eggs]
    r = api.post("/api/sync")
    assert r.status_code == 200, r.text
    cooked = api.get("/api/cooked/recent").json()["cooked"]
    assert cooked[0]["recipe_name"] == "Test bread" and cooked[0]["user"] == "Ryan"

    tray = api.get("/api/put-away").json()["items"]
    assert [t["item_id"] for t in tray] == [eggs["id"]]
    r = api.post("/api/put-away", json={"items": [{"item_id": eggs["id"], "amount_text": "10"}]})
    assert r.status_code == 200, r.text
    assert r.json()["items"] == []

    # Undoing the cooking drops it from the banner.
    api.post(f"/api/activity/{cooked[0]['event_id']}/undo")
    assert api.get("/api/cooked/recent").json()["cooked"] == []


def test_manual_cooked(api, stocked):
    r = api.post(f"/api/recipes/{RECIPE['slug']}/cooked", json={"servings": 2})
    assert r.status_code == 200, r.text
    assert qty(stocked, EGGS) == 11


def test_hook_needs_no_auth(api):
    assert api.post("/api/hooks/mealie", json={"anything": 1}, headers={"Authorization": ""}).status_code == 200
