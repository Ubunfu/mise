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

from . import foodtypes
from .db import Database
from .units import (
    BaseUnit,
    FoodConversions,
    standard_unit,
    FoodUnit,
    amount_in_base,
    convert_natural,
    defaults_for,
    derive_base,
    format_count,
    normalize,
    pluralize,
    relation,
    starter_for,
    unit_label,
)

TRACKING = ("quantity", "presence", "staple")


class StockError(ValueError):
    pass


@dataclass
class FoodSettings:
    food_id: str
    food_name: str = ""
    tracking: str = "presence"
    base_unit: BaseUnit = "piece"
    """What the stock number is kept in. Follows the count unit when there is one."""
    grams_per_cup: float | None = None
    grams_per_piece: float | None = None
    units: list[FoodUnit] = field(default_factory=list)
    count_unit: str | None = None
    """What stock is shown and counted in ("stick"); None shows the base unit."""
    min_amount: float | None = None
    keep_stocked: bool = True
    """False: "only when a recipe needs it". Never low or out on its own, only short on recipes."""
    saved: bool = False
    """False when nothing is stored yet and these are defaults."""

    @property
    def conversions(self) -> FoodConversions:
        gpc, gpp = self.grams_per_cup, self.grams_per_piece
        if gpc is None or gpp is None:
            d_gpc, d_gpp = defaults_for(self.food_name)
            gpc = gpc if gpc is not None else d_gpc
            gpp = gpp if gpp is not None else d_gpp
        return FoodConversions(self.base_unit, gpc, gpp, units=tuple(self.units), count_unit=self.count_unit)

    @property
    def default_buy(self) -> FoodUnit | None:
        return self.conversions.default_buy

    @property
    def package_amount(self) -> float | None:
        """One of the default buy unit, in the base unit."""
        u = self.default_buy
        return self.conversions.value_of(u.name) if u else None

    @property
    def package_label(self) -> str | None:
        u = self.default_buy
        return u.name if u else None

    @property
    def stepper_like(self) -> bool:
        """Counted in whole things (eggs, sticks, heads) rather than measured (cups, grams)."""
        if not self.count_unit:
            return self.base_unit == "piece"
        if self.conversions.find(self.count_unit):
            return True
        std = standard_unit(self.count_unit)
        return not (std and std[0] != "count")

    def fmt(self, amount: float) -> str:
        """An amount in the base unit, shown in the count unit: "2.5 sticks"."""
        return format_count(amount, self.conversions)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        conv = self.conversions
        d["effective_grams_per_cup"] = conv.grams_per_cup
        d["effective_grams_per_piece"] = conv.grams_per_piece
        d["package_amount"] = self.package_amount
        d["package_label"] = self.package_label
        d["package_text"] = self.fmt(self.package_amount) if self.package_amount else ""
        d["min_text"] = self.fmt(self.min_amount) if self.min_amount else ""
        d["count_label"] = count_label(self)
        d["units"] = [
            {**u.to_dict(), "converts": conv.value_of(u.name) is not None, "relation": relation(u.name, conv)}
            for u in self.units
        ]
        start = starter_for(self.food_name)
        d["starter"] = (
            {"count_unit": start[0], "units": [u.to_dict() for u in start[1]], "summary": starter_summary(*start)}
            if start else None
        )
        d["uses_starter"] = bool(start) and self.count_unit == start[0] and {u.name for u in start[1]} <= {
            u.name for u in self.units
        }
        return d


def count_label(s: FoodSettings) -> str:
    """The count unit as a plural word for labels: "sticks", "grams"."""
    if not s.count_unit:
        return {"g": "grams", "ml": "millilitres", "piece": "pieces"}[s.base_unit]
    own = s.conversions.find(s.count_unit)
    return (own.plural if own and own.plural else None) or pluralize(own.name if own else s.count_unit)


def starter_summary(count_unit: str, units) -> str:
    buys = [u.name for u in units if u.buy]
    text = f"counted in {pluralize(count_unit)}"
    if buys:
        text = f"bought by the {' or '.join(buys)}, {text}" if not buys[0][0].isdigit() else f"bought as {' or '.join(buys)}, {text}"
    return text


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
    display: str = ""
    count_unit: str | None = None
    count_value: float = 1.0
    """Base units in one count unit, so +/- can step by one."""
    stepper: bool = False
    """Counted in whole things (eggs, sticks), so a +/- stepper makes sense."""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _display(s: FoodSettings, qty: float | None, have: bool) -> str:
    if s.tracking == "staple":
        return "always have"
    if s.tracking == "quantity":
        return s.fmt(qty or 0)
    return "have" if have else "out"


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
            # Not set up yet: a common food starts with its usual units, ready for "Count it".
            start = starter_for(food_name)
            if start:
                count, units = start
                return FoodSettings(food_id=food_id, food_name=food_name, units=list(units), count_unit=count,
                                    base_unit=derive_base(units, count, "piece"))
            return FoodSettings(food_id=food_id, food_name=food_name)
        r = dict(rows[0])
        units = [
            FoodUnit(u["name"], u["amount"], u["of_unit"], bool(u["buy"]), bool(u["recipe"]), bool(u["default_buy"]),
                     u["plural"])
            for u in self.db.query("SELECT * FROM food_unit WHERE food_id = ? ORDER BY position, name", (food_id,))
        ]
        return FoodSettings(
            food_id=r["food_id"],
            food_name=r["food_name"] or food_name,
            tracking=r["tracking"],
            base_unit=r["base_unit"],
            grams_per_cup=r["grams_per_cup"],
            grams_per_piece=r["grams_per_piece"],
            units=units,
            count_unit=r["count_unit"],
            min_amount=r["min_amount"],
            keep_stocked=bool(r["keep_stocked"]),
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
        s.units = _clean_units(s.units, s.food_name)
        s.count_unit = normalize(s.count_unit) or None
        s.base_unit = derive_base(s.units, s.count_unit, s.base_unit)
        _check_units(s)
        old = self.settings(s.food_id, s.food_name)
        with self.db.tx() as conn:
            rec = _Recorder(conn)
            conn.execute(
                """
                INSERT INTO food_settings (food_id, food_name, tracking, base_unit, grams_per_cup,
                    grams_per_piece, count_unit, min_amount, keep_stocked, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                ON CONFLICT (food_id) DO UPDATE SET
                    food_name = excluded.food_name, tracking = excluded.tracking,
                    base_unit = excluded.base_unit, grams_per_cup = excluded.grams_per_cup,
                    grams_per_piece = excluded.grams_per_piece, count_unit = excluded.count_unit,
                    min_amount = excluded.min_amount, keep_stocked = excluded.keep_stocked,
                    updated_at = excluded.updated_at
                """,
                (s.food_id, s.food_name, s.tracking, s.base_unit, s.grams_per_cup, s.grams_per_piece,
                 s.count_unit, s.min_amount, int(s.keep_stocked)),
            )
            conn.execute("DELETE FROM food_unit WHERE food_id = ?", (s.food_id,))
            conn.executemany(
                """INSERT INTO food_unit (food_id, name, plural, amount, of_unit, buy, recipe, default_buy, position)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (s.food_id, u.name, u.plural, u.amount, u.of, int(u.buy), int(u.recipe), int(u.default_buy), i)
                    for i, u in enumerate(s.units)
                ],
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
                    # "Have" with no amount: start from one usual package if known, else one of what it's counted in.
                    rec.set_quantity(r["id"], new.package_amount or new.conversions.count_value)
                elif old.tracking == "quantity" and old.base_unit != new.base_unit:
                    converted = convert_natural(r["quantity"], old.base_unit, new.conversions)
                    if converted is None:
                        raise StockError(
                            f"Mise can't turn the {old.fmt(r['quantity'])} of {new.food_name or 'this food'} "
                            f"you have into {count_label(new)}; add a unit that links them, or count what you have after"
                        )
                    rec.set_quantity(r["id"], converted)
        else:
            has_any = any((r["quantity"] is None) or (r["quantity"] > EPS) for r in rows)
            for r in rows:
                rec.delete(r["id"])
            if new.tracking == "presence" and has_any:
                rec.insert(food_id, None)

    def apply_starter(self, food_id: str, food_name: str, user: str) -> FoodSettings:
        """Switch a food to its usual units, keeping anything extra you added."""
        start = starter_for(food_name)
        if not start:
            raise StockError(f"Mise has no usual setup for {food_name or 'this food'}")
        count, units = start
        s = self.settings(food_id, food_name)
        names = {u.name for u in units}
        keep = [u for u in s.units if u.name not in names]
        if any(u.default_buy for u in units):
            keep = [FoodUnit(u.name, u.amount, u.of, u.buy, u.recipe, False, u.plural) for u in keep]
        s.units = list(units) + keep
        s.count_unit = count
        s.tracking = "quantity"
        s.food_name = s.food_name or food_name
        return self.save_settings(s, user)

    def set_keep_stocked(self, food_id: str, food_name: str, keep: bool, user: str) -> FoodSettings:
        """Keep a food stocked, or want it only when a recipe needs it. Touches nothing else."""
        with self.db.tx() as conn:
            conn.execute(
                """
                INSERT INTO food_settings (food_id, food_name, keep_stocked) VALUES (?, ?, ?)
                ON CONFLICT (food_id) DO UPDATE SET keep_stocked = excluded.keep_stocked,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                (food_id, food_name, int(keep)),
            )
            name = food_name or food_id
            what = "keep stocked" if keep else "only when a recipe needs it"
            self._log(conn, user, "settings", f"{name}: {what}", [])
        return self.settings(food_id, food_name)

    # ---- food types --------------------------------------------------------

    def food_types(self) -> dict[str, str]:
        """Types someone picked, by food id. Foods not in here go by foodtypes.guess."""
        return {r["food_id"]: r["type"] for r in self.db.query("SELECT food_id, type FROM food_type")}

    def food_type(self, food_id: str, food_name: str = "") -> tuple[str, bool]:
        """(type, picked): the picked type, else a guess from the name."""
        rows = self.db.query("SELECT type FROM food_type WHERE food_id = ?", (food_id,))
        return (rows[0]["type"], True) if rows else (foodtypes.guess(food_name), False)

    def set_food_type(self, food_id: str, food_name: str, food_type: str | None, user: str) -> tuple[str, bool]:
        """Pick a food's type; None goes back to Mise's guess."""
        try:
            t = foodtypes.clean(food_type)
        except ValueError as e:
            raise StockError(str(e)) from e
        name = food_name or "this food"
        with self.db.tx() as conn:
            if t is None:
                conn.execute("DELETE FROM food_type WHERE food_id = ?", (food_id,))
                summary = f"{name} is grouped by Mise's guess again ({foodtypes.guess(food_name)})"
            else:
                conn.execute(
                    "INSERT INTO food_type (food_id, type) VALUES (?, ?) "
                    "ON CONFLICT (food_id) DO UPDATE SET type = excluded.type",
                    (food_id, t),
                )
                summary = f"Moved {name} to {t}"
            self._log(conn, user, "settings", summary, [])
        return self.food_type(food_id, food_name)

    # ---- recipe units -----------------------------------------------------

    def note_recipe_units(self, recipe_id: str, pairs) -> None:
        """Remember which units a recipe uses for which foods: (food_id, unit name) pairs."""
        if not recipe_id:
            return
        rows = [(f, u, recipe_id) for f, u in pairs if f]
        if rows:
            with self.db.tx() as conn:
                conn.executemany(
                    "INSERT OR IGNORE INTO recipe_unit (food_id, unit_name, recipe_id) VALUES (?, ?, ?)", rows
                )

    def recipe_units(self, food_id: str, food_name: str = "") -> list[dict]:
        """The units your recipes ask for this food in, and whether each converts."""
        s = self.settings(food_id, food_name)
        conv = s.conversions
        rows = self.db.query(
            """SELECT unit_name, COUNT(DISTINCT recipe_id) AS recipes FROM recipe_unit
               WHERE food_id = ? GROUP BY unit_name ORDER BY recipes DESC, unit_name""",
            (food_id,),
        )
        out = []
        for r in rows:
            name = r["unit_name"]
            unit = {"name": name} if name else None
            converts = conv.value_of(name) is not None if name else (conv.values.get("piece") is not None)
            out.append({
                "name": name,
                "label": name or "no unit (whole ones)",
                "recipes": r["recipes"],
                "converts": converts,
                "relation": relation(name, conv) if name and converts else None,
                "own": conv.find(name) is not None if name else False,
                "unit_label": unit_label(unit),
            })
        return out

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
        return FoodStock(
            food_id, s.food_name or food_name, s.tracking, s.base_unit, qty, have, rows,
            display=_display(s, qty, have), count_unit=s.count_unit, count_value=s.conversions.count_value,
            stepper=s.tracking == "quantity" and s.stepper_like,
        )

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

    def barcode_count(self, food_id: str) -> int:
        return self.db.query("SELECT COUNT(*) AS n FROM barcode WHERE food_id = ?", (food_id,))[0]["n"]

    # ---- moving and removing pantry foods ---------------------------------

    # Tables whose rows belong to one pantry food. recipe_unit stays put: it says
    # which units recipes use for the Mealie food, and those recipes don't change.
    _FOOD_TABLES = ("food_settings", "food_unit", "stock_item", "food_type")

    def move_food(self, old_id: str, new_id: str, new_name: str, user: str, old_name: str = "") -> dict:
        """Make this pantry entry a different Mealie food: its stock, units, type and barcodes go with it.

        The old Mealie food isn't touched, since recipes may use it.
        """
        if old_id == new_id:
            raise StockError(f"this is already {new_name or 'that food'}")
        if self.has_record(new_id):
            raise StockError(
                f"{new_name or 'that food'} is already in your pantry; remove one of them first, "
                "then add its stock to the other"
            )
        old_name = old_name or self.settings(old_id).food_name or "this food"
        with self.db.tx() as conn:
            for table in self._FOOD_TABLES:
                conn.execute(f"UPDATE {table} SET food_id = ? WHERE food_id = ?", (new_id, old_id))
            conn.execute("UPDATE food_settings SET food_name = ? WHERE food_id = ?", (new_name, new_id))
            codes = conn.execute("UPDATE barcode SET food_id = ? WHERE food_id = ?", (new_id, old_id)).rowcount
            event = self._log(conn, user, "settings", f"Changed {old_name} to {new_name}", [])
        return {"event": event, "barcodes": codes}

    def forget_food(self, food_id: str, user: str, food_name: str = "") -> dict:
        """Take a food out of Mise's pantry. The Mealie food stays, for recipes.

        Its barcodes forget which food they are, so the next scan asks again.
        """
        name = food_name or self.settings(food_id).food_name or "this food"
        with self.db.tx() as conn:
            rows = sum(
                conn.execute(f"DELETE FROM {table} WHERE food_id = ?", (food_id,)).rowcount
                for table in self._FOOD_TABLES
            )
            codes = conn.execute(
                "UPDATE barcode SET food_id = NULL, unit_name = NULL WHERE food_id = ?", (food_id,)
            ).rowcount
            if not rows and not codes:
                raise StockError(f"{name} isn't in Mise's pantry")
            event = self._log(conn, user, "settings", f"Removed {name} from the pantry", [])
        return {"event": event, "barcodes": codes}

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
                text = summary or f"Added {s.fmt(amount)} {name}"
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
                text = summary or f"Used {s.fmt(amount)} {name}"
            elif s.tracking == "presence":
                for r in conn.execute("SELECT id FROM stock_item WHERE food_id = ?", (food_id,)).fetchall():
                    rec.delete(r["id"])
                # Remember the food, so it stays in the pantry (and in Low / Out) instead of vanishing.
                conn.execute(
                    "INSERT OR IGNORE INTO food_settings (food_id, food_name) VALUES (?, ?)",
                    (food_id, s.food_name or food_name),
                )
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
            return self._log(conn, user, "set", f"Counted {name}: {s.fmt(amount)}", rec.changes)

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

    def amount_from_text(self, food_id: str, food_name: str, text: str, settings: FoodSettings | None = None) -> float:
        """A typed amount ("2 boxes", "1 1/2 sticks", "500 g", or a bare "3" in the count unit) in the base unit."""
        s = settings or self.settings(food_id, food_name)
        amount = amount_in_base(text, s.conversions)
        if amount is not None:
            return amount
        from .units import parse_quantity

        name = food_name or s.food_name or "this food"
        parsed = parse_quantity(text)
        if parsed is None:
            raise StockError(f"couldn't read the amount “{text}”; try something like 2 boxes, 3 cups or 500 g")
        raise StockError(
            f"Mise doesn't know how much a “{parsed[1]}” of {name} is; add it to {name}'s units, "
            f"or give the amount in {count_label(s)}"
        )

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


def _clean_units(units, food_name: str) -> list[FoodUnit]:
    out: list[FoodUnit] = []
    seen: set[str] = set()
    for u in units:
        name = normalize(u.name)
        if not name:
            continue
        if name in seen:
            raise StockError(f"{food_name or 'this food'} has two units called “{name}”")
        seen.add(name)
        of = normalize(u.of) or None
        if u.amount is not None and u.amount <= 0:
            raise StockError(f"one {name} has to be more than zero")
        if u.amount is not None and not of:
            raise StockError(f"say what one {name} is measured in, such as 1 {name} = 4 sticks")
        if of == name:
            raise StockError(f"a {name} can't be measured in {pluralize(name)}")
        out.append(FoodUnit(name, u.amount, of if u.amount is not None else None, u.buy, u.recipe,
                            u.default_buy and u.buy, (u.plural or "").strip().lower() or None))
    buys = [u for u in out if u.buy]
    if buys and not any(u.default_buy for u in buys):
        first = buys[0]
        out[out.index(first)] = FoodUnit(first.name, first.amount, first.of, True, first.recipe, True, first.plural)
    elif sum(u.default_buy for u in out) > 1:
        keep = next(u for u in out if u.default_buy)
        out = [u if u is keep or not u.default_buy else FoodUnit(u.name, u.amount, u.of, u.buy, u.recipe, False, u.plural)
               for u in out]
    return out


def _check_units(s: FoodSettings) -> None:
    """Every unit has to lead somewhere Mise understands, or it would silently count as nothing."""
    if s.tracking != "quantity":
        return
    conv = s.conversions
    for u in s.units:
        if conv.value_of(u.name) is None:
            if u.amount is None:
                raise StockError(f"say how much one {u.name} of {s.food_name or 'this food'} is (1 {u.name} = …)")
            raise StockError(
                f"Mise can't work out what one {u.name} of {s.food_name or 'this food'} is from {u.amount:g} {u.of}; "
                f"link {u.of} to {count_label(s)} with another unit"
            )
