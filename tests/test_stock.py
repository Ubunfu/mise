import pytest

from mise.stock import FoodSettings, StockError

from .conftest import pkg


def qty(stock, fid):
    return stock.food_stock(fid).quantity


def test_presence_is_default(stock):
    stock.add("f1", None, "Ryan", food_name="Cumin")
    assert stock.food_stock("f1").have
    stock.use("f1", None, "Ryan")
    assert not stock.food_stock("f1").have


def test_quantity_add_use_fifo(stock):
    stock.save_settings(FoodSettings("flour", "Flour", "quantity", "g", 120), "Ryan")
    stock.add("flour", 1000, "Ryan", use_by="2027-01-01")
    stock.add("flour", 500, "Ryan", use_by="2026-12-01")
    stock.use("flour", 600, "Sam")
    items = stock.food_stock("flour").items
    # The bag expiring first was emptied first.
    assert [i["quantity"] for i in items] == [900]
    assert items[0]["use_by"] == "2027-01-01"


def test_set_total(stock):
    stock.save_settings(FoodSettings("eggs", "Eggs", "quantity", "piece"), "Ryan")
    stock.add("eggs", 12, "Ryan")
    stock.set_total("eggs", 5, "Ryan")
    assert qty(stock, "eggs") == 5
    stock.set_total("eggs", 8, "Ryan")
    assert qty(stock, "eggs") == 8


def test_undo_composes_with_later_changes(stock):
    stock.save_settings(FoodSettings("eggs", "Eggs", "quantity", "piece"), "Ryan")
    stock.add("eggs", 12, "Ryan")
    wrong = stock.use("eggs", 6, "Ryan")  # mistaken deduction
    stock.use("eggs", 2, "Sam")           # real use afterwards
    assert qty(stock, "eggs") == 4
    stock.undo(wrong["id"], "Ryan")
    assert qty(stock, "eggs") == 10
    with pytest.raises(StockError):
        stock.undo(wrong["id"], "Ryan")


def test_undo_restores_deleted_package(stock):
    stock.save_settings(FoodSettings("milk", "Milk", "quantity", "ml"), "Ryan")
    stock.add("milk", 1000, "Ryan", use_by="2026-12-01")
    ev = stock.use("milk", 1000, "Ryan")
    assert stock.food_stock("milk").items == []
    stock.undo(ev["id"], "Ryan")
    items = stock.food_stock("milk").items
    assert items[0]["quantity"] == 1000 and items[0]["use_by"] == "2026-12-01"


def test_undo_add(stock):
    stock.save_settings(FoodSettings("rice", "Rice", "quantity", "g"), "Ryan")
    ev = stock.add("rice", 900, "Ryan")
    stock.use("rice", 100, "Ryan")
    stock.undo(ev["id"], "Ryan")
    assert qty(stock, "rice") == 0


def test_staples_are_not_counted(stock):
    stock.save_settings(FoodSettings("salt", "Salt", "staple"), "Ryan")
    assert stock.food_stock("salt").have
    with pytest.raises(StockError):
        stock.use("salt", 1, "Ryan")


def test_switch_presence_to_quantity_uses_package(stock):
    stock.add("butter", None, "Ryan", food_name="Butter")
    stock.save_settings(FoodSettings("butter", "Butter", "quantity", "g", units=[pkg("package", 454, "g")]), "Ryan")
    assert qty(stock, "butter") == pytest.approx(454)
    stock.save_settings(FoodSettings("butter", "Butter", "presence"), "Ryan")
    assert stock.food_stock("butter").have


def test_activity_feed(stock):
    stock.add("x", None, "Ryan", food_name="Basil")
    stock.use("x", None, "Sam")
    feed = stock.activity()
    assert [e["user"] for e in feed] == ["Sam", "Ryan"]
    assert feed[0]["can_undo"]


def test_common_food_defaults(stock):
    s = stock.settings("f", "Flour")
    assert s.conversions.grams_per_cup == 120
    s2 = stock.settings("e", "Eggs")
    assert s2.conversions.grams_per_piece == 50


def test_unwritable_data_dir_gives_clear_error(tmp_path):
    import os

    from mise.db import Database, DataDirError

    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    if os.access(ro, os.W_OK):  # running as root: permissions aren't enforced
        pytest.skip("root ignores folder permissions")
    with pytest.raises(DataDirError, match="chown"):
        Database(str(ro / "mise.db"))
