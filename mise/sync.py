"""Watching Mealie: "I Made This" deducts stock, checked-off list items fill the put-away tray,
and recipes added to a list from Mealie get trimmed to what you're short (see trim.py).

Mealie doesn't send a dedicated "made this" event, so Mise polls once a minute.
A Mealie notifier pointed at /api/hooks/mealie makes it react within seconds.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone

from . import putaway, trim
from .cooking import deduct_recipe
from .mealie import MealieClient, MealieError
from .stock import StockService

log = logging.getLogger("mise.sync")


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class Syncer:
    def __init__(self, stock: StockService, mealie: MealieClient, interval: float = 60, trim_lists: bool = True):
        self.stock = stock
        self.mealie = mealie
        self.interval = interval
        self.trim_lists = trim_lists
        self._run_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.household_id: str | None = None
        self.household_slug: str | None = None
        self.last_error: str | None = None
        self.on_shopping_items: list = []
        """Called with every shopping list item read from Mealie, each pass (Home Assistant's Shopping list)."""

    # ---- state ------------------------------------------------------------

    def _get(self, key: str) -> str | None:
        rows = self.stock.db.query("SELECT value FROM sync_state WHERE key = ?", (key,))
        return rows[0]["value"] if rows else None

    def _set(self, key: str, value: str) -> None:
        with self.stock.db.tx() as conn:
            conn.execute("INSERT OR REPLACE INTO sync_state (key, value) VALUES (?, ?)", (key, value))

    def person_name(self, user_id: str | None) -> str:
        if user_id:
            rows = self.stock.db.query("SELECT name FROM person WHERE id = ?", (str(user_id),))
            if rows:
                return rows[0]["name"]
        return "Someone in Mealie"

    # ---- one pass ---------------------------------------------------------

    def run_once(self) -> dict:
        """Check Mealie once. Safe to call from several places; runs one at a time."""
        with self._run_lock:
            result = {"cooked": [], "new_put_away": 0, "auto_put_away": None, "trimmed": None}
            try:
                if self.household_id is None:
                    me = self.mealie.me()
                    self.household_id = str(me.get("householdId") or "")
                    self.household_slug = str(me.get("householdSlug") or "")
                result["cooked"] = self._cooking()
                result["new_put_away"], result["trimmed"] = self._lists()
                ev = putaway.auto_apply_stale(self.stock)
                result["auto_put_away"] = ev["summary"] if ev else None
                self.last_error = None
            except MealieError as e:
                self.last_error = str(e)
                log.warning("sync with Mealie failed: %s", e)
            return result

    def _cooking(self) -> list[str]:
        started = self._get("watch_started")
        if started is None:
            # First run: only react to cooking from now on, not the whole history.
            self._set("watch_started", datetime.now(timezone.utc).isoformat())
            return []
        since = _parse_ts(started)
        done = []
        for ev in reversed(self.mealie.timeline_made_events()):
            if self.household_id and str(ev.get("householdId") or "") not in ("", self.household_id):
                continue
            created = _parse_ts(ev.get("createdAt"))
            if since and created and created < since:
                continue
            if self.stock.db.query("SELECT 1 FROM cooked WHERE timeline_event_id = ?", (ev["id"],)):
                continue
            try:
                recipe = self.mealie.recipe(str(ev["recipeId"]))
            except MealieError as e:
                if e.status == 404:  # recipe deleted since; nothing to take out
                    self._mark_cooked(ev, "", "recipe no longer exists")
                    continue
                raise
            out = deduct_recipe(
                self.stock, recipe, self.person_name(ev.get("userId")), timeline_event_id=ev["id"]
            )
            done.append(out["event"]["summary"])
        return done

    def _mark_cooked(self, ev: dict, name: str, detail: str) -> None:
        with self.stock.db.tx() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO cooked (timeline_event_id, recipe_id, recipe_name, user, detail) "
                "VALUES (?, ?, ?, ?, ?)",
                (ev["id"], str(ev.get("recipeId") or ""), name, "Mise", detail),
            )

    @property
    def lock(self) -> threading.Lock:
        """Held during a pass. Hold it to add to a list and mark_added() before Mise looks."""
        return self._run_lock

    @property
    def watching_lists(self) -> bool:
        """Whether checked-off items go in the put-away tray (they do from the second pass on)."""
        return self._get("lists_started") is not None

    def mark_added(self, items: list[dict]) -> None:
        """Items Mise itself just put on a list: already only what's short, so never trimmed."""
        trim.mark_seen(self.stock, items)

    def _trim(self, items: list[dict]) -> str | None:
        if self._get("trim_started") is None:
            # First look (or first since updating): what's already on the lists stays.
            trim.mark_seen(self.stock, items)
            self._set("trim_started", datetime.now(timezone.utc).isoformat())
            return None
        trim.forget_missing(self.stock, items)
        if not self.trim_lists:
            trim.mark_seen(self.stock, items)
            return None
        result = trim.trim(self.stock, self.mealie, items, self.household_slug)
        for flag in result["flagged"]:
            self.stock.note("Mise", "unit_problem", trim.flag_summary(flag))
        text = trim.summary(result)
        if text:
            self.stock.note("Mise", "trimmed", text)
        self._list_changed = bool(text or result["flagged"] or result["resolved"])
        return text

    def _lists(self) -> tuple[int, str | None]:
        items = self.mealie.shopping_items()
        self._list_changed = False
        trimmed = self._trim(items)
        if self._list_changed:
            items = self.mealie.shopping_items()
        for listener in self.on_shopping_items:
            try:
                listener(items)
            except Exception:
                log.exception("a shopping list listener failed")
        first = self._get("lists_started") is None
        new = 0
        for item in items:
            if not item.get("checked"):
                continue
            if first:
                putaway.ignore_existing(self.stock, item)
            elif putaway.record_checked(self.stock, item):
                new += 1
        putaway.unchecked(self.stock, [i["id"] for i in items if not i.get("checked")])
        if first:
            self._set("lists_started", datetime.now(timezone.utc).isoformat())
        return new, trimmed

    # ---- background loop --------------------------------------------------

    def poke(self) -> None:
        """Run a pass soon (from the Mealie notifier hook), without waiting for the minute."""
        self._wake.set()

    def start(self) -> None:
        if self._thread:
            return
        self._thread = threading.Thread(target=self._loop, name="mise-sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:  # never let the loop die
                log.exception("sync pass crashed")
            self._wake.wait(self.interval)
            self._wake.clear()
