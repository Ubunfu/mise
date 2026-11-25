"""The put-away tray: shopping-list items checked off in Mealie, waiting to go into stock.

Each item gets a suggested amount: the item's own quantity and unit when they
convert, otherwise its quantity in usual packages. You confirm or fix amounts on
the Put away screen; anything left for 24 hours goes in with the suggestion.
"""

from __future__ import annotations

from .stock import EPS, StockError, StockService
from .units import format_amount, to_base, unit_label

AUTO_APPLY_HOURS = 24


def suggest(item: dict, stock: StockService) -> tuple[str, float | None, str]:
    """(status, suggested amount in base unit, text to show) for a checked-off Mealie item."""
    food = item.get("food") or {}
    food_id = food.get("id") or item.get("foodId")
    if not food_id:
        return "ignored", None, ""
    s = stock.settings(food_id, food.get("name", ""))
    if s.tracking == "staple":
        return "ignored", None, ""
    if s.tracking == "presence":
        return "pending", None, "on hand"

    qty = float(item.get("quantity") or 0) or 1.0
    unit = item.get("unit")
    amount = None
    if unit:
        amount = to_base(qty, unit, s.conversions)
    elif s.package_amount:
        # Shortfalls Mise adds are "N × package", with no unit.
        amount = qty * s.package_amount
    elif s.base_unit == "piece":
        amount = qty
    if amount is None and s.package_amount:
        amount = s.package_amount
    if amount is None:
        return "pending", None, ""
    if unit:
        text = f"{qty:g} {unit_label(unit)}".strip()
    elif s.package_amount and s.package_label:
        text = f"{qty:g} × {s.package_label}" if qty != 1 else s.package_label
    else:
        text = format_amount(amount, s.base_unit)
    return "pending", amount, text


def record_checked(stock: StockService, item: dict) -> bool:
    """Add a newly checked-off item to the tray. Returns False if it was already known."""
    if stock.db.query("SELECT 1 FROM put_away WHERE item_id = ?", (item["id"],)):
        return False
    status, amount, text = suggest(item, stock)
    food = item.get("food") or {}
    with stock.db.tx() as conn:
        conn.execute(
            """INSERT INTO put_away (item_id, list_id, food_id, food_name, display, suggested_amount,
                   suggested_text, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                item["id"],
                item.get("shoppingListId"),
                food.get("id") or item.get("foodId"),
                food.get("name") or "",
                item.get("display") or food.get("name") or item.get("note") or "",
                amount,
                text,
                status,
            ),
        )
    return status == "pending"


def ignore_existing(stock: StockService, item: dict) -> None:
    """Remember an item that was already checked off before Mise started watching, without adding it."""
    with stock.db.tx() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO put_away (item_id, list_id, display, status) VALUES (?, ?, ?, 'ignored')",
            (item["id"], item.get("shoppingListId"), item.get("display") or ""),
        )


def unchecked(stock: StockService, item_ids: list[str]) -> None:
    """Items un-ticked in Mealie before being put away leave the tray."""
    if not item_ids:
        return
    with stock.db.tx() as conn:
        conn.executemany("DELETE FROM put_away WHERE item_id = ? AND status = 'pending'", [(i,) for i in item_ids])


def pending(stock: StockService) -> list[dict]:
    rows = stock.db.query("SELECT * FROM put_away WHERE status = 'pending' ORDER BY seen_at, food_name")
    out = []
    for r in rows:
        d = dict(r)
        s = stock.settings(d["food_id"], d["food_name"]) if d["food_id"] else None
        d["tracking"] = s.tracking if s else None
        d["base_unit"] = s.base_unit if s else None
        d["needs_amount"] = d["tracking"] == "quantity" and d["suggested_amount"] is None
        out.append(d)
    return out


def apply(stock: StockService, user: str, choices: list[dict], *, kind: str = "bought", summary_prefix: str = "Put away") -> dict | None:
    """Put items into stock in one undoable event.

    choices: [{"item_id", "amount_text" (optional override), "skip" (optional)}]
    """
    adds: list[tuple[str, float]] = []
    presents: list[str] = []
    names: list[str] = []
    applied: list[str] = []
    skipped: list[str] = []
    for c in choices:
        rows = stock.db.query("SELECT * FROM put_away WHERE item_id = ? AND status = 'pending'", (c["item_id"],))
        if not rows:
            continue
        row = dict(rows[0])
        if c.get("skip"):
            skipped.append(row["item_id"])
            continue
        s = stock.settings(row["food_id"], row["food_name"])
        name = s.food_name or row["food_name"]
        if s.tracking == "presence":
            presents.append(row["food_id"])
            names.append(name)
        elif s.tracking == "quantity":
            text = (c.get("amount_text") or "").strip()
            amount = stock.amount_from_text(row["food_id"], name, text) if text else row["suggested_amount"]
            if amount is None or amount <= EPS:
                raise StockError(f"how much {name} did you buy?")
            adds.append((row["food_id"], amount))
            names.append(f"{format_amount(amount, s.base_unit)} {name}")
        applied.append(row["item_id"])

    event = None
    if applied:
        event = stock.apply_batch(user, kind, f"{summary_prefix}: {', '.join(names)}", adds=adds, presents=presents)
    with stock.db.tx() as conn:
        for item_id in applied:
            conn.execute(
                "UPDATE put_away SET status = 'applied', event_id = ? WHERE item_id = ?",
                (event["id"] if event else None, item_id),
            )
        for item_id in skipped:
            conn.execute("UPDATE put_away SET status = 'skipped' WHERE item_id = ?", (item_id,))
    return event


def auto_apply_stale(stock: StockService, hours: int = AUTO_APPLY_HOURS) -> dict | None:
    """Put away, with their suggested amounts, items left unconfirmed for a day."""
    rows = stock.db.query(
        """SELECT * FROM put_away WHERE status = 'pending'
           AND seen_at <= strftime('%Y-%m-%dT%H:%M:%fZ', 'now', ?)""",
        (f"-{hours} hours",),
    )
    choices = []
    for r in rows:
        if r["food_id"] and stock.settings(r["food_id"]).tracking == "quantity" and r["suggested_amount"] is None:
            continue  # no sensible default; it waits for a person
        choices.append({"item_id": r["item_id"]})
    if not choices:
        return None
    return apply(stock, "Mise", choices, summary_prefix="Put away automatically after a day")
