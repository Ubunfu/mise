"""Have / need / short for one recipe, and the shopping items for its shortfall."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any

from .stock import EPS, StockService
from .units import (
    from_base,
    normalize,
    round_up_nicely,
    to_base,
    unit_label,
    why_unconvertible,
)


@dataclass
class Line:
    food_id: str | None
    food_name: str
    status: str
    """enough, short, missing, staple, cant_check"""
    tracking: str | None = None
    reason: str = ""
    need_text: str = ""
    have_text: str = ""
    short_text: str = ""
    # in the food's base unit, for quantity foods
    need_base: float | None = None
    have_base: float | None = None
    short_base: float | None = None
    # what the recipe asked for, scaled, summed across the recipe
    quantity: float = 0
    unit: dict | None = None
    ingredients: list[str] = field(default_factory=list)
    source: str = "mise"
    """mise, or mealie when the on-hand answer came from Mealie's own flag"""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RecipeCheck:
    recipe_id: str
    slug: str
    name: str
    servings: float
    recipe_servings: float
    scale: float
    lines: list[Line]

    @property
    def counts(self) -> dict[str, int]:
        c: dict[str, int] = {}
        for line in self.lines:
            c[line.status] = c.get(line.status, 0) + 1
        return c

    @property
    def ready(self) -> bool:
        return not any(line.status in ("short", "missing") for line in self.lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "recipe_id": self.recipe_id,
            "slug": self.slug,
            "name": self.name,
            "servings": self.servings,
            "recipe_servings": self.recipe_servings,
            "scale": self.scale,
            "ready": self.ready,
            "counts": self.counts,
            "lines": [line.to_dict() for line in self.lines],
        }


def _fmt(q: float) -> str:
    if abs(q - round(q)) < 0.01:
        return str(int(round(q)))
    return f"{q:.2f}".rstrip("0").rstrip(".")


def _with_unit(q: float, unit: dict | None) -> str:
    label = unit_label(unit)
    return f"{_fmt(q)} {label}".strip()


def check_recipe(
    recipe: dict,
    stock: StockService,
    *,
    servings: float | None = None,
    household_slug: str | None = None,
) -> RecipeCheck:
    recipe_servings = float(recipe.get("recipeServings") or recipe.get("recipeYieldQuantity") or 0)
    if servings and recipe_servings:
        scale = servings / recipe_servings
    else:
        scale = 1.0
        servings = recipe_servings or None

    # Group ingredients by food so "butter" in the crust and the filling count together.
    groups: dict[str, dict] = {}
    unlinked: list[Line] = []
    for ing in recipe.get("recipeIngredient") or []:
        text = ing.get("display") or ing.get("note") or ing.get("originalText") or ""
        if ing.get("referencedRecipe"):
            unlinked.append(Line(None, text, "cant_check", reason="uses another recipe", ingredients=[text]))
            continue
        food = ing.get("food")
        if not food or not food.get("id"):
            if text.strip():
                unlinked.append(
                    Line(None, text, "cant_check", reason="not linked to a Mealie food; run the ingredient parser",
                         ingredients=[text])
                )
            continue
        g = groups.setdefault(food["id"], {"food": food, "parts": []})
        g["parts"].append(((ing.get("quantity") or 0) * scale, ing.get("unit"), text))

    # Learn which units recipes use for each food, for its settings screen.
    stock.note_recipe_units(
        recipe.get("id", ""),
        [(fid, normalize((p[1] or {}).get("name"))) for fid, g in groups.items() for p in g["parts"] if p[0]],
    )

    lines: list[Line] = []
    for food_id, g in groups.items():
        food = g["food"]
        lines.append(_check_food(food_id, food, g["parts"], stock, household_slug))

    order = {"missing": 0, "short": 1, "cant_check": 2, "enough": 3, "staple": 4}
    lines.sort(key=lambda line: (order.get(line.status, 9), line.food_name.lower()))
    lines += unlinked
    return RecipeCheck(
        recipe_id=recipe.get("id", ""),
        slug=recipe.get("slug", ""),
        name=recipe.get("name", ""),
        servings=servings or 0,
        recipe_servings=recipe_servings,
        scale=scale,
        lines=lines,
    )


def _check_food(food_id: str, food: dict, parts: list, stock: StockService, household_slug: str | None) -> Line:
    name = food.get("name") or "?"
    settings = stock.settings(food_id, name)
    texts = [p[2] for p in parts]
    first_unit = next((p[1] for p in parts if p[1]), None)
    line = Line(food_id, name, "enough", tracking=settings.tracking, ingredients=texts, unit=first_unit)

    if settings.tracking == "staple":
        line.status = "staple"
        line.have_text = "always have"
        return line

    if settings.tracking == "presence":
        if stock.has_record(food_id):
            have = stock.food_stock(food_id, name).have
        else:
            # Nothing recorded in Mise yet: trust Mealie's own on-hand flag.
            have = bool(household_slug) and household_slug in (food.get("householdsWithIngredientFood") or [])
            line.source = "mealie"
        line.status = "enough" if have else "missing"
        line.have_text = "have" if have else "out"
        same_unit = all((p[1] or {}).get("id") == (first_unit or {}).get("id") for p in parts)
        if same_unit:
            line.quantity = sum(p[0] for p in parts)
            line.need_text = _with_unit(line.quantity, first_unit) if line.quantity else ""
        else:
            line.need_text = ", ".join(texts)
        return line

    # Quantity-tracked: convert each part to the food's base unit.
    conv = settings.conversions
    need = 0.0
    for qty, unit, text in parts:
        if not qty:
            continue  # "salt, to taste": nothing to subtract
        b = to_base(qty, unit, conv)
        if b is None:
            line.status = "cant_check"
            line.reason = why_unconvertible(unit, conv, name)
            line.need_text = ", ".join(texts)
            line.have_text = settings.fmt(stock.food_stock(food_id, name).quantity or 0)
            return line
        need += b

    have = stock.food_stock(food_id, name).quantity or 0
    short = max(0.0, need - have)
    line.need_base, line.have_base, line.short_base = need, have, short
    line.status = "short" if short > EPS else "enough"
    if have <= EPS and need > EPS:
        line.status = "missing"

    # Show amounts in the recipe's unit when there is one, else what the food is counted in.
    if first_unit and from_base(1, first_unit, conv):
        line.quantity = from_base(need, first_unit, conv) or 0
        line.need_text = _with_unit(line.quantity, first_unit)
        line.have_text = _with_unit(from_base(have, first_unit, conv) or 0, first_unit)
        line.short_text = _with_unit(from_base(short, first_unit, conv) or 0, first_unit) if short > EPS else ""
    else:
        line.quantity = need if settings.base_unit == "piece" else 0
        line.need_text = settings.fmt(need)
        line.have_text = settings.fmt(have)
        line.short_text = settings.fmt(short) if short > EPS else ""
    return line


def shortfall_items(check: RecipeCheck, stock: StockService, shopping_list_id: str) -> list[dict]:
    """Mealie shopping-list items for what the recipe is short, rounded up to what you'd buy."""
    items = []
    for line in check.lines:
        if line.status not in ("short", "missing") or not line.food_id:
            continue
        settings = stock.settings(line.food_id, line.food_name)
        item: dict[str, Any] = {
            "shoppingListId": shopping_list_id,
            "foodId": line.food_id,
            "quantity": 1,
            "note": "",
        }
        if check.recipe_id:
            item["recipeReferences"] = [
                {"recipeId": check.recipe_id, "recipeQuantity": 1, "recipeScale": 1}
            ]
        if settings.tracking == "quantity" and line.short_base:
            if settings.package_amount:
                # 0.6 c flour becomes "flour, 1 × 5 lb bag": always whole packages of the usual size.
                item["quantity"] = math.ceil(line.short_base / settings.package_amount - EPS)
                item["note"] = settings.package_label or settings.fmt(settings.package_amount)
            elif line.unit and from_base(1, line.unit, settings.conversions):
                amount = from_base(line.short_base, line.unit, settings.conversions) or 0
                item["quantity"] = round_up_nicely(amount)
                item["unitId"] = line.unit.get("id")
            else:
                item["quantity"] = round_up_nicely(line.short_base) if settings.base_unit == "piece" else 1
                if settings.base_unit != "piece":
                    item["note"] = settings.fmt(round_up_nicely(line.short_base))
        else:
            # Have/don't food: ask for what the recipe uses, or one package.
            if settings.package_label:
                item["note"] = settings.package_label
            elif line.quantity and line.unit:
                item["quantity"] = round_up_nicely(line.quantity)
                item["unitId"] = line.unit.get("id")
            elif line.quantity:
                item["quantity"] = math.ceil(line.quantity - EPS)
        items.append(item)
    return items
