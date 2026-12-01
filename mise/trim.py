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

Each recipe is checked against stock on its own: two recipes that each fit in
what you have, but not together, both come off.
"""

from __future__ import annotations

import logging

from .check import _check_food
from .mealie import MealieClient, MealieError
from .stock import StockService
from .units import round_up_nicely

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
    """Trim newly added recipe amounts. Returns the food names {"removed": [...], "cut": [...]}."""
    seen = {r["ref_id"]: r["amount"] for r in stock.db.query("SELECT ref_id, amount FROM list_recipe_ref")}
    out: dict[str, list[str]] = {"removed": [], "cut": []}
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
        result = None
        if food_id:
            try:
                result = _trim_item(stock, mealie, item, food_id, food, new, seen, household_slug)
            except MealieError as e:
                if e.status != 404:  # 404: deleted in Mealie meanwhile; nothing to do
                    raise
        if result is None:
            mark_seen(stock, [item])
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


def summary(result: dict) -> str | None:
    parts = []
    if result["removed"]:
        parts.append(f"Took off the shopping list, you have enough: {', '.join(result['removed'])}")
    if result["cut"]:
        parts.append(f"Cut to what you're short: {', '.join(result['cut'])}")
    return ". ".join(parts) or None
