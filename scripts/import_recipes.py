#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["openpyxl>=3.1"]
# ///
"""Load recipes from a spreadsheet into Mealie.

Each sheet is a category (Veggie, Chickens, ...). Each row with a "Recipe Name" is a recipe:

- A link on the name (or a URL in any cell) is the recipe's source. Mealie imports the
  ingredients, steps, servings and picture from that page, as its own "Import from URL" does.
- A cell that holds the recipe itself (numbered steps, ingredient lines above them) becomes the
  recipe's ingredients and instructions. A row with no name continues the recipe above it.
- Notes and rating columns become recipe notes. --rate-from also sets your own star rating.
- Ingredients are run through Mealie's ingredient parser, and every one that matches a food (and
  unit) already in Mealie is linked to it, so Mise can check stock for it. The rest stay as text.

A recipe whose name or source URL is already in Mealie is skipped, so it is safe to run again.
If Mealie can't read a page, the recipe is still created with its link and notes, tagged
"Needs details", so you can fill it in by hand or delete it and import it from Mealie.

Run it from a computer that can reach Mealie (on the tailnet):

    export MEALIE_URL=https://<machine>.<tailnet>.ts.net:8444
    export MEALIE_TOKEN=...        # or leave unset and paste it at the prompt
    uv run scripts/import_recipes.py "Good Recipes.xlsx" --dry-run
    uv run scripts/import_recipes.py "Good Recipes.xlsx" --limit 3
    uv run scripts/import_recipes.py "Good Recipes.xlsx"

(Without uv: pip install openpyxl, then python3 scripts/import_recipes.py ...)
"""

from __future__ import annotations

import argparse
import datetime as dt
import getpass
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

# Sheet name -> Mealie category. Sheets not listed keep their own name.
CATEGORIES = {
    "veggie": "Vegetarian",
    "fishes": "Fish",
    "chickens": "Chicken",
    "beefy": "Beef",
    "deserts": "Dessert",
    "desserts": "Dessert",
}
NEEDS_DETAILS_TAG = "Needs details"
TRACKING_PARAMS = {"fbclid", "gclid", "_pos", "_sid", "_ss"}
URL_RE = re.compile(r"https?://\S+")
STEP_RE = re.compile(r"^\s*\d+\s*[.)]\s+")
QTY_RE = re.compile(r"^\s*(\d|[½⅓⅔¼¾⅛])")


# ---------------------------------------------------------------- spreadsheet


@dataclass
class SheetRecipe:
    name: str
    sheet: str
    category: str
    urls: list[str] = field(default_factory=list)
    notes: list[tuple[str, str]] = field(default_factory=list)  # (title, text)
    ratings: dict[str, str] = field(default_factory=dict)  # column header -> "8/10"
    body: str | None = None  # the recipe itself, typed into a cell

    @property
    def url(self) -> str | None:
        return self.urls[0] if self.urls else None


def clean_url(url: str) -> str:
    """Drop Facebook/Google tracking junk so the saved source link is the real one."""
    url = url.strip().rstrip(").,;")
    parts = urllib.parse.urlsplit(url)
    query = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        if k not in TRACKING_PARAMS and not k.startswith("utm_")
    ]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def url_key(url: str | None) -> str | None:
    """Compare URLs by host and path only: http/https, www and trailing slashes don't matter."""
    if not url:
        return None
    parts = urllib.parse.urlsplit(url.strip())
    host = parts.netloc.lower().removeprefix("www.")
    return f"{host}{parts.path.rstrip('/')}".lower() or None


def name_key(name: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def rating_text(value: Any) -> str | None:
    """Ratings like 8/10. Excel turned some of them into dates (8/10 -> 10 Aug), so undo that."""
    if value is None or value == "":
        return None
    if isinstance(value, (dt.datetime, dt.date)):
        return f"{value.month}/{value.day}"
    text = str(value).strip()
    return text or None


def looks_like_recipe(text: str) -> bool:
    """A cell holding the recipe itself: at least two numbered steps."""
    return sum(1 for line in text.splitlines() if STEP_RE.match(line)) >= 2


def read_spreadsheet(path: str, sheets: list[str] | None = None) -> list[SheetRecipe]:
    import openpyxl  # imported here so --help works without it

    wb = openpyxl.load_workbook(path, data_only=True)
    recipes: list[SheetRecipe] = []
    for ws in wb.worksheets:
        if sheets and ws.title.lower() not in {s.lower() for s in sheets}:
            continue
        rows = ws.iter_rows()
        header_row = next(rows, None)
        if not header_row:
            continue
        headers = [str(c.value).strip() if c.value is not None else "" for c in header_row]
        try:
            name_col = next(i for i, h in enumerate(headers) if h.lower() in ("recipe name", "name", "recipe"))
        except StopIteration:
            print(f"  skipping sheet {ws.title!r}: no 'Recipe Name' column", file=sys.stderr)
            continue
        category = CATEGORIES.get(ws.title.strip().lower(), ws.title.strip())
        current: SheetRecipe | None = None
        for row in rows:
            name_cell = row[name_col] if name_col < len(row) else None
            name = str(name_cell.value).strip() if name_cell is not None and name_cell.value is not None else ""
            if name:
                current = SheetRecipe(name=name, sheet=ws.title, category=category)
                recipes.append(current)
            elif current is None:
                continue  # stray cells above the first recipe
            for i, cell in enumerate(row):
                header = headers[i] if i < len(headers) else ""
                if cell.hyperlink is not None and cell.hyperlink.target:
                    add_url(current, cell.hyperlink.target)
                if i == name_col or cell.value is None:
                    continue
                add_cell(current, header, cell.value)
    return recipes


def add_url(recipe: SheetRecipe, url: str) -> None:
    url = clean_url(url)
    if url_key(url) not in {url_key(u) for u in recipe.urls}:
        recipe.urls.append(url)


def add_cell(recipe: SheetRecipe, header: str, value: Any) -> None:
    h = header.lower()
    if isinstance(value, str):
        for url in URL_RE.findall(value):
            add_url(recipe, url)
        text = URL_RE.sub("", value).strip()
        if not text:
            return  # the cell was only a link
        if looks_like_recipe(text):
            recipe.body = text if recipe.body is None else recipe.body + "\n\n" + text
            return
    if "rating" in h:
        rating = rating_text(value)
        if rating:
            recipe.ratings[header] = rating
        return
    if isinstance(value, (dt.datetime, dt.date)):
        value = rating_text(value)
    text = str(value).strip()
    if text:
        recipe.notes.append((header or "Notes", text))


def parse_body(text: str) -> tuple[list[dict], list[dict]]:
    """Split a typed recipe into Mealie ingredients (with section titles) and steps."""
    ingredients: list[dict] = []
    steps: list[str] = []
    pending_title: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if STEP_RE.match(line):
            steps.append(STEP_RE.sub("", line).strip())
        elif steps:
            steps[-1] += " " + line  # a step that wrapped onto another line
        elif QTY_RE.match(line):
            ing = {"note": line, "originalText": line, "quantity": 0}
            if pending_title:
                ing["title"] = pending_title
                pending_title = None
            ingredients.append(ing)
        else:
            pending_title = line  # "Cheese sauce": a heading for the lines below it
    instructions = [{"text": s} for s in steps]
    return ingredients, instructions


# ---------------------------------------------------------------- Mealie


class MealieError(Exception):
    pass


Transport = Callable[[str, str, Any], Any]  # (method, path, json body) -> parsed JSON


class Mealie:
    def __init__(self, base_url: str, token: str, ssl_context: ssl.SSLContext | None = None,
                 transport: Transport | None = None):
        self.base = base_url.rstrip("/").removesuffix("/api") + "/api"
        self.token = token
        self.ssl = ssl_context
        self.transport = transport or self._urllib

    def _urllib(self, method: str, path: str, body: Any) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.base + path, data=data, method=method,
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json",
                     "Content-Type": "application/json"},
        )
        try:
            # Importing from a slow recipe site can take a while.
            with urllib.request.urlopen(req, timeout=180, context=self.ssl) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            try:
                parsed = json.loads(detail).get("detail", detail)
                if isinstance(parsed, dict):
                    parsed = parsed.get("message", parsed)
                detail = str(parsed)
            except (ValueError, AttributeError):
                pass
            raise MealieError(f"{method} {path}: Mealie said {e.code}: {detail[:300]}") from None
        except urllib.error.URLError as e:
            if "CERTIFICATE_VERIFY_FAILED" in str(e):
                raise MealieError(
                    f"can't trust the certificate at {self.base} ({e.reason}). Use the Tailscale "
                    "https://<machine>.<tailnet>.ts.net address, or pass --ca-file or --insecure."
                ) from None
            raise MealieError(f"can't reach Mealie at {self.base} ({e.reason})") from None
        return json.loads(raw) if raw else None

    def req(self, method: str, path: str, body: Any = None) -> Any:
        return self.transport(method, path, body)

    def me(self) -> dict:
        return self.req("GET", "/users/self")

    def all_recipes(self) -> list[dict]:
        data = self.req("GET", "/recipes?perPage=-1&page=1")
        return data.get("items", []) if isinstance(data, dict) else data

    def recipe(self, slug: str) -> dict:
        return self.req("GET", f"/recipes/{urllib.parse.quote(slug)}")

    def create_from_url(self, url: str) -> str:
        return self.req("POST", "/recipes/create/url", {"url": url, "includeTags": False})

    def create_blank(self, name: str) -> str:
        return self.req("POST", "/recipes", {"name": name})

    def patch(self, slug: str, data: dict) -> dict:
        return self.req("PATCH", f"/recipes/{urllib.parse.quote(slug)}", data)

    def parse_ingredients(self, lines: list[str]) -> list[dict]:
        return self.req("POST", "/parser/ingredients", {"parser": "nlp", "ingredients": lines})

    def organizer(self, kind: str, name: str, cache: dict[str, dict]) -> dict:
        """The category or tag with this name, made if Mealie doesn't have it yet."""
        if kind not in cache:
            data = self.req("GET", f"/organizers/{kind}?perPage=-1&page=1")
            items = data.get("items", []) if isinstance(data, dict) else data
            cache[kind] = {name_key(x["name"]): x for x in items}
        found = cache[kind].get(name_key(name))
        if found is None:
            found = self.req("POST", f"/organizers/{kind}", {"name": name})
            cache[kind][name_key(name)] = found
        return {k: found[k] for k in ("id", "name", "slug")}

    def rate(self, user_id: str, slug: str, stars: float) -> None:
        self.req("POST", f"/users/{user_id}/ratings/{urllib.parse.quote(slug)}", {"rating": stars})


# ---------------------------------------------------------------- import


def ingredient_text(ing: dict) -> str:
    return (ing.get("originalText") or ing.get("note") or ing.get("display") or "").strip()


def link_foods(mealie: Mealie, ingredients: list[dict]) -> tuple[list[dict], int, int]:
    """Link each ingredient to an existing Mealie food (and unit) when the parser finds one.

    Never creates foods or units: an ingredient the parser can't fully match stays as text,
    exactly as it was. Returns (ingredients, linked, linkable).
    """
    todo = [i for i, ing in enumerate(ingredients) if not ing.get("food") and ingredient_text(ing)]
    if not todo:
        return ingredients, 0, 0
    parsed = mealie.parse_ingredients([ingredient_text(ingredients[i]) for i in todo])
    out = list(ingredients)
    linked = 0
    for i, result in zip(todo, parsed):
        p = (result or {}).get("ingredient") or {}
        food, unit = p.get("food") or {}, p.get("unit")
        if not food.get("id") or (unit and not unit.get("id")):
            continue
        orig = ingredients[i]
        new = {
            "quantity": p.get("quantity") or 0,
            "unit": unit or None,
            "food": food,
            "note": p.get("note") or "",
            "originalText": ingredient_text(orig),
            "title": orig.get("title"),
            "display": "",
        }
        if orig.get("referenceId"):
            new["referenceId"] = orig["referenceId"]
        out[i] = new
        linked += 1
    return out, linked, len(todo)


def with_organizer(current: list[dict] | None, item: dict) -> list[dict]:
    current = [{k: c[k] for k in ("id", "name", "slug")} for c in current or []]
    return current if any(c["id"] == item["id"] for c in current) else current + [item]


def stars(rating: str | None) -> float | None:
    """'8/10' -> 4.0 stars (Mealie rates 0-5, in half stars). 11/10 counts as 5."""
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*$", rating or "")
    if not m or float(m.group(2)) == 0:
        return None
    value = float(m.group(1)) / float(m.group(2)) * 5
    return max(0.0, min(5.0, round(value * 2) / 2))


def build_notes(r: SheetRecipe) -> list[dict]:
    notes = [{"title": title, "text": text} for title, text in r.notes]
    if r.ratings:
        notes.append({"title": "Ratings", "text": "\n".join(f"{k}: {v}" for k, v in r.ratings.items())})
    if len(r.urls) > 1:
        notes.append({"title": "Other sources", "text": "\n".join(r.urls[1:])})
    return notes


def describe(r: SheetRecipe) -> str:
    bits = [f"[{r.category}]"]
    if r.url:
        bits.append(f"from {urllib.parse.urlsplit(r.url).netloc.removeprefix('www.')}")
    elif r.body:
        bits.append("typed-in recipe")
    else:
        bits.append("name only")
    if r.notes:
        bits.append(f"{len(r.notes)} note(s)")
    if r.ratings:
        bits.append("ratings " + ", ".join(r.ratings.values()))
    return " ".join(bits)


def import_one(mealie: Mealie, r: SheetRecipe, user_id: str | None, rate_from: str | None,
               link: bool, organizers: dict[str, dict]) -> str:
    """Create one recipe. Returns a one-line result."""
    slug, scraped, problems = None, False, []
    for url in r.urls:
        try:
            slug = mealie.create_from_url(url)
            scraped = True
            break
        except MealieError as e:
            problems.append(str(e))
    if slug is None:
        slug = mealie.create_blank(r.name)

    recipe = mealie.recipe(slug)
    patch: dict[str, Any] = {
        # Keep your name for it ("JA Sloppy Joes"), and keep the slug so links don't move.
        "name": r.name,
        "slug": recipe["slug"],
        "recipeCategory": with_organizer(recipe.get("recipeCategory"),
                                         mealie.organizer("categories", r.category, organizers)),
        "notes": (recipe.get("notes") or []) + build_notes(r),
    }
    if r.url and not recipe.get("orgURL"):
        patch["orgURL"] = r.url
    tags = list(recipe.get("tags") or [])
    ingredients = recipe.get("recipeIngredient") or []
    if r.body:
        typed_ings, steps = parse_body(r.body)
        if not ingredients:
            ingredients = typed_ings
        if steps and not recipe.get("recipeInstructions"):
            patch["recipeInstructions"] = steps
    if not scraped and not r.body:
        tags = with_organizer(tags, mealie.organizer("tags", NEEDS_DETAILS_TAG, organizers))
    patch["tags"] = tags
    linked = total = 0
    if ingredients:
        if link:
            ingredients, linked, total = link_foods(mealie, ingredients)
        patch["recipeIngredient"] = ingredients
    mealie.patch(recipe["slug"], patch)

    rated = ""
    if rate_from and user_id and (s := stars(r.ratings.get(rate_from))) is not None:
        mealie.rate(user_id, recipe["slug"], s)
        rated = f", rated {s:g}★"
    how = "imported" if scraped else ("typed-in" if r.body else "link only, tagged Needs details")
    foods = f", {linked}/{total} ingredients linked to foods" if total else ""
    out = f"{how}{foods}{rated}"
    if problems and not scraped:
        out += f"\n      Mealie couldn't read the page: {problems[-1]}"
    return out


def ssl_context(args: argparse.Namespace) -> ssl.SSLContext | None:
    if args.insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    if args.ca_file:
        return ssl.create_default_context(cafile=args.ca_file)
    return None


def main(argv: list[str] | None = None, transport: Transport | None = None) -> int:
    ap = argparse.ArgumentParser(description="Import recipes from a spreadsheet into Mealie.")
    ap.add_argument("spreadsheet", help="the .xlsx file")
    ap.add_argument("--url", default=os.environ.get("MEALIE_URL"),
                    help="Mealie address, e.g. https://nas.tail1234.ts.net:8444 (default: $MEALIE_URL)")
    ap.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    ap.add_argument("--limit", type=int, help="import at most this many new recipes")
    ap.add_argument("--only", help="only recipes whose name contains this text")
    ap.add_argument("--sheet", action="append", help="only this sheet (repeatable)")
    ap.add_argument("--rate-from", metavar="COLUMN",
                    help='set your own Mealie star rating from this column, e.g. "Ryan Rating"')
    ap.add_argument("--no-link-foods", action="store_true", help="leave ingredients as plain text")
    ap.add_argument("--ca-file", help="PEM certificate to trust (for a self-signed Mealie)")
    ap.add_argument("--insecure", action="store_true", help="don't check Mealie's certificate")
    args = ap.parse_args(argv)

    recipes = read_spreadsheet(args.spreadsheet, args.sheet)
    if args.only:
        recipes = [r for r in recipes if args.only.lower() in r.name.lower()]
    print(f"{len(recipes)} recipes in {os.path.basename(args.spreadsheet)}")

    if not args.url:
        ap.error("set MEALIE_URL or pass --url")
    token = os.environ.get("MEALIE_TOKEN") or getpass.getpass("Mealie API token (not shown): ").strip()
    if not token:
        ap.error("no API token")
    mealie = Mealie(args.url, token, ssl_context(args), transport)

    try:
        me = mealie.me()
        existing = mealie.all_recipes()
    except MealieError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    print(f"Signed in to Mealie as {me.get('fullName') or me.get('username')}; "
          f"it has {len(existing)} recipes.\n")
    names = {name_key(x.get("name")) for x in existing}
    urls = {url_key(x.get("orgURL")) for x in existing} - {None}

    done = skipped = failed = 0
    organizers: dict[str, dict] = {}
    for r in recipes:
        if name_key(r.name) in names or any(url_key(u) in urls for u in r.urls):
            print(f"  skip  {r.name} (already in Mealie)")
            skipped += 1
            continue
        if args.limit is not None and done >= args.limit:
            break
        if args.dry_run:
            print(f"  would add  {r.name}  {describe(r)}")
            done += 1
            continue
        print(f"  add   {r.name}  {describe(r)}", flush=True)
        try:
            print(f"      {import_one(mealie, r, me.get('id'), args.rate_from, not args.no_link_foods, organizers)}")
            done += 1
        except MealieError as e:
            print(f"      FAILED: {e}")
            failed += 1
        names.add(name_key(r.name))
        urls.update(url_key(u) for u in r.urls)

    verb = "would add" if args.dry_run else "added"
    print(f"\nDone: {verb} {done}, skipped {skipped} already in Mealie, {failed} failed.")
    if args.limit is not None and done >= args.limit:
        print(f"Stopped at --limit {args.limit}. Run again without it for the rest.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
