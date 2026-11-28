"""Home Assistant over MQTT: discovery, state, events and commands, against a fake broker client."""

import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from mise import putaway
from mise.homeassistant import HomeAssistantBridge
from mise.stock import FoodSettings

from .conftest import CUMIN, EGGS, FLOUR, SALT, pkg

OK = SimpleNamespace(is_failure=False)


class FakeClient:
    def __init__(self):
        self.published: list[tuple[str, str, bool]] = []
        self.subscribed: list[str] = []
        self.will = None

    def will_set(self, topic, payload, qos=0, retain=False):
        self.will = (topic, payload, retain)

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))

    def subscribe(self, topic, qos=0):
        self.subscribed.append(topic)

    def connect_async(self, *a, **k):
        pass

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def last(self, topic):
        for t, p, _ in reversed(self.published):
            if t == topic:
                try:
                    return json.loads(p)
                except ValueError:
                    return p
        raise KeyError(topic)

    def topics(self):
        return [t for t, _, _ in self.published]


@pytest.fixture
def pantry(stock):
    stock.save_settings(FoodSettings(FLOUR["id"], "Flour", "quantity", "g", units=[pkg("2 lb bag", 907, "g")], min_amount=500), "Ryan")
    stock.add(FLOUR["id"], 300, "Ryan")
    stock.save_settings(FoodSettings(EGGS["id"], "Egg", "quantity", "piece", min_amount=4), "Ryan")
    stock.add(EGGS["id"], 12, "Sam", use_by=(date.today() + timedelta(days=2)).isoformat())
    stock.save_settings(FoodSettings(SALT["id"], "Salt", "staple"), "Ryan")
    stock.save_settings(FoodSettings(CUMIN["id"], "Cumin", "presence"), "Ryan")
    return stock


@pytest.fixture
def bridge(pantry):
    client = FakeClient()
    b = HomeAssistantBridge(pantry, host="broker", version="test", client=client, shopping_list=True,
                            food_names=lambda: {FLOUR["id"]: "Flour", EGGS["id"]: "Egg", CUMIN["id"]: "Cumin"},
                            shopping_lists=lambda: [{"id": "L", "name": "Groceries"}])
    b.start()
    b._on_connect(client, None, None, OK)
    yield b
    b.stop()


def test_connect_announces_entities_and_state(bridge):
    c = bridge.client
    assert c.will == ("mise/status", "offline", True)
    assert "mise/command/#" in c.subscribed and "homeassistant/status" in c.subscribed
    assert "homeassistant/sensor/mise/+/config" in c.subscribed  # to find old per-food sensors
    topics = c.topics()
    for t in [
        "homeassistant/sensor/mise/low_or_out/config",
        "homeassistant/sensor/mise/to_put_away/config",
        "homeassistant/sensor/mise/expiring_soon/config",
        "homeassistant/sensor/mise/shopping_list/config",
        "homeassistant/sensor/mise/last_change/config",
        "homeassistant/event/mise/activity/config",
        "homeassistant/button/mise/undo_last/config",
        "homeassistant/button/mise/sync/config",
    ]:
        assert t in topics, t
    # No per-food stock sensors any more.
    assert not [t for t in topics if "/food_" in t]
    assert c.last("mise/status") == "online"
    cfg = c.last("homeassistant/sensor/mise/low_or_out/config")
    assert cfg["name"] == "Low or out" and cfg["value_template"] == "{{ value_json.low_or_out.count }}"
    assert cfg["device"]["identifiers"] == ["mise"] and cfg["availability_topic"] == "mise/status"


def test_low_or_out_matches_the_pantry(bridge):
    s = bridge.client.last("mise/state")["low_or_out"]
    # Cumin is a have/don't food with none on hand; flour is under its Running low amount; salt is a staple.
    assert s["count"] == 2
    assert s["attributes"]["names"] == ["Cumin", "Flour"]  # out first, then low
    assert s["attributes"]["items"] == [
        {"food": "Cumin", "status": "out", "have": "out"},
        {"food": "Flour", "status": "low", "have": "300 g", "low_below": "500 g"},
    ]
    assert s["attributes"]["out"] == 1 and s["attributes"]["low"] == 1 and s["attributes"]["more"] == 0


def test_expiring_soon(bridge, pantry):
    s = bridge.client.last("mise/state")["expiring"]
    soon = (date.today() + timedelta(days=2)).isoformat()
    assert s["count"] == 1
    assert s["attributes"]["items"] == [{"food": "Egg", "use_by": soon, "days_left": 2, "have": "12"}]
    assert s["attributes"]["within_days"] == 3
    # Already past its date: still listed, with negative days.
    pantry.add(CUMIN["id"], None, "Ryan", use_by=(date.today() - timedelta(days=1)).isoformat())
    bridge.publish_all()
    s = bridge.client.last("mise/state")["expiring"]
    assert s["attributes"]["names"] == ["Cumin", "Egg"] and s["attributes"]["expired"] == 1


def test_state_last_change(bridge):
    s = bridge.client.last("mise/state")
    assert s["put_away"]["count"] == 0
    assert s["last_change"]["summary"].startswith("Changed settings for Cumin")


def test_changes_publish_state_and_event(bridge, pantry):
    bridge.client.published.clear()
    ev = pantry.add(FLOUR["id"], 907, "Sam")
    bridge.publish_all()  # what the background thread does after a write
    assert bridge.client.last("mise/state")["low_or_out"]["attributes"]["names"] == ["Cumin"]
    event = bridge.client.last("mise/event")
    assert event == {
        "event_type": "add", "summary": ev["summary"], "user": "Sam", "event_id": ev["id"],
        "can_undo": True, "undo_topic": "mise/command/undo",
    }
    # Only new events go out.
    bridge.client.published.clear()
    bridge.publish_all()
    assert "mise/event" not in bridge.client.topics()


def test_writes_wake_the_bridge(bridge, pantry):
    bridge._dirty.clear()
    pantry.add(FLOUR["id"], 100, "Sam")
    assert bridge._dirty.is_set()


def test_undo_from_notification(bridge, pantry):
    ev = pantry.add(FLOUR["id"], 907, "Sam")
    bridge.handle_message("mise/command/undo", str(ev["id"]))
    assert pantry.food_stock(FLOUR["id"]).quantity == pytest.approx(300)
    assert pantry.activity(limit=1)[0]["user"] == "Home Assistant"
    # Already undone: ignored, no crash.
    bridge.handle_message("mise/command/undo", json.dumps({"event_id": ev["id"]}))
    bridge.handle_message("mise/command/undo", "not a number")


def test_undo_last_button(bridge, pantry):
    pantry.use(EGGS["id"], 2, "Ryan")
    bridge.handle_message("mise/command/undo_last", "PRESS")
    assert pantry.food_stock(EGGS["id"]).quantity == 12


def test_sync_button(pantry):
    calls = []
    b = HomeAssistantBridge(pantry, host="broker", client=FakeClient(), sync_now=lambda: calls.append(1))
    b.handle_message("mise/command/sync", "PRESS")
    assert calls == [1]


def test_old_sensors_are_removed(pantry):
    # What an earlier version left behind.
    with pantry.db.tx() as conn:
        conn.execute("INSERT INTO sync_state (key, value) VALUES ('ha_foods', ?)",
                     (json.dumps({FLOUR["id"]: "Flour|g"}),))
    client = FakeClient()
    b = HomeAssistantBridge(pantry, host="broker", client=client)
    b.start()
    b._on_connect(client, None, None, OK)
    for t in ["running_low", "use_soon", "out_of", f"food_{FLOUR['id']}"]:
        assert (f"homeassistant/sensor/mise/{t}/config", "", True) in client.published, t
    assert (f"mise/food/{FLOUR['id']}", "", True) in client.published
    assert not pantry.db.query("SELECT 1 FROM sync_state WHERE key = 'ha_foods'")
    # No shopping list without the Mealie poller: that sensor is cleared too.
    assert ("homeassistant/sensor/mise/shopping_list/config", "", True) in client.published
    assert "shopping" not in client.last("mise/state")
    # A per-food sensor Mise forgot about comes back from the broker as retained: cleared.
    client.published.clear()
    b.handle_message(f"homeassistant/sensor/mise/food_{EGGS['id']}/config", '{"name": "Egg stock"}')
    assert client.published == [
        (f"homeassistant/sensor/mise/food_{EGGS['id']}/config", "", True),
        (f"mise/food/{EGGS['id']}", "", True),
    ]
    # Its own sensors and the empty echo of a clear are left alone.
    client.published.clear()
    b.handle_message("homeassistant/sensor/mise/low_or_out/config", '{"name": "Low or out"}')
    b.handle_message(f"homeassistant/sensor/mise/food_{EGGS['id']}/config", "")
    assert client.published == []
    b.stop()


def test_shopping_list(bridge):
    s = bridge.client.last("mise/state")["shopping"]
    assert s["count"] is None  # nothing read from Mealie yet: unknown, not zero
    bridge.set_shopping_items([
        {"id": "a", "shoppingListId": "L", "position": 1, "checked": False, "display": "2 cups milk",
         "label": {"name": "Dairy"}},
        {"id": "b", "shoppingListId": "L", "position": 0, "checked": False, "display": "",
         "food": {"name": "Eggs"}},
        {"id": "c", "shoppingListId": "L", "position": 2, "checked": True, "display": "Bread"},
    ])
    bridge.publish_all()
    s = bridge.client.last("mise/state")["shopping"]
    assert s["count"] == 2
    assert s["attributes"]["names"] == ["Eggs", "2 cups milk"]
    assert s["attributes"]["items"][1] == {"item": "2 cups milk", "list": "Groceries", "label": "Dairy"}


def test_long_lists_fit_home_assistant(bridge):
    bridge.set_shopping_items([{"id": str(n), "shoppingListId": "L", "position": n, "checked": False,
                                "display": f"item number {n} " + "x" * 80} for n in range(500)])
    bridge.publish_all()
    s = bridge.client.last("mise/state")["shopping"]
    assert s["count"] == 500
    attrs = s["attributes"]
    assert len(json.dumps(attrs)) <= 12_000 and attrs["more"] == 500 - len(attrs["items"]) > 0
    assert attrs["names"][0].startswith("item number 0 ")


def test_syncer_feeds_the_shopping_list(pantry, fake):
    import httpx

    from mise.mealie import MealieClient
    from mise.sync import Syncer

    fake.items = [{"id": "a", "shoppingListId": fake.lists[0]["id"], "checked": False, "display": "Milk"}]
    seen = []
    syncer = Syncer(pantry, MealieClient("http://mealie", "service", transport=httpx.MockTransport(fake.handler)))
    syncer.on_shopping_items.append(seen.append)
    syncer.run_once()
    assert seen == [fake.items]


def test_put_away_tray_count(bridge, pantry):
    item = {"id": "i1", "shoppingListId": "L", "checked": True, "quantity": 1, "unit": None,
            "food": {"id": FLOUR["id"], "name": "Flour"}, "display": "1 Flour"}
    putaway.record_checked(pantry, item)
    bridge.publish_all()
    s = bridge.client.last("mise/state")
    assert s["put_away"]["count"] == 1
    assert s["put_away"]["attributes"]["names"] == ["Flour"]
    assert s["put_away"]["attributes"]["items"][0]["food"] == "Flour"
    assert s["put_away"]["attributes"]["items"][0]["amount"] == "2 lb bag"


def test_home_assistant_restart_resends_discovery(bridge):
    bridge.client.published.clear()
    bridge.handle_message("homeassistant/status", "online")
    assert "homeassistant/button/mise/undo_last/config" in bridge.client.topics()
    assert bridge.client.last("mise/status") == "online"


def test_refused_connection_is_not_connected(pantry):
    b = HomeAssistantBridge(pantry, host="broker", client=FakeClient())
    b._on_connect(b.client, None, None, SimpleNamespace(is_failure=True))
    assert not b.connected and b.client.published == []


def test_low_stock_setting_from_text(client):
    r = client.put(f"/api/foods/{FLOUR['id']}/settings",
                   json={"tracking": "quantity", "base_unit": "g", "min_text": "1 lb"})
    assert r.status_code == 200, r.text
    s = r.json()["settings"]
    assert s["min_amount"] == pytest.approx(453.6, rel=1e-3) and s["min_text"] == "454 g"


def test_status_reports_home_assistant(client):
    assert client.get("/api/sync/status").json()["home_assistant"] == {"enabled": False, "connected": False}
