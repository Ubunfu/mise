"""Home Assistant over MQTT: discovery, state, events and commands, against a fake broker client."""

import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from mise import putaway
from mise.homeassistant import HomeAssistantBridge
from mise.stock import FoodSettings

from .conftest import CUMIN, EGGS, FLOUR, SALT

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
    stock.save_settings(FoodSettings(FLOUR["id"], "Flour", "quantity", "g", package_amount=907, package_label="2 lb bag", min_amount=500), "Ryan")
    stock.add(FLOUR["id"], 300, "Ryan")
    stock.save_settings(FoodSettings(EGGS["id"], "Egg", "quantity", "piece", min_amount=4), "Ryan")
    stock.add(EGGS["id"], 12, "Sam", use_by=(date.today() + timedelta(days=2)).isoformat())
    stock.save_settings(FoodSettings(SALT["id"], "Salt", "staple"), "Ryan")
    stock.save_settings(FoodSettings(CUMIN["id"], "Cumin", "presence"), "Ryan")
    return stock


@pytest.fixture
def bridge(pantry):
    client = FakeClient()
    b = HomeAssistantBridge(pantry, host="broker", version="test", client=client,
                            food_names=lambda: {FLOUR["id"]: "Flour", EGGS["id"]: "Egg", CUMIN["id"]: "Cumin"})
    b.start()
    b._on_connect(client, None, None, OK)
    yield b
    b.stop()


def test_connect_announces_entities_and_state(bridge):
    c = bridge.client
    assert c.will == ("mise/status", "offline", True)
    assert "mise/command/#" in c.subscribed and "homeassistant/status" in c.subscribed
    topics = c.topics()
    for t in [
        "homeassistant/sensor/mise/to_put_away/config",
        "homeassistant/sensor/mise/running_low/config",
        "homeassistant/sensor/mise/use_soon/config",
        "homeassistant/sensor/mise/out_of/config",
        "homeassistant/sensor/mise/last_change/config",
        "homeassistant/event/mise/activity/config",
        "homeassistant/button/mise/undo_last/config",
        "homeassistant/button/mise/sync/config",
        f"homeassistant/sensor/mise/food_{FLOUR['id']}/config",
        f"homeassistant/sensor/mise/food_{EGGS['id']}/config",
    ]:
        assert t in topics, t
    assert f"homeassistant/sensor/mise/food_{SALT['id']}/config" not in topics  # staples aren't counted
    assert c.last("mise/status") == "online"
    cfg = c.last(f"homeassistant/sensor/mise/food_{FLOUR['id']}/config")
    assert cfg["name"] == "Flour stock" and cfg["unit_of_measurement"] == "g" and cfg["device_class"] == "weight"
    assert cfg["device"]["identifiers"] == ["mise"] and cfg["availability_topic"] == "mise/status"
    eggs = c.last(f"homeassistant/sensor/mise/food_{EGGS['id']}/config")
    assert "unit_of_measurement" not in eggs  # pieces have no unit


def test_state_summaries(bridge):
    s = bridge.client.last("mise/state")
    assert s["low"]["count"] == 1 and s["low"]["attributes"]["foods"] == ["Flour"]
    assert s["use_soon"]["attributes"]["foods"] == ["Egg"]
    assert s["out"]["attributes"]["foods"] == ["Cumin"]  # presence food with nothing on hand
    assert s["put_away"]["count"] == 0
    assert s["last_change"]["summary"].startswith("Changed settings for Cumin")
    flour = bridge.client.last(f"mise/food/{FLOUR['id']}")
    assert flour["quantity"] == 300 and flour["display"] == "300 g" and flour["running_low"] is True


def test_changes_publish_state_and_event(bridge, pantry):
    bridge.client.published.clear()
    ev = pantry.add(FLOUR["id"], 907, "Sam")
    bridge.publish_all()  # what the background thread does after a write
    assert bridge.client.last(f"mise/food/{FLOUR['id']}")["quantity"] == 1207
    assert bridge.client.last("mise/state")["low"]["count"] == 0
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


def test_food_no_longer_counted_is_removed(bridge, pantry):
    pantry.save_settings(FoodSettings(EGGS["id"], "Egg", "presence"), "Ryan")
    bridge.client.published.clear()
    bridge.publish_all()
    assert bridge.client.last(f"homeassistant/sensor/mise/food_{EGGS['id']}/config") == ""
    # And it isn't announced again on the next pass.
    bridge.client.published.clear()
    bridge.publish_all()
    assert f"homeassistant/sensor/mise/food_{EGGS['id']}/config" not in bridge.client.topics()


def test_put_away_tray_count(bridge, pantry):
    item = {"id": "i1", "shoppingListId": "L", "checked": True, "quantity": 1, "unit": None,
            "food": {"id": FLOUR["id"], "name": "Flour"}, "display": "1 Flour"}
    putaway.record_checked(pantry, item)
    bridge.publish_all()
    s = bridge.client.last("mise/state")
    assert s["put_away"] == {"count": 1, "attributes": {"items": ["Flour"]}}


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
