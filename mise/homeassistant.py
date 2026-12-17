"""Home Assistant over MQTT.

Mise publishes its pantry to an MQTT broker (Mosquitto) using Home Assistant's
MQTT discovery, so the entities appear in Home Assistant with no custom
integration:

- Low or out, To put away, Expiring soon and Shopping list: each a count, with the
  items themselves as attributes (``names`` for a quick list, ``items`` with details)
- Last change: what changed, who and when
- an Activity event entity that fires on every change (for notifications)
- buttons: Undo last change, Sync with Mealie

Earlier versions published a stock sensor per food (and separate Running low, Use soon
and Out of sensors). Mise removes those from Home Assistant when it connects, by
clearing their retained discovery messages.

Home Assistant can also send commands: publish an event id to ``<topic>/command/undo``
to undo that change (used by the Undo action on a notification).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable

from .stock import EPS, StockError, StockService

log = logging.getLogger("mise.homeassistant")

EXPIRING_DAYS = 3
EVENT_TYPES = ["cooked", "bought", "add", "use", "set", "have", "undo", "unit_problem"]
HA_USER = "Home Assistant"
REFRESH_SECONDS = 15 * 60  # re-check use-by dates and names even when nothing changes
EVENT_MAX_AGE_SECONDS = 10 * 60
# Home Assistant won't record attributes over 16 KiB (and warns about it); stay well under.
ATTRIBUTES_MAX_BYTES = 12_000
# Sensors earlier versions published, removed on connect.
RETIRED_SENSORS = ["running_low", "use_soon", "out_of"]


def _age_seconds(ts: str) -> float:
    try:
        then = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return 0
    return (datetime.now(timezone.utc) - then).total_seconds()


def _summary(rows: list[dict], name_key: str, **extra) -> dict:
    """A count and its items, as one sensor's state and attributes.

    ``names`` is the plain list (easy in a card or notification), ``items`` has the details.
    A very long list is cut to fit Home Assistant's attribute size limit; ``more`` says how
    many were left out, and the count is still the full count.
    """
    names = [r[name_key] for r in rows]
    attrs = {"names": names, "items": rows, **extra, "more": 0}
    keep = len(rows)
    while keep and len(json.dumps(attrs)) > ATTRIBUTES_MAX_BYTES:
        keep = max(0, min(keep - 1, keep * ATTRIBUTES_MAX_BYTES // len(json.dumps(attrs))))
        attrs.update(names=names[:keep], items=rows[:keep], more=len(rows) - keep)
    return {"count": len(rows), "attributes": attrs}


class HomeAssistantBridge:
    def __init__(
        self,
        stock: StockService,
        *,
        host: str,
        port: int = 1883,
        username: str = "",
        password: str = "",
        tls: bool = False,
        discovery_prefix: str = "homeassistant",
        topic: str = "mise",
        version: str = "",
        food_names: Callable[[], dict[str, str]] | None = None,
        shopping_lists: Callable[[], list[dict]] | None = None,
        shopping_list: bool = False,
        sync_now: Callable[[], None] | None = None,
        client: Any = None,
    ):
        self.stock = stock
        self.host, self.port = host, port
        self.username, self.password, self.tls = username, password, tls
        self.prefix = discovery_prefix.strip("/")
        self.topic = topic.strip("/")
        self.version = version
        self.food_names = food_names or (lambda: {})
        self.shopping_lists = shopping_lists or (lambda: [])
        self.shopping_list = shopping_list
        """Show the Mealie shopping list (needs the Mealie poller, which feeds set_shopping_items)."""
        self._shopping: list[dict] | None = None
        self._list_names: dict[str, str] = {}
        self.sync_now = sync_now or (lambda: None)
        self.client = client
        self.connected = False
        self._dirty = threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._last_event_id = self._max_event_id()
        self._names: dict[str, str] = {}
        self._names_at = 0.0

    # ---- topics -----------------------------------------------------------

    @property
    def availability_topic(self) -> str:
        return f"{self.topic}/status"

    @property
    def state_topic(self) -> str:
        return f"{self.topic}/state"

    @property
    def event_topic(self) -> str:
        return f"{self.topic}/event"

    def food_topic(self, food_id: str) -> str:
        """Where earlier versions published each food's stock; only cleared now."""
        return f"{self.topic}/food/{food_id}"

    def command_topic(self, name: str) -> str:
        return f"{self.topic}/command/{name}"

    def _config_topic(self, component: str, object_id: str) -> str:
        return f"{self.prefix}/{component}/{self.topic}/{object_id}/config"

    # ---- lifecycle --------------------------------------------------------

    def start(self) -> None:
        """Connect in the background and keep Home Assistant up to date. Never raises for a missing broker."""
        if self.client is None:
            import paho.mqtt.client as mqtt

            self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{self.topic}-{int(time.time())}")
            if self.username:
                self.client.username_pw_set(self.username, self.password or None)
            if self.tls:
                self.client.tls_set()
            self.client.reconnect_delay_set(min_delay=2, max_delay=60)
        self.client.will_set(self.availability_topic, "offline", qos=1, retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.stock.db.on_commit.append(self.changed)
        self.client.connect_async(self.host, self.port, keepalive=60)
        self.client.loop_start()
        self._thread = threading.Thread(target=self._loop, name="mise-homeassistant", daemon=True)
        self._thread.start()
        log.info("Home Assistant: connecting to MQTT broker %s:%s", self.host, self.port)

    def stop(self) -> None:
        self._stop.set()
        self._dirty.set()
        if self.changed in self.stock.db.on_commit:
            self.stock.db.on_commit.remove(self.changed)
        if self.client is not None:
            try:
                self.client.publish(self.availability_topic, "offline", qos=1, retain=True)
                self.client.disconnect()
                self.client.loop_stop()
            except Exception:
                pass

    def changed(self) -> None:
        """Something in the database changed: publish soon (several changes are sent together)."""
        self._dirty.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._dirty.wait(timeout=REFRESH_SECONDS)
            if self._stop.is_set():
                return
            time.sleep(0.3)  # let a burst of writes settle
            self._dirty.clear()
            if self.connected:
                try:
                    self.publish_all()
                except Exception:
                    log.exception("Home Assistant: publishing failed")

    # ---- MQTT callbacks ---------------------------------------------------

    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        if getattr(reason_code, "is_failure", False):
            log.warning("Home Assistant: the MQTT broker refused the connection: %s", reason_code)
            return
        self.connected = True
        log.info("Home Assistant: connected to MQTT broker")
        client.subscribe(self.command_topic("#"), qos=1)
        client.subscribe(f"{self.prefix}/status", qos=1)  # Home Assistant restarted: send discovery again
        # Retained configs of per-food sensors from earlier versions come back here, to be cleared.
        client.subscribe(self._config_topic("sensor", "+"), qos=1)
        self.publish_discovery()
        client.publish(self.availability_topic, "online", qos=1, retain=True)
        self.publish_all()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None) -> None:
        self.connected = False
        if self._stop.is_set():
            return
        log.warning("Home Assistant: disconnected from MQTT broker (%s); retrying", reason_code)

    def _on_message(self, client, userdata, msg) -> None:
        payload = msg.payload.decode("utf-8", "replace").strip() if msg.payload else ""
        try:
            self.handle_message(msg.topic, payload)
        except Exception:
            log.exception("Home Assistant: command on %s failed", msg.topic)

    def handle_message(self, topic: str, payload: str) -> None:
        if topic == f"{self.prefix}/status":
            if payload == "online":
                self.publish_discovery()
                self.client.publish(self.availability_topic, "online", qos=1, retain=True)
                self.publish_all()
            return
        if topic.startswith(f"{self.prefix}/sensor/{self.topic}/") and topic.endswith("/config"):
            object_id = topic.split("/")[-2]
            if payload and object_id.startswith("food_"):
                self.remove_food_sensor(object_id.removeprefix("food_"))
            return
        name = topic.removeprefix(self.command_topic(""))
        if name == "undo_last":
            self.undo_last()
        elif name == "undo":
            self.undo(payload)
        elif name == "sync":
            self.sync_now()
        else:
            log.info("Home Assistant: ignoring unknown command %s", topic)

    # ---- commands ---------------------------------------------------------

    def undo(self, payload: str) -> dict | None:
        try:
            event_id = int(json.loads(payload).get("event_id")) if payload.startswith("{") else int(payload)
        except (ValueError, TypeError, AttributeError):
            log.warning("Home Assistant: undo needs a change number, got %r", payload)
            return None
        try:
            return self.stock.undo(event_id, HA_USER)
        except StockError as e:
            log.info("Home Assistant: couldn't undo %s: %s", event_id, e)
            return None

    def undo_last(self) -> dict | None:
        for ev in self.stock.activity(limit=50):
            if ev["can_undo"]:
                return self.stock.undo(ev["id"], HA_USER)
        return None

    # ---- what to publish ----------------------------------------------------

    def _device(self) -> dict:
        return {
            "identifiers": [self.topic],
            "name": "Mise",
            "manufacturer": "Mise",
            "model": "Pantry for Mealie",
            "sw_version": self.version,
        }

    def _base(self, object_id: str, name: str, icon: str) -> dict:
        return {
            "name": name,
            "unique_id": f"{self.topic}_{object_id}",
            "icon": icon,
            "device": self._device(),
            "availability_topic": self.availability_topic,
        }

    def discovery(self) -> dict[str, dict]:
        """Discovery messages for the fixed entities, by config topic."""
        out: dict[str, dict] = {}

        def summary(object_id: str, name: str, icon: str, key: str) -> None:
            c = self._base(object_id, name, icon)
            c.update(
                state_topic=self.state_topic,
                value_template=f"{{{{ value_json.{key}.count }}}}",
                json_attributes_topic=self.state_topic,
                json_attributes_template=f"{{{{ value_json.{key}.attributes | tojson }}}}",
                state_class="measurement",
                unit_of_measurement="items",
            )
            out[self._config_topic("sensor", object_id)] = c

        summary("low_or_out", "Low or out", "mdi:alert-circle-outline", "low_or_out")
        summary("to_put_away", "To put away", "mdi:basket-unfill", "put_away")
        summary("expiring_soon", "Expiring soon", "mdi:clock-alert-outline", "expiring")
        if self.shopping_list:
            summary("shopping_list", "Shopping list", "mdi:cart-outline", "shopping")

        last = self._base("last_change", "Last change", "mdi:history")
        last.update(
            state_topic=self.state_topic,
            value_template="{{ value_json.last_change.summary[:250] }}",
            json_attributes_topic=self.state_topic,
            json_attributes_template="{{ value_json.last_change | tojson }}",
        )
        out[self._config_topic("sensor", "last_change")] = last

        ev = self._base("activity", "Activity", "mdi:pot-steam-outline")
        ev.update(state_topic=self.event_topic, event_types=EVENT_TYPES)
        out[self._config_topic("event", "activity")] = ev

        b = self._base("undo_last", "Undo last change", "mdi:undo")
        b.update(command_topic=self.command_topic("undo_last"))
        out[self._config_topic("button", "undo_last")] = b

        b = self._base("sync", "Sync with Mealie", "mdi:sync")
        b.update(command_topic=self.command_topic("sync"))
        out[self._config_topic("button", "sync")] = b
        return out

    def names(self) -> dict[str, str]:
        if time.time() - self._names_at > REFRESH_SECONDS or not self._names:
            try:
                self._names = self.food_names() or self._names
            except Exception as e:  # Mealie down: keep the names we had
                log.info("Home Assistant: couldn't refresh food names from Mealie: %s", e)
            self._names_at = time.time()
        return self._names

    def set_shopping_items(self, items: list[dict]) -> None:
        """The household's shopping list items, as the Mealie poller just read them."""
        unchecked = [i for i in items if not i.get("checked")]
        if unchecked != self._shopping:
            self._shopping = unchecked
            self.changed()

    def list_names(self, list_ids: set[str]) -> dict[str, str]:
        if list_ids - set(self._list_names):
            try:
                self._list_names = {str(x["id"]): x.get("name") or "" for x in self.shopping_lists()}
            except Exception as e:
                log.info("Home Assistant: couldn't read shopping list names from Mealie: %s", e)
        return self._list_names

    def snapshot(self, today: date | None = None) -> dict:
        """The summary state, as Home Assistant will see it."""
        from . import putaway

        today = today or date.today()
        names = self.names()
        low_or_out, expiring = [], []
        for food_id in self.stock.known_food_ids():
            s = self.stock.settings(food_id, names.get(food_id, ""))
            if s.tracking == "staple":
                continue  # staples never show as low or out, same as the pantry
            fs = self.stock.food_stock(food_id, s.food_name or names.get(food_id, ""))
            name = fs.food_name or names.get(food_id) or "Unknown food"
            dated = sorted(
                r["use_by"][:10] for r in fs.items if r.get("use_by") and (r["quantity"] is None or r["quantity"] > EPS)
            )
            if dated:
                days = (date.fromisoformat(dated[0]) - today).days
                if days <= EXPIRING_DAYS:
                    expiring.append({"food": name, "use_by": dated[0], "days_left": days, "have": fs.display})
            # Same rule as the pantry's Low / Out section.
            if not s.keep_stocked:
                pass  # only when a recipe needs it: never low or out on its own
            elif not fs.have:
                low_or_out.append({"food": name, "status": "out", "have": fs.display})
            elif s.tracking == "quantity" and s.min_amount and (fs.quantity or 0) < s.min_amount - EPS:
                low_or_out.append({"food": name, "status": "low", "have": fs.display, "low_below": s.fmt(s.min_amount)})
        low_or_out.sort(key=lambda x: (x["status"] != "out", x["food"].lower()))
        expiring.sort(key=lambda x: (x["use_by"], x["food"].lower()))

        tray = [
            {"food": i["food_name"] or i["display"], "amount": i["suggested_text"] or "", "from_list": i["display"]}
            for i in putaway.pending(self.stock)
        ]
        last = next(iter(self.stock.activity(limit=1)), None)
        state = {
            "low_or_out": _summary(low_or_out, "food", out=sum(x["status"] == "out" for x in low_or_out),
                                   low=sum(x["status"] == "low" for x in low_or_out)),
            "put_away": _summary(tray, "food"),
            "expiring": _summary(expiring, "food", within_days=EXPIRING_DAYS,
                                 expired=sum(x["days_left"] < 0 for x in expiring)),
            "last_change": {
                "summary": last["summary"] if last else "",
                "user": last["user"] if last else "",
                "at": last["ts"] if last else None,
                "kind": last["kind"] if last else None,
                "event_id": last["id"] if last else None,
                "can_undo": bool(last and last["can_undo"]),
            },
        }
        if self.shopping_list:
            state["shopping"] = self._shopping_summary()
        return state

    def _shopping_summary(self) -> dict:
        if self._shopping is None:
            return {"count": None, "attributes": {"names": [], "items": []}}  # not read from Mealie yet
        lists = self.list_names({str(i.get("shoppingListId") or "") for i in self._shopping})
        rows = []
        for i in sorted(self._shopping, key=lambda i: (str(i.get("shoppingListId") or ""), i.get("position") or 0)):
            food = i.get("food") or {}
            label = i.get("label") or food.get("label") or {}
            text = (i.get("display") or food.get("name") or i.get("note") or "").strip()
            rows.append({
                "item": text,
                "list": lists.get(str(i.get("shoppingListId") or ""), ""),
                "label": label.get("name") or "",
            })
        return _summary(rows, "item")

    # ---- publishing -----------------------------------------------------------

    def publish_discovery(self) -> None:
        for topic, config in self.discovery().items():
            self.client.publish(topic, json.dumps(config), qos=1, retain=True)
        self.remove_retired()

    def remove_retired(self) -> None:
        """Clear sensors earlier versions published, so they don't linger in Home Assistant."""
        retired = list(RETIRED_SENSORS) + ([] if self.shopping_list else ["shopping_list"])
        for object_id in retired:
            self.client.publish(self._config_topic("sensor", object_id), "", qos=1, retain=True)
        # Per-food sensors Mise remembers announcing; any others are cleared as the broker replays them.
        rows = self.stock.db.query("SELECT value FROM sync_state WHERE key = 'ha_foods'")
        for food_id in json.loads(rows[0]["value"]) if rows else {}:
            self.remove_food_sensor(food_id)
        if rows:
            # Written straight to the connection: going through tx() would wake this bridge again.
            with self.stock.db.lock:
                self.stock.db.conn.execute("DELETE FROM sync_state WHERE key = 'ha_foods'")

    def remove_food_sensor(self, food_id: str) -> None:
        self.client.publish(self._config_topic("sensor", f"food_{food_id}"), "", qos=1, retain=True)
        self.client.publish(self.food_topic(food_id), "", qos=1, retain=True)

    def publish_all(self) -> None:
        with self._lock:
            state = self.snapshot()
            self.client.publish(self.state_topic, json.dumps(state), qos=1, retain=True)
            self._publish_events()

    def _max_event_id(self) -> int:
        rows = self.stock.db.query("SELECT MAX(id) AS m FROM event")
        return rows[0]["m"] or 0

    def _publish_events(self) -> None:
        rows = self.stock.db.query("SELECT id FROM event WHERE id > ? ORDER BY id", (self._last_event_id,))
        for r in rows:
            ev = next(e for e in self.stock.activity(limit=1, before_id=r["id"] + 1))
            self._last_event_id = ev["id"]
            if ev["kind"] not in EVENT_TYPES:
                continue  # settings changes aren't news
            if _age_seconds(ev["ts"]) > EVENT_MAX_AGE_SECONDS:
                continue  # missed while the broker was down; too late to notify about
            payload = {
                "event_type": ev["kind"],
                "summary": ev["summary"],
                "user": ev["user"],
                "event_id": ev["id"],
                "can_undo": ev["can_undo"],
                "undo_topic": self.command_topic("undo"),
            }
            self.client.publish(self.event_topic, json.dumps(payload), qos=1, retain=False)
