"""Taking a recipe's ingredients out of stock when someone cooks it."""

from __future__ import annotations

from .check import check_recipe
from .stock import EPS, StockService
from .units import format_amount, from_base, unit_label


def _fmt(q: float) -> str:
    return str(int(round(q))) if abs(q - round(q)) < 0.01 else f"{q:.2f}".rstrip("0").rstrip(".")


def deduct_recipe(
    stock: StockService,
    recipe: dict,
    user: str,
    *,
    servings: float | None = None,
    timeline_event_id: str | None = None,
) -> dict:
    """Take out what the recipe uses, as one undoable event.

    Only counted foods change: a have/don't food (a jar of cumin) isn't used up by one
    recipe, and staples are never counted. Takes what's there when stock is short.
    Returns the cooked record, including the stock event id for Undo.
    """
    check = check_recipe(recipe, stock, servings=servings)
    takes: list[tuple[str, float]] = []
    parts: list[str] = []
    skipped: list[str] = []
    for line in check.lines:
        if not line.food_id or line.tracking != "quantity":
            continue
        if line.status == "cant_check" or not line.need_base:
            skipped.append(line.food_name)
            continue
        take = min(line.need_base, line.have_base or 0)
        if take <= EPS:
            continue
        takes.append((line.food_id, take))
        settings = stock.settings(line.food_id, line.food_name)
        shown = from_base(take, line.unit, settings.conversions) if line.unit else None
        if shown:
            parts.append(f"{_fmt(shown)} {unit_label(line.unit)} {line.food_name}".replace("  ", " "))
        else:
            parts.append(f"{format_amount(take, settings.base_unit)} {line.food_name}")

    detail = ", ".join(parts) if parts else "nothing counted"
    summary = f"Cooked {check.name}: {detail}"
    if skipped:
        summary += f" (couldn't convert {', '.join(skipped)})"
    event = stock.apply_batch(user, "cooked", summary, takes=takes)

    with stock.db.tx() as conn:
        if timeline_event_id:
            conn.execute(
                """INSERT OR REPLACE INTO cooked (timeline_event_id, recipe_id, recipe_name, user, event_id, detail)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (timeline_event_id, check.recipe_id, check.name, user, event["id"], detail),
            )
    return {"event": event, "recipe": check.name, "detail": detail, "skipped": skipped}


def recent_cooked(stock: StockService, hours: int = 12) -> list[dict]:
    """Cooked events from the last few hours that can still be undone, for the pantry banner."""
    rows = stock.db.query(
        """SELECT c.*, e.undone_by FROM cooked c JOIN event e ON e.id = c.event_id
           WHERE c.ts >= strftime('%Y-%m-%dT%H:%M:%fZ', 'now', ?)
           ORDER BY c.ts DESC""",
        (f"-{hours} hours",),
    )
    return [dict(r) for r in rows if r["undone_by"] is None]
