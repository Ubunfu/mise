"""Creating Mealie foods, and renaming or removing pantry foods."""

from mise.units import FoodUnit

from .conftest import BUTTER, FLOUR

CODE = "0012345678905"


def scan_as(client, food_id, package="1 box"):
    client.get(f"/api/barcodes/{CODE}")
    return client.post(f"/api/barcodes/{CODE}", json={"food_id": food_id, "package_text": package})


def test_create_food_makes_a_mealie_food(client, fake):
    r = client.post("/api/foods", json={"name": "  Shell  mac & cheese "})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] is True and body["food_name"] == "Shell mac & cheese"
    assert fake.created_foods[0]["id"] == body["food_id"]
    # Not listed in the pantry unless asked.
    assert body["food_id"] not in [f["food_id"] for f in client.get("/api/pantry").json()["foods"]]


def test_create_food_reuses_one_with_the_same_name(client, fake):
    body = client.post("/api/foods", json={"name": "flour", "add_to_pantry": True}).json()
    assert body == {"food_id": FLOUR["id"], "food_name": "Flour", "created": False}
    assert not fake.created_foods
    foods = {f["food_id"]: f for f in client.get("/api/pantry").json()["foods"]}
    assert foods[FLOUR["id"]]["display"] == "out"


def test_create_food_can_add_it_to_the_pantry(client):
    body = client.post("/api/foods", json={"name": "Shell mac & cheese", "add_to_pantry": True}).json()
    foods = {f["food_id"]: f for f in client.get("/api/pantry").json()["foods"]}
    assert foods[body["food_id"]]["food_name"] == "Shell mac & cheese"


def test_scan_then_create_food_links_the_barcode(client, fake):
    new = client.post("/api/foods", json={"name": "Shell mac & cheese"}).json()
    r = scan_as(client, new["food_id"], package="2")
    assert r.status_code == 200, r.text
    b = client.get(f"/api/barcodes/{CODE}").json()
    assert b["matched"] and b["food_name"] == "Shell mac & cheese"


def test_rename_to_a_new_name_creates_the_food_and_moves_everything(client, fake, stock):
    # The scan was wrongly saved as butter.
    scan_as(client, BUTTER["id"], package="2")
    client.put(f"/api/foods/{BUTTER['id']}/type", json={"food_type": "Pasta & grains"})
    before = client.get(f"/api/foods/{BUTTER['id']}").json()
    assert before["in_pantry"] and before["barcodes"] == 1

    r = client.post(f"/api/foods/{BUTTER['id']}/move", json={"name": "Shell mac & cheese"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] and body["barcodes"] == 1
    new_id = body["food_id"]
    assert body["event"]["summary"] == "Changed Butter to Shell mac & cheese"

    # The barcode, stock and type are now the new food's; butter is untouched in Mealie but gone from Mise.
    b = client.get(f"/api/barcodes/{CODE}").json()
    assert b["food_id"] == new_id
    moved = client.get(f"/api/foods/{new_id}").json()
    assert moved["stock"]["have"] and moved["food_type"] == "Pasta & grains"
    assert moved["stock"]["food_name"] == "Shell mac & cheese"
    assert not stock.has_record(BUTTER["id"])
    assert BUTTER in fake.foods
    pantry = {f["food_id"] for f in client.get("/api/pantry").json()["foods"]}
    assert new_id in pantry and BUTTER["id"] not in pantry


def test_rename_to_an_existing_mealie_food(client, stock):
    s = stock.settings(BUTTER["id"], "Butter")
    s.tracking, s.units, s.count_unit = "quantity", [FoodUnit("stick", 0.5, "cup")], "stick"
    stock.save_settings(s, "Ryan")
    stock.add(BUTTER["id"], 2, "Ryan", food_name="Butter")
    r = client.post(f"/api/foods/{BUTTER['id']}/move", json={"food_id": FLOUR["id"]})
    assert r.status_code == 200, r.text
    assert not r.json()["created"]
    st = client.get(f"/api/foods/{FLOUR['id']}").json()
    assert st["stock"]["quantity"] == 2 and st["settings"]["count_unit"] == "stick"


def test_rename_refuses_a_food_already_in_the_pantry(client, stock):
    stock.add(BUTTER["id"], None, "Ryan", food_name="Butter")
    stock.add(FLOUR["id"], None, "Ryan", food_name="Flour")
    r = client.post(f"/api/foods/{BUTTER['id']}/move", json={"name": "flour"})
    assert r.status_code == 400 and "already in your pantry" in r.json()["detail"]
    assert stock.has_record(BUTTER["id"])


def test_remove_from_pantry_clears_mise_data_but_keeps_the_mealie_food(client, fake, stock):
    scan_as(client, BUTTER["id"], package="2")
    client.put(f"/api/foods/{BUTTER['id']}/type", json={"food_type": "Dairy & eggs"})
    r = client.delete(f"/api/foods/{BUTTER['id']}")
    assert r.status_code == 200, r.text
    assert r.json()["barcodes"] == 1
    assert r.json()["event"]["summary"] == "Removed Butter from the pantry"
    assert not stock.has_record(BUTTER["id"])
    assert BUTTER["id"] not in stock.food_types()
    assert BUTTER in fake.foods
    # The barcode is forgotten, so the next scan asks which food it is.
    b = client.get(f"/api/barcodes/{CODE}").json()
    assert not b["matched"]
    assert BUTTER["id"] not in [f["food_id"] for f in client.get("/api/pantry").json()["foods"]]


def test_remove_something_not_in_the_pantry(client):
    r = client.delete(f"/api/foods/{FLOUR['id']}")
    assert r.status_code == 400
