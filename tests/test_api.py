from .conftest import FLOUR, RECIPE, CheckedClient


def test_requires_token(client):
    r = client.get("/api/me", headers={"Authorization": ""})
    assert r.status_code == 401
    r = client.get("/api/me", headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401
    assert client.get("/api/me").json()["name"] == "Ryan"


def test_track_flour_and_check(client, fake):
    r = client.put(f"/api/foods/{FLOUR['id']}/settings",
                   json={"tracking": "quantity", "base_unit": "g", "package_text": "2 lb", "package_label": "2 lb bag"})
    assert r.status_code == 200, r.text
    assert round(r.json()["settings"]["package_amount"]) == 907
    r = client.post(f"/api/foods/{FLOUR['id']}/add", json={"amount_text": "1 cup"})
    assert r.status_code == 200, r.text
    assert round(r.json()["stock"]["quantity"], 6) == 120

    r = client.get(f"/api/recipes/{RECIPE['slug']}/check")
    flour = next(line for line in r.json()["lines"] if line["food_name"] == "Flour")
    assert flour["status"] == "short"

    r = client.post(f"/api/recipes/{RECIPE['slug']}/shortfall", json={})
    assert r.status_code == 200, r.text
    posted = fake.posted[-1]
    assert any(i["foodId"] == FLOUR["id"] and i["note"] == "2 lb bag" for i in posted)

    feed = client.get("/api/activity").json()["events"]
    assert feed[0]["kind"] == "shortfall" and feed[0]["user"] == "Ryan"


def test_undo_by_partner(client):
    client.put(f"/api/foods/{FLOUR['id']}/settings", json={"tracking": "quantity", "base_unit": "g"})
    ev = client.post(f"/api/foods/{FLOUR['id']}/add", json={"amount_text": "500 g"}).json()["event"]
    r = client.post(f"/api/activity/{ev['id']}/undo", headers={"Authorization": "Bearer tok-sam"})
    assert r.status_code == 200
    assert r.json()["event"]["user"] == "Sam"
    assert client.get(f"/api/foods/{FLOUR['id']}").json()["stock"]["quantity"] == 0


def test_bad_amount_is_400(client):
    client.put(f"/api/foods/{FLOUR['id']}/settings", json={"tracking": "quantity", "base_unit": "g"})
    r = client.post(f"/api/foods/{FLOUR['id']}/add", json={"amount_text": "a handful"})
    assert r.status_code == 400


def test_pantry_lists_mealie_foods(client):
    foods = client.get("/api/pantry", params={"all_foods": True}).json()["foods"]
    cumin = next(f for f in foods if f["food_name"] == "Cumin")
    assert cumin["have"] and cumin["source"] == "mealie"


def test_unknown_recipe_404(client):
    assert client.get("/api/recipes/nope/check").status_code == 404


def test_unreachable_mealie_is_clear_error(db):
    import httpx
    from fastapi.testclient import TestClient

    from mise.app import create_app
    from mise.config import Settings
    from mise.mealie import MealieClient

    def down(request):
        raise httpx.ConnectError("[Errno -2] Name or service not known", request=request)

    mealie = MealieClient("http://mealie:9000", "service", transport=httpx.MockTransport(down))
    app = create_app(Settings(db_path=":memory:"), db, mealie)
    r = CheckedClient(app).get("/api/me", headers={"Authorization": "Bearer tok-ryan"})
    assert r.status_code == 502
    assert "Can't reach Mealie at http://mealie:9000" in r.json()["detail"]
