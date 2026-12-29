"""Home Assistant entities, published through MQTT discovery with retained messages."""
import json
import threading
from datetime import date, datetime, timedelta
from itertools import groupby

import paho.mqtt.client as paho

BASE = "oura_ring"
STATE, STAGES, TRENDS = f"{BASE}/state", f"{BASE}/hypnogram", f"{BASE}/trends"
NIGHTS = f"{BASE}/nights"
SYNC_COMMAND, STATUS = f"{BASE}/sync/set", f"{BASE}/status"
DEVICE = {"identifiers": [BASE], "name": "Oura Ring", "manufacturer": "Oura", "model": "Ring Gen3"}
TREND_FIELDS = ("total_min", "deep_min", "rem_min", "efficiency_pct", "rhr_bpm", "hrv_ms",
                "temp_delta_c")
# The order of the numbers in each night's "v" list; the dashboard card relies on it.
NIGHT_VALUES = ("total_min", "deep_min", "rem_min", "light_min", "awake_min", "efficiency_pct",
                "rhr_bpm", "hrv_ms", "resp_rate", "temp_delta_c", "spo2_pct")
NIGHTS_SHOWN, TREND_DAYS = 30, 45  # the extra days let the oldest shown night have a baseline

# key: (name, unit, device class, icon, decimals)
SENSORS = {
    "total_sleep": ("Total sleep", "min", "duration", None, 0),
    "deep_sleep": ("Deep sleep", "min", "duration", None, 0),
    "rem_sleep": ("REM sleep", "min", "duration", None, 0),
    "light_sleep": ("Light sleep", "min", "duration", None, 0),
    "awake_time": ("Awake time", "min", "duration", None, 0),
    "sleep_efficiency": ("Sleep efficiency", "%", None, "mdi:percent", 0),
    "resting_hr": ("Resting heart rate", "bpm", None, "mdi:heart", 0),
    "hrv_avg": ("HRV", "ms", None, "mdi:heart-pulse", 0),
    "resp_rate": ("Breathing rate", "br/min", None, "mdi:lungs", 1),
    "temp_delta": ("Temperature change", "°C", None, "mdi:thermometer", 2),
    "spo2_avg": ("Blood oxygen", "%", None, "mdi:water-percent", 1),
    "battery": ("Battery", "%", "battery", None, 0),
    "last_sync": ("Last sync", None, "timestamp", None, None),
    "bedtime": ("Bedtime", None, "timestamp", "mdi:bed", None),
    "wake_time": ("Wake time", None, "timestamp", "mdi:weather-sunset-up", None),
}
NIGHT_FIELDS = {
    "total_sleep": "total_min", "deep_sleep": "deep_min", "rem_sleep": "rem_min",
    "light_sleep": "light_min", "awake_time": "awake_min", "sleep_efficiency": "efficiency_pct",
    "resting_hr": "rhr_bpm", "hrv_avg": "hrv_ms", "resp_rate": "resp_rate",
    "temp_delta": "temp_delta_c", "spo2_avg": "spo2_pct", "bedtime": "bedtime_utc",
    "wake_time": "wake_utc",
}


def discovery(with_button):
    """Yield (topic, config) for every entity."""
    def entity(kind, key, name, **extra):
        return f"homeassistant/{kind}/{BASE}/{key}/config", {
            "name": name, "unique_id": f"{BASE}_{key}", "default_entity_id": f"{kind}.oura_{key}",
            "device": DEVICE, **{k: v for k, v in extra.items() if v is not None}}

    for key, (name, unit, kind, icon, digits) in SENSORS.items():
        yield entity("sensor", key, name, state_topic=STATE, unit_of_measurement=unit,
                     device_class=kind, icon=icon, suggested_display_precision=digits,
                     state_class="measurement" if unit else None,
                     entity_category="diagnostic" if key in ("battery", "last_sync") else None,
                     value_template=f"{{{{ value_json.{key} }}}}")
    yield entity("sensor", "hypnogram", "Sleep stages", state_topic=STAGES, icon="mdi:chart-timeline",
                 value_template="{{ value_json.date }}", json_attributes_topic=STAGES)
    yield entity("sensor", "trends", "Trends", state_topic=TRENDS, icon="mdi:chart-line",
                 value_template="{{ value_json.newest }}", json_attributes_topic=TRENDS)
    yield entity("sensor", "nights", "Previous nights", state_topic=NIGHTS, icon="mdi:calendar-month",
                 value_template="{{ value_json.newest }}", json_attributes_topic=NIGHTS)
    yield entity("sensor", "status", "Collector status", state_topic=STATUS,
                 icon="mdi:information-outline", entity_category="diagnostic")
    if with_button:
        yield entity("button", "sync_now", "Sync now", command_topic=SYNC_COMMAND, icon="mdi:sync")


def compact(night):
    """One night in few bytes, with stages as runs ("W12L30"): Home Assistant's recorder
    does not store more than 16 KB of attributes."""
    stages = "".join(f"{s}{len(list(run))}" for s, run in groupby(night["stages"] or ""))
    return {"d": night["date"], "b": int(datetime.fromisoformat(night["bedtime_utc"]).timestamp()),
            "w": int(datetime.fromisoformat(night["wake_utc"]).timestamp()),
            "v": [night[f] for f in NIGHT_VALUES], "s": stages}


def messages(nights, battery=None, last_sync=None):
    """Yield (topic, payload) for the newest night, recent nights and trends."""
    if not nights:
        return
    newest = nights[-1]
    state = {key: newest[field] for key, field in NIGHT_FIELDS.items()}
    yield STATE, {**state, "battery": battery, "last_sync": last_sync}
    yield STAGES, {"date": newest["date"], "start": newest["bedtime_utc"], "epoch_s": 30,
                   "stages": newest["stages"], "source": newest["source"]}
    yield TRENDS, {"newest": newest["date"], "dates": [n["date"] for n in nights],
                   **{f: [n[f] for n in nights] for f in TREND_FIELDS}}
    first = (date.fromisoformat(newest["date"]) - timedelta(days=NIGHTS_SHOWN - 1)).isoformat()
    yield NIGHTS, {"newest": newest["date"],
                   "nights": [compact(n) for n in nights if n["date"] >= first]}


class Publisher:
    def __init__(self, host, port, username, password, tls=False, on_sync=None):
        self.ready = threading.Event()
        self.on_sync = on_sync
        self.kept = {}
        self.client = paho.Client(paho.CallbackAPIVersion.VERSION2, client_id="oura_collector")
        if username:
            self.client.username_pw_set(username, password)
        if tls:
            self.client.tls_set()
        self.client.on_connect = self._connected
        self.client.on_message = self._message
        self.client.connect_async(host, port)
        self.client.loop_start()

    def _connected(self, client, _userdata, _flags, reason, _properties):
        if reason.is_failure:
            print(f"MQTT connection refused: {reason}", flush=True)
            return
        for topic, config in discovery(with_button=self.on_sync is not None):
            client.publish(topic, json.dumps(config), qos=1, retain=True)
        if self.on_sync:
            client.subscribe(SYNC_COMMAND, qos=1)
        for topic, payload in list(self.kept.items()):
            client.publish(topic, payload, qos=1, retain=True)
        self.ready.set()

    def _message(self, _client, _userdata, message):
        # A retained command is an old button press that would repeat at every restart.
        if message.topic == SYNC_COMMAND and not message.retain and self.on_sync:
            self.on_sync()

    def send(self, topic, payload):
        text = payload if isinstance(payload, str) else json.dumps(payload)
        self.kept[topic] = text
        if self.client.is_connected():
            self.client.publish(topic, text, qos=1, retain=True)

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()
