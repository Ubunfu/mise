"""Managing Mealie's shopping lists from the List tab."""

import pytest

from mise.listedit import splits, suggest
from mise.units import FoodUnit

from .conftest import BUTTER, EGGS, FLOUR, TOMATOES, pkg

POUND = {"id": "u-lb", "name": "pound", "pluralName": "pounds", "abbreviation": "lb"}
CAN_U = {"id": "u-can", "name": "can", "pluralName": "cans", "abbreviation": ""}
FLOZ = {"id": "u-floz", "name": "fluid ounce", "abbreviation": "fl oz"}
UNITS = [POUND, CAN_U, FLOZ]


@pytest.fixture
def lid(fake):
    fake.units = UNITS
    return fake.lists[0]["id"]


def item(iid, lid, f=None, qty=1, unit=None, note="", checked=False, **kw):
    return {"id": iid, "shoppingListId": lid, "checked": checked, "food": f, "foodId": f and f["id"], "quantity": qty,
            "unit": unit, "note": note, "display": f"{qty} {f['name'] if f else note}", **kw}


def add(client, lid, text, **kw):
    r = client.post(f"/api/shopping-lists/{lid}/items", json={"text": text, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def edit(client, iid, ok=200, **body):
    r = client.put(f"/api/shopping-items/{iid}", json=body)
    assert r.status_code == ok, r.text
    return r.json()


def boxes(client):
    r = client.put(f"/api/foods/{BUTTER['id']}/settings", json={
        "tracking": "quantity", "count_unit": "stick", "units": [
            {"name": "box", "amount": 4, "of": "stick", "buy": True, "default_buy": True}]})
    assert r.status_code == 200, r.text


# ---- reading the list ---------------------------------------------------------------


def test_the_list_is_grouped_and_says_whats_in_stock(client, fake, lid):
    boxes(client)
    client.post(f"/api/foods/{BUTTER['id']}/add", json={"amount_text": "2 sticks"})
    fake.items = [
        item("a", lid, TOMATOES, 3, unit=CAN_U), item("b", lid, BUTTER, 2, note="box"), item("c", lid, note="paper towels", qty=0),
        item("d", lid, FLOUR, 1, checked=True, updatedAt="2026-01-01"), item("e", lid, EGGS, 1, checked=True, updatedAt="2026-01-02"),
        item("f", "another-list", EGGS)]
    r = client.get(f"/api/shopping-lists/{lid}/items").json()
    by = {i["id"]: i for i in r["items"]}
    assert set(by) == {"a", "b", "c"} and [i["id"] for i in r["checked"]] == ["e", "d"]
    assert (by["b"]["amount"], by["b"]["note"], by["b"]["in_stock"]) == ("2 boxes", "", "have 2 sticks")
    assert by["a"]["amount"] == "3 can" and by["a"]["in_stock"] is None
    assert (by["c"]["name"], by["c"]["amount"], by["c"]["food_id"]) == ("paper towels", "", None)


# ---- adding --------------------------------------------------------------------------


@pytest.mark.parametrize("text, want", [
    ("onions", [("", "onions")]),
    ("2 onions", [("2", "onions")]),
    ("2 lb onions", [("2", "lb onions"), ("2 lb", "onions")]),
    ("500g flour", [("500", "g flour"), ("500 g", "flour")]),
    ("1 1/2 lbs of beef", [("1 1/2", "lbs of beef"), ("1 1/2 lbs", "beef")]),
    ("5 lb bag flour", [("5", "lb bag flour"), ("5 lb", "bag flour"), ("5 lb bag", "flour")]),
    ("3 cloves", [("3", "cloves")]),
    ("2% milk", [("", "2% milk")]),
    ("7up", [("", "7up")]),
    ("12", [("", "12")]),
])
def test_splits(text, want):
    assert splits(text, UNITS) == want


@pytest.mark.parametrize("text, food, qty, unit, note", [
    ("3 cans tomatoes", TOMATOES, 3, "u-can", ""),
    ("2 LB Flour", FLOUR, 2, "u-lb", ""),
    ("2 boxes butter", BUTTER, 2, None, "box"),
    ("butter", BUTTER, 1, None, "box"),
    ("6 eggs", EGGS, 6, None, ""),
    ("6 large eggs", EGGS, 6, None, "large"),
    ("paper towels", None, 0, None, "paper towels"),
    ("2 lb venison", None, 2, "u-lb", "venison"),
    ("2% milk", None, 0, None, "2% milk"),
])
def test_adding(client, fake, lid, text, food, qty, unit, note):
    boxes(client)
    r = add(client, lid, text)
    [[posted]] = fake.posted
    assert (posted.get("foodId"), posted["quantity"], posted.get("unitId"), posted["note"]) == (
        food and food["id"], qty, unit, note)
    assert r["message"].startswith("Added") and len(r["items"]) == 1


def test_adding_a_suggested_food(client, fake, lid):
    add(client, lid, "2 lb", food_id=FLOUR["id"])
    [[posted]] = fake.posted
    assert (posted["foodId"], posted["quantity"], posted["unitId"]) == (FLOUR["id"], 2, "u-lb")
    assert client.post(f"/api/shopping-lists/{lid}/items", json={"text": " "}).status_code == 400


def test_suggestions(client, fake, lid):
    def ask(q):
        return [(f["name"], f["amount"]) for f in client.get("/api/shopping-lists/suggest", params={"q": q}).json()["foods"]]

    assert ask("2 lb flo") == [(FLOUR["name"], "2 lb")]
    assert ask("tom") == [(TOMATOES["name"], "")]
    assert ask("t") == [] and ask("zzz") == []
    foods = [{"id": n, "name": n} for n in ("Red onion", "Onion", "Onion powder")]
    assert [f["name"] for f in suggest("onion", foods, UNITS)] == ["Onion", "Onion powder", "Red onion"]


# ---- changing -------------------------------------------------------------------------


def test_checking_off_goes_to_put_away_at_once(client, fake, lid):
    client.post("/api/sync")  # Mise is watching
    boxes(client)
    fake.items = [item("b", lid, BUTTER, 2, note="box")]
    r = edit(client, "b", checked=True)
    assert r["items"] == [] and [i["id"] for i in r["checked"]] == ["b"] and fake.items[0]["checked"]
    [tray] = client.get("/api/put-away").json()["items"]
    assert tray["suggested_text"] == "2 boxes"
    client.post("/api/sync")
    assert len(client.get("/api/put-away").json()["items"]) == 1
    edit(client, "b", checked=False)
    assert client.get("/api/put-away").json()["items"] == []


def test_clearing_checked_items_still_puts_them_away(client, fake, lid):
    client.post("/api/sync")
    fake.items = [item("a", lid, FLOUR, checked=True), item("b", lid, EGGS), item("c", "other", EGGS, checked=True)]
    r = client.delete(f"/api/shopping-lists/{lid}/checked").json()
    assert r["message"] == "Cleared 1 item" and r["undo"] == ["a"] and r["checked"] == []
    assert [i["id"] for i in fake.items] == ["b", "c"]
    assert [i["food_name"] for i in client.get("/api/put-away").json()["items"]] == [FLOUR["name"]]


@pytest.mark.parametrize("amount, qty, unit, note", [
    ("3", 3, None, ""), ("2 lb", 2, "u-lb", ""), ("2 boxes", 2, None, "box"), ("box", 1, None, "box"), ("", 0, None, ""),
    ("1/2 pound", 0.5, "u-lb", ""),
])
def test_changing_the_amount(client, fake, lid, amount, qty, unit, note):
    boxes(client)
    fake.items = [item("b", lid, BUTTER, 1, note="box")]
    edit(client, "b", amount=amount)
    [i] = fake.items
    assert (i["quantity"], i["unitId"], i["note"]) == (qty, unit, note) and (i["unit"] or {}).get("id") == unit


def test_amounts_that_cant_be_saved(client, fake, lid):
    boxes(client)
    fake.items = [item("b", lid, BUTTER, 1, note="box")]
    assert "no unit called “smidgen”" in edit(client, "b", 400, amount="2 smidgens")["detail"].replace("smidgens", "smidgen")
    assert "more than nothing" in edit(client, "b", 400, amount="0")["detail"]
    # The note holds "box", so there's no room for another note until Mealie has the unit.
    assert "not both" in edit(client, "b", 400, note="unsalted")["detail"]
    fake.units = [*UNITS, {"id": "u-box", "name": "box", "pluralName": "boxes"}]
    [line] = edit(client, "b", note="unsalted")["items"]
    assert (line["amount"], line["note"]) == ("1 box", "unsalted") and fake.items[0]["unitId"] == "u-box"


def test_note_name_and_list(client, fake, lid):
    refs = [{"id": "r", "recipeId": "x", "recipeQuantity": 1, "recipeScale": 1}]
    fake.items = [item("a", lid, FLOUR, 2, recipeReferences=refs), item("t", lid, note="towels", qty=0)]
    edit(client, "a", note=" bread flour ")
    assert fake.items[0]["note"] == "bread flour" and fake.items[0]["quantity"] == 2
    assert [i["name"] for i in edit(client, "t", name="Paper towels")["items"]] == [FLOUR["name"], "Paper towels"]
    r = edit(client, "a", list_id="other")
    assert [i["id"] for i in r["items"]] == ["t"]
    assert fake.items[0]["shoppingListId"] == "other" and fake.items[0]["recipeReferences"] == []
    assert "not on the list any more" in edit(client, "gone", 400, checked=True)["detail"]


def test_mises_unit_warning_survives_an_edit(client, fake, lid, db):
    warn = "⚠ Mise can't convert glug for Flour: fix its units in Mise"
    fake.items = [item("a", lid, FLOUR, 2, note=f"{warn} · sifted")]
    db.conn.execute("INSERT INTO unit_flag (item_id, food_id, food_name, unit_name, reason, warn, note, refs, ts) "
                    "VALUES ('a', ?, 'Flour', 'glug', '', 1, 'sifted', '{}', '')", (FLOUR["id"],))
    [line] = client.get(f"/api/shopping-lists/{lid}/items").json()["items"]
    assert line["note"] == "sifted" and line["warning"]
    edit(client, "a", note="fine")
    assert fake.items[0]["note"] == f"{warn} · fine"
    [line] = edit(client, "a", amount="3")["items"]
    assert line["note"] == "fine" and line["amount"] == "3" and fake.items[0]["note"] == f"{warn} · fine"


def test_delete_and_undo(client, fake, lid):
    refs = [{"id": "r", "recipeId": "x", "recipeQuantity": 1, "recipeScale": 2, "shoppingListItemId": "a"}]
    fake.items = [item("a", lid, FLOUR, 2, unit=POUND, note="bread", recipeReferences=refs), item("b", lid, EGGS)]
    r = client.delete("/api/shopping-items/a").json()
    assert r["message"] == f"Deleted {FLOUR['name']}" and r["undo"] == ["a"] and [i["id"] for i in r["items"]] == ["b"]
    client.post(f"/api/shopping-lists/{lid}/restore", json={"ids": r["undo"]})
    back = fake.items[-1]
    assert (back["id"], back["foodId"], back["quantity"], back["unitId"], back["note"], back["shoppingListId"]) == (
        "a", FLOUR["id"], 2, "u-lb", "bread", lid)
    assert fake.posted[-1][0]["recipeReferences"] == [{"recipeId": "x", "recipeQuantity": 1, "recipeScale": 2}]
    assert client.post(f"/api/shopping-lists/{lid}/restore", json={"ids": r["undo"]}).status_code == 400
