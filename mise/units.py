"""Unit conversion.

Each counted food has its own short list of units, each defined in terms of
another unit people actually know: 1 box = 4 sticks, 1 stick = ½ cup. Some are
how it's bought (box), one is what it's counted in (stick), and some are what
recipes ask for (cup, tbsp). Mise follows the chain between them, and already
knows how standard units relate (16 tbsp to a cup, 16 oz to a pound).

Underneath, the stock number is kept in a plain base unit (grams, millilitres
or pieces) picked from the count unit, so changing how a food is shown never
rewrites its history. Mass and volume can still bridge through the food's
density (grams per cup, pre-filled for common foods), and pieces through grams
per piece, which is how a "454 g" barcode becomes sticks of butter.

Mealie's seeded units carry no machine-readable standard unit, so units are
recognised by name, plural or abbreviation, or by Mealie's ``standardUnit``
field when someone has filled it in.
"""

from __future__ import annotations

import math
import re
from collections import deque
from dataclasses import dataclass, field
from functools import cached_property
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
class FoodUnit:
    """One unit of one food: "1 box = 4 stick". A unit with no amount is a standard
    unit Mise already knows (gallon), or the food's own count unit (egg)."""

    name: str
    amount: float | None = None
    of: str | None = None
    buy: bool = False
    """You buy it like this (box, 2 lb bag)."""
    recipe: bool = False
    """Recipes ask for it (stick, clove)."""
    default_buy: bool = False
    """The size a shortfall goes on the shopping list as."""
    plural: str | None = None

    def to_dict(self) -> dict:
        return {
            "name": self.name, "amount": self.amount, "of": self.of, "buy": self.buy,
            "recipe": self.recipe, "default_buy": self.default_buy, "plural": self.plural,
        }

    @classmethod
    def from_dict(cls, d: dict) -> FoodUnit:
        return cls(
            name=normalize(d.get("name")),
            amount=float(d["amount"]) if d.get("amount") not in (None, "") else None,
            of=normalize(d.get("of")) or None,
            buy=bool(d.get("buy")),
            recipe=bool(d.get("recipe")),
            default_buy=bool(d.get("default_buy")),
            plural=(d.get("plural") or "").strip().lower() or None,
        )


_ROOTS: dict[Kind, BaseUnit] = {"mass": "g", "volume": "ml", "count": "piece"}
_MEASURE = ("mass", "volume")


def standard_unit(name: str) -> tuple[Kind, float] | None:
    key = _lookup(normalize(name), _UNITS)
    return _UNITS[key] if key is not None else None


@dataclass(frozen=True)
class FoodConversions:
    base_unit: BaseUnit = "piece"
    grams_per_cup: float | None = None
    grams_per_piece: float | None = None
    unit_overrides: dict[str, float] | None = None
    """Shorthand for units given straight in the base unit, e.g. {"can": 400}."""
    package_amount: float | None = None
    """Shorthand for a default buy unit ("package") given in the base unit."""
    units: tuple[FoodUnit, ...] = field(default_factory=tuple)
    count_unit: str | None = None
    """What stock is shown and counted in; None means the base unit itself."""

    def __post_init__(self):
        extra: list[FoodUnit] = []
        for name, amount in (self.unit_overrides or {}).items():
            extra.append(FoodUnit(normalize(name), amount, self.base_unit, recipe=True))
        if self.package_amount and not any(u.default_buy for u in self.units):
            extra.append(FoodUnit("package", self.package_amount, self.base_unit, buy=True, default_buy=True))
        if extra:
            object.__setattr__(self, "units", tuple(self.units) + tuple(extra))

    @property
    def grams_per_ml(self) -> float | None:
        return self.grams_per_cup / CUP_ML if self.grams_per_cup else None

    # ---- finding a food's own unit by any spelling ------------------------

    @cached_property
    def _by_name(self) -> dict[str, FoodUnit]:
        out: dict[str, FoodUnit] = {}
        for u in self.units:
            out.setdefault(u.name, u)
        for u in self.units:
            out.setdefault(u.plural or pluralize(u.name), u)
        return out

    def find(self, name: str | None) -> FoodUnit | None:
        name = normalize(name)
        if not name:
            return None
        if name in self._by_name:
            return self._by_name[name]
        for single in _singulars(name):
            if single in self._by_name:
                return self._by_name[single]
        return None

    @property
    def default_buy(self) -> FoodUnit | None:
        buys = [u for u in self.units if u.buy]
        return next((u for u in buys if u.default_buy), buys[0] if buys else None)

    # ---- the conversion graph -------------------------------------------

    @cached_property
    def values(self) -> dict[str, float]:
        """How many base units one of each node is: "u:<name>" for the food's units, and g/ml/piece."""
        edges = _edges(self.units, self.count_unit, bridges=(self.grams_per_ml, self.grams_per_piece))
        return _solve(edges, self.base_unit)

    def value_of(self, name: str | None) -> float | None:
        """Base units in one ``name`` (a food unit or a standard one), or None if unknown."""
        return base_per_unit({"name": name or ""}, self)

    @property
    def count_value(self) -> float:
        return (self.value_of(self.count_unit) if self.count_unit else None) or 1.0


def _singulars(name: str) -> list[str]:
    out = []
    if name.endswith("ies"):
        out.append(name[:-3] + "y")
    if name.endswith("ves"):
        out += [name[:-3] + "f", name[:-3] + "fe"]
    if name.endswith("es"):
        out.append(name[:-2])
    if name.endswith("s"):
        out.append(name[:-1])
    return out


def _edges(units, count_unit: str | None, bridges=(None, None)) -> list[tuple[str, str, float]]:
    """(a, b, f): one a is f of b. Nodes are "u:<food unit>" and the roots g, ml, piece."""
    conv = FoodConversions(units=tuple(units))
    cu = conv.find(count_unit) if count_unit else None
    count_name = (cu.name if cu else normalize(count_unit)) if count_unit else None
    countstandard_unit = standard_unit(count_name) if count_name else None
    # Counted in a plain standard unit (cup, g): nothing to add to the graph.
    plain = cu is None and bool(countstandard_unit) and countstandard_unit[0] in _MEASURE  # type: ignore[index]

    def node(name: str | None) -> tuple[str, float] | None:
        u = conv.find(name)
        if u is not None:
            return f"u:{u.name}", 1.0
        n = normalize(name)
        if count_name and not plain and (n == count_name or count_name in _singulars(n)):
            return f"u:{count_name}", 1.0
        std = standard_unit(n)
        if std:
            return _ROOTS[std[0]], std[1]
        return None

    edges: list[tuple[str, str, float]] = []
    for u in units:
        here = f"u:{u.name}"
        std = standard_unit(u.name)
        if std and std[0] in _MEASURE:
            # A food's own "cup" is still a cup: it bridges to the volume root.
            edges.append((here, _ROOTS[std[0]], std[1]))
        elif u.amount is None and std:
            edges.append((here, "piece", std[1]))  # clove, slice: one piece
        if u.amount and u.of:
            target = node(u.of)
            if target and target[0] != here:
                edges.append((here, target[0], u.amount * target[1]))
    gpm, gpp = bridges
    if gpm:
        edges.append(("ml", "g", gpm))
    if gpp:
        edges.append(("piece", "g", gpp))

    # A count unit nobody defined (egg) is one piece. So is one whose chain leads nowhere.
    if count_name and not plain:
        here = f"u:{count_name}"
        if cu is None:
            edges.append((here, "piece", countstandard_unit[1] if countstandard_unit else 1.0))
        elif not _reaches_root(here, edges):
            edges.append((here, "piece", 1.0))
    return edges


def _reaches_root(start: str, edges) -> bool:
    adj: dict[str, set[str]] = {}
    for a, b, _ in edges:
        if a in _ROOTS.values() and b in _ROOTS.values():
            continue  # density bridges don't count here
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    seen, todo = {start}, deque([start])
    while todo:
        n = todo.popleft()
        if n in ("g", "ml", "piece"):
            return True
        for m in adj.get(n, ()):
            if m not in seen:
                seen.add(m)
                todo.append(m)
    return False


def _solve(edges, base: str) -> dict[str, float]:
    adj: dict[str, list[tuple[str, float]]] = {}
    for a, b, f in edges:
        if f <= 0:
            continue
        adj.setdefault(a, []).append((b, f))      # value[a] = f * value[b]
        adj.setdefault(b, []).append((a, 1 / f))  # value[b] = value[a] / f
    values = {base: 1.0}
    todo = deque([base])
    while todo:
        n = todo.popleft()
        for m, f in adj.get(n, ()):
            if m not in values:
                # value[n] = f * value[m]
                values[m] = values[n] / f
                todo.append(m)
    return values


def derive_base(units, count_unit: str | None, fallback: BaseUnit) -> BaseUnit:
    """The base unit a count unit implies: butter counted in sticks of ½ cup is kept in ml."""
    if not count_unit:
        return fallback
    conv = FoodConversions(units=tuple(units))
    cu = conv.find(count_unit)
    std = standard_unit(count_unit)
    if cu is None and std:
        return _ROOTS[std[0]]
    edges = [e for e in _edges(units, count_unit) if not (e[0] in _ROOTS.values() and e[1] in _ROOTS.values())]
    start = f"u:{cu.name if cu else normalize(count_unit)}"
    adj: dict[str, list[str]] = {}
    for a, b, _ in edges:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    seen, todo = {start}, deque([start])
    while todo:
        n = todo.popleft()
        if n in ("g", "ml", "piece"):
            return n  # type: ignore[return-value]
        for m in adj.get(n, ()):
            if m not in seen:
                seen.add(m)
                todo.append(m)
    return "piece"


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


def food_unit_for(unit: dict | None, conv: FoodConversions) -> FoodUnit | None:
    """The food's own unit a Mealie unit (or {"name": ...}) means, if it is one."""
    for name in unit_names(unit):
        u = conv.find(name)
        if u is not None:
            return u
    return None


def base_per_unit(unit: dict | None, conv: FoodConversions) -> float | None:
    """How many of the food's base unit one of ``unit`` is, or None if unknown."""
    values = conv.values
    own = food_unit_for(unit, conv)
    if own is not None and f"u:{own.name}" in values:
        return values[f"u:{own.name}"]
    if conv.count_unit and not own:
        # The count unit itself when it isn't one of the food's listed units ("egg").
        for name in unit_names(unit):
            if name == normalize(conv.count_unit) or normalize(conv.count_unit) in _singulars(name):
                v = values.get(f"u:{normalize(conv.count_unit)}")
                if v:
                    return v

    ident = _identify(unit)
    if ident is None:
        if _container(unit) is None:
            return None
        package = conv.default_buy
        if package is not None and f"u:{package.name}" in values:
            return values[f"u:{package.name}"]
        return 1.0 if conv.base_unit == "piece" else None
    kind, amount = ident
    root = values.get(_ROOTS[kind])
    return amount * root if root else None


def why_unconvertible(unit: dict | None, conv: FoodConversions, food_name: str) -> str:
    """Say what setting would let ``unit`` convert, for a unit base_per_unit can't."""
    label = unit_label(unit) or "no unit"
    if _container(unit) is not None:
        return f"can't tell how much a {label} of {food_name} is; add “{label}” to its units in settings"
    ident = _identify(unit)
    if ident is None and food_unit_for(unit, conv) is None:
        return f"Mise doesn't know the unit “{label}”; add it to {food_name}'s units in settings (1 {label} = …)"
    return f"can't convert {label} for {food_name}; add “1 {label} = …” to its units in settings"


def to_base(quantity: float, unit: dict | None, conv: FoodConversions) -> float | None:
    factor = base_per_unit(unit, conv)
    return None if factor is None else quantity * factor


def from_base(amount: float, unit: dict | None, conv: FoodConversions) -> float | None:
    factor = base_per_unit(unit, conv)
    return None if not factor else amount / factor


def convert_natural(value: float, kind: BaseUnit, conv: FoodConversions) -> float | None:
    """Convert an amount in g, ml or pieces into the food's base unit."""
    if kind == conv.base_unit:
        return value
    factor = conv.values.get(kind)
    return None if factor is None else value * factor


# ---- reading and writing amounts in a food's own units ------------------------

_FRACTIONS = {"½": 0.5, "⅓": 1 / 3, "⅔": 2 / 3, "¼": 0.25, "¾": 0.75, "⅛": 0.125}


def parse_quantity(text: str) -> tuple[float, str] | None:
    """"1 1/2 cups" -> (1.5, "cups"); "½ stick" -> (0.5, "stick"). None when there's no number up front."""
    t = (text or "").strip().lower().replace(",", ".")
    try:
        if m := re.match(r"(\d+)\s+(\d+)\s*/\s*(\d+)", t):
            value = int(m[1]) + int(m[2]) / int(m[3])
        elif m := re.match(r"(\d+)\s*/\s*(\d+)", t):
            value = int(m[1]) / int(m[2])
        elif m := re.match(r"(\d*\.?\d+)?\s*([½⅓⅔¼¾⅛])?", t):
            if not m[1] and not m[2]:
                return None
            value = (float(m[1]) if m[1] else 0.0) + (_FRACTIONS[m[2]] if m[2] else 0.0)
        else:
            return None
    except ZeroDivisionError:
        return None
    rest = re.sub(r"^(x|×)\s+", "", t[m.end():].strip())
    rest = re.sub(r"^of\s+", "", rest)
    return value, normalize(rest)


def amount_in_base(text: str, conv: FoodConversions) -> float | None:
    """A typed amount in the food's base unit. A bare number is in the count unit."""
    whole = conv.find(text)
    if whole is not None and normalize(text)[:1].isdigit():
        return conv.value_of(whole.name)  # "5 lb bag": one of them
    parsed = parse_quantity(text)
    if parsed is None:
        return None
    value, rest = parsed
    if not rest:
        return value * conv.count_value if conv.count_unit else value
    factor = conv.value_of(rest)
    return None if factor is None else value * factor


_NO_PLURAL = {"g", "kg", "mg", "oz", "lb", "lbs", "ml", "l", "cl", "dl", "tsp", "tbsp", "c", "fl oz", "pt",
              "qt", "gal", "dozen", "each", "ea", "pc", "pcs", "whole", "large", "medium", "small", ""}


def pluralize(name: str) -> str:
    name = normalize(name)
    if name in _NO_PLURAL or (name and name[0].isdigit()):
        return name
    if " of " in name:
        head, tail = name.split(" of ", 1)
        return f"{pluralize(head)} of {tail}"
    words = name.split(" ")
    last = words[-1]
    if last in ("potato", "tomato"):
        last += "es"
    elif last in ("loaf", "leaf", "half", "knife"):
        last = "knives" if last == "knife" else last[:-1] + "ves"
    elif re.search(r"[^aeiou]y$", last):
        last = last[:-1] + "ies"
    elif re.search(r"(s|x|z|ch|sh)$", last):
        last += "es"
    else:
        last += "s"
    return " ".join(words[:-1] + [last])


def fmt_number(q: float) -> str:
    if abs(q - round(q)) < 0.01:
        return str(int(round(q)))
    if q >= 10:
        return f"{q:.1f}".rstrip("0").rstrip(".")
    return f"{q:.2f}".rstrip("0").rstrip(".")


def unit_phrase(q: float, name: str, plural: str | None = None) -> str:
    """2.5 and "stick" -> "2.5 sticks"; 2 and "2 lb bag" -> "2 × 2 lb bag"."""
    n = fmt_number(q)
    if not name:
        return n
    if name[0].isdigit():
        return name if n == "1" else f"{n} × {name}"
    return f"{n} {name if n == '1' else (plural or pluralize(name))}"


def format_count(amount: float, conv: FoodConversions) -> str:
    """Stock in the food's count unit: "2.5 sticks", "3 cups", or "450 g" for a gram-counted food."""
    cu = conv.count_unit
    if not cu:
        return format_amount(amount, conv.base_unit)
    std = standard_unit(cu)
    own = conv.find(cu)
    if own is None and std and std[0] in _MEASURE and std[1] == 1.0:
        return format_amount(amount, _ROOTS[std[0]])  # counted in plain g or ml
    factor = conv.count_value
    plural = own.plural if own else None
    return unit_phrase(amount / factor, own.name if own else normalize(cu), plural)


def relation(name: str, conv: FoodConversions) -> str | None:
    """How a unit relates to the count unit, the way round that reads well: "1 cup = 2 sticks"."""
    v = conv.value_of(name)
    if not v:
        return None
    cu = conv.count_unit
    own = conv.find(name)
    label = own.name if own else normalize(name)
    if not cu:
        return f"1 {label} = {format_amount(v, conv.base_unit)}"
    cv = conv.count_value
    cown = conv.find(cu)
    clabel = cown.name if cown else normalize(cu)
    if clabel == label:
        return None
    n = v / cv
    if n >= 0.25:
        return f"1 {label} = {unit_phrase(n, clabel, cown.plural if cown else None)}"
    return f"1 {clabel} = {unit_phrase(1 / n, label, own.plural if own else None)}"


# ---- the US starter set ------------------------------------------------------
#
# How common foods are usually bought, counted and cooked with, so most foods
# arrive set up. Grams per cup and per piece (COMMON_FOODS) bridge to barcodes.


def _u(name, amount=None, of=None, buy=False, default=False, recipe=False, plural=None) -> FoodUnit:
    return FoodUnit(name, amount, of, buy=buy or default, recipe=recipe, default_buy=default, plural=plural)


_BAG = lambda size, unit="lb": _u(f"{size} {unit} bag", size, unit, buy=True)  # noqa: E731

STARTER: dict[str, tuple[str, tuple[FoodUnit, ...]]] = {
    "butter": ("stick", (_u("box", 4, "stick", default=True), _u("stick", 0.5, "cup", recipe=True))),
    "egg": ("egg", (_u("dozen", 12, "egg", default=True), _u("18-pack", 18, "egg", buy=True))),
    "flour": ("cup", (_u("5 lb bag", 5, "lb", default=True), _BAG(2))),
    "bread flour": ("cup", (_u("5 lb bag", 5, "lb", default=True),)),
    "whole wheat flour": ("cup", (_u("5 lb bag", 5, "lb", default=True),)),
    "sugar": ("cup", (_u("4 lb bag", 4, "lb", default=True),)),
    "brown sugar": ("cup", (_u("2 lb bag", 2, "lb", default=True),)),
    "powdered sugar": ("cup", (_u("2 lb bag", 2, "lb", default=True),)),
    "rice": ("cup", (_u("2 lb bag", 2, "lb", default=True), _BAG(5))),
    "brown rice": ("cup", (_u("2 lb bag", 2, "lb", default=True),)),
    "oats": ("cup", (_u("canister", 42, "oz", default=True),)),
    "milk": ("cup", (_u("gallon", default=True), _u("half gallon", 0.5, "gallon", buy=True))),
    "heavy cream": ("cup", (_u("pint", default=True), _u("quart", buy=True))),
    "olive oil": ("cup", (_u("bottle", 500, "ml", default=True),)),
    "vegetable oil": ("cup", (_u("bottle", 48, "fl oz", default=True),)),
    "honey": ("cup", (_u("bottle", 12, "oz", default=True),)),
    "maple syrup": ("cup", (_u("bottle", 12, "fl oz", default=True),)),
    "chicken broth": ("cup", (_u("carton", 32, "fl oz", default=True), _u("can", 14.5, "fl oz", buy=True, recipe=True))),
    "chocolate chips": ("cup", (_u("bag", 12, "oz", default=True),)),
    "shredded cheese": ("cup", (_u("bag", 8, "oz", default=True),)),
    "parmesan": ("cup", (_u("container", 5, "oz", default=True),)),
    "yogurt": ("cup", (_u("tub", 32, "oz", default=True),)),
    "sour cream": ("cup", (_u("tub", 16, "oz", default=True),)),
    "cocoa powder": ("cup", (_u("can", 8, "oz", default=True),)),
    "kosher salt": ("cup", (_u("box", 3, "lb", default=True),)),
    "onion": ("onion", (_u("each", 1, "onion", default=True), _BAG(3))),
    "garlic": ("head", (_u("head", 10, "clove", default=True), _u("clove", recipe=True))),
    "lemon": ("lemon", (_u("each", 1, "lemon", default=True), _BAG(2))),
    "lime": ("lime", (_u("each", 1, "lime", default=True), _BAG(2))),
    "potato": ("potato", (_u("5 lb bag", 5, "lb", default=True),)),
    "carrot": ("carrot", (_u("2 lb bag", 2, "lb", default=True),)),
    "tomato": ("tomato", (_u("each", 1, "tomato", default=True),)),
    "banana": ("banana", (_u("bunch", 6, "banana", default=True),)),
    "apple": ("apple", (_u("3 lb bag", 3, "lb", default=True),)),
}
_STARTER_ALIASES = {
    "all-purpose flour": "flour", "all purpose flour": "flour", "granulated sugar": "sugar", "white sugar": "sugar",
    "icing sugar": "powdered sugar", "white rice": "rice", "rolled oats": "oats", "chicken stock": "chicken broth",
    "yellow onion": "onion", "red onion": "onion", "whole milk": "milk", "unsalted butter": "butter",
    "salted butter": "butter", "large egg": "egg", "grated parmesan": "parmesan",
}


def starter_for(food_name: str | None) -> tuple[str, tuple[FoodUnit, ...]] | None:
    """(count unit, units) for a common food, or None."""
    name = normalize(food_name)
    for candidate in [name, *_singulars(name)]:
        candidate = _STARTER_ALIASES.get(candidate, candidate)
        if candidate in STARTER:
            return STARTER[candidate]
    return None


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
