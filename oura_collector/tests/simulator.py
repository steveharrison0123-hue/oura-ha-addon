"""Build an oura.db like the one open_oura writes, from a list of known nights."""
import json
import sqlite3
from datetime import datetime

CODES = {"D": 0, "L": 1, "R": 2, "W": 3}
NAMES = ["deep", "light", "rem", "awake"]
SCHEMA = """
CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, serial TEXT, tag INTEGER, name TEXT,
    ring_timestamp INTEGER, body BLOB, decoded_json TEXT, captured_unix INTEGER);
CREATE VIEW events_with_anchors AS SELECT * FROM events;
"""


def build(path, nights, reboot_before=None, boot_unix=None):
    """nights: dicts with bedtime_utc, wake_utc, stages, heart, hrv (5-minute lists).
    `reboot_before` is the index of a night before which the ring restarts at zero."""
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    boot = boot_unix or datetime.fromisoformat(nights[0]["bedtime_utc"]).timestamp() - 86400
    rows = []

    def add(tag, unix, captured, value):
        rows.append(("SIM", tag, "", round((unix - boot) * 10), b"", json.dumps(value), int(captured)))

    for index, night in enumerate(nights):
        start = datetime.fromisoformat(night["bedtime_utc"]).timestamp()
        end = datetime.fromisoformat(night["wake_utc"]).timestamp()
        captured = end + 3600
        if index == reboot_before:
            boot = start - 1800
            add(0x41, boot, captured, {"reason": 0})
        for first in range(0, len(night["heart"]), 6):
            add(0x5D, start + first * 300, captured, {
                "hr_bpm": [round(v or 0) for v in night["heart"][first:first + 6]],
                "rmssd_ms": [round(v or 0) for v in night["hrv"][first:first + 6]], "interval_min": 5})

        def window(finish, when):
            add(0x76, when, captured, {"bedtime_start_ds": round((start - boot) * 10),
                                       "bedtime_end_ds": round((finish - boot) * 10)})

        if end - start > 5 * 3600:
            window(end - 3600, end - 3500)  # an early analysis, refined below
        window(end, end + 60)
        text = night["stages"] or ""
        for page in range(0, len(text), 52):
            codes = [CODES[c] for c in text[page:page + 52].ljust(52, "D")]  # zero padding
            add(0x5A, end + 61 + page / 520, captured,
                {"header": page // 52, "phases": [NAMES[c] for c in codes]})
        add(0x42, captured, captured + 1, {"unix_time": int(captured)})
    db.executemany("INSERT INTO events (serial, tag, name, ring_timestamp, body, decoded_json, "
                   "captured_unix) VALUES (?,?,?,?,?,?,?)", rows)
    db.commit()
    db.close()
