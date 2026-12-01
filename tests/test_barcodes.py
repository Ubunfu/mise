"""Barcode scanning: reading photos, Open Food Facts lookups, remembering products."""

import io

import pytest
import zxingcpp
from PIL import Image

from mise import barcodes
from mise.barcodes import BarcodeError, clean_code, guess_foods, package_text
from mise.stock import FoodSettings

from .conftest import EGGS, FLOUR, SALT, TOMATOES, food

SPAGHETTI = food("Spaghetti")
PASTA = food("Pasta")
CODE = "8076800195057"  # a 500 g pack of spaghetti


def photo(code: str, fmt=zxingcpp.BarcodeFormat.EAN13, rotate=0) -> bytes:
    """A JPEG 'photo' of a barcode, like a phone would send."""
    bc = zxingcpp.create_barcode(code, fmt)
    img = Image.fromarray(_array(zxingcpp.write_barcode_to_image(bc, scale=6, add_quiet_zones=True)))
    canvas = Image.new("L", (img.width + 400, img.height + 300), 255)
    canvas.paste(img, (200, 150))
    if rotate:
        canvas = canvas.rotate(rotate, expand=True, fillcolor=255)
    buf = io.BytesIO()
    canvas.convert("RGB").save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _array(zimg):
    import numpy as np

    return np.asarray(zimg)


# ---- pure helpers -------------------------------------------------------------


def test_clean_code():
    assert clean_code(" 8076 8001 95057 ") == CODE
    assert clean_code("012000001086") == "0012000001086"  # UPC-A as EAN-13
    with pytest.raises(BarcodeError):
        clean_code("12")


@pytest.mark.parametrize(
    "product,expected",
    [
        ({"product_quantity": 500, "product_quantity_unit": "g", "quantity": "500 g"}, "500 g"),
        ({"product_quantity": "1.5", "product_quantity_unit": "l"}, "1.5 l"),
        ({"quantity": "2 lb"}, "2 lb"),
        ({"quantity": "6 x 100 g"}, "600 g"),
        ({"quantity": "12 × 33 cl"}, "3.96 l"),
        ({"quantity": "12 eggs"}, "12"),
        ({"quantity": "family size"}, ""),
        ({}, ""),
    ],
)
def test_package_text(product, expected):
    assert package_text(product) == expected


def test_guess_foods_prefers_longest_whole_word_match():
    foods = [SPAGHETTI, PASTA, SALT, food("Spaghetti sauce"), food("Ham")]
    got = guess_foods("Barilla Spaghetti n.5 pasta", foods)
    assert [f["name"] for f in got] == ["Spaghetti", "Pasta"]
    assert guess_foods("Hamburger buns", foods) == []  # "ham" is not a whole word here


# ---- reading photos -------------------------------------------------------------


def test_decode_photo():
    assert barcodes.decode_image(photo(CODE)) == [CODE]


def test_decode_rotated_upc_photo():
    assert barcodes.decode_image(photo("012000001086", zxingcpp.BarcodeFormat.UPCA, rotate=90)) == ["0012000001086"]


def test_decode_photo_without_barcode():
    buf = io.BytesIO()
    Image.new("RGB", (400, 300), "white").save(buf, "JPEG")
    assert barcodes.decode_image(buf.getvalue()) == []


def test_decode_rejects_non_image():
    with pytest.raises(BarcodeError):
        barcodes.decode_image(b"not a photo")


def test_decode_api(client):
    r = client.post("/api/barcodes/decode", content=photo(CODE), headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 200, r.text
    assert r.json() == {"codes": [CODE]}


# ---- lookups and scanning through the API ------------------------------------------


@pytest.fixture
def spaghetti(fake, off_fake, stock):
    fake.foods.append(SPAGHETTI)
    off_fake.products[CODE] = {
        "product_name": "Spaghetti n.5",
        "brands": "Barilla,Barilla Group",
        "quantity": "500 g",
        "product_quantity": 500,
        "product_quantity_unit": "g",
    }
    stock.save_settings(FoodSettings(SPAGHETTI["id"], "Spaghetti", "quantity", "g"), "test")
    return SPAGHETTI


def test_first_scan_asks_with_guess_then_remembers(client, spaghetti, off_fake, stock):
    r = client.get(f"/api/barcodes/{CODE}").json()
    assert r["found"] and not r["matched"]
    assert r["product_name"] == "Spaghetti n.5" and r["brand"] == "Barilla"
    assert r["package_text"] == "500 g"
    assert r["suggestions"][0]["id"] == spaghetti["id"]

    r = client.post(f"/api/barcodes/{CODE}", json={"food_id": spaghetti["id"], "package_text": "500 g", "count": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["event"]["summary"] == "Scanned 2 × Barilla Spaghetti n.5 500 g: 1 kg Spaghetti"
    assert body["stock"]["quantity"] == pytest.approx(1000)

    # Second time: known, no new Open Food Facts call, amount ready to use.
    r = client.get(f"/api/barcodes/{CODE}").json()
    assert r["matched"] and r["food_id"] == spaghetti["id"] and r["amount"] == pytest.approx(500)
    assert off_fake.calls == [CODE]


def test_scan_is_one_undo(client, spaghetti):
    ev = client.post(f"/api/barcodes/{CODE}", json={"food_id": spaghetti["id"], "package_text": "500 g"}).json()["event"]
    client.post(f"/api/activity/{ev['id']}/undo")
    assert client.get(f"/api/foods/{spaghetti['id']}").json()["stock"]["quantity"] == pytest.approx(0)


def test_package_converts_to_food_unit(client, fake, off_fake, stock):
    stock.save_settings(FoodSettings(FLOUR["id"], "Flour", "quantity", "g"), "test")
    off_fake.products["5000000000001"] = {"product_name": "Plain flour", "quantity": "2 lb"}
    r = client.get("/api/barcodes/5000000000001").json()
    assert r["package_text"] == "2 lb" and r["suggestions"][0]["id"] == FLOUR["id"]
    body = client.post("/api/barcodes/5000000000001", json={"food_id": FLOUR["id"], "package_text": "2 lb"}).json()
    assert body["stock"]["quantity"] == pytest.approx(907.18, rel=1e-3)


def test_eggs_counted_in_pieces(client, off_fake, stock):
    stock.save_settings(FoodSettings(EGGS["id"], "Egg", "quantity", "piece"), "test")
    off_fake.products["5000000000002"] = {"product_name": "Free range eggs", "quantity": "12 eggs"}
    r = client.get("/api/barcodes/5000000000002").json()
    assert r["package_text"] == "12" and r["suggestions"][0]["id"] == EGGS["id"]
    body = client.post("/api/barcodes/5000000000002", json={"food_id": EGGS["id"], "package_text": "12"}).json()
    assert body["stock"]["quantity"] == 12


def test_unknown_product_can_still_be_matched(client, off_fake, stock):
    stock.save_settings(FoodSettings(FLOUR["id"], "Flour", "quantity", "g"), "test")
    r = client.get("/api/barcodes/5000000000003").json()
    assert not r["found"] and not r["matched"] and r["suggestions"] == []
    # Needs a size the first time, because nothing knows it.
    r = client.post("/api/barcodes/5000000000003", json={"food_id": FLOUR["id"]})
    assert r.status_code == 400 and "how much" in r.json()["detail"]
    r = client.post("/api/barcodes/5000000000003", json={"food_id": FLOUR["id"], "package_text": "1 kg"})
    assert r.status_code == 200 and r.json()["stock"]["quantity"] == pytest.approx(1000)


def test_bad_package_text_is_a_clear_error(client, spaghetti):
    r = client.post(f"/api/barcodes/{CODE}", json={"food_id": spaghetti["id"], "package_text": "a lot"})
    assert r.status_code == 400 and "couldn't read" in r.json()["detail"]


def test_presence_food_is_marked_on_hand(client, off_fake):
    off_fake.products["5000000000004"] = {"product_name": "Chopped tomatoes", "quantity": "400 g"}
    body = client.post("/api/barcodes/5000000000004", json={"food_id": TOMATOES["id"], "package_text": "400 g"}).json()
    assert body["stock"]["have"] is True
    assert "on hand" in body["event"]["summary"]


def test_staple_is_not_counted(client, stock):
    stock.save_settings(FoodSettings(SALT["id"], "Salt", "staple"), "test")
    r = client.post("/api/barcodes/5000000000005", json={"food_id": SALT["id"], "package_text": "1 kg"})
    assert r.status_code == 400 and "staple" in r.json()["detail"]


def test_remember_only_for_put_away(client, spaghetti):
    body = client.post(f"/api/barcodes/{CODE}", json={"food_id": spaghetti["id"], "package_text": "500 g", "add": False}).json()
    assert body["event"] is None and body["stock"]["quantity"] == pytest.approx(0)
    assert body["barcode"]["matched"] and body["barcode"]["amount"] == pytest.approx(500)


def test_open_food_facts_down_still_lets_you_match(client, off_fake, stock):
    off_fake.down = True
    r = client.get("/api/barcodes/5000000000006").json()
    assert "couldn't reach Open Food Facts" in r["off_error"] and not r["matched"]
    # Not cached, so it asks again when it's back.
    off_fake.down = False
    off_fake.products["5000000000006"] = {"product_name": "Plain flour", "quantity": "1 kg"}
    assert client.get("/api/barcodes/5000000000006").json()["found"]


def test_rematch_barcode_to_another_food(client, spaghetti, fake, stock):
    fake.foods.append(PASTA)
    stock.save_settings(FoodSettings(PASTA["id"], "Pasta", "quantity", "g"), "test")
    client.get(f"/api/barcodes/{CODE}")
    client.post(f"/api/barcodes/{CODE}", json={"food_id": spaghetti["id"], "package_text": "500 g", "add": False})
    client.post(f"/api/barcodes/{CODE}", json={"food_id": PASTA["id"], "package_text": "500 g", "add": False})
    r = client.get(f"/api/barcodes/{CODE}").json()
    assert r["food_id"] == PASTA["id"] and r["product_name"] == "Spaghetti n.5"


def test_barcodes_need_sign_in(client):
    r = client.get(f"/api/barcodes/{CODE}", headers={"Authorization": ""})
    assert r.status_code == 401


def test_scan_says_when_the_food_still_needs_setting_up(client, fake, off_fake, stock):
    # Never set up: the app opens its settings after the scan, and keeps doing so until they're saved.
    off_fake.products["5000000000011"] = {"product_name": "Flour", "quantity": "2 lb"}
    body = client.post("/api/barcodes/5000000000011", json={"food_id": FLOUR["id"], "package_text": "2 lb"}).json()
    assert body["new_food"] is True
    stock.save_settings(FoodSettings(FLOUR["id"], "Flour", "quantity", "g"), "test")
    off_fake.products["5000000000012"] = {"product_name": "Flour", "quantity": "5 lb"}
    body = client.post("/api/barcodes/5000000000012", json={"food_id": FLOUR["id"], "package_text": "5 lb"}).json()
    assert body["new_food"] is False

    # Already set up before its first barcode: no need to open its settings.
    stock.save_settings(FoodSettings(EGGS["id"], "Egg", "quantity", "piece"), "test")
    off_fake.products["5000000000013"] = {"product_name": "Eggs", "quantity": "12 eggs"}
    body = client.post("/api/barcodes/5000000000013", json={"food_id": EGGS["id"], "package_text": "12"}).json()
    assert body["new_food"] is False
