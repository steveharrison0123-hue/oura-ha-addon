"""Oura Collector add-on. See README.md for the three modes."""
import json
import os
import signal
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import mqtt
from nights import nights_from_ring
from summary import Summary, export

SHARE = Path("/share/oura")
HISTORY = SHARE / "history.jsonl"
STATE_FILE = Path("/data/state.json")


def log(text):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}", flush=True)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def mqtt_settings():
    request = urllib.request.Request("http://supervisor/services/mqtt", headers={
        "Authorization": f"Bearer {os.environ['SUPERVISOR_TOKEN']}"})
    with urllib.request.urlopen(request, timeout=20) as reply:
        return json.load(reply)["data"]


def load_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def refresh(summary, publisher, zone, state, database="/data/oura.db"):
    """Recalculate from the stored events, then publish and export."""
    if os.path.exists(database):
        summary.save(nights_from_ring(database, zone))
        summary.update_temperature_deltas()
    for topic, payload in mqtt.messages(summary.nights(mqtt.TREND_DAYS), state.get("battery"), state.get("last_sync")):
        publisher.send(topic, payload)
    data, markdown = export(summary, zone)
    if data:
        write(SHARE / "ai_summary.json", json.dumps(data, indent=2))
        write(SHARE / "ai_summary.md", markdown)


def collect(summary, publisher, zone, state, every, wake, stop):
    import ring  # only this mode and pairing need Bluetooth
    while not stop.is_set():
        publisher.send(mqtt.STATUS, "Syncing")
        try:
            battery = ring.sync()
            state["last_sync"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if battery is not None:
                state["battery"] = battery
            write(STATE_FILE, json.dumps(state))
            refresh(summary, publisher, zone, state)
            status = "OK"
        except ring.NotNearby:
            status = "Ring not nearby"
        except Exception as err:  # keep running: the ring holds its data until next time
            status = f"Problem: {err}"[:250]
        log(status)
        publisher.send(mqtt.STATUS, status)
        wake.wait(every * 60)
        wake.clear()


def main():
    options = json.loads(Path("/data/options.json").read_text(encoding="utf-8"))
    mode = options["mode"]
    if mode == "pair":
        import ring
        log("Pairing with a freshly reset ring.")
        ring.pair()
        log("Paired. Now change the mode to 'collect' and start the add-on again.")
        return 0

    zone = ZoneInfo(os.environ.get("TZ") or "UTC")
    state, wake, stop = load_state(), threading.Event(), threading.Event()

    def finish(*_):
        stop.set()
        wake.set()

    signal.signal(signal.SIGTERM, finish)
    summary = Summary("/data/summary.db")
    if HISTORY.exists():
        log(f"Imported {summary.import_history(HISTORY)} nights of Oura history.")
    settings = mqtt_settings()
    publisher = mqtt.Publisher(settings["host"], int(settings["port"]), settings.get("username"),
                               settings.get("password"), settings.get("ssl", False),
                               on_sync=wake.set if mode == "collect" else None)
    if not publisher.ready.wait(30):
        log("MQTT is not connected yet; values will be sent when it is.")
    refresh(summary, publisher, zone, state)
    log(f"Published {len(summary.nights())} nights. Mode: {mode}.")
    if mode == "collect":
        collect(summary, publisher, zone, state, options["sync_minutes"], wake, stop)
    else:
        publisher.send(mqtt.STATUS, "History only")
        stop.wait()
    publisher.close()
    summary.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
