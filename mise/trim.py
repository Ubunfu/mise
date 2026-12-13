"""Trimming recipes added with Mealie's own "Add to shopping list" down to what you're short.

Mealie puts every ingredient of a recipe on the list, whoever adds it and from
whichever phone. Each list item keeps one reference per recipe with that
recipe's amount, so on every pass Mise looks at the amounts newly added to
unchecked items and checks just those against stock:

- enough, or a staple: the recipe's part comes off; an item left with nothing is deleted.
- short: the recipe's part is cut to what's short, rounded up the way you'd write it.
- out, can't be converted, or not linked to a food: left as Mealie added it.

Only new amounts count, so Mise never fights a person: put something back on the
list by hand, or raise its quantity, and it stays. Shortfalls Mise adds itself
are marked as seen when it adds them, and so is everything already on the lists
the first time Mise looks.

Each pass is checked against stock on its own: two recipes that each fit in
what you have, but not together, both come off.

The same food can land on the list as several items: Mealie only merges items
with the same food and unit, so "1 cup sugar" in a cake and "2 tbsp sugar" in
its topping stay apart. Mise adds up everything new for a food across those
items before checking it, then leaves one item with what's short (or none).
If any of them can't be converted, all of that food's items are left alone,
since the total isn't known.
"""

from __future__ import annotations

import logging

from .check import _check_food
from .mealie import MealieClient, MealieError
from .stock import StockService
from .units import from_base, round_up_nicely

log = logging.getLogger("mise.trim")

TOL = 1e-6
"""Mealie quantities are floats; anything smaller than this is nothing."""


def _scale(ref: dict) -> float:
    s = ref.get("recipeScale")
    return 1.0 if s is None else float(s)


def _amount(ref: dict) -> float:
    """What this recipe puts on the item, in the item's unit."""
    return float(ref.get("recipeQuantity") or 0) * _scale(ref)


def mark_seen(stock: StockService, items: list[dict]) -> None:
    """Remember the recipe amounts on these items as already looked at."""
    rows = [(r["id"], _amount(r)) for i in items for r in (i.get("recipeReferences") or []) if r.get("id")]
    if rows:
        with stock.db.tx() as conn:
            conn.executemany("INSERT OR REPLACE INTO list_recipe_ref (ref_id, amount) VALUES (?, ?)", rows)


def forget_missing(stock: StockService, items: list[dict]) -> None:
    """Drop what Mise remembers about references no longer on any list."""
    present = {r["id"] for i in items for r in (i.get("recipeReferences") or []) if r.get("id")}
    gone = [r["ref_id"] for r in stock.db.query("SELECT ref_id FROM list_recipe_ref") if r["ref_id"] not in present]
    if gone:
        with stock.db.tx() as conn:
            conn.executemany("DELETE FROM list_recipe_ref WHERE ref_id = ?", [(g,) for g in gone])


def trim(stock: StockService, mealie: MealieClient, items: list[dict], household_slug: str | None) -> dict:
    """Trim newly added recipe amounts. Returns the food names {"removed": [...], "cut": [...], "combined": [...]}."""
    seen = {r["ref_id"]: r["amount"] for r in stock.db.query("SELECT ref_id, amount FROM list_recipe_ref")}
    out: dict[str, list[str]] = {"removed": [], "cut": [], "combined": []}
    groups: dict[str, list[tuple[dict, list[tuple[dict, float]]]]] = {}
    for item in items:
        refs = item.get("recipeReferences") or []
        if item.get("checked") or not refs:
            continue
        new = [(r, _amount(r) - seen.get(r["id"], 0.0)) for r in refs if r.get("id")]
        new = [(r, d) for r, d in new if d > TOL]
        if not new:
            mark_seen(stock, [item])  # a recipe taken off or scaled down: remember the lower amount
            continue
        food = item.get("food") or {}
        food_id = food.get("id") or item.get("foodId")
        if not food_id:
            mark_seen(stock, [item])
            continue
        groups.setdefault(food_id, []).append((item, new))

    for food_id, group in groups.items():
        food = group[0][0].get("food") or {}
        result = None
        try:
            if len(group) == 1:
                item, new = group[0]
                result = _trim_item(stock, mealie, item, food_id, food, new, seen, household_slug)
            else:
                result = _trim_group(stock, mealie, food_id, food, group, seen, household_slug)
        except MealieError as e:
            if e.status != 404:  # 404: deleted in Mealie meanwhile; nothing to do
                raise
        if result is None:
            mark_seen(stock, [i for i, _ in group])
        else:
            out[result[0]].append(result[1])
    return out


def _trim_item(
    stock: StockService,
    mealie: MealieClient,
    item: dict,
    food_id: str,
    food: dict,
    new: list[tuple[dict, float]],
    seen: dict[str, float],
    household_slug: str | None,
) -> tuple[str, str] | None:
    delta = sum(d for _, d in new)
    name = food.get("name") or item.get("display") or "?"
    line = _check_food(food_id, food, [(delta, item.get("unit"), item.get("display") or name)], stock, household_slug)
    if line.status in ("enough", "staple"):
        keep = 0.0
    elif line.status == "short" and line.need_base and line.short_base is not None:
        keep = round_up_nicely(delta * line.short_base / line.need_base)
    else:
        return None
    if keep >= delta - TOL:
        return None

    remaining = float(item.get("quantity") or 0) - (delta - keep)
    if remaining <= TOL:
        mealie.delete_shopping_item(item["id"])
        return ("removed" if keep == 0 else "cut"), name

    # Shrink only the new part of each new recipe's reference, so Mealie's
    # "remove recipe" takes off what's really there.
    fraction = keep / delta
    added = {id(r): d for r, d in new}
    refs = []
    for ref in item.get("recipeReferences") or []:
        if id(ref) in added:
            target = seen.get(ref["id"], 0.0) + added[id(ref)] * fraction
            if target <= TOL:
                continue
            scale = _scale(ref) or 1.0
            ref = {**ref, "recipeQuantity": target / scale, "recipeScale": scale}
        refs.append(ref)
    updated = {**item, "quantity": remaining, "recipeReferences": refs}
    mealie.update_shopping_item(updated)
    mark_seen(stock, [updated])
    return ("removed" if keep == 0 else "cut"), name


def _without_new(item: dict, new: list[tuple[dict, float]], seen: dict[str, float], keep: float = 0.0) -> dict:
    """The item with its new recipe amounts taken off, and `keep` (in its unit) put back on them."""
    delta = sum(d for _, d in new)
    added = {id(r): d for r, d in new}
    refs = []
    for ref in item.get("recipeReferences") or []:
        if id(ref) in added:
            target = seen.get(ref["id"], 0.0) + (keep * added[id(ref)] / delta if delta else 0.0)
            if target <= TOL:
                continue
            scale = _scale(ref) or 1.0
            ref = {**ref, "recipeQuantity": target / scale, "recipeScale": scale}
        refs.append(ref)
    return {**item, "quantity": float(item.get("quantity") or 0) - delta + keep, "recipeReferences": refs}


def _save(stock: StockService, mealie: MealieClient, item: dict) -> None:
    if item["quantity"] <= TOL:
        mealie.delete_shopping_item(item["id"])
    else:
        mealie.update_shopping_item(item)
        mark_seen(stock, [item])


def _trim_group(
    stock: StockService,
    mealie: MealieClient,
    food_id: str,
    food: dict,
    group: list[tuple[dict, list[tuple[dict, float]]]],
    seen: dict[str, float],
    household_slug: str | None,
) -> tuple[str, str] | None:
    """One food on several items (cups in one, tbsp in another): check the total, keep one item."""
    name = food.get("name") or group[0][0].get("display") or "?"
    parts = [(sum(d for _, d in new), item.get("unit"), item.get("display") or name) for item, new in group]
    line = _check_food(food_id, food, parts, stock, household_slug)
    if line.status in ("enough", "staple"):
        for item, new in group:
            _save(stock, mealie, _without_new(item, new, seen))
        return "removed", name
    if line.status not in ("short", "missing") or line.short_base is None:
        return None  # can't be converted, or a have/don't food: leave them as Mealie added them

    # What's short goes on the first item, in its unit; the others lose their new amounts.
    conv = stock.settings(food_id, name).conversions
    first, first_new = group[0]
    keep = round_up_nicely(from_base(line.short_base, first.get("unit"), conv) or 0)
    if not keep:
        return None
    _save(stock, mealie, _without_new(first, first_new, seen, keep))
    for item, new in group[1:]:
        _save(stock, mealie, _without_new(item, new, seen))
    return "combined", name


def summary(result: dict) -> str | None:
    parts = []
    if result["removed"]:
        parts.append(f"Took off the shopping list, you have enough: {', '.join(result['removed'])}")
    if result["cut"]:
        parts.append(f"Cut to what you're short: {', '.join(result['cut'])}")
    if result.get("combined"):
        parts.append(f"Combined into one item with what you're short: {', '.join(result['combined'])}")
    return ". ".join(parts) or None
