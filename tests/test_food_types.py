from mise import foodtypes

from .conftest import BUTTER, CUMIN, EGGS, FLOUR, SALT, TOMATOES


def test_guesses_starter_foods():
    from mise.units import STARTER

    for name in STARTER:
        assert foodtypes.guess(name) != foodtypes.OTHER, name
    assert foodtypes.guess("Butter") == "Dairy & eggs"
    assert foodtypes.guess("All-purpose flour") == "Baking"
    assert foodtypes.guess("Kosher salt") == "Spices & seasonings"


def test_longest_phrase_wins():
    assert foodtypes.guess("Garlic") == "Produce"
    assert foodtypes.guess("Garlic powder") == "Spices & seasonings"
    assert foodtypes.guess("Peanut butter") == "Oils, sauces & condiments"
    assert foodtypes.guess("Chicken broth") == "Canned & jarred"
    assert foodtypes.guess("Chicken thighs") == "Meat & fish"
    assert foodtypes.guess("Black pepper") == "Spices & seasonings"
    assert foodtypes.guess("Red bell peppers") == "Produce"
    assert foodtypes.guess("Diced tomatoes") == "Canned & jarred"
    assert foodtypes.guess("Tomatoes") == "Produce"
    assert foodtypes.guess("Something odd") == "Other"
    assert foodtypes.guess("") == "Other"


def test_clean_and_order():
    assert foodtypes.clean("  baking ") == "Baking"
    assert foodtypes.clean("baby food") == "Baby food"
    assert foodtypes.clean("") is None
    order = foodtypes.ordered(["Baby food", "Baking"])
    assert order[0] == "Baking" and order[-1] == "Other" and order[-2] == "Baby food"


def test_pantry_has_types_and_status(client):
    client.put(f"/api/foods/{FLOUR['id']}/settings",
               json={"tracking": "quantity", "count_unit": "cup", "min_text": "2"})
    client.post(f"/api/foods/{FLOUR['id']}/add", json={"amount_text": "1"})
    client.post(f"/api/foods/{EGGS['id']}/add", json={})
    client.put(f"/api/foods/{TOMATOES['id']}/settings", json={"tracking": "presence"})
    client.put(f"/api/foods/{SALT['id']}/settings", json={"tracking": "staple"})
    body = client.get("/api/pantry").json()
    foods = {f["food_name"]: f for f in body["foods"]}
    assert foods["Flour"]["food_type"] == "Baking" and not foods["Flour"]["food_type_picked"]
    assert foods["Flour"]["status"] == "low"
    assert foods["Egg"]["food_type"] == "Dairy & eggs" and foods["Egg"]["status"] == "ok"
    assert foods["Tomatoes"]["status"] == "out"
    assert foods["Salt"]["status"] == "ok"
    assert body["types"][0] == "Baking" and body["types"][-1] == "Other"
    assert [f["food_name"] for f in body["foods"]] == sorted(foods, key=str.lower)


def test_pick_a_type_and_go_back(client):
    client.post(f"/api/foods/{CUMIN['id']}/add", json={})
    r = client.put(f"/api/foods/{CUMIN['id']}/type", json={"food_type": "taco night"})
    assert r.status_code == 200, r.text
    assert r.json()["food_type"] == "Taco night" and r.json()["food_type_picked"]
    assert "Taco night" in r.json()["types"]
    cumin = next(f for f in client.get("/api/pantry").json()["foods"] if f["food_name"] == "Cumin")
    assert cumin["food_type"] == "Taco night"
    # Picking a type doesn't make Mise start tracking a food it was leaving to Mealie.
    butter = client.put(f"/api/foods/{BUTTER['id']}/type", json={"food_type": "Baking"})
    assert butter.status_code == 200
    detail = client.get(f"/api/foods/{BUTTER['id']}").json()
    assert detail["food_type"] == "Baking" and detail["food_type_picked"]
    assert not detail["settings"]["saved"]

    r = client.put(f"/api/foods/{CUMIN['id']}/type", json={"food_type": None})
    assert r.json()["food_type"] == "Spices & seasonings" and not r.json()["food_type_picked"]
    assert "Taco night" not in r.json()["types"]
    assert client.get("/api/activity").json()["events"][0]["summary"].startswith("Cumin is grouped")


def test_type_too_long_is_400(client):
    r = client.put(f"/api/foods/{CUMIN['id']}/type", json={"food_type": "x" * 41})
    assert r.status_code == 400


def test_marked_out_stays_in_pantry(client):
    client.post(f"/api/foods/{TOMATOES['id']}/add", json={})
    client.post(f"/api/foods/{TOMATOES['id']}/use", json={})
    tomatoes = [f for f in client.get("/api/pantry").json()["foods"] if f["food_name"] == "Tomatoes"]
    assert tomatoes and tomatoes[0]["status"] == "out" and tomatoes[0]["source"] == "mise"
