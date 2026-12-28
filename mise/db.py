"""SQLite storage. One file, one connection, guarded by a lock.

Mise is a two-person app; a single serialized connection is plenty and keeps
every stock change and its event log entry in one transaction.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager

MIGRATIONS: list[str] = [
    # 1: phase 2 schema
    """
    CREATE TABLE food_settings (
        food_id TEXT PRIMARY KEY,           -- Mealie food id
        food_name TEXT NOT NULL DEFAULT '', -- cached for display; Mealie owns the name
        tracking TEXT NOT NULL DEFAULT 'presence'
            CHECK (tracking IN ('quantity', 'presence', 'staple')),
        base_unit TEXT NOT NULL DEFAULT 'piece' CHECK (base_unit IN ('g', 'ml', 'piece')),
        grams_per_cup REAL,
        grams_per_piece REAL,
        unit_overrides TEXT,                -- JSON {"can": 400}
        package_amount REAL,                -- usual package, in base unit
        package_label TEXT,                 -- "2 lb bag"
        min_amount REAL,                    -- low-stock minimum (phase 3)
        updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );

    CREATE TABLE stock_item (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        food_id TEXT NOT NULL,
        quantity REAL,                      -- base unit; NULL for have/don't foods
        location TEXT,
        use_by TEXT,
        opened INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );
    CREATE INDEX stock_item_food ON stock_item (food_id);

    CREATE TABLE event (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        user TEXT NOT NULL,
        kind TEXT NOT NULL,                 -- add, use, set, have, settings, cooked, bought, undo
        summary TEXT NOT NULL,
        changes TEXT NOT NULL DEFAULT '[]', -- JSON [{row_id, before, after}]
        undoes INTEGER REFERENCES event (id),
        undone_by INTEGER REFERENCES event (id)
    );
    """,
    # 2: phase 3, cooking and put-away
    """
    CREATE TABLE person (
        id TEXT PRIMARY KEY,                -- Mealie user id
        name TEXT NOT NULL
    );

    CREATE TABLE sync_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );

    -- One row per Mealie "I Made This" timeline event Mise has handled.
    CREATE TABLE cooked (
        timeline_event_id TEXT PRIMARY KEY,
        recipe_id TEXT NOT NULL,
        recipe_name TEXT NOT NULL DEFAULT '',
        user TEXT NOT NULL,
        event_id INTEGER REFERENCES event (id),  -- the stock change, for Undo
        detail TEXT NOT NULL DEFAULT '',          -- what was taken out, for display
        ts TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );

    -- Shopping-list items checked off in Mealie, waiting to be put away.
    CREATE TABLE put_away (
        item_id TEXT PRIMARY KEY,           -- Mealie shopping list item id
        list_id TEXT,
        food_id TEXT,
        food_name TEXT NOT NULL DEFAULT '',
        display TEXT NOT NULL DEFAULT '',
        suggested_amount REAL,              -- base unit; NULL for have/don't foods or unknown
        suggested_text TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending', 'applied', 'skipped', 'ignored')),
        seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        event_id INTEGER REFERENCES event (id)
    );
    CREATE INDEX put_away_status ON put_away (status);
    """,
    # 3: barcodes
    """
    -- What Mise knows about a product barcode: Open Food Facts' answer, and once
    -- someone has confirmed it, which Mealie food it is and how much is in it.
    CREATE TABLE barcode (
        code TEXT PRIMARY KEY,              -- digits; 12-digit UPC-A stored as 13-digit EAN
        food_id TEXT,                       -- Mealie food; NULL until someone picks it
        package_text TEXT NOT NULL DEFAULT '',  -- "500 g", "12"; converted to the food's base unit when used
        product_name TEXT NOT NULL DEFAULT '',
        brand TEXT NOT NULL DEFAULT '',
        quantity_text TEXT NOT NULL DEFAULT '', -- Open Food Facts' own wording, for display
        off_found INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );
    """,
    # 4: per-food units (how it's bought, counted and cooked with)
    """
    -- One food's own units, each defined by another: 1 box = 4 stick, 1 stick = 0.5 cup.
    CREATE TABLE food_unit (
        food_id TEXT NOT NULL,
        name TEXT NOT NULL,                 -- singular, lowercase: "box", "2 lb bag"
        plural TEXT,                        -- when it isn't name + s
        amount REAL,                        -- one of this is `amount` of `of_unit`; NULL for a known unit
        of_unit TEXT,                       -- another of this food's units, or a standard one (cup, lb, g)
        buy INTEGER NOT NULL DEFAULT 0,     -- bought like this
        recipe INTEGER NOT NULL DEFAULT 0,  -- recipes ask for it
        default_buy INTEGER NOT NULL DEFAULT 0,
        position INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (food_id, name)
    );

    -- What stock is shown and counted in; NULL keeps the base unit (g, ml, piece).
    -- package_amount, package_label and unit_overrides are no longer read: they move to food_unit here.
    ALTER TABLE food_settings ADD COLUMN count_unit TEXT;

    INSERT OR IGNORE INTO food_unit (food_id, name, amount, of_unit, recipe, position)
        SELECT fs.food_id, lower(trim(j.key)), j.value, fs.base_unit, 1, 10
        FROM food_settings fs, json_each(fs.unit_overrides) j
        WHERE fs.unit_overrides IS NOT NULL AND json_valid(fs.unit_overrides);

    INSERT OR IGNORE INTO food_unit (food_id, name, amount, of_unit, buy, default_buy, position)
        SELECT food_id,
            CASE
                WHEN trim(COALESCE(package_label, '')) = '' THEN 'package'
                WHEN trim(package_label) NOT GLOB '*[^0-9]*' THEN trim(package_label) || '-pack'
                ELSE lower(trim(package_label))
            END,
            package_amount, base_unit, 1, 1, 0
        FROM food_settings WHERE package_amount IS NOT NULL AND package_amount > 0;

    -- Which of a food's units recipes in Mealie use, learned as recipes are checked.
    CREATE TABLE recipe_unit (
        food_id TEXT NOT NULL,
        unit_name TEXT NOT NULL,            -- Mealie unit name, lowercase; '' for none ("2 eggs")
        recipe_id TEXT NOT NULL,
        seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
        PRIMARY KEY (food_id, unit_name, recipe_id)
    );

    -- A remembered barcode is one of the food's buy units.
    ALTER TABLE barcode ADD COLUMN unit_name TEXT;
    UPDATE barcode SET unit_name = (
        SELECT u.name FROM food_unit u WHERE u.food_id = barcode.food_id AND u.default_buy = 1
    ) WHERE package_text = '' AND food_id IS NOT NULL;
    """,
    # 5: food types, for grouping the pantry list
    """
    -- A type someone picked for a food. Foods without a row get one guessed from their name.
    CREATE TABLE food_type (
        food_id TEXT PRIMARY KEY,
        type TEXT NOT NULL
    );
    """,
    """
    -- Recipe amounts Mise has already looked at on Mealie shopping list items, by recipe
    -- reference id, so only what a recipe newly adds gets trimmed to what you're short.
    CREATE TABLE list_recipe_ref (
        ref_id TEXT PRIMARY KEY,
        amount REAL NOT NULL
    );
    """,
    """
    -- Shopping list items Mise couldn't trim because a unit doesn't convert for the food.
    -- warn: this item's own unit is the problem, and its note carries a warning.
    -- note: the item's note before the warning; refs: {ref_id: amount seen before}, put
    -- back once the food's units are fixed so the item gets trimmed after all.
    CREATE TABLE unit_flag (
        item_id TEXT PRIMARY KEY,
        food_id TEXT NOT NULL,
        food_name TEXT NOT NULL DEFAULT '',
        unit_name TEXT NOT NULL DEFAULT '',
        reason TEXT NOT NULL DEFAULT '',
        warn INTEGER NOT NULL DEFAULT 0,
        note TEXT NOT NULL DEFAULT '',
        refs TEXT NOT NULL DEFAULT '{}',
        ts TEXT NOT NULL
    );
    """,
    """
    -- 0: only when a recipe needs it. Such foods never show as low or out on their own;
    -- recipes still flag them short. Every food starts out kept stocked.
    ALTER TABLE food_settings ADD COLUMN keep_stocked INTEGER NOT NULL DEFAULT 1;
    """,
    """
    -- The household's Kroger sign-in ("account") and chosen store ("store"), as JSON.
    CREATE TABLE kroger_state (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );

    -- The Kroger product someone chose for a food ("food:<Mealie id>"), or for a list line
    -- without one ("text:<line>"). Kroger's rules for its API say not to store data about what
    -- went in a cart or what was searched for, so no prices, quantities or guesses here.
    CREATE TABLE kroger_product (
        item_key TEXT PRIMARY KEY,
        upc TEXT NOT NULL,
        description TEXT NOT NULL DEFAULT ''
    );

    -- Shopping list items marked as sent to Kroger, until they're checked off in Mealie.
    -- About the list, not the cart: no products here.
    CREATE TABLE kroger_sent (
        item_id TEXT PRIMARY KEY,           -- Mealie shopping list item id
        quantity REAL NOT NULL,             -- the item's quantity then: Mealie may add to it later
        user TEXT NOT NULL,
        ts TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );
    """,
]


class DataDirError(RuntimeError):
    """The database folder can't be written, almost always a host folder owned by root."""

    def __init__(self, path: str, cause: Exception):
        folder = os.path.dirname(os.path.abspath(path))
        uid = os.getuid() if hasattr(os, "getuid") else "?"
        gid = os.getgid() if hasattr(os, "getgid") else "?"
        super().__init__(
            f"Mise can't write its database at {path} ({cause}). "
            f"Mise runs as user {uid}:{gid}, so the host folder mounted at {folder} must belong to it. "
            f"On TrueNAS, run in the shell: sudo chown -R {uid}:{gid} <host folder>, then restart the app."
        )


class Database:
    def __init__(self, path: str):
        try:
            if path != ":memory:":
                os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys = ON")
            if path != ":memory:":
                self.conn.execute("PRAGMA journal_mode = WAL")
        except (PermissionError, sqlite3.OperationalError) as e:
            raise DataDirError(path, e) from e
        self.lock = threading.RLock()
        self.on_commit: list = []
        """Callables run (with no arguments) after every committed write, e.g. to tell Home Assistant."""
        self._migrate()

    def _migrate(self) -> None:
        with self.lock:
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
                self.conn.executescript("BEGIN;" + sql + f"PRAGMA user_version = {i}; COMMIT;")

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")
                for fn in list(self.on_commit):
                    try:
                        fn()
                    except Exception:  # a listener must never break a write
                        pass

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, params).fetchall()
