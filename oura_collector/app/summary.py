"""summary.db: one row per night, plus everything calculated from those rows."""
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone

from nights import mean, rounded

FIELDS = ["date", "source", "bedtime_utc", "wake_utc", "total_min", "deep_min", "rem_min",
          "light_min", "awake_min", "efficiency_pct", "rhr_bpm", "hr_avg_bpm", "hrv_ms",
          "resp_rate", "spo2_pct", "temp_c", "temp_delta_c", "stages"]
BASELINE_NIGHTS, BASELINE_MINIMUM = 14, 7
SCHEMA = """
CREATE TABLE IF NOT EXISTS nights (
    date TEXT PRIMARY KEY, source TEXT NOT NULL, bedtime_utc TEXT NOT NULL, wake_utc TEXT NOT NULL,
    total_min INTEGER, deep_min INTEGER, rem_min INTEGER, light_min INTEGER, awake_min INTEGER,
    efficiency_pct REAL, rhr_bpm REAL, hr_avg_bpm REAL, hrv_ms REAL, resp_rate REAL, spo2_pct REAL,
    temp_c REAL, temp_delta_c REAL, stages TEXT)
"""


class Summary:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute(SCHEMA)

    def close(self):
        self.db.close()

    def save(self, nights):
        """Insert or update. Oura's own record of a night is never replaced by ours."""
        marks = ",".join("?" * len(FIELDS))
        updates = ",".join(f"{f}=excluded.{f}" for f in FIELDS[1:])
        with self.db:
            self.db.executemany(
                f"INSERT INTO nights ({','.join(FIELDS)}) VALUES ({marks}) ON CONFLICT(date) "
                f"DO UPDATE SET {updates} WHERE nights.source='ring' OR excluded.source='oura'",
                [[night.get(f) for f in FIELDS] for night in nights])

    def import_history(self, path):
        with open(path, encoding="utf-8") as lines:
            nights = [json.loads(line) for line in lines if line.strip()]
        self.save(nights)
        return len(nights)

    def nights(self, days=None):
        """Oldest first, limited to the last `days` calendar days that lead up to the newest."""
        rows = [dict(r) for r in self.db.execute("SELECT * FROM nights ORDER BY date")]
        if rows and days:
            first = date.fromisoformat(rows[-1]["date"]) - timedelta(days=days - 1)
            rows = [r for r in rows if date.fromisoformat(r["date"]) >= first]
        return rows

    def baseline(self, field, before, source=None):
        """Mean of the 14 days before a night, never including it. None until 7 have data."""
        first = (date.fromisoformat(before) - timedelta(days=BASELINE_NIGHTS)).isoformat()
        values = [r[0] for r in self.db.execute(
            f"SELECT {field} FROM nights WHERE date >= ? AND date < ? AND {field} IS NOT NULL "
            "AND (? IS NULL OR source = ?)", (first, before, source, source))]
        return mean(values) if len(values) >= BASELINE_MINIMUM else None

    def update_temperature_deltas(self):
        """Oura's history has only differences, so ring nights are compared with ring nights."""
        changes = []
        for night in self.db.execute("SELECT date, temp_c FROM nights WHERE source='ring'").fetchall():
            usual = self.baseline("temp_c", night["date"], "ring")
            known = usual is not None and night["temp_c"] is not None
            changes.append((round(night["temp_c"] - usual, 2) if known else None, night["date"]))
        with self.db:
            self.db.executemany("UPDATE nights SET temp_delta_c=? WHERE date=?", changes)


BASELINE_FIELDS = ("total_min", "rhr_bpm", "hrv_ms", "deep_min", "rem_min")


def export(summary, zone, days=14):
    """The compact AI summary, as (data, markdown)."""
    nights = summary.nights(days)
    if not nights:
        return None, None
    newest = nights[-1]["date"]
    after = (date.fromisoformat(newest) + timedelta(days=1)).isoformat()
    columns = ["total_min", "efficiency_pct", "deep_min", "rem_min", "light_min", "awake_min",
               "rhr_bpm", "hrv_ms", "resp_rate", "temp_delta_c", "spo2_pct"]

    def clock(value):
        return datetime.fromisoformat(value).astimezone(zone).strftime("%H:%M")

    data = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "window_days": days,
        "average_of_last_14_days": {f: rounded(summary.baseline(f, after), 1) for f in BASELINE_FIELDS},
        "nights": [{"date": n["date"], "bedtime": clock(n["bedtime_utc"]), "wake": clock(n["wake_utc"]),
                    **{c: n[c] for c in columns}, "source": n["source"]} for n in nights],
    }
    head = ["date", "bedtime", "wake", *columns, "source"]
    lines = [f"# Sleep summary: {days} days to {newest}", "",
             "Durations are minutes. HRV is rMSSD in ms. Temperature is the difference from usual in C.",
             "Source `oura` is Oura's own history; `ring` is calculated locally.", "",
             "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for night in data["nights"]:
        lines.append("| " + " | ".join("" if night[h] is None else str(night[h]) for h in head) + " |")
    lines += ["", "14-day averages: " + ", ".join(
        f"{k} {v}" for k, v in data["average_of_last_14_days"].items() if v is not None)]
    return data, "\n".join(lines) + "\n"
