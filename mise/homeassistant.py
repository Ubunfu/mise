"""Home Assistant over MQTT.

Mise publishes its pantry to an MQTT broker (Mosquitto) using Home Assistant's
MQTT discovery, so the entities appear in Home Assistant with no custom
integration:

- a "<food> stock" sensor for every counted food
- To put away, Running low, Use soon and Out of: counts, with the foods as attributes
- Last change: what changed, who and when
- an Activity event entity that fires on every change (for notifications)
- buttons: Undo last change, Sync with Mealie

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

from .stock import EPS, StockError, StockService, count_label

log = logging.getLogger("mise.homeassistant")

USE_SOON_DAYS = 3
EVENT_TYPES = ["cooked", "bought", "add", "use", "set", "have", "undo"]
HA_USER = "Home Assistant"
REFRESH_SECONDS = 15 * 60  # re-check use-by dates and names even when nothing changes
EVENT_MAX_AGE_SECONDS = 10 * 60
HA_UNIT = {"g": "g", "ml": "mL", "piece": None}
HA_DEVICE_CLASS = {"g": "weight", "ml": "volume_storage", "piece": None}


def _age_seconds(ts: str) -> float:
    try:
        then = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return 0
    return (datetime.now(timezone.utc) - then).total_seconds()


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

        summary("to_put_away", "To put away", "mdi:basket-unfill", "put_away")
        summary("running_low", "Running low", "mdi:alert-circle-outline", "low")
        summary("use_soon", "Use soon", "mdi:clock-alert-outline", "use_soon")
        summary("out_of", "Out of", "mdi:cart-outline", "out")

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

    def food_discovery(self, food_id: str, name: str, base_unit: str) -> dict:
        """``base_unit`` is g, ml or piece, or a food's own count unit ("sticks") shown as is."""
        c = self._base(f"food_{food_id}", f"{name} stock", "mdi:food-variant")
        c.update(
            state_topic=self.food_topic(food_id),
            value_template="{{ value_json.quantity }}",
            json_attributes_topic=self.food_topic(food_id),
            json_attributes_template="{{ {'display': value_json.display, 'package': value_json.package, 'running_low': value_json.running_low, 'use_by': value_json.use_by} | tojson }}",
            state_class="measurement",
            suggested_display_precision=0,
        )
        if base_unit not in HA_UNIT:
            c["unit_of_measurement"] = base_unit
            c["suggested_display_precision"] = 1
        elif HA_UNIT[base_unit]:
            c["unit_of_measurement"] = HA_UNIT[base_unit]
            c["device_class"] = HA_DEVICE_CLASS[base_unit]
        return c

    def names(self) -> dict[str, str]:
        if time.time() - self._names_at > REFRESH_SECONDS or not self._names:
            try:
                self._names = self.food_names() or self._names
            except Exception as e:  # Mealie down: keep the names we had
                log.info("Home Assistant: couldn't refresh food names from Mealie: %s", e)
            self._names_at = time.time()
        return self._names

    def snapshot(self, today: date | None = None) -> tuple[dict, dict[str, dict]]:
        """(the summary state, each counted food's state) as Home Assistant will see them."""
        from . import putaway

        today = today or date.today()
        soon = (today + timedelta(days=USE_SOON_DAYS)).isoformat()
        names = self.names()
        low, out_of, use_soon, foods = [], [], [], {}
        for food_id in self.stock.known_food_ids():
            s = self.stock.settings(food_id, names.get(food_id, ""))
            if s.tracking == "staple":
                continue
            fs = self.stock.food_stock(food_id, s.food_name or names.get(food_id, ""))
            name = fs.food_name or names.get(food_id) or "Unknown food"
            dated = sorted(
                r["use_by"][:10] for r in fs.items if r.get("use_by") and (r["quantity"] is None or r["quantity"] > EPS)
            )
            if dated and dated[0] <= soon:
                use_soon.append({"food": name, "use_by": dated[0]})
            if not fs.have:
                out_of.append(name)
            if s.tracking == "quantity":
                qty = fs.quantity or 0
                is_low = bool(s.min_amount) and qty < s.min_amount - EPS
                if is_low and fs.have:
                    low.append({"food": name, "have": fs.display, "low_below": s.fmt(s.min_amount)})
                foods[food_id] = {
                    "name": name,
                    # Counted in its own unit (sticks, cups): Home Assistant gets that, not millilitres.
                    "base_unit": count_label(s) if s.count_unit else s.base_unit,
                    "quantity": round(qty / s.conversions.count_value, 2) if s.count_unit else round(qty, 2),
                    "display": fs.display,
                    "package": s.package_label or "",
                    "running_low": is_low or not fs.have,
                    "use_by": dated[0] if dated else None,
                }
        tray = putaway.pending(self.stock)
        last = next(iter(self.stock.activity(limit=1)), None)
        state = {
            "put_away": {
                "count": len(tray),
                "attributes": {"items": [i["food_name"] or i["display"] for i in tray]},
            },
            "low": {"count": len(low), "attributes": {"foods": [x["food"] for x in low], "details": low}},
            "use_soon": {
                "count": len(use_soon),
                "attributes": {"foods": [x["food"] for x in use_soon], "details": sorted(use_soon, key=lambda x: x["use_by"])},
            },
            "out": {"count": len(out_of), "attributes": {"foods": sorted(out_of, key=str.lower)}},
            "last_change": {
                "summary": last["summary"] if last else "",
                "user": last["user"] if last else "",
                "at": last["ts"] if last else None,
                "kind": last["kind"] if last else None,
                "event_id": last["id"] if last else None,
                "can_undo": bool(last and last["can_undo"]),
            },
        }
        return state, foods

    # ---- publishing -----------------------------------------------------------

    def publish_discovery(self) -> None:
        for topic, config in self.discovery().items():
            self.client.publish(topic, json.dumps(config), qos=1, retain=True)

    def publish_all(self) -> None:
        with self._lock:
            state, foods = self.snapshot()
            self.client.publish(self.state_topic, json.dumps(state), qos=1, retain=True)
            self._publish_foods(foods)
            self._publish_events()

    def _publish_foods(self, foods: dict[str, dict]) -> None:
        rows = self.stock.db.query("SELECT value FROM sync_state WHERE key = 'ha_foods'")
        before: dict[str, str] = json.loads(rows[0]["value"]) if rows else {}
        now: dict[str, str] = {}
        for food_id, f in foods.items():
            signature = f"{f['name']}|{f['base_unit']}"
            if before.get(food_id) != signature:
                cfg = self.food_discovery(food_id, f["name"], f["base_unit"])
                self.client.publish(self._config_topic("sensor", f"food_{food_id}"), json.dumps(cfg), qos=1, retain=True)
            now[food_id] = signature
            self.client.publish(self.food_topic(food_id), json.dumps(f), qos=1, retain=True)
        for food_id in set(before) - set(now):  # no longer counted: remove its sensor
            self.client.publish(self._config_topic("sensor", f"food_{food_id}"), "", qos=1, retain=True)
            self.client.publish(self.food_topic(food_id), "", qos=1, retain=True)
        if now != before:
            # Written straight to the connection: going through tx() would wake this bridge again.
            with self.stock.db.lock:
                self.stock.db.conn.execute(
                    "INSERT OR REPLACE INTO sync_state (key, value) VALUES ('ha_foods', ?)", (json.dumps(now),)
                )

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
