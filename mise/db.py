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
