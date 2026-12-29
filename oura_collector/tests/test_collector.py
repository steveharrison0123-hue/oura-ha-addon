"""Run:  python tests/test_collector.py  (EPOCH_TIME_DIR = open_oura's tools folder)"""
import asyncio
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path[:0] = [str(HERE), str(HERE.parent / "app"), os.environ["EPOCH_TIME_DIR"]]
import socket

if not hasattr(socket, "CMSG_LEN"):  # Windows lacks this; only needed to import dbus-fast
    socket.CMSG_LEN = lambda size: size
    socket.SCM_RIGHTS = 1
import bluez
import mqtt
import nights
import ring
import simulator
from summary import Summary, export

LONDON = ZoneInfo("Europe/London")


def made_up(count, start=datetime(2026, 3, 20, 23, 0, tzinfo=timezone.utc)):
    result = []
    for i in range(count):
        begin = start + timedelta(days=i)
        result.append({"bedtime_utc": begin.isoformat(), "wake_utc": (begin + timedelta(hours=8)).isoformat(),
                       # same totals every night, but a different order
                       "stages": "W" * (20 + i) + "L" * 480 + "D" * 180 + "R" * 200 + "W" * (80 - i),
                       "heart": [60] * 40 + [50 + i % 3] * 56, "hrv": [0] * 6 + [40 + i] * 90})
    return result


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name)

    def tearDown(self):
        self.folder.cleanup()

    def run_ring(self, source, **options):
        simulator.build(self.path / "o.db", source, **options)
        return nights.nights_from_ring(str(self.path / "o.db"), LONDON)

    def test_values_across_reboot_and_clock_change(self):
        source = made_up(20)  # the UK clocks change on 29 March 2026
        out = self.run_ring(source, reboot_before=9)
        self.assertEqual([n["date"] for n in out], [f"2026-{m:02}-{d:02}" for m, d in
                         [(3, x) for x in range(21, 32)] + [(4, x) for x in range(1, 10)]])
        for i, (night, true) in enumerate(zip(out, source)):
            self.assertEqual((night["total_min"], night["deep_min"], night["rem_min"], night["awake_min"]),
                             (430, 90, 100, 50))
            self.assertEqual((night["rhr_bpm"], night["hrv_ms"]), (50 + i % 3, 40 + i))
            self.assertEqual(night["stages"], true["stages"])
            self.assertLess(abs((datetime.fromisoformat(night["wake_utc"])
                                 - datetime.fromisoformat(true["wake_utc"])).total_seconds()), 2)

    def test_missing_or_short_stage_pages_give_no_stages(self):
        for broken in ("", "L" * 300):
            source = made_up(2)
            source[1]["stages"] = broken
            out = self.run_ring(source)
            self.assertIsNotNone(out[0]["stages"])
            self.assertIsNone(out[1]["stages"])
            self.assertNotIn("total_min", out[1])
            self.assertEqual(out[1]["hrv_ms"], 41)
            (self.path / "o.db").unlink()

    def test_undated_night_is_left_out(self):
        simulator.build(self.path / "o.db", made_up(1))
        import sqlite3
        db = sqlite3.connect(self.path / "o.db")
        db.execute("DELETE FROM events WHERE tag=66")
        db.commit()
        db.close()
        self.assertEqual(nights.nights_from_ring(str(self.path / "o.db"), LONDON), [])

    def test_oura_history_wins_and_baselines_exclude_tonight(self):
        db = Summary(":memory:")
        base = {"bedtime_utc": "2026-01-01T00:00:00+00:00", "wake_utc": "2026-01-01T07:00:00+00:00"}
        db.save([{**base, "date": "2026-01-01", "source": "oura", "total_min": 400}])
        db.save([{**base, "date": "2026-01-01", "source": "ring", "total_min": 1}])
        self.assertEqual(db.nights()[0]["total_min"], 400)
        db.save([{**base, "date": f"2026-02-{d:02}", "source": "ring", "temp_c": 35.0} for d in range(1, 9)])
        db.save([{**base, "date": "2026-02-09", "source": "ring", "temp_c": 35.5}])
        db.update_temperature_deltas()
        delta = {n["date"]: n["temp_delta_c"] for n in db.nights()}
        self.assertIsNone(delta["2026-02-07"])   # six earlier nights: too few
        self.assertEqual(delta["2026-02-08"], 0)  # seven: enough
        self.assertEqual(delta["2026-02-09"], 0.5)
        db.close()


class Publishing(unittest.TestCase):
    def test_entities_and_sizes(self):
        db = Summary(":memory:")
        db.save([{"date": f"2026-01-{d:02}", "source": "oura", "bedtime_utc": f"2026-01-{d:02}T00:00:00+00:00",
                  "wake_utc": f"2026-01-{d:02}T09:00:00+00:00", "total_min": 400, "stages": "L" * 1900}
                 for d in range(1, 32)])
        sent = dict(mqtt.messages(db.nights(30), 80, "2026-01-31T10:00:00+00:00"))
        self.assertEqual(len(sent[mqtt.TRENDS]["dates"]), 30)
        for topic in (mqtt.STAGES, mqtt.TRENDS):  # Home Assistant's recorder limit
            self.assertLess(len(json.dumps(sent[topic])), 16384)
        configs = dict(mqtt.discovery(True))
        ids = [c["unique_id"] for c in configs.values()]
        self.assertEqual(len(ids), len(set(ids)))
        for key in mqtt.SENSORS:
            self.assertIn(key, sent[mqtt.STATE])
        self.assertNotIn("button", str(list(dict(mqtt.discovery(False)))))
        data, text = export(db, LONDON)
        self.assertEqual(len(data["nights"]), 14)
        self.assertIn("2026-01-31", text)
        db.close()

    def test_previous_nights(self):
        db = Summary(":memory:")
        db.save([{"date": (datetime(2026, 1, 1) + timedelta(days=i)).date().isoformat(), "source": "oura",
                  "bedtime_utc": "2026-01-01T00:00:00+00:00", "wake_utc": "2026-01-01T09:00:00+00:00",
                  "total_min": i, "stages": None if i == 49 else "W" * 12 + "L" * 3 + "D"} for i in range(50) if i != 40])
        sent = dict(mqtt.messages(db.nights(mqtt.TREND_DAYS)))
        nights_sent = sent[mqtt.NIGHTS]["nights"]
        self.assertEqual((len(sent[mqtt.TRENDS]["dates"]), len(nights_sent)), (44, 29))
        self.assertEqual((nights_sent[0]["d"], nights_sent[0]["v"][0], nights_sent[0]["s"]), ("2026-01-21", 20, "W12L3D1"))
        self.assertEqual((nights_sent[-1]["w"] - nights_sent[-1]["b"], nights_sent[-1]["s"]), (9 * 3600, ""))
        db.close()

    def test_old_button_press_is_ignored(self):
        presses = []
        fake = types.SimpleNamespace(on_sync=lambda: presses.append(1))
        for retained in (True, False):
            mqtt.Publisher._message(fake, None, None, types.SimpleNamespace(topic=mqtt.SYNC_COMMAND, retain=retained))
        self.assertEqual(len(presses), 1)


class RingCommands(unittest.TestCase):
    def setUp(self):
        self.closed = []
        self.real, bluez.disconnect = bluez.disconnect, lambda: self.closed.append(1)
        self.popen = ring.subprocess.Popen

    def tearDown(self):
        bluez.disconnect, ring.subprocess.Popen = self.real, self.popen

    def fake(self, code):
        ring.subprocess.Popen = lambda args, **kw: self.popen([sys.executable, "-u", "-c", code], **kw)

    def test_reset_is_refused(self):
        self.fake("raise SystemExit('must never run')")
        for command in ("factory-reset", "rdata", "feature-mode"):
            with self.assertRaises(ValueError):
                ring.run(command)
        source = "".join(p.read_text(encoding="utf-8") for p in (HERE.parent / "app").glob("*.py"))
        self.assertNotIn("factory-reset", source)

    def test_outcomes(self):
        self.fake("print('Done: 5 events')")
        self.assertIn("Done", ring.run("sync"))
        self.fake("import sys; print('Error: connecting to ring: no matching Oura ring found'); sys.exit(1)")
        with self.assertRaises(ring.NotNearby):
            ring.run("sync")
        self.assertEqual(self.closed, [])
        self.fake("import sys; print('Error: authentication failed'); sys.exit(1)")
        with self.assertRaisesRegex(ring.RingError, "authentication"):
            ring.run("sync")
        self.fake("import time; print('x'); time.sleep(30)")
        with self.assertRaisesRegex(ring.RingError, "no progress"):
            ring.run("sync", quiet=1)
        self.assertEqual(len(self.closed), 2)


class Bonding(unittest.TestCase):
    """Drives the pairing steps against a stand-in for the system Bluetooth service."""

    def bond(self, ring_count, stays_paired=True):
        V, calls = bluez.Variant, []
        found = {f"/org/bluez/hci0/new{i}": {"Address": V("s", f"NEW{i}"), "RSSI": V("n", -60),
                 "ManufacturerData": V("a{qv}", {0x02B2: V("ay", b"\x04")}), "Paired": V("b", False)}
                 for i in range(ring_count)}
        old = {"/org/bluez/hci0/old": {"Address": V("s", "OLD"), "Name": V("s", "Oura Ring Gen3"), "Paired": V("b", True)}}
        other = {"/org/bluez/hci0/tv": {"Address": V("s", "TV"), "Name": V("s", "TV"), "RSSI": V("n", -40)}}
        known = {**old, **other}

        async def call(_bus, path, _interface, member, _sig="", body=(), timeout=30):
            calls.append((member, path if member == "Pair" else list(body)))
            if member == "GetManagedObjects":
                return [{"/org/bluez/hci0": {bluez.ADAPTER: {}}, **{p: {bluez.DEVICE: d} for p, d in known.items()}}]
            if member == "RemoveDevice":
                known.pop(body[0])
            if member == "StartDiscovery":
                known.update(found)
            if member == "Pair":
                known[path]["Paired"] = V("b", stays_paired)
            return []

        class Bus:
            def __init__(self, **_):
                pass

            async def connect(self):
                return self

            def export(self, *_):
                pass

            def disconnect(self):
                calls.append(("closed", None))

        saved = bluez.call, bluez.MessageBus, bluez.asyncio.sleep
        async def no_wait(_):
            pass
        bluez.call, bluez.MessageBus, bluez.asyncio.sleep = call, Bus, no_wait
        bluez.SCAN_S = 3
        try:
            return asyncio.run(bluez._bond()), calls
        except bluez.BluetoothError as err:
            return str(err), calls
        finally:
            bluez.call, bluez.MessageBus, bluez.asyncio.sleep = saved

    def test_bonds_only_with_the_ring(self):
        address, calls = self.bond(1)
        self.assertEqual(address, "NEW0")
        self.assertIn(("RemoveDevice", ["/org/bluez/hci0/old"]), calls)
        self.assertEqual([c for c in calls if c[0] == "Pair"], [("Pair", "/org/bluez/hci0/new0")])
        self.assertEqual([c for c in calls if c[0] == "RemoveDevice"].__len__(), 1)

    def test_problems_are_reported(self):
        for count, stays, text in ((0, True, "no ring heard"), (2, True, "more than one"), (1, False, "stay bonded")):
            message, calls = self.bond(count, stays)
            self.assertIn(text, message)
            self.assertIn(("StopDiscovery", []), calls)
            self.assertEqual(calls[-1][0], "closed")


class Service(unittest.TestCase):
    """The main loop, with the ring and MQTT replaced by stand-ins."""

    def test_refresh_and_collect(self):
        import threading
        import main
        sent, stop, wake = [], threading.Event(), threading.Event()
        publisher = types.SimpleNamespace(send=lambda t, p: sent.append((t, p)))
        outcomes = [ring.NotNearby(), ring.RingError("authentication failed"), 77]

        def fake_sync():
            result = outcomes.pop(0)
            wake.set()  # skip the 30 minute wait
            if not outcomes:
                stop.set()
            if isinstance(result, Exception):
                raise result
            return result

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            simulator.build(path / "o.db", made_up(9))
            saved = main.SHARE, main.STATE_FILE, ring.sync, main.refresh
            real = main.refresh
            main.SHARE, main.STATE_FILE, ring.sync = path / "share", path / "state.json", fake_sync
            main.refresh = lambda *a: real(*a, database=str(path / "o.db"))
            db, state = Summary(":memory:"), {}
            try:
                main.collect(db, publisher, LONDON, state, 30, wake, stop)
                self.assertEqual([p for t, p in sent if t == mqtt.STATUS],
                                 ["Syncing", "Ring not nearby", "Syncing", "Problem: authentication failed", "Syncing", "OK"])
                values = dict(sent)[mqtt.STATE]
                self.assertEqual((values["battery"], values["total_sleep"], values["hrv_avg"]), (77, 430, 48))
                self.assertIn("2026-03-29", (path / "share" / "ai_summary.md").read_text(encoding="utf-8"))
                self.assertEqual(json.loads((path / "state.json").read_text())["battery"], 77)
            finally:
                main.SHARE, main.STATE_FILE, ring.sync, main.refresh = saved
                db.close()


if __name__ == "__main__":
    unittest.main()
