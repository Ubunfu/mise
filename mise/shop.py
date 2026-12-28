"""The Shop screen: a Mealie shopping list matched to Kroger products, ready to send to the cart.

Each food on the list (or line of text, for items without a food) is matched to a product:
the one picked last time, else one whose barcode you've scanned, else Kroger's first search
result. How many packages comes from the list's amount and the product's size.

Items stay unchecked in Mealie when they're sent, since nothing has been bought yet. Mise
marks them as sent, because Kroger's cart can't be read and sending twice doubles it.

What's saved is kept to that mark and the product someone chose for each food: Kroger's
acceptable use rules prohibit storing data from carts and searches. So no prices, no cart
history (Activity included), and a guess isn't saved until someone says it's right.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from typing import Any

from .kroger import GRAMS_PER_POUND, Kroger, KrogerError, upc_from_barcode
from .stock import FoodSettings, StockService
from .units import CONTAINERS, FoodConversions, convert_natural, food_unit_for, normalize, parse_quantity
from .units import standard_unit, to_base

MAX_PACKAGES = 99
_BUYABLE = CONTAINERS | {"bunch", "head", "loaf", "piece", "each", "whole", "large", "medium", "small"}
"""Units where "2" of them means buying two."""
_COUNT_WORDS = {"ct", "count", "each", "ea", "pk", "pack", "piece", "pc"}


# ---- how many packages -----------------------------------------------------------


def size_in_base(size: str, conv: FoodConversions) -> float | None:
    """A Kroger size ("16 oz", "12 ct", "1 gal") in the food's base unit, or None if that's unclear."""
    parts = [p for p in (parse_quantity(x) for x in size.split("/")) if p]
    if not parts:
        return None
    counts = [p for p in parts if p[1] in _COUNT_WORDS]
    if len(parts) > 1:
        # "12 ct / 12 fl oz" may mean 12 oz each or in all, so only the count can be trusted.
        if not counts or conv.base_unit != "piece":
            return None
        parts = counts
    value, unit = parts[0]
    if value <= 0:
        return None
    if unit in _COUNT_WORDS:
        return value * conv.count_value if conv.base_unit == "piece" else convert_natural(value, "piece", conv)
    base = conv.value_of(unit)
    if base is None and unit == "oz":
        base = conv.value_of("fl oz")  # drinks are often labelled just "oz"
    return value * base if base else None


def _wanted(qty: float, item: dict, s: FoodSettings, conv: FoodConversions) -> float | None:
    """A list item's amount in the base unit; None when it doesn't say or can't be converted."""
    if item.get("unit"):
        return to_base(qty, item["unit"], conv)
    # Shortfalls Mise adds are "2" with the buy unit in the note ("5 lb bag").
    unit = food_unit_for({"name": (item.get("note") or "").strip()}, conv)
    if unit is None and s.tracking == "quantity":
        unit = s.default_buy
    if unit is not None:
        value = conv.value_of(unit.name)
        return qty * value if value else None
    return qty * conv.count_value if s.tracking == "quantity" and conv.base_unit == "piece" else None


def packages(wanted: list[tuple[float, dict]], s: FoodSettings | None, size: str,
             each_pounds: float | None = None) -> int:
    """How many of a product of this size cover the list's (quantity, item) amounts.

    ``each_pounds`` is for things priced by the pound but bought one at a time, whose size ("1 lb") is only
    what the price is for.
    """
    if each_pounds:
        return _whole(sum(_pieces(q or 1, item, s, each_pounds * GRAMS_PER_POUND) for q, item in wanted) - 0.05)
    if s is not None:
        # The food's own base unit first; the others compare "2 lb" with "16 oz" for foods without settings.
        for base in dict.fromkeys((s.base_unit, "g", "ml")):
            conv = replace(s.conversions, base_unit=base)
            each = size_in_base(size, conv)
            amounts = [_wanted(q or 1, item, s, conv) for q, item in wanted]
            if each and all(amounts):
                return _whole(sum(amounts) / each - 0.05)  # type: ignore[arg-type]  # 5%: 454 g is a pound
    # Can't compare: "2 cans" or a plain "2" means two of them, "3 cups" means one package.
    return _whole(sum(_packages_named(q, item) for q, item in wanted))


def _pieces(qty: float, item: dict, s: FoodSettings | None, each_grams: float) -> float:
    """How many pieces a list item is: 2 onions are 2 whatever they weigh, but 2 lb depends on it."""
    weight = standard_unit((item.get("unit") or {}).get("name") or "")
    if weight and weight[0] == "mass":
        return qty * weight[1] / each_grams
    if s is not None:
        for base, one in (("piece", 1.0), ("g", each_grams)):
            amount = _wanted(qty, item, s, replace(s.conversions, base_unit=base))
            if amount:
                return amount / one
    return _packages_named(qty, item)


def _packages_named(qty: float, item: dict) -> float:
    unit = item.get("unit")
    if unit and normalize(unit.get("name")) not in _BUYABLE:
        return 1
    return qty or 1


def _whole(n: float) -> int:
    return min(MAX_PACKAGES, max(1, math.ceil(n - 1e-9)))


# ---- reading the list -----------------------------------------------------------


def search_term(text: str) -> str:
    """What to look for: "2 cans tomato soup (low salt), for Friday" -> "tomato soup"."""
    text = re.sub(r"\([^)]*\)", " ", text).split(",")[0]
    parsed = parse_quantity(text)
    if parsed:
        words = parsed[1].split()
        for n in (2, 1):  # "fl oz" before "oz"
            unit = " ".join(words[:n])
            singular = unit[:-1] if unit.endswith("s") else unit
            if len(words) > n and (standard_unit(unit) or unit in CONTAINERS or singular in CONTAINERS):
                words = words[n:]
                break
        text = " ".join(words[1:] if len(words) > 1 and words[0] == "of" else words)
    return " ".join(re.sub(r"[^\w\s'&%.-]", " ", text).split()[:8])


def _text(item: dict) -> str:
    """The list line as Mealie shows it, without Mise's own unit warning."""
    return (item.get("display") or item.get("note") or "").split("⚠")[0].strip()


def _sent(stock: StockService) -> dict[str, dict]:
    return {r["item_id"]: dict(r) for r in stock.db.query("SELECT * FROM kroger_sent")}


def forget_finished(stock: StockService, items: list[dict]) -> None:
    """Items checked off or deleted in Mealie are done; if they come back, they can be sent again."""
    open_ids = {i["id"] for i in items if not i.get("checked")}
    done = [(i,) for i in _sent(stock) if i not in open_ids]
    if done:
        with stock.db.tx() as conn:
            conn.executemany("DELETE FROM kroger_sent WHERE item_id = ?", done)


def _groups(stock: StockService, items: list[dict], list_id: str) -> list[dict]:
    """The list's unchecked items, one entry per food (or per line of text)."""
    sent = _sent(stock)
    groups: dict[str, dict] = {}
    for item in items:
        if item.get("checked") or item.get("shoppingListId") != list_id:
            continue
        food = item.get("food") or {}
        food_id = food.get("id") or item.get("foodId")
        text = _text(item)
        name = food.get("name") or text
        if not name:
            continue
        key = f"food:{food_id}" if food_id else f"text:{normalize(text)}"
        g = groups.setdefault(key, {"key": key, "food_id": food_id, "name": name, "items": [], "sent": None})
        qty = float(item.get("quantity") or 0)
        was = sent.get(item["id"])
        if was:
            g["sent"] = {"user": was["user"], "ts": was["ts"]}
        g["items"].append({"item": item, "text": text or name, "quantity": qty,
                           # Mealie adds to an existing line, so 1 sent and 3 now leaves 2 to send.
                           "left": qty - was["quantity"] if was else qty,
                           "pending": was is None or qty > was["quantity"] + 1e-6})
    return list(groups.values())


def version(stock: StockService, items: list[dict], list_id: str, status: dict) -> str:
    """Changes when the Shop screen for this list would, apart from Kroger's own prices and stock.

    Phones ask for this every few seconds, so it never calls Kroger, which limits calls per day.
    """
    groups = _groups(stock, items, list_id)
    keys = {g["key"] for g in groups}
    picks = {k: p["upc"] for k, p in picked(stock).items() if k in keys}
    seen = [groups, sorted(picks.items()), status["connected"], status["store"]]
    return str(uuid.uuid5(uuid.NAMESPACE_OID, json.dumps(seen, sort_keys=True)))


# ---- matching --------------------------------------------------------------------


def picked(stock: StockService) -> dict[str, dict]:
    return {r["item_key"]: dict(r) for r in stock.db.query("SELECT * FROM kroger_product")}


def pick(stock: StockService, key: str, product: dict) -> None:
    """Remember which product a food (or line of text) is, for next time."""
    with stock.db.tx() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO kroger_product (item_key, upc, description) VALUES (?, ?, ?)",
            (key, product["upc"], product["description"]),
        )


def _scanned(stock: StockService, food_id: str | None) -> list[str]:
    if not food_id:
        return []
    rows = stock.db.query("SELECT code FROM barcode WHERE food_id = ? ORDER BY updated_at DESC LIMIT 5", (food_id,))
    return [u for u in (upc_from_barcode(r["code"]) for r in rows) if u]


def _first_result(kroger: Kroger, term: str) -> dict | None:
    try:
        found = kroger.search(term)
    except KrogerError as e:
        if e.status == 400:  # Kroger can't search for this text; the person can type something else
            return None
        raise
    return next((p for p in found if p["available"]), None)


def review(stock: StockService, kroger: Kroger, items: list[dict], list_id: str) -> list[dict[str, Any]]:
    """Everything the Shop screen needs for one list. ``items`` is every item in the household."""
    forget_finished(stock, items)
    groups = _groups(stock, items, list_id)
    picks = picked(stock)
    scanned = {g["key"]: _scanned(stock, g["food_id"]) for g in groups if g["key"] not in picks}
    known = kroger.products([picks[g["key"]]["upc"] for g in groups if g["key"] in picks]
                            + [u for upcs in scanned.values() for u in upcs])

    def match(g: dict) -> tuple[dict | None, str | None]:
        if g["key"] in picks:
            p = picks[g["key"]]
            gone = {"upc": p["upc"], "description": p["description"], "brand": "", "size": "",
                    "price": None, "regular_price": None, "by_weight": False, "each_price": None,
                    "each_pounds": None, "image": None, "available": False}
            return known.get(p["upc"], gone), "picked"
        for upc in scanned[g["key"]]:
            if upc in known and known[upc]["available"]:
                return known[upc], "scanned"
        found = _first_result(kroger, search_term(g["name"]))
        return found, "search" if found else None

    with ThreadPoolExecutor(6) as pool:
        matches = list(pool.map(match, groups))

    out = []
    for g, (product, source) in zip(groups, matches):
        pending = [i for i in g["items"] if i["pending"]]
        use = pending or g["items"]
        s = stock.settings(g["food_id"], g["name"]) if g["food_id"] else None
        wanted = [(i["left"] if pending else i["quantity"], i["item"]) for i in use]
        out.append({
            "key": g["key"],
            "name": g["name"],
            "list_text": " + ".join(i["text"] for i in g["items"]),
            "search": search_term(g["name"]),
            "pending": bool(pending),
            "sent": g["sent"],
            "product": product,
            "match": source,
            "quantity": packages(wanted, s, product["size"], product["each_pounds"]) if product else 1,
            "list_items": [{"id": i["item"]["id"], "quantity": i["quantity"]} for i in use],
        })
    return out


def quantity_for(stock: StockService, items: list[dict], key: str, list_id: str, size: str,
                 each_pounds: float | None = None) -> int:
    """How many packages after swapping to a product of another size."""
    g = next((g for g in _groups(stock, items, list_id) if g["key"] == key), None)
    if g is None:
        return 1
    pending = [i for i in g["items"] if i["pending"]]
    wanted = [(i["left"] if pending else i["quantity"], i["item"]) for i in pending or g["items"]]
    return packages(wanted, stock.settings(g["food_id"], g["name"]) if g["food_id"] else None, size, each_pounds)


# ---- sending ----------------------------------------------------------------------


def send(stock: StockService, kroger: Kroger, user: str, lines: list[dict]) -> dict[str, Any]:
    """Add the ticked lines to the Kroger cart, then mark their list items as sent.

    Refuses a line someone else sent since this screen was loaded, unless it's marked
    ``again``: the cart would otherwise quietly hold double.
    """
    if not lines:
        raise KrogerError("tick something to send first")
    sent = _sent(stock)
    for line in lines:
        for item in line["list_items"]:
            was = sent.get(item["id"])
            if was and not line["again"] and item["quantity"] <= was["quantity"] + 1e-6:
                raise KrogerError(f"{was['user']} already sent {line['name']} to Kroger; refresh to see the latest")
    quantities: dict[str, int] = {}
    for line in lines:
        upc = line["upc"]
        quantities[upc] = quantities.get(upc, 0) + line["quantity"]
    kroger.add_to_cart(quantities)
    with stock.db.tx() as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO kroger_sent (item_id, quantity, user) VALUES (?, ?, ?)",
            [(i["id"], i["quantity"], user) for line in lines for i in line["list_items"]],
        )
    n = len(lines)
    return {"sent": n, "message": f"Added {n} item{'' if n == 1 else 's'} to your Kroger cart"}
