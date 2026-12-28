"""API responses keep their exact JSON on the wire.

The phone app and Home Assistant read these payloads, so typing them for the
OpenAPI spec must not change a byte. This walks every documented endpoint
through one scenario and compares each response body with a recording in
tests/golden/wire_format.json, made before the response models existed.

Ids and timestamps change from run to run, so they are swapped for stable
placeholders; everything else (key order, 2 vs 2.0, nulls) must match exactly.
Re-record only on purpose, after a deliberate payload change::

    MISE_RECORD_WIRE=1 pytest tests/test_wire_format.py
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from mise.kroger import Kroger

from .conftest import BUTTER, CUMIN, EGGS, FLOUR, RECIPE, SALT
from .test_barcodes import photo

GOLDEN = Path(__file__).parent / "golden" / "wire_format.json"

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TS = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)?")


def normalize(text: str, ids: dict[str, str]) -> str:
    text = UUID.sub(lambda m: ids.setdefault(m.group(), f"<id{len(ids) + 1}>"), text)
    text = re.sub(r"(state|code_challenge)=[\w-]+", r"\1=<random>", text)
    return TS.sub("<ts>", text)


def scenario(client, fake, off_fake, db):
    """(label, method, path, json body or None) for every endpoint, in an order that builds up state."""
    off_fake.products["5000000000005"] = {"product_name": "Plain flour", "brands": "Mill", "quantity": "2 lb"}
    flour, eggs, butter = FLOUR["id"], EGGS["id"], BUTTER["id"]
    return [
        ("health", "GET", "/api/health", None),
        ("me", "GET", "/api/me", None),
        ("pantry empty", "GET", "/api/pantry", None),
        ("pantry all", "GET", "/api/pantry?all_foods=true", None),
        ("food-types", "GET", "/api/food-types", None),
        ("flour settings", "PUT", f"/api/foods/{flour}/settings",
         {"tracking": "quantity", "base_unit": "g", "package_text": "2 lb", "package_label": "2 lb bag",
          "min_text": "1 lb"}),
        ("butter starter", "POST", f"/api/foods/{butter}/starter", None),
        ("eggs settings", "PUT", f"/api/foods/{eggs}/settings",
         {"tracking": "quantity", "units": [{"name": "dozen", "amount": 12, "of": "egg", "buy": True,
                                             "default_buy": True}, {"name": "egg"}], "count_unit": "egg"}),
        ("salt staple", "PUT", f"/api/foods/{SALT['id']}/settings", {"tracking": "staple"}),
        ("cumin only when needed", "PUT", f"/api/foods/{CUMIN['id']}/keep-stocked", {"keep_stocked": False}),
        ("add flour", "POST", f"/api/foods/{flour}/add", {"location": "pantry"}),
        ("add eggs", "POST", f"/api/foods/{eggs}/add", {"amount_text": "1 dozen"}),
        ("add butter", "POST", f"/api/foods/{butter}/add", {"amount": 2}),
        ("use eggs", "POST", f"/api/foods/{eggs}/use", {"amount": 2}),
        ("set eggs", "POST", f"/api/foods/{eggs}/set", {"amount_text": "11"}),
        ("add cumin", "POST", f"/api/foods/{CUMIN['id']}/add", {}),
        ("food flour", "GET", f"/api/foods/{flour}", None),
        ("food eggs", "GET", f"/api/foods/{eggs}", None),
        ("set type", "PUT", f"/api/foods/{flour}/type", {"food_type": "Baking"}),
        ("pantry stocked", "GET", "/api/pantry", None),
        ("pantry search", "GET", "/api/pantry?q=tom", None),
        ("recipes", "GET", "/api/recipes", None),
        ("check", "GET", f"/api/recipes/{RECIPE['slug']}/check", None),
        ("check scaled", "GET", f"/api/recipes/{RECIPE['slug']}/check?servings=8", None),
        ("shopping lists", "GET", "/api/shopping-lists", None),
        ("shortfall", "POST", f"/api/recipes/{RECIPE['slug']}/shortfall", {"servings": 8}),
        ("list food", "POST", f"/api/foods/{eggs}/shopping-list", {}),
        ("list ingredient", "POST", f"/api/recipes/{RECIPE['slug']}/shopping-list", {"food_id": butter}),
        ("on the list", "GET", "/api/shopping-list", None),
        ("cooked", "POST", f"/api/recipes/{RECIPE['slug']}/cooked", {}),
        ("cooked recent", "GET", "/api/cooked/recent", None),
        ("put-away list", "GET", "/api/put-away", None),
        ("put-away confirm", "POST", "/api/put-away",
         {"items": [{"item_id": "item-flour", "amount_text": "1 bag"}, {"item_id": "item-milk", "skip": True}]}),
        ("put-away after", "GET", "/api/put-away", None),
        ("unit-problems", "GET", "/api/unit-problems", None),
        ("decode", "POST", "/api/barcodes/decode", photo("5000000000005")),
        ("barcode unknown", "GET", "/api/barcodes/5000000000005", None),
        ("barcode scan", "POST", "/api/barcodes/5000000000005", {"food_id": flour, "count": 2}),
        ("barcode known", "GET", "/api/barcodes/5000000000005", None),
        ("activity", "GET", "/api/activity?limit=5", None),
        ("undo", "POST", "/api/activity/10/undo", None),
        ("sync first", "POST", "/api/sync", None),
        ("sync made this", "POST", "/api/sync", None),
        ("cooked recent after sync", "GET", "/api/cooked/recent", None),
        ("sync status", "GET", "/api/sync/status", None),
        ("hook", "POST", "/api/hooks/mealie", {"anything": 1}),
        ("new food", "POST", "/api/foods", {"name": "Oat milk", "add_to_pantry": True}),
        ("existing food", "POST", "/api/foods", {"name": "flour"}),
        ("move", "POST", f"/api/foods/{butter}/move", {"name": "Unsalted butter"}),
        ("remove", "DELETE", f"/api/foods/{eggs}", None),
        ("kroger status", "GET", "/api/kroger", None),
        ("kroger order version", "GET",
         f"/api/kroger/order/version?shopping_list_id={fake.lists[0]['id']}", None),
        ("kroger connect", "POST", "/api/kroger/connect", {"origin": "https://mise.example"}),
        ("kroger stores", "GET", "/api/kroger/stores?zip=45202", None),
        ("kroger store", "PUT", "/api/kroger/store", {"store_id": "01400513"}),
        ("kroger products", "GET", "/api/kroger/products?q=flour", None),
        ("kroger order", "GET", f"/api/kroger/order?shopping_list_id={fake.lists[0]['id']}", None),
        ("kroger pick", "PUT", "/api/kroger/pick",
         {"key": f"food:{flour}", "product": {"upc": "0001111000002", "size": "5 lb"},
          "shopping_list_id": fake.lists[0]["id"]}),
        ("kroger send", "POST", "/api/kroger/order",
         {"lines": [{"name": "Flour", "upc": "0001111000002", "quantity": 1,
                     "list_items": [{"id": "item-1", "quantity": 1}]}]}),
        ("kroger disconnect", "DELETE", "/api/kroger/connection", None),
        ("list items", "GET", f"/api/shopping-lists/{fake.lists[0]['id']}/items", None),
        ("list suggest", "GET", "/api/shopping-lists/suggest?q=2%20flo", None),
        ("list add", "POST", f"/api/shopping-lists/{fake.lists[0]['id']}/items", {"text": "2 flour"}),
        ("list edit", "PUT", "/api/shopping-items/wire-item", {"amount": "3", "checked": True}),
        ("list clear checked", "DELETE", f"/api/shopping-lists/{fake.lists[0]['id']}/checked", None),
        ("list restore", "POST", f"/api/shopping-lists/{fake.lists[0]['id']}/restore", {"ids": ["wire-item"]}),
        ("list delete", "DELETE", "/api/shopping-items/wire-item", None),
    ]


def _seed_put_away(db):
    db.conn.execute(
        """INSERT INTO put_away (item_id, list_id, food_id, food_name, display, suggested_amount, suggested_text)
           VALUES ('item-flour', 'l1', ?, 'Flour', '1 bag flour', 907.18, '2 lb'),
                  ('item-milk', 'l1', NULL, '', 'milk', NULL, ''),
                  ('item-eggs', 'l1', ?, 'Egg', 'eggs', NULL, '')""",
        (FLOUR["id"], EGGS["id"]),
    )


def record(client, fake, off_fake, db) -> list[dict]:
    ids: dict[str, str] = {}
    for f in (FLOUR, BUTTER, EGGS, SALT, CUMIN):  # same placeholder for the same food every run
        normalize(f["id"], ids)
    out = []
    for label, method, path, body in scenario(client, fake, off_fake, db):
        if label == "put-away list":
            _seed_put_away(db)
        if label == "sync made this":
            fake.timeline.append({"id": "made-1", "recipeId": RECIPE["id"], "userId": "u1", "eventType": "comment",
                                  "subject": "Ryan made this", "createdAt": "2999-01-01T00:00:00+00:00",
                                  "householdId": "hh-1"})
        if label == "list items":
            fake.items = [{"id": "wire-item", "shoppingListId": fake.lists[0]["id"], "checked": False, "quantity": 1,
                           "note": "paper towels", "display": "paper towels"}]
        if label == "kroger send":
            Kroger(db, "id", "secret")._save("account", {"access_token": "user-1", "expires_at": time.time() + 900,
                                                         "refresh_token": "r", "user": "Ryan"})
        if isinstance(body, bytes):
            r = client.request(method, path, content=body, headers={"content-type": "image/png"})
        else:
            r = client.request(method, path, json=body)
        out.append({"label": label, "request": f"{method} {normalize(path, ids)}", "status": r.status_code,
                    "body": normalize(r.text, ids)})
    return out


def test_responses_match_recording(client, fake, off_fake, db):
    got = record(client, fake, off_fake, db)
    if os.environ.get("MISE_RECORD_WIRE"):
        GOLDEN.write_text(json.dumps(got, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert [g["label"] for g in got] == [w["label"] for w in want]
    for g, w in zip(got, want):
        assert g == w, f"{g['label']}: the response changed on the wire"


def test_recording_covers_every_endpoint(client):
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))
    spec = client.get("/api/openapi.json").json()
    documented = {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops}
    hit = set()
    for w in want:
        method, path = w["request"].split(" ", 1)
        path = path.split("?")[0]
        for m, p in documented:
            pattern = "^" + re.sub(r"\{[^}]+\}", "[^/]+", p) + "$"
            if m == method and re.match(pattern, path):
                hit.add((m, p))
    assert documented - hit == set()
    assert all(w["status"] == 200 for w in want), [w["label"] for w in want if w["status"] != 200]
