"""Managing Mealie's shopping lists from Mise's List tab.

Mealie stays in charge: every change here is a change to the Mealie item, made
as the person who tapped, and the list is always read back from Mealie. Mise
keeps no copy. It only adds what Mealie doesn't know: the food's type to group
by and what's in the pantry.

An amount is written the way people say it ("3", "2 lb", "2 boxes"). A unit is
one of Mealie's when it has it. A food's own buy unit goes in the item's note
instead, the way Mise's shortfalls do, so both end up on one line and Put away
knows how much that is.
"""

from __future__ import annotations

import re
from typing import Any

from . import foodtypes, putaway
from .check import pantry_item
from .mealie import MealieClient, MealieError
from .stock import StockError, StockService
from .trim import WARNING
from .units import CONTAINERS, FoodConversions, FoodUnit, fmt_number, food_unit_for, normalize, parse_quantity
from .units import _singulars, standard_unit, unit_label, unit_names, unit_phrase

MAX_SUGGESTIONS = 6
_REF_FIELDS = ("recipeId", "recipeQuantity", "recipeScale", "recipeNote")


# ---- reading ------------------------------------------------------------------------


def _food_id(item: dict) -> str | None:
    return (item.get("food") or {}).get("id") or item.get("foodId")


def _conversions(stock: StockService, item: dict) -> FoodConversions | None:
    fid = _food_id(item)
    return stock.settings(fid, (item.get("food") or {}).get("name") or "").conversions if fid else None


def _flagged_note(stock: StockService, item: dict) -> str | None:
    """The person's own note under Mise's "can't convert" warning; None when there's no warning."""
    if not (item.get("note") or "").startswith(WARNING):
        return None
    rows = stock.db.query("SELECT note FROM unit_flag WHERE item_id = ?", (item["id"],))
    return rows[0]["note"] if rows else ""


def _own_unit(item: dict, note: str, conv: FoodConversions | None) -> FoodUnit | None:
    """The food's own unit when the note is just that ("box")."""
    return food_unit_for({"name": note}, conv) if conv and note and not item.get("unit") else None


def _in_stock(stock: StockService, food_id: str, name: str) -> str | None:
    if not stock.has_record(food_id):
        return None
    fs = stock.food_stock(food_id, name).to_dict()
    if fs["tracking"] == "staple":
        return "staple"
    if not fs["have"]:
        return None
    return f"have {fs['display']}" if fs["tracking"] == "quantity" else "have it"


def view(stock: StockService, items: list[dict], list_id: str) -> dict[str, Any]:
    """One list, for the List tab: what's still to buy in food type order, then what's checked off, newest first."""
    picked = stock.food_types()
    order = foodtypes.ordered(picked.values())
    todo, done = [], []
    for item in items:
        if item.get("shoppingListId") != list_id:
            continue
        food = item.get("food") or {}
        food_id = _food_id(item)
        flagged = _flagged_note(stock, item)
        note = ((item.get("note") or "") if flagged is None else flagged).strip()
        qty = float(item.get("quantity") or 0)
        own = _own_unit(item, note, _conversions(stock, item))
        if own:
            amount, note = unit_phrase(qty or 1, own.name, own.plural), ""
        else:
            amount = f"{fmt_number(qty)} {unit_label(item.get('unit'))}".strip() if qty else ""
        name = food.get("name") or note or item.get("display") or ""
        (done if item.get("checked") else todo).append((item, {
            "id": item["id"],
            "name": name,
            "food_id": food_id,
            "amount": amount,
            "note": note if food_id else "",
            "checked": bool(item.get("checked")),
            "food_type": (picked.get(food_id) or foodtypes.guess(name)) if food_id else foodtypes.guess(name),
            "in_stock": _in_stock(stock, food_id, name) if food_id else None,
            "warning": flagged is not None,
        }))
    todo.sort(key=lambda x: (order.index(x[1]["food_type"]) if x[1]["food_type"] in order else len(order),
                             x[1]["name"].lower()))
    done.sort(key=lambda x: x[0].get("updatedAt") or "", reverse=True)
    return {"items": [v for _, v in todo], "checked": [v for _, v in done]}


# ---- understanding what was typed -------------------------------------------------------


def _find_unit(name: str, units: list[dict]) -> dict | None:
    """The Mealie unit called this, by any of its names."""
    wanted = {n for n in (normalize(name), *_singulars(normalize(name))) if n}
    return next((u for u in units if wanted & set(unit_names(u))), None)


def _is_unit(word: str, units: list[dict]) -> bool:
    names = [normalize(word), *_singulars(normalize(word))]
    return any(standard_unit(n) or n in CONTAINERS or n == "bag" for n in names) or _find_unit(word, units) is not None


_LEADING = re.compile(r"^((?:\d+\s+\d+\s*/\s*\d+|\d+\s*/\s*\d+|\d*[.,]?\d+(?:\s*[½⅓⅔¼¾⅛])?|[½⅓⅔¼¾⅛])(?:\s*[x×](?=\s))?)(.*)$")


def splits(text: str, units: list[dict]) -> list[tuple[str, str]]:
    """Ways to read "2 lb onions" as (amount, name): the least in the amount first.

    Always ends with some name left, and starts with the whole text as the name when there's no number.
    """
    text = " ".join(text.split())
    m = _LEADING.match(text)
    # "2% milk" and "7up" aren't amounts; "500g flour" is.
    if not m or not m[2].strip() or not (m[2][0] == " " or _is_unit(m[2].split()[0], units)):
        return [("", text)]
    words = m[2].split()
    out = [(m[1].strip(), " ".join(words))]
    for n in range(1, len(words)):
        two_words = n < len(words) - 1 and _is_unit(" ".join(words[n - 1:n + 1]), units)  # "fl oz"
        if not (_is_unit(words[n - 1], units) or two_words or (n > 1 and _is_unit(" ".join(words[n - 2:n]), units))):
            break
        rest = words[n:]
        if rest[0].lower() == "of" and len(rest) > 1:
            rest = rest[1:]
        out.append((f"{m[1].strip()} {' '.join(words[:n])}", " ".join(rest)))
    return out


def _names(food: dict) -> set[str]:
    return {(food.get(k) or "").casefold() for k in ("name", "pluralName")} - {""}


def _match_food(name: str, foods: list[dict]) -> dict | None:
    wanted = {name.casefold(), *_singulars(name.casefold())}
    return next((f for f in foods if name.casefold() in _names(f)), None) or next(
        (f for f in foods if wanted & _names(f)), None)


def suggest(text: str, foods: list[dict], units: list[dict]) -> list[dict]:
    """Foods to offer while typing, each with the amount typed so far."""
    options = splits(text, units)
    for amount, name in reversed(options):
        q = name.casefold()
        if len(q) < 2:
            continue
        hits = [f for f in foods if any(q in n for n in _names(f)) or _match_food(name, [f])]
        if hits:
            # Names that start with it, then a word that starts with it, then the rest.
            def rank(f: dict) -> tuple:
                n = (f.get("name") or "").casefold()
                return (not n.startswith(q), f" {q}" not in f" {n}", len(n), n)

            return [{"food_id": f["id"], "name": f.get("name") or "", "amount": amount}
                    for f in sorted(hits, key=rank)[:MAX_SUGGESTIONS]]
    return []


def set_amount(item: dict, text: str, conv: FoodConversions | None, units: list[dict]) -> None:
    """Write a typed amount onto a Mealie item. Leaves the note alone unless it holds the unit."""
    text = " ".join(text.split())
    note = (item.get("note") or "").strip()
    if _own_unit(item, note, conv):
        note = ""

    def put(qty: float, unit: dict | None = None, own: FoodUnit | None = None) -> None:
        if own and note:
            raise StockError(f"Mealie has no unit called “{own.name}”, so this can have that amount or a note, not both")
        item.update(quantity=qty, unit=unit, unitId=unit["id"] if unit else None, note=own.name if own else note)

    if not text:
        return put(0)
    own = conv.find(text) if conv else None
    if own:  # "5 lb bag" or "box": one of them
        return put(1, own=own)
    qty, name = parse_quantity(text) or (1.0, text)
    if qty <= 0:
        raise StockError("the amount has to be more than nothing")
    if not name:
        return put(qty)
    own = conv.find(name) if conv else None
    unit = _find_unit(name, units)
    # A buy unit goes on the way Mise's shortfalls do, so Mealie puts them on the same line.
    if own and not (unit and (note or not own.buy)):
        return put(qty, own=own)
    if unit:
        return put(qty, unit=unit)
    raise StockError(f"Mealie has no unit called “{name}”. Try a number, or a number and a unit, like 2 lb")


# ---- changing the list -------------------------------------------------------------------


def new_item(stock: StockService, client: MealieClient, list_id: str, text: str, food_id: str | None) -> tuple[dict, str]:
    """(the Mealie item for what was typed, how to say it). With ``food_id``, ``text`` is only the amount."""
    text = " ".join(text.split())
    units = client.units()
    if food_id:
        food, amount = client.food(food_id), text
    else:
        if not text:
            raise StockError("type something to add")
        foods, food, amount = client.foods(), None, ""
        for amount, name in splits(text, units):
            food = _match_food(name, foods)
            if food:
                break
    if food:
        name = food.get("name") or ""
        if not amount:
            usual = pantry_item(food["id"], name, stock, list_id)
            return usual.item, usual.text
        item = {"shoppingListId": list_id, "foodId": food["id"], "quantity": 0, "note": ""}
        try:
            set_amount(item, amount, stock.settings(food["id"], name).conversions, units)
        except StockError:  # "2 large eggs": Mealie has no unit for it, so keep the word as the note
            qty, word = parse_quantity(amount) or (1.0, amount)
            item.update(quantity=qty, note=word)
        item.pop("unit", None)
        return item, f"{name} ({amount})"
    # Not a Mealie food: a line of text, with an amount if Mealie can hold it.
    item = {"shoppingListId": list_id, "quantity": 0, "note": text}
    for amount, name in reversed(splits(text, units)):
        try:
            set_amount(typed := {**item, "note": name}, amount, None, units)
        except StockError:
            continue
        typed.pop("unit", None)
        return typed, text
    return item, text


def edit(stock: StockService, client: MealieClient, item: dict, *, amount: str | None = None, note: str | None = None,
         name: str | None = None, list_id: str | None = None, checked: bool | None = None) -> dict:
    """A Mealie item with these changes, not saved yet."""
    item = dict(item)
    flagged = _flagged_note(stock, item)
    warning = item["note"] if flagged is not None else ""
    if flagged is not None:
        item["note"] = flagged
    conv = _conversions(stock, item)
    own = _own_unit(item, (item.get("note") or "").strip(), conv)
    if note is not None:
        if own and amount is None:  # the note was holding the unit, so write the amount again without it
            amount = unit_phrase(float(item.get("quantity") or 0) or 1, own.name, own.plural)
        item["note"] = note.strip()
    if name is not None and not _food_id(item):
        if not name.strip():
            raise StockError("type a name")
        item["note"] = name.strip()
    if amount is not None:
        set_amount(item, amount, conv, client.units())
    if warning:
        with stock.db.tx() as conn:
            conn.execute("UPDATE unit_flag SET note = ? WHERE item_id = ?", (item["note"], item["id"]))
        head = warning.removesuffix(f" · {flagged}") if flagged else warning
        item["note"] = f"{head} · {item['note']}" if item["note"] else head
    if list_id is not None and list_id != item.get("shoppingListId"):
        item["shoppingListId"] = list_id
        item["recipeReferences"] = []  # the recipe is on the old list, not this one
    if checked is not None:
        item["checked"] = checked
    return item


def for_restore(item: dict) -> dict:
    """A deleted item as something Mealie can create again, with its old id."""
    keep = ("id", "shoppingListId", "checked", "position", "quantity", "note", "foodId", "unitId", "labelId", "extras")
    out = {k: item[k] for k in keep if item.get(k) is not None}
    out["foodId"] = _food_id(item)
    out["unitId"] = (item.get("unit") or {}).get("id") or item.get("unitId")
    out["recipeReferences"] = [{k: r[k] for k in _REF_FIELDS if k in r} for r in item.get("recipeReferences") or []]
    return out


def bought(stock: StockService, items: list[dict]) -> None:
    """Put checked items in the put-away tray now, before they can disappear from the list."""
    for item in items:
        if item.get("checked"):
            putaway.record_checked(stock, item)
    putaway.unchecked(stock, [i["id"] for i in items if not i.get("checked")])


def find(client: MealieClient, item_id: str) -> dict:
    try:
        return client.shopping_item(item_id)
    except MealieError as e:
        if e.status == 404:
            raise StockError("that's not on the list any more; someone else may have changed it") from e
        raise
