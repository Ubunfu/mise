"""Unit conversion.

Mise stores every tracked food in one base unit: grams, millilitres or pieces.
Recipe amounts come from Mealie in whatever unit the recipe uses, so they are
converted on the way in and out. Mass and volume convert to each other through
the food's density (grams per cup); pieces convert through grams per piece.

Mealie's seeded units carry no machine-readable standard unit, so units are
recognised by name, plural or abbreviation, or by Mealie's ``standardUnit``
field when someone has filled it in.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

BaseUnit = Literal["g", "ml", "piece"]
Kind = Literal["mass", "volume", "count"]

CUP_ML = 236.588

# name -> (kind, amount of g / ml / piece in one of this unit)
_UNITS: dict[str, tuple[Kind, float]] = {
    # mass
    "mg": ("mass", 0.001),
    "milligram": ("mass", 0.001),
    "g": ("mass", 1.0),
    "gram": ("mass", 1.0),
    "gr": ("mass", 1.0),
    "kg": ("mass", 1000.0),
    "kilogram": ("mass", 1000.0),
    "oz": ("mass", 28.3495),
    "ounce": ("mass", 28.3495),
    "lb": ("mass", 453.592),
    "lbs": ("mass", 453.592),
    "pound": ("mass", 453.592),
    # volume
    "ml": ("volume", 1.0),
    "milliliter": ("volume", 1.0),
    "millilitre": ("volume", 1.0),
    "cl": ("volume", 10.0),
    "dl": ("volume", 100.0),
    "l": ("volume", 1000.0),
    "liter": ("volume", 1000.0),
    "litre": ("volume", 1000.0),
    "tsp": ("volume", 4.92892),
    "teaspoon": ("volume", 4.92892),
    "tbsp": ("volume", 14.7868),
    "tablespoon": ("volume", 14.7868),
    "c": ("volume", CUP_ML),
    "cup": ("volume", CUP_ML),
    "fl oz": ("volume", 29.5735),
    "fluid ounce": ("volume", 29.5735),
    "fluid_ounce": ("volume", 29.5735),
    "pt": ("volume", 473.176),
    "pint": ("volume", 473.176),
    "qt": ("volume", 946.353),
    "quart": ("volume", 946.353),
    "gal": ("volume", 3785.41),
    "gallon": ("volume", 3785.41),
    # plain counts
    "": ("count", 1.0),
    "piece": ("count", 1.0),
    "pc": ("count", 1.0),
    "pcs": ("count", 1.0),
    "each": ("count", 1.0),
    "ea": ("count", 1.0),
    "whole": ("count", 1.0),
    "large": ("count", 1.0),
    "medium": ("count", 1.0),
    "small": ("count", 1.0),
    # natural pieces of a food: converted through grams per piece
    "clove": ("count", 1.0),
    "slice": ("count", 1.0),
    "stick": ("count", 1.0),
    "head": ("count", 1.0),
    "bunch": ("count", 1.0),
    "sprig": ("count", 1.0),
    "loaf": ("count", 1.0),
    "fillet": ("count", 1.0),
}

# Containers: "1 can of biscuits", "2 jars of salsa". One container is the food's
# usual package when that is set, else one piece for a food counted in pieces.
CONTAINERS: set[str] = {
    "can", "tin", "jar", "bottle", "box", "bag", "package", "pkg", "pack", "packet",
    "carton", "container", "tub", "tube", "pouch", "envelope", "block", "brick",
}

BASE_KIND: dict[BaseUnit, Kind] = {"g": "mass", "ml": "volume", "piece": "count"}

# Pre-filled conversions for common foods, matched on the Mealie food name.
# grams per cup, grams per piece
COMMON_FOODS: dict[str, tuple[float | None, float | None]] = {
    "flour": (120, None),
    "all-purpose flour": (120, None),
    "all purpose flour": (120, None),
    "bread flour": (127, None),
    "whole wheat flour": (120, None),
    "sugar": (200, None),
    "granulated sugar": (200, None),
    "white sugar": (200, None),
    "brown sugar": (220, None),
    "powdered sugar": (120, None),
    "icing sugar": (120, None),
    "rice": (185, None),
    "white rice": (185, None),
    "brown rice": (190, None),
    "rolled oats": (90, None),
    "oats": (90, None),
    "butter": (227, 113),
    "milk": (245, None),
    "water": (236.6, None),
    "heavy cream": (238, None),
    "olive oil": (216, None),
    "vegetable oil": (218, None),
    "oil": (218, None),
    "honey": (340, None),
    "maple syrup": (322, None),
    "cocoa powder": (85, None),
    "salt": (288, None),
    "kosher salt": (145, None),
    "chocolate chips": (170, None),
    "parmesan": (100, None),
    "shredded cheese": (113, None),
    "yogurt": (245, None),
    "sour cream": (230, None),
    "chicken broth": (240, None),
    "chicken stock": (240, None),
    "egg": (None, 50),
    "eggs": (None, 50),
    "onion": (None, 150),
    "yellow onion": (None, 150),
    "red onion": (None, 150),
    "garlic": (None, 5),
    "lemon": (None, 100),
    "lime": (None, 65),
    "potato": (None, 210),
    "carrot": (None, 60),
    "tomato": (None, 120),
    "banana": (None, 120),
    "apple": (None, 180),
}


def normalize(name: str | None) -> str:
    return (name or "").strip().lower().rstrip(".")


def unit_names(unit: dict | None) -> list[str]:
    """Every name a Mealie unit object goes by, most specific first."""
    if not unit:
        return [""]
    names = [
        unit.get("standardUnit"),
        unit.get("abbreviation"),
        unit.get("name"),
        unit.get("pluralName"),
        unit.get("pluralAbbreviation"),
    ]
    names += [a.get("name") for a in unit.get("aliases") or []]
    return [normalize(n) for n in names if n]


def unit_label(unit: dict | None) -> str:
    if not unit:
        return ""
    return unit.get("abbreviation") or unit.get("name") or ""


@dataclass(frozen=True)
class FoodConversions:
    base_unit: BaseUnit = "piece"
    grams_per_cup: float | None = None
    grams_per_piece: float | None = None
    unit_overrides: dict[str, float] | None = None
    """Food-specific units, e.g. {"can": 400} for a food stored in grams."""
    package_amount: float | None = None
    """The usual package, in the base unit; what one can, jar or bag is."""

    @property
    def grams_per_ml(self) -> float | None:
        return self.grams_per_cup / CUP_ML if self.grams_per_cup else None


def defaults_for(food_name: str | None) -> tuple[float | None, float | None]:
    name = normalize(food_name)
    if name in COMMON_FOODS:
        return COMMON_FOODS[name]
    if name.endswith("s") and name[:-1] in COMMON_FOODS:
        return COMMON_FOODS[name[:-1]]
    return (None, None)


def _lookup(name: str, table) -> str | None:
    """``name`` if it is in ``table``, else its singular form if that is."""
    if name in table:
        return name
    for suffix in ("es", "s"):
        if name.endswith(suffix) and name[: -len(suffix)] in table:
            return name[: -len(suffix)]
    return None


def _identify(unit: dict | None) -> tuple[Kind, float] | None:
    if unit and unit.get("standardUnit"):
        std = _UNITS.get(normalize(unit["standardUnit"]).replace("_", " ")) or _UNITS.get(
            normalize(unit["standardUnit"])
        )
        if std:
            qty = unit.get("standardQuantity") or 1.0
            return (std[0], std[1] * qty)
    for name in unit_names(unit):
        key = _lookup(name, _UNITS)
        if key is not None:
            return _UNITS[key]
    return None


def _container(unit: dict | None) -> str | None:
    if not unit or unit.get("standardUnit"):
        return None
    for name in unit_names(unit):
        key = _lookup(name, CONTAINERS)
        if key is not None:
            return key
    return None


def base_per_unit(unit: dict | None, conv: FoodConversions) -> float | None:
    """How many of the food's base unit one of ``unit`` is, or None if unknown."""
    for name in unit_names(unit):
        if conv.unit_overrides and name in conv.unit_overrides:
            return conv.unit_overrides[name]

    ident = _identify(unit)
    if ident is None:
        if _container(unit) is None:
            return None
        if conv.package_amount:
            return conv.package_amount
        return 1.0 if conv.base_unit == "piece" else None
    kind, amount = ident
    target = BASE_KIND[conv.base_unit]
    if kind == target:
        return amount

    # Convert through grams.
    gpm = conv.grams_per_ml
    gpp = conv.grams_per_piece
    if kind == "mass":
        grams = amount
    elif kind == "volume":
        if gpm is None:
            return None
        grams = amount * gpm
    else:  # count
        if gpp is None:
            return None
        grams = amount * gpp

    if target == "mass":
        return grams
    if target == "volume":
        return grams / gpm if gpm else None
    return grams / gpp if gpp else None


def why_unconvertible(unit: dict | None, conv: FoodConversions, food_name: str) -> str:
    """Say what setting would let ``unit`` convert, for a unit base_per_unit can't."""
    label = unit_label(unit) or "no unit"
    if _container(unit) is not None:
        return f"can't tell how much a {label} of {food_name} is; set its usual package size in its settings"
    ident = _identify(unit)
    if ident is None:
        return f"Mise doesn't know the unit “{label}”; change the recipe to a unit like g, cup or piece"
    kinds = {ident[0], BASE_KIND[conv.base_unit]}
    need = []
    if "volume" in kinds and conv.grams_per_cup is None:
        need.append("grams per cup")
    if "count" in kinds and conv.grams_per_piece is None:
        need.append("grams per piece")
    what = " and ".join(need) or "grams per cup or piece"
    return f"can't convert {label} for {food_name}; add {what} in its settings"


def to_base(quantity: float, unit: dict | None, conv: FoodConversions) -> float | None:
    factor = base_per_unit(unit, conv)
    return None if factor is None else quantity * factor


def from_base(amount: float, unit: dict | None, conv: FoodConversions) -> float | None:
    factor = base_per_unit(unit, conv)
    return None if not factor else amount / factor


_NATURAL_UNIT = {"g": {"name": "gram"}, "ml": {"name": "milliliter"}, "piece": {"name": "piece"}}


def convert_natural(value: float, kind: BaseUnit, conv: FoodConversions) -> float | None:
    """Convert an amount in g, ml or pieces into the food's base unit."""
    if kind == conv.base_unit:
        return value
    factor = base_per_unit(_NATURAL_UNIT[kind], conv)
    return None if factor is None else value * factor


def parse_amount(text: str) -> tuple[float, BaseUnit] | None:
    """Parse a typed amount such as "2 lb", "500g", "1.5 l" or "12" into base units.

    Used for package sizes and manual entries. Returns (amount, base kind) where
    the base is the natural base for that unit; callers convert across kinds.
    """
    text = text.strip().lower()
    num = ""
    i = 0
    while i < len(text) and (text[i].isdigit() or text[i] in "./"):
        num += text[i]
        i += 1
    rest = normalize(text[i:])
    if not num:
        return None
    try:
        if "/" in num:
            a, b = num.split("/", 1)
            value = float(a) / float(b)
        else:
            value = float(num)
    except (ValueError, ZeroDivisionError):
        return None
    ident = _UNITS.get(rest) or (_UNITS.get(rest[:-1]) if rest.endswith("s") else None)
    if ident is None:
        return None
    kind, factor = ident
    base: BaseUnit = {"mass": "g", "volume": "ml", "count": "piece"}[kind]  # type: ignore[assignment]
    return value * factor, base


def round_up_nicely(value: float) -> float:
    """Round a shopping amount up to something a person would write down."""
    if value <= 0:
        return 0
    if value < 1:
        for step in (0.25, 1 / 3, 0.5, 2 / 3, 0.75, 1):
            if value <= step + 1e-9:
                return round(step, 3)
    if value < 10:
        return math.ceil(value * 2 - 1e-9) / 2
    if value < 100:
        return float(math.ceil(value - 1e-9))
    return float(math.ceil(value / 10 - 1e-9) * 10)


def format_amount(value: float, base: BaseUnit) -> str:
    if base == "g":
        if value >= 1000:
            return f"{value / 1000:.2f}".rstrip("0").rstrip(".") + " kg"
        return f"{value:.0f} g"
    if base == "ml":
        if value >= 1000:
            return f"{value / 1000:.2f}".rstrip("0").rstrip(".") + " l"
        return f"{value:.0f} ml"
    return f"{value:.2f}".rstrip("0").rstrip(".")
