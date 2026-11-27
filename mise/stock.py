"""Stock, food settings, the activity log and undo.

Every change to stock goes through ``StockService``, which records the
before and after state of each touched row in one event. Undo applies the
inverse of those changes as a new event, so it composes with anything that
happened since (if your partner used two eggs after the wrong deduction,
undoing it still leaves those two eggs used).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from typing import Any

from .db import Database
from .units import BaseUnit, FoodConversions, convert_natural, defaults_for, format_amount, parse_amount

TRACKING = ("quantity", "presence", "staple")


class StockError(ValueError):
    pass


@dataclass
class FoodSettings:
    food_id: str
    food_name: str = ""
    tracking: str = "presence"
    base_unit: BaseUnit = "piece"
    grams_per_cup: float | None = None
    grams_per_piece: float | None = None
    unit_overrides: dict[str, float] = field(default_factory=dict)
    package_amount: float | None = None
    package_label: str | None = None
    min_amount: float | None = None
    saved: bool = False
    """False when nothing is stored yet and these are defaults."""

    @property
    def conversions(self) -> FoodConversions:
        gpc, gpp = self.grams_per_cup, self.grams_per_piece
        if gpc is None or gpp is None:
            d_gpc, d_gpp = defaults_for(self.food_name)
            gpc = gpc if gpc is not None else d_gpc
            gpp = gpp if gpp is not None else d_gpp
        return FoodConversions(self.base_unit, gpc, gpp, self.unit_overrides or None, self.package_amount)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        conv = self.conversions
        d["effective_grams_per_cup"] = conv.grams_per_cup
        d["effective_grams_per_piece"] = conv.grams_per_piece
        d["package_text"] = format_amount(self.package_amount, self.base_unit) if self.package_amount else ""
        d["min_text"] = format_amount(self.min_amount, self.base_unit) if self.min_amount else ""
        return d


@dataclass
class FoodStock:
    food_id: str
    food_name: str
    tracking: str
    base_unit: BaseUnit
    quantity: float | None
    """Total in base unit, for quantity-tracked foods."""
    have: bool
    items: list[dict]

    @property
    def display(self) -> str:
        if self.tracking == "staple":
            return "always have"
        if self.tracking == "quantity":
            return format_amount(self.quantity or 0, self.base_unit)
        return "have" if self.have else "out"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["display"] = self.display
        return d


def _row(conn: sqlite3.Connection, row_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM stock_item WHERE id = ?", (row_id,)).fetchone()
    return dict(r) if r else None


class _Recorder:
    """Collects row changes made inside one transaction."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.changes: list[dict] = []

    def insert(self, food_id: str, quantity: float | None, location=None, use_by=None, opened=0, row_id=None) -> int:
        cur = self.conn.execute(
            "INSERT INTO stock_item (id, food_id, quantity, location, use_by, opened) VALUES (?, ?, ?, ?, ?, ?)",
            (row_id, food_id, quantity, location, use_by, opened),
        )
        new_id = cur.lastrowid
        self.changes.append({"row_id": new_id, "before": None, "after": _row(self.conn, new_id)})
        return new_id

    def set_quantity(self, row_id: int, quantity: float | None) -> None:
        before = _row(self.conn, row_id)
        self.conn.execute("UPDATE stock_item SET quantity = ? WHERE id = ?", (quantity, row_id))
        self.changes.append({"row_id": row_id, "before": before, "after": _row(self.conn, row_id)})

    def delete(self, row_id: int) -> None:
        before = _row(self.conn, row_id)
        self.conn.execute("DELETE FROM stock_item WHERE id = ?", (row_id,))
        self.changes.append({"row_id": row_id, "before": before, "after": None})


EPS = 1e-9


class StockService:
    def __init__(self, db: Database):
        self.db = db

    # ---- food settings -------------------------------------------------

    def settings(self, food_id: str, food_name: str = "") -> FoodSettings:
        rows = self.db.query("SELECT * FROM food_settings WHERE food_id = ?", (food_id,))
        if not rows:
            return FoodSettings(food_id=food_id, food_name=food_name)
        r = dict(rows[0])
        return FoodSettings(
            food_id=r["food_id"],
            food_name=r["food_name"] or food_name,
            tracking=r["tracking"],
            base_unit=r["base_unit"],
            grams_per_cup=r["grams_per_cup"],
            grams_per_piece=r["grams_per_piece"],
            unit_overrides=json.loads(r["unit_overrides"]) if r["unit_overrides"] else {},
            package_amount=r["package_amount"],
            package_label=r["package_label"],
            min_amount=r["min_amount"],
            saved=True,
        )

    def all_settings(self) -> dict[str, FoodSettings]:
        ids = [r["food_id"] for r in self.db.query("SELECT food_id FROM food_settings")]
        return {i: self.settings(i) for i in ids}

    def save_settings(self, s: FoodSettings, user: str) -> FoodSettings:
        if s.tracking not in TRACKING:
            raise StockError(f"tracking must be one of {', '.join(TRACKING)}")
        if s.base_unit not in ("g", "ml", "piece"):
            raise StockError("base unit must be g, ml or piece")
        old = self.settings(s.food_id, s.food_name)
        with self.db.tx() as conn:
            rec = _Recorder(conn)
            conn.execute(
                """
                INSERT INTO food_settings (food_id, food_name, tracking, base_unit, grams_per_cup,
                    grams_per_piece, unit_overrides, package_amount, package_label, min_amount, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                ON CONFLICT (food_id) DO UPDATE SET
                    food_name = excluded.food_name, tracking = excluded.tracking,
                    base_unit = excluded.base_unit, grams_per_cup = excluded.grams_per_cup,
                    grams_per_piece = excluded.grams_per_piece, unit_overrides = excluded.unit_overrides,
                    package_amount = excluded.package_amount, package_label = excluded.package_label,
                    min_amount = excluded.min_amount, updated_at = excluded.updated_at
                """,
                (
                    s.food_id,
                    s.food_name,
                    s.tracking,
                    s.base_unit,
                    s.grams_per_cup,
                    s.grams_per_piece,
                    json.dumps(s.unit_overrides) if s.unit_overrides else None,
                    s.package_amount,
                    s.package_label,
                    s.min_amount,
                ),
            )
            # Switching how a food is tracked changes what its stock rows mean.
            if old.tracking != s.tracking or (old.saved and old.base_unit != s.base_unit and s.tracking == "quantity"):
                self._convert_rows(rec, conn, s.food_id, old, s)
            name = s.food_name or s.food_id
            self._log(conn, user, "settings", f"Changed settings for {name}", rec.changes)
        return self.settings(s.food_id)

    def _convert_rows(self, rec: _Recorder, conn, food_id: str, old: FoodSettings, new: FoodSettings) -> None:
        rows = conn.execute("SELECT * FROM stock_item WHERE food_id = ?", (food_id,)).fetchall()
        if new.tracking == "quantity":
            for r in rows:
                if r["quantity"] is None:
                    # "Have" with no amount: start from one usual package if known, else 1 piece.
                    rec.set_quantity(r["id"], new.package_amount or (1 if new.base_unit == "piece" else 0))
                elif old.tracking == "quantity" and old.base_unit != new.base_unit:
                    converted = convert_natural(r["quantity"], old.base_unit, new.conversions)
                    rec.set_quantity(r["id"], converted or 0)
        else:
            has_any = any((r["quantity"] is None) or (r["quantity"] > EPS) for r in rows)
            for r in rows:
                rec.delete(r["id"])
            if new.tracking == "presence" and has_any:
                rec.insert(food_id, None)

    # ---- reading stock --------------------------------------------------

    def food_stock(self, food_id: str, food_name: str = "") -> FoodStock:
        s = self.settings(food_id, food_name)
        rows = [dict(r) for r in self.db.query("SELECT * FROM stock_item WHERE food_id = ? ORDER BY id", (food_id,))]
        qty = sum(r["quantity"] or 0 for r in rows) if s.tracking == "quantity" else None
        if s.tracking == "staple":
            have = True
        elif s.tracking == "quantity":
            have = (qty or 0) > EPS
        else:
            have = len(rows) > 0
        return FoodStock(food_id, s.food_name or food_name, s.tracking, s.base_unit, qty, have, rows)

    def known_food_ids(self) -> list[str]:
        rows = self.db.query(
            "SELECT food_id FROM food_settings UNION SELECT DISTINCT food_id FROM stock_item"
        )
        return [r["food_id"] for r in rows]

    def has_record(self, food_id: str) -> bool:
        """Whether Mise knows anything about this food (else fall back to Mealie's on-hand flag)."""
        return bool(
            self.db.query(
                "SELECT 1 FROM food_settings WHERE food_id = ? UNION SELECT 1 FROM stock_item WHERE food_id = ?",
                (food_id, food_id),
            )
        )

    # ---- changing stock -------------------------------------------------

    def add(
        self,
        food_id: str,
        amount: float | None,
        user: str,
        *,
        food_name: str = "",
        location: str | None = None,
        use_by: str | None = None,
        kind: str = "add",
        summary: str | None = None,
    ) -> dict:
        """Add a package (quantity foods) or mark as on hand (presence foods)."""
        s = self.settings(food_id, food_name)
        name = s.food_name or food_name or "item"
        with self.db.tx() as conn:
            rec = _Recorder(conn)
            if s.tracking == "quantity":
                if amount is None or amount <= 0:
                    raise StockError("amount must be more than zero")
                rec.insert(food_id, amount, location, use_by)
                text = summary or f"Added {format_amount(amount, s.base_unit)} {name}"
            elif s.tracking == "presence":
                if not conn.execute("SELECT 1 FROM stock_item WHERE food_id = ?", (food_id,)).fetchone():
                    rec.insert(food_id, None, location, use_by)
                text = summary or f"Marked {name} as on hand"
            else:
                raise StockError(f"{name} is a staple, so it isn't counted")
            return self._log(conn, user, kind, text, rec.changes)

    def use(self, food_id: str, amount: float | None, user: str, *, food_name: str = "",
            kind: str = "use", summary: str | None = None) -> dict:
        """Take stock out: oldest use-by first. Presence foods are marked out."""
        s = self.settings(food_id, food_name)
        name = s.food_name or food_name or "item"
        with self.db.tx() as conn:
            rec = _Recorder(conn)
            if s.tracking == "quantity":
                if amount is None or amount <= 0:
                    raise StockError("amount must be more than zero")
                if self._take(rec, conn, food_id, amount) >= amount - EPS:
                    raise StockError(f"there's no {name} left to use")
                text = summary or f"Used {format_amount(amount, s.base_unit)} {name}"
            elif s.tracking == "presence":
                for r in conn.execute("SELECT id FROM stock_item WHERE food_id = ?", (food_id,)).fetchall():
                    rec.delete(r["id"])
                text = summary or f"Marked {name} as out"
            else:
                raise StockError(f"{name} is a staple, so it isn't counted")
            return self._log(conn, user, kind, text, rec.changes)

    def set_total(self, food_id: str, amount: float, user: str, *, food_name: str = "") -> dict:
        """Correct a quantity food to what's actually on the shelf."""
        s = self.settings(food_id, food_name)
        name = s.food_name or food_name or "item"
        if s.tracking != "quantity":
            raise StockError(f"{name} isn't tracked by quantity")
        if amount < 0:
            raise StockError("amount can't be negative")
        with self.db.tx() as conn:
            rec = _Recorder(conn)
            current = sum(
                r["quantity"] or 0
                for r in conn.execute("SELECT quantity FROM stock_item WHERE food_id = ?", (food_id,))
            )
            diff = amount - current
            if diff < -EPS:
                self._take(rec, conn, food_id, -diff)
            elif diff > EPS:
                newest = conn.execute(
                    "SELECT * FROM stock_item WHERE food_id = ? ORDER BY id DESC LIMIT 1", (food_id,)
                ).fetchone()
                if newest:
                    rec.set_quantity(newest["id"], (newest["quantity"] or 0) + diff)
                else:
                    rec.insert(food_id, diff)
            return self._log(conn, user, "set", f"Counted {name}: {format_amount(amount, s.base_unit)}", rec.changes)

    def apply_batch(self, user: str, kind: str, summary: str, adds=(), takes=(), presents=()) -> dict:
        """Several changes as ONE event, so one Undo reverses all of them.

        adds: (food_id, amount_in_base) packages to add to quantity foods
        takes: (food_id, amount_in_base) to remove from quantity foods; takes what's there if short
        presents: food_ids to mark as on hand (have/don't foods)
        """
        with self.db.tx() as conn:
            rec = _Recorder(conn)
            for food_id, amount in adds:
                if amount and amount > EPS:
                    rec.insert(food_id, amount)
            for food_id, amount in takes:
                if amount and amount > EPS:
                    self._take(rec, conn, food_id, amount)
            for food_id in presents:
                if not conn.execute("SELECT 1 FROM stock_item WHERE food_id = ?", (food_id,)).fetchone():
                    rec.insert(food_id, None)
            return self._log(conn, user, kind, summary, rec.changes)

    def amount_from_text(self, food_id: str, food_name: str, text: str) -> float:
        """A typed amount ("2 lb", "500 g", "3") in this food's base unit."""
        parsed = parse_amount(text)
        if parsed is None:
            raise StockError(f"couldn't read the amount “{text}”; try something like 2 lb, 500 g or 3")
        value, kind = parsed
        s = self.settings(food_id, food_name)
        converted = convert_natural(value, kind, s.conversions)
        if converted is None:
            raise StockError(
                f"{food_name or 'this food'} is counted in {s.base_unit}; add its grams per cup or piece to use {text}"
            )
        return converted

    def _take(self, rec: _Recorder, conn, food_id: str, amount: float) -> float:
        """Remove ``amount`` from rows, soonest use-by (then oldest) first. Returns what couldn't be taken."""
        rows = conn.execute(
            """SELECT * FROM stock_item WHERE food_id = ?
               ORDER BY use_by IS NULL, use_by, opened DESC, id""",
            (food_id,),
        ).fetchall()
        left = amount
        for r in rows:
            if left <= EPS:
                break
            q = r["quantity"] or 0
            if q <= left + EPS:
                rec.delete(r["id"])
                left -= q
            else:
                rec.set_quantity(r["id"], q - left)
                left = 0
        return max(left, 0)

    # ---- activity and undo ---------------------------------------------

    def note(self, user: str, kind: str, summary: str) -> dict:
        """Log something that changed no stock, such as adding a shortfall to the list."""
        with self.db.tx() as conn:
            return self._log(conn, user, kind, summary, [])

    def _log(self, conn, user: str, kind: str, summary: str, changes: list[dict], undoes: int | None = None) -> dict:
        cur = conn.execute(
            "INSERT INTO event (user, kind, summary, changes, undoes) VALUES (?, ?, ?, ?, ?)",
            (user, kind, summary, json.dumps(changes), undoes),
        )
        return self._event(conn.execute("SELECT * FROM event WHERE id = ?", (cur.lastrowid,)).fetchone())

    @staticmethod
    def _event(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["changes"] = json.loads(d["changes"])
        d["can_undo"] = (
            d["undone_by"] is None and d["undoes"] is None and d["kind"] != "settings" and bool(d["changes"])
        )
        return d

    def activity(self, limit: int = 50, before_id: int | None = None) -> list[dict]:
        if before_id:
            rows = self.db.query("SELECT * FROM event WHERE id < ? ORDER BY id DESC LIMIT ?", (before_id, limit))
        else:
            rows = self.db.query("SELECT * FROM event ORDER BY id DESC LIMIT ?", (limit,))
        return [self._event(r) for r in rows]

    def undo(self, event_id: int, user: str) -> dict:
        with self.db.tx() as conn:
            r = conn.execute("SELECT * FROM event WHERE id = ?", (event_id,)).fetchone()
            if not r:
                raise StockError("no such change")
            ev = self._event(r)
            if ev["undone_by"] is not None:
                raise StockError("that change was already undone")
            if ev["kind"] == "settings":
                raise StockError("settings changes can't be undone here; edit the settings instead")
            if ev["undoes"] is not None:
                raise StockError("an undo can't be undone; make the change again instead")
            rec = _Recorder(conn)
            for ch in reversed(ev["changes"]):
                self._invert(rec, conn, ch)
            result = self._log(conn, user, "undo", f"Undid: {ev['summary']}", rec.changes, undoes=event_id)
            conn.execute("UPDATE event SET undone_by = ? WHERE id = ?", (result["id"], event_id))
            return result

    def _invert(self, rec: _Recorder, conn, ch: dict) -> None:
        before, after = ch["before"], ch["after"]
        row_id = ch["row_id"]
        current = _row(conn, row_id)
        if before is None:  # row was created
            if current is None:
                return
            if after["quantity"] is None or current["quantity"] is None:
                rec.delete(row_id)
                return
            remaining = current["quantity"] - after["quantity"]
            if remaining <= EPS:
                rec.delete(row_id)
            else:
                rec.set_quantity(row_id, remaining)
        elif after is None:  # row was deleted
            if current is None:
                rec.insert(
                    before["food_id"], before["quantity"], before["location"], before["use_by"],
                    before["opened"], row_id=row_id,
                )
            elif before["quantity"] is not None and current["quantity"] is not None:
                rec.set_quantity(row_id, current["quantity"] + before["quantity"])
        else:  # quantity changed
            delta = (before["quantity"] or 0) - (after["quantity"] or 0)
            if current is None:
                if delta > EPS:
                    rec.insert(before["food_id"], delta, before["location"], before["use_by"], before["opened"], row_id=row_id)
            else:
                new_q = (current["quantity"] or 0) + delta
                if new_q <= EPS:
                    rec.delete(row_id)
                else:
                    rec.set_quantity(row_id, new_q)
