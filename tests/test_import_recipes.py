"""scripts/import_recipes.py against a fake Mealie."""

from __future__ import annotations

import datetime as dt
import importlib.util
import pathlib
import re
import sys
import uuid

import openpyxl
import pytest

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "import_recipes.py"
spec = importlib.util.spec_from_file_location("import_recipes", SCRIPT)
imp = importlib.util.module_from_spec(spec)
sys.modules["import_recipes"] = imp
spec.loader.exec_module(imp)

PURRITO_BODY = """Chicken
4 chicken breast
2 cans red kidney beans

Cheese sauce
1/2c low fat milk
1 pinch fairy dust

1. Put chicken and beans in a crock pot.
2. Blend the milk.
"""


@pytest.fixture
def xlsx(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Veggie"
    ws.append(["Recipe Name", "Picture", "Angela Rating", "Ryan Rating", "Ryan Notes", "Ang Notes"])
    ws.append(["Potato Curry", None, "10/10", "8/10", "So good.", "Spicy!"])
    ws["A2"].hyperlink = "https://tasty.co/recipe/potato-curry?fbclid=abc123"
    ws.append(["Blocked Site Melts", None, None, None, None, None])
    ws["A3"].hyperlink = "https://blocked.example/melts/"
    ws.append(["Already There", None, None, None, None, None])
    ws["A4"].hyperlink = "https://www.old.example/thing"
    ws.append(["Grilly Cheese", "1. Butter bread.\n2. Grill it.", None, None, None, None])
    ws2 = wb.create_sheet("Chickens")
    ws2.append(["Recipe Name", "Picture", "Angela Rating", "Ryan Rating", "Ryan Notes", "Ang Notes"])
    # Excel turned "8/10" and "9/10" into dates.
    ws2.append(["Purritos", None, dt.datetime(2025, 8, 10), dt.datetime(2025, 9, 10), "Works as a dip.", None])
    ws2.append([None, None, None, None, PURRITO_BODY, None])  # continues the recipe above
    ws2.append(["Chicken Breast", "https://a.example/one", "https://b.example/two", None, None, None])
    path = tmp_path / "recipes.xlsx"
    wb.save(path)
    return str(path)


class FakeMealie:
    """Just enough of Mealie v3.31's API for the importer."""

    def __init__(self):
        self.recipes: dict[str, dict] = {
            "already": {"id": "r0", "slug": "already", "name": "Something else", "orgURL": "http://old.example/thing/"}
        }
        self.foods = {"chicken breast": {"id": "f1", "name": "chicken breast"},
                      "milk": {"id": "f2", "name": "milk"},
                      "kidney bean": {"id": "f3", "name": "kidney bean"}}
        self.units = {"cup": {"id": "u1", "name": "cup"}}
        self.organizers = {"categories": [], "tags": []}
        self.ratings: dict[str, float] = {}
        self.calls: list[tuple[str, str]] = []

    def _new(self, name, **extra):
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        self.recipes[slug] = {"id": str(uuid.uuid4()), "slug": slug, "name": name, "orgURL": None,
                              "recipeCategory": [], "tags": [], "notes": [], "recipeIngredient": [],
                              "recipeInstructions": [], **extra}
        return slug

    def __call__(self, method, path, body):
        self.calls.append((method, path))
        path, _, _query = path.partition("?")
        if (method, path) == ("GET", "/users/self"):
            return {"id": "me", "fullName": "Ryan"}
        if (method, path) == ("GET", "/recipes"):
            return {"items": list(self.recipes.values())}
        if (method, path) == ("POST", "/recipes/create/url"):
            if "blocked" in body["url"]:
                raise imp.MealieError("POST /recipes/create/url: Mealie said 400: couldn't scrape")
            return self._new("Site Title " + body["url"][-6:], orgURL=body["url"], recipeIngredient=[
                {"note": "1 cup milk", "originalText": "1 cup milk", "referenceId": "ref1"},
                {"note": "a dash of love", "referenceId": "ref2"},
            ], recipeInstructions=[{"text": "Cook."}])
        if (method, path) == ("POST", "/recipes"):
            return self._new(body["name"])
        if method == "GET" and path.startswith("/organizers/"):
            return {"items": self.organizers[path.split("/")[2]]}
        if method == "POST" and path.startswith("/organizers/"):
            item = {"id": str(uuid.uuid4()), "name": body["name"], "slug": body["name"].lower().replace(" ", "-")}
            self.organizers[path.split("/")[2]].append(item)
            return item
        if method == "GET" and path.startswith("/recipes/"):
            return dict(self.recipes[path.split("/")[2]])
        if method == "PATCH" and path.startswith("/recipes/"):
            slug = path.split("/")[2]
            assert body["slug"] == slug
            self.recipes[slug].update(body)
            return self.recipes[slug]
        if (method, path) == ("POST", "/parser/ingredients"):
            return [self._parse(line) for line in body["ingredients"]]
        if method == "POST" and "/ratings/" in path:
            self.ratings[path.split("/")[-1]] = body["rating"]
            return None
        raise AssertionError(f"unexpected {method} {path}")

    def _parse(self, line):
        m = re.match(r"^([\d/.]+)\s*(cup|c|cans?)?\s+(.*)$", line)
        if not m:
            return {"ingredient": {"food": {"name": line}, "note": ""}}
        qty, unit, rest = m.groups()
        unit_obj = None
        if unit in ("cup", "c"):
            unit_obj = self.units["cup"]
        elif unit:
            unit_obj = {"name": unit}  # not in Mealie: no id
        rest = rest.removeprefix("low fat ").removeprefix("red ")
        food = self.foods.get(rest.removesuffix("s")) or self.foods.get(rest) or {"name": rest}
        q = eval(qty) if "/" in qty else float(qty)  # test data only
        return {"ingredient": {"quantity": q, "unit": unit_obj, "food": food, "note": ""}}


def run(xlsx, fake, *args, monkeypatch, capsys):
    monkeypatch.setenv("MEALIE_TOKEN", "t")
    code = imp.main([xlsx, "--url", "https://nas.example.ts.net:8444", *args], transport=fake)
    return code, capsys.readouterr().out


def test_reads_the_sheet_quirks(xlsx):
    recipes = {r.name: r for r in imp.read_spreadsheet(xlsx)}
    curry = recipes["Potato Curry"]
    assert curry.category == "Vegetarian"
    assert curry.url == "https://tasty.co/recipe/potato-curry"  # fbclid gone
    assert curry.ratings == {"Angela Rating": "10/10", "Ryan Rating": "8/10"}
    assert curry.notes == [("Ryan Notes", "So good."), ("Ang Notes", "Spicy!")]
    purritos = recipes["Purritos"]
    assert purritos.ratings == {"Angela Rating": "8/10", "Ryan Rating": "9/10"}  # dates undone
    assert purritos.notes == [("Ryan Notes", "Works as a dip.")]
    assert purritos.body.startswith("Chicken")
    assert recipes["Grilly Cheese"].body.startswith("1. Butter")
    assert recipes["Chicken Breast"].urls == ["https://a.example/one", "https://b.example/two"]


def test_parse_body_sections_and_steps():
    ings, steps = imp.parse_body(PURRITO_BODY)
    assert [i["note"] for i in ings] == ["4 chicken breast", "2 cans red kidney beans", "1/2c low fat milk",
                                         "1 pinch fairy dust"]
    assert ings[0]["title"] == "Chicken" and ings[2]["title"] == "Cheese sauce" and "title" not in ings[1]
    assert [s["text"] for s in steps] == ["Put chicken and beans in a crock pot.", "Blend the milk."]


def test_stars():
    assert imp.stars("8/10") == 4.0
    assert imp.stars("7.5/10") == 4.0  # 3.75 -> nearest half star
    assert imp.stars("11/10") == 5.0
    assert imp.stars("great") is None


def test_dry_run_changes_nothing(xlsx, monkeypatch, capsys):
    fake = FakeMealie()
    code, out = run(xlsx, fake, "--dry-run", monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0
    assert all(m == "GET" for m, _ in fake.calls)
    assert "skip  Already There" in out
    assert "would add 5" in out


def test_limit(xlsx, monkeypatch, capsys):
    fake = FakeMealie()
    _, out = run(xlsx, fake, "--limit", "1", monkeypatch=monkeypatch, capsys=capsys)
    assert len(fake.recipes) == 2
    assert "Stopped at --limit 1" in out


def test_import_then_rerun_skips_everything(xlsx, monkeypatch, capsys):
    fake = FakeMealie()
    code, out = run(xlsx, fake, "--rate-from", "Ryan Rating", monkeypatch=monkeypatch, capsys=capsys)
    assert code == 0, out
    by_name = {r["name"]: r for r in fake.recipes.values()}

    curry = by_name["Potato Curry"]  # spreadsheet name kept over the site's title
    assert [c["name"] for c in curry["recipeCategory"]] == ["Vegetarian"]
    assert [n["title"] for n in curry["notes"]] == ["Ryan Notes", "Ang Notes", "Ratings"]
    milk, love = curry["recipeIngredient"]
    assert milk["food"]["id"] == "f2" and milk["unit"]["id"] == "u1" and milk["quantity"] == 1
    assert milk["referenceId"] == "ref1" and milk["originalText"] == "1 cup milk"
    assert love == {"note": "a dash of love", "referenceId": "ref2"}  # no match: left as it was
    assert fake.ratings[curry["slug"]] == 4.0

    blocked = by_name["Blocked Site Melts"]
    assert blocked["orgURL"] == "https://blocked.example/melts/"
    assert [t["name"] for t in blocked["tags"]] == ["Needs details"]
    assert "couldn't read the page" in out

    purritos = by_name["Purritos"]
    assert [c["name"] for c in purritos["recipeCategory"]] == ["Chicken"]
    ings = purritos["recipeIngredient"]
    assert ings[0]["food"]["id"] == "f1" and ings[0]["title"] == "Chicken"
    assert "food" not in ings[1]  # "cans" isn't a Mealie unit, so not linked
    assert ings[2]["food"]["id"] == "f2" and ings[2]["title"] == "Cheese sauce"
    assert len(purritos["recipeInstructions"]) == 2
    assert fake.ratings[purritos["slug"]] == 4.5

    grilly = by_name["Grilly Cheese"]
    assert grilly["tags"] == [] and len(grilly["recipeInstructions"]) == 2

    breast = by_name["Chicken Breast"]
    assert breast["notes"][-1] == {"title": "Other sources", "text": "https://b.example/two"}

    # One Vegetarian category, made once and reused.
    assert [c["name"] for c in fake.organizers["categories"]] == ["Vegetarian", "Chicken"]

    count = len(fake.recipes)
    fake.calls.clear()
    code, out = run(xlsx, fake, monkeypatch=monkeypatch, capsys=capsys)
    assert len(fake.recipes) == count
    assert all(m == "GET" for m, _ in fake.calls)
    assert "added 0, skipped 6" in out
