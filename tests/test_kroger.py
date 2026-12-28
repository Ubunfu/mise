"""Sending the shopping list to a Kroger pickup cart, against a fake Kroger."""

import json
from urllib.parse import parse_qs, urlparse

import pytest

from mise.kroger import Kroger, upc_from_barcode
from mise.shop import packages, search_term
from mise.stock import FoodSettings
from mise.units import FoodUnit

from .conftest import CAN, EGGS, FLOUR, TOMATOES

ORIGIN = "https://mise.example.ts.net:9926"


@pytest.fixture
def shopping(client, fake, kroger_fake):
    """Connected, with a store, and a list of flour, tomatoes and a line of text."""
    connect(client)
    client.put("/api/kroger/store", json={"store_id": "01400513"})
    lid = fake.lists[0]["id"]
    fake.items = [
        item("i-flour", lid, FLOUR, 2, note="5 lb bag"),
        item("i-tom", lid, TOMATOES, 3, unit=CAN),
        {"id": "i-text", "shoppingListId": lid, "checked": False, "quantity": 1, "note": "paper towels",
         "display": "paper towels"},
        {**item("i-done", lid, EGGS, 1), "checked": True},
        item("i-other", "another-list", EGGS, 1),
    ]
    return lid


def item(iid, lid, f, qty, unit=None, note=""):
    return {"id": iid, "shoppingListId": lid, "checked": False, "food": f, "foodId": f["id"], "quantity": qty,
            "unit": unit, "note": note, "display": f"{qty} {f['name']} {note}".strip()}


def connect(client, code="good-code"):
    url = client.post("/api/kroger/connect", json={"origin": ORIGIN}).json()["url"]
    q = parse_qs(urlparse(url).query)
    return client.get("/api/kroger/callback", params={"state": q["state"][0], "code": code}), q


def order(client, lid):
    r = client.get("/api/kroger/order", params={"shopping_list_id": lid})
    assert r.status_code == 200, r.text
    return {line["name"]: line for line in r.json()["lines"]}


def line_body(line, **kw):
    return {"name": line["name"], "upc": line["product"]["upc"], "quantity": line["quantity"],
            "list_items": line["list_items"], **kw}


def send(client, *lines):
    return client.post("/api/kroger/order", json={"lines": list(lines)})


# ---- signing in ------------------------------------------------------------------


def test_sign_in(client, kroger_fake):
    assert client.get("/api/kroger").json()["connected"] is False
    r, q = connect(client)
    assert r.status_code == 200 and "Kroger is connected" in r.text
    assert q["redirect_uri"] == [ORIGIN + "/api/kroger/callback"] and q["scope"] == ["cart.basic:write"]
    status = client.get("/api/kroger").json()
    assert status["connected"] and status["connected_by"] == "Ryan"
    assert "token" not in json.dumps(status)
    # The state works once.
    assert client.get("/api/kroger/callback", params={"state": q["state"][0], "code": "good-code"}).status_code == 400


def test_callback_needs_a_sign_in_someone_started(client, kroger_fake):
    r = client.get("/api/kroger/callback", params={"state": "made-up", "code": "good-code"})
    assert r.status_code == 400 and not client.get("/api/kroger").json()["connected"]
    assert client.post("/api/kroger/connect", json={"origin": "javascript:alert(1)//"}).status_code == 400


def test_not_set_up(db):
    k = Kroger(db, "", "")
    assert k.status()["configured"] is False
    with pytest.raises(Exception, match="KROGER_CLIENT_ID"):
        k.stores("45202")


def test_expired_token_is_renewed_and_the_new_refresh_token_kept(client, shopping, kroger_fake):
    kroger_fake.user_token = "changed"  # Kroger stops accepting the saved one
    assert send(client, line_body(order(client, shopping)["Flour"])).status_code == 200
    assert kroger_fake.refreshes == ["refresh-1"] and len(kroger_fake.carts) == 1
    kroger_fake.user_token = "changed again"
    kroger_fake.refresh_ok = False
    fresh = line_body(order(client, shopping)["Tomatoes"])
    r = send(client, fresh)
    assert r.status_code == 400 and "connect Kroger again" in r.json()["detail"]
    assert kroger_fake.refreshes == ["refresh-1", "refresh-2"]
    assert client.get("/api/kroger").json()["connected"] is False


def test_stores(client, kroger_fake):
    [store] = client.get("/api/kroger/stores?zip=45202").json()["stores"]
    assert store == {"id": "01400513", "name": "Kroger - Downtown", "address": "100 Main St, Cincinnati, OH 45202"}
    assert client.get("/api/kroger/stores?zip=nope").status_code == 400
    assert client.put("/api/kroger/store", json={"store_id": "99999999"}).status_code == 400


# ---- the order --------------------------------------------------------------------


def test_order_matches_only_unchecked_items_on_this_list(client, shopping, kroger_fake):
    lines = order(client, shopping)
    assert set(lines) == {"Flour", "Tomatoes", "paper towels"}
    assert lines["Flour"]["product"]["description"] == "Kroger Flour 5 lb"  # the out-of-stock one is passed over
    assert lines["Flour"]["quantity"] == 2 and lines["Flour"]["match"] == "search"
    assert lines["Flour"]["product"]["price"] == 2.99  # the sale price
    assert lines["Tomatoes"]["quantity"] == 3
    assert lines["paper towels"]["key"] == "text:paper towels"


def test_a_scanned_barcode_beats_a_search(client, shopping, kroger_fake, db):
    kroger_fake.add("0001111000009", "Store flour", "2 lb", 1.5)
    db.conn.execute("INSERT INTO barcode (code, food_id) VALUES ('0011110000095', ?)", (FLOUR["id"],))
    line = order(client, shopping)["Flour"]
    assert line["match"] == "scanned" and line["product"]["upc"] == "0001111000009"


def test_a_picked_product_is_remembered(client, shopping, kroger_fake):
    line = order(client, shopping)["Flour"]
    kroger_fake.add("0009999000001", "Big flour", "10 lb", 6)
    body = {"upc": "0009999000001", "description": "Big flour", "size": "10 lb"}
    r = client.put("/api/kroger/pick", json={"key": line["key"], "product": body, "shopping_list_id": shopping})
    assert r.json() == {"quantity": 1}  # two 5 lb bags are one 10 lb bag
    line = order(client, shopping)["Flour"]
    assert line["match"] == "picked" and line["product"]["description"] == "Big flour" and line["quantity"] == 1
    # No longer sold here: still shown, but not available.
    del kroger_fake.products["0009999000001"]
    line = order(client, shopping)["Flour"]
    assert line["product"]["description"] == "Big flour" and line["product"]["available"] is False


def test_version_changes_with_the_order(client, shopping, fake, kroger_fake):
    def version():
        return client.get("/api/kroger/order/version", params={"shopping_list_id": shopping}).json()["version"]

    line = order(client, shopping)["Flour"]
    seen = [version()]
    assert version() == seen[0]
    fake.items[4]["quantity"] = 9  # on another list
    assert version() == seen[0]
    fake.items[0]["quantity"] = 3
    seen.append(version())
    fake.items.append(item("i-new", shopping, EGGS, 1))
    seen.append(version())
    fake.items[1]["checked"] = True
    seen.append(version())
    send(client, line_body(line))
    seen.append(version())
    body = {"upc": "0001111000002", "description": "Flour", "size": "5 lb"}
    client.put("/api/kroger/pick", json={"key": line["key"], "product": body, "shopping_list_id": shopping})
    seen.append(version())
    client.delete("/api/kroger/connection")
    seen.append(version())
    assert len(set(seen)) == len(seen)


# ---- sending ----------------------------------------------------------------------


def test_send_only_some(client, shopping, fake, kroger_fake):
    lines = order(client, shopping)
    r = send(client, line_body(lines["Flour"]), line_body(lines["Tomatoes"], quantity=4))
    assert r.json() == {"sent": 2, "message": "Added 2 items to your Kroger cart"}
    assert kroger_fake.carts == [[
        {"upc": lines["Flour"]["product"]["upc"], "quantity": 2, "modality": "PICKUP"},
        {"upc": lines["Tomatoes"]["product"]["upc"], "quantity": 4, "modality": "PICKUP"}]]
    assert all(not i["checked"] for i in fake.items if i["id"] != "i-done")  # nothing is bought yet
    after = order(client, shopping)
    assert not after["Flour"]["pending"] and after["Flour"]["sent"]["user"] == "Ryan"
    assert after["paper towels"]["pending"] and after["paper towels"]["sent"] is None


def test_only_choices_and_a_sent_mark_are_saved(client, shopping, db):
    """Kroger's acceptable use rules: nothing stored about the cart or searches."""
    before = client.get("/api/activity").json()
    line = order(client, shopping)["Flour"]
    send(client, line_body(line))
    assert order(client, shopping)["Flour"]["match"] == "search"  # a guess isn't remembered by sending it
    assert db.query("SELECT * FROM kroger_product") == []
    assert client.get("/api/activity").json() == before
    [row] = db.query("SELECT * FROM kroger_sent")
    assert set(row.keys()) == {"item_id", "quantity", "user", "ts"} and row["item_id"] == "i-flour"

def test_the_other_phone_cant_send_it_twice_by_accident(client, shopping, kroger_fake):
    line = line_body(order(client, shopping)["Flour"])
    assert send(client, line).status_code == 200
    r = client.post("/api/kroger/order", json={"lines": [line]}, headers={"Authorization": "Bearer tok-sam"})
    assert r.status_code == 400 and "Ryan already sent Flour" in r.json()["detail"]
    assert len(kroger_fake.carts) == 1
    assert send(client, {**line, "again": True}).status_code == 200


def test_more_added_after_sending_sends_only_the_rest(client, shopping, fake, kroger_fake):
    send(client, line_body(order(client, shopping)["Flour"]))
    fake.items[0]["quantity"] = 3
    line = order(client, shopping)["Flour"]
    assert line["pending"] and line["sent"] and line["quantity"] == 1
    assert send(client, line_body(line)).status_code == 200
    assert not order(client, shopping)["Flour"]["pending"]


def test_checking_off_forgets_it_was_sent(client, shopping, fake, kroger_fake):
    send(client, line_body(order(client, shopping)["Flour"]))
    fake.items[0]["checked"] = True
    client.post("/api/sync")
    fake.items[0]["checked"] = False
    assert order(client, shopping)["Flour"]["pending"]


@pytest.mark.parametrize("how, says", [
    ("timeout", "may or may not be in your cart"),
    (503, "may or may not be in your cart"),
    (400, "Kroger said no: bad item"),
    (429, "daily limit"),
])
def test_a_failed_send_records_nothing(client, shopping, kroger_fake, how, says):
    line = line_body(order(client, shopping)["Flour"])
    kroger_fake.cart_fails = how
    r = send(client, line)
    assert r.status_code == 400 and says in r.json()["detail"]
    assert order(client, shopping)["Flour"]["pending"]
    assert kroger_fake.cart_calls == 1  # never retried on its own


def test_same_product_twice_is_one_cart_line(client, shopping, kroger_fake):
    lines = order(client, shopping)
    a, b = line_body(lines["Flour"], quantity=1), line_body(lines["Tomatoes"], quantity=2)
    b["upc"] = a["upc"]
    send(client, a, b)
    assert [i["quantity"] for i in kroger_fake.carts[0]] == [3]


# ---- package counts and search words ---------------------------------------------------


BUTTER = FoodSettings("b", "Butter", "quantity", "ml", count_unit="stick",
                      units=[FoodUnit("box", 4, "stick", buy=True, default_buy=True), FoodUnit("stick", 0.5, "cup")])
EGG = FoodSettings("e", "Egg", "quantity", "piece", count_unit="egg",
                   units=[FoodUnit("dozen", 12, "egg", buy=True, default_buy=True)])
CHICKEN = FoodSettings("c", "Chicken thighs")
MILK = FoodSettings("m", "Milk", "quantity", "ml", count_unit="cup",
                    units=[FoodUnit("gallon", buy=True, default_buy=True)])


@pytest.mark.parametrize("settings, qty, unit, note, size, want", [
    (BUTTER, 6, "stick", "", "16 oz", 2),
    (BUTTER, 1, None, "box", "16 oz", 1),
    (BUTTER, 1, None, "box", "8 oz", 2),
    (EGG, 1, None, "dozen", "12 ct", 1),
    (EGG, 1, None, "dozen", "18 ct", 1),
    (EGG, 2, None, "dozen", "18 ct", 2),
    (MILK, 1, None, "gallon", "1 gal", 1),
    (MILK, 1, None, "gallon", "0.5 gal", 2),
    (CHICKEN, 3, "pound", "", "24 oz", 2),
    (CHICKEN, 3, "cup", "", "24 oz", 1),
    (CHICKEN, 2, "can", "", "12.5 oz", 2),
    (CHICKEN, 2, None, "", "24 oz", 2),
    (CHICKEN, 0, None, "", "24 oz", 1),
    (CHICKEN, 500, None, "", "", 99),
    (MILK, 1, None, "gallon", "12 ct / 12 fl oz", 1),  # each or in all? don't guess
])
def test_packages(settings, qty, unit, note, size, want):
    li = {"unit": {"name": unit} if unit else None, "note": note}
    assert packages([(qty, li)], settings, size) == want


# ---- priced by weight ---------------------------------------------------------------


ONION = FoodSettings("o", "Onion", "quantity", "piece")


def by_weight(kroger_fake, client, q="onions", **item):
    kroger_fake.add("0000000004093", "Yellow Onions", "1 lb", 1.29, categories=["Produce"], **item)
    [p] = client.get(f"/api/kroger/products?q={q}").json()["products"]
    return p


def test_kroger_estimates_what_one_costs(client, shopping, kroger_fake):
    p = by_weight(kroger_fake, client, soldBy="WEIGHT", estimates={"regularPerUnitEstimate": 0.65})
    assert (p["price"], p["by_weight"], p["each_price"], p["each_pounds"]) == (1.29, True, 0.65, 0.504)
    p = by_weight(kroger_fake, client, q="yellow", soldBy="WEIGHT", promo=0.99,
                  estimates={"regularPerUnitEstimate": 0.65, "promoPerUnitEstimate": 0.5})
    assert (p["price"], p["each_price"]) == (0.99, 0.5)


@pytest.mark.parametrize("estimates", [{}, {"regularPerUnitEstimate": 1.29}])
def test_a_typical_weight_when_kroger_has_no_estimate(client, shopping, kroger_fake, estimates):
    p = by_weight(kroger_fake, client, soldBy="WEIGHT", estimates=estimates)
    assert p["by_weight"] and p["each_price"] == 0.42 and p["each_pounds"] == 0.326


def test_weight_unknown_or_not_by_weight(client, shopping, kroger_fake):
    kroger_fake.add("0000000004000", "Dragon fruit", "1 lb", 4.99, categories=["Produce"], soldBy="WEIGHT")
    [p] = client.get("/api/kroger/products?q=dragon").json()["products"]
    assert p["by_weight"] and p["each_price"] is None and p["each_pounds"] is None
    kroger_fake.add("0000000004001", "Strawberries", "1 lb", 3.99, categories=["Produce"], soldBy="UNIT",
                    estimates={"regularPerUnitEstimate": 3.99})
    [p] = client.get("/api/kroger/products?q=strawberries").json()["products"]
    assert not p["by_weight"] and p["each_price"] == 3.99


def test_onions_on_the_list_are_counted_not_weighed(client, shopping, fake, kroger_fake):
    kroger_fake.add("0000000004093", "Yellow Onions", "1 lb", 1.29, categories=["Produce"], soldBy="WEIGHT",
                    estimates={"regularPerUnitEstimate": 0.65})
    fake.items = [{"id": "i-onion", "shoppingListId": shopping, "checked": False, "quantity": 5, "note": "onions",
                   "display": "5 onions"}]
    [line] = order(client, shopping).values()
    assert line["quantity"] == 5
    body = {k: line["product"][k] for k in ("upc", "description", "size", "each_pounds")}
    r = client.put("/api/kroger/pick", json={"key": line["key"], "product": body, "shopping_list_id": shopping})
    assert r.json() == {"quantity": 5}


@pytest.mark.parametrize("settings, qty, unit, want", [
    (ONION, 5, None, 5),
    (ONION, 2, "pound", 4),
    (ONION, 1, "pound", 2),
    (CHICKEN, 2, "pound", 4),
    (CHICKEN, 2, None, 2),
    (CHICKEN, 3, "cup", 1),
    (None, 3, None, 3),
    (None, 24, "ounce", 3),
])
def test_pieces_of_half_a_pound(settings, qty, unit, want):
    li = {"unit": {"name": unit} if unit else None, "note": ""}
    assert packages([(qty, li)], settings, "1 lb", 0.5) == want


@pytest.mark.parametrize("text, want", [
    ("2 cans tomato soup (low salt), for Friday", "tomato soup"),
    ("paper towels", "paper towels"),
    ("16 fl oz heavy cream", "heavy cream"),
    ("3 lbs of chicken", "chicken"),
    ("7 up", "up"),
    ("Half & half", "Half & half"),
])
def test_search_term(text, want):
    assert search_term(text) == want


def test_upc_from_barcode():
    assert upc_from_barcode("0011110417008") == "0001111041700"
    assert upc_from_barcode("12345670") is None
