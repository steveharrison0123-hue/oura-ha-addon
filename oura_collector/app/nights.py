"""Turn the ring events that open_oura stored in oura.db into one summary per night."""
import json
import math
import sqlite3
from datetime import datetime, timezone

import epoch_time  # from open_oura: ring ticks (0.1 s since boot) -> UTC

EPOCH_S = 30
PAGE_EPOCHS = 52  # stages per sleep_phase_data event
LETTERS = {"deep": "D", "light": "L", "rem": "R", "awake": "W"}
TAG_TEMP, TAG_STAGES, TAG_HRV = 0x46, 0x5A, 0x5D
TAG_SLEEP_INFO, TAG_SPO2, TAG_SLEEP_TEMP, TAG_BEDTIME = 0x6A, 0x6F, 0x75, 0x76
MIN_NIGHT_S, MAX_NIGHT_S = 3 * 3600, 16 * 3600


def mean(values):
    return sum(values) / len(values) if values else None


def median(values):
    values = sorted(values)
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def rounded(value, digits):
    return None if value is None else round(value, digits)


def iso(unix):
    return datetime.fromtimestamp(unix, timezone.utc).isoformat(timespec="seconds")


class Events:
    def __init__(self, path):
        self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        clock = self.db.execute(
            "SELECT ring_timestamp, tag, CASE WHEN tag IN (66, 133) THEN decoded_json END, "
            "captured_unix FROM events_with_anchors ORDER BY captured_unix, id").fetchall()
        self.epochs = epoch_time.build_epochs(clock)
        self.unix = epoch_time.make_unix_s(self.epochs) if self.epochs else None

    def close(self):
        self.db.close()

    def dated(self, ticks, captured):
        """UTC seconds, or None when the ring's clock cannot be trusted at that point."""
        if epoch_time.undated_reason(self.epochs, ticks, captured) is not None:
            return None
        return self.unix(ticks, captured)

    def rows(self, tag, first=0, last=2 ** 32):
        for ticks, captured, body in self.db.execute(
                "SELECT ring_timestamp, captured_unix, decoded_json FROM events WHERE tag=? "
                "AND ring_timestamp BETWEEN ? AND ? AND decoded_json IS NOT NULL ORDER BY id",
                (tag, first, last)):
            yield ticks, captured, json.loads(body)

    def windows(self):
        """Sleep windows found by the ring. A later analysis replaces an earlier one that
        it overlaps, because the ring refines a window as the night goes on."""
        kept = []
        for _, captured, value in self.rows(TAG_BEDTIME):
            start, end = value["bedtime_start_ds"], value["bedtime_end_ds"]
            if not MIN_NIGHT_S <= (end - start) / 10 <= MAX_NIGHT_S:
                continue
            begin, finish = self.dated(start, captured), self.dated(end, captured)
            # Both ends must agree with the tick count, or the clock jumped in between.
            if begin is None or finish is None or abs(finish - begin - (end - start) / 10) > 300:
                continue
            window = {"start": start, "end": end, "begin": begin, "finish": finish}
            kept = [w for w in kept if w["finish"] <= begin or w["begin"] >= finish]
            kept.append(window)
        return sorted(kept, key=lambda w: w["begin"])

    def stage_sets(self):
        """Group numbered stage pages into complete runs, each covering one sleep."""
        sets, previous = [], None
        for ticks, captured, value in self.rows(TAG_STAGES):
            header = value["header"]
            if previous is None or header != previous + 1:
                sets.append({"first": ticks, "begin": self.dated(ticks, captured), "header": header,
                             "stages": ""})
            sets[-1]["last"] = ticks
            sets[-1]["stages"] += "".join(LETTERS[p] for p in value["phases"])
            previous = header
        return [s for s in sets if s["header"] in (0, 1)]

    def in_window(self, tag, window):
        """(utc, ticks, value) for events that belong to this window and this boot."""
        for ticks, captured, value in self.rows(tag, window["start"] - 6000, window["end"]):
            when = self.dated(ticks, captured)
            expected = window["begin"] + (ticks - window["start"]) / 10
            if when is not None and abs(when - expected) <= 300:
                yield expected, ticks, value


def stages_for(window, sets):
    """Return the stage string for a window, or None if no page set clearly fits it.

    Pages are padded with zero bits, which read as deep sleep, so the text is always cut
    to the window and a set of the wrong length is refused rather than guessed at."""
    count = max(1, math.floor((window["end"] - window["start"]) / 10 / EPOCH_S + 0.5))
    for pages in reversed(sets):
        near = window["start"] <= pages["first"] and pages["last"] <= window["end"] + 12 * 36000
        # Tick counts repeat after a reboot, so the date must agree as well.
        expected = window["begin"] + (pages["first"] - window["start"]) / 10
        near = near and pages["begin"] is not None and abs(pages["begin"] - expected) <= 300
        length = len(pages["stages"])
        if near and count - 2 <= length < count + 2 * PAGE_EPOCHS:  # the end can round by a minute
            return pages["stages"][:count]
    return None


def stage_minutes(stages):
    minutes = {letter: stages.count(letter) * EPOCH_S / 60 for letter in "DLRW"}
    asleep = minutes["D"] + minutes["L"] + minutes["R"]
    return {
        "total_min": round(asleep), "deep_min": round(minutes["D"]),
        "light_min": round(minutes["L"]), "rem_min": round(minutes["R"]),
        "awake_min": round(minutes["W"]),
        "efficiency_pct": round(100 * asleep / (len(stages) * EPOCH_S / 60), 1),
    }


def summarise(events, window, sets, zone):
    heart, hrv = [], []
    for when, _, value in events.in_window(TAG_HRV, window):
        step = value.get("interval_min", 5) * 60
        for i, (bpm, rmssd) in enumerate(zip(value["hr_bpm"], value["rmssd_ms"])):
            if window["begin"] - 1 <= when + i * step <= window["finish"]:
                if bpm:
                    heart.append(bpm)
                if rmssd:
                    hrv.append(rmssd)

    def temperatures(tag):
        return [t for _, _, v in events.in_window(tag, window) for t in v["temps_c"][:1] if 28 <= t <= 42]

    breath = [v["breath"] for _, _, v in events.in_window(TAG_SLEEP_INFO, window) if 5 <= v["breath"] <= 40]
    spo2 = [s for _, _, v in events.in_window(TAG_SPO2, window) for s in v["spo2_percent"] if 70 <= s <= 100]
    night = {
        "date": datetime.fromtimestamp(window["finish"], zone).date().isoformat(),
        "source": "ring",
        "bedtime_utc": iso(window["begin"]), "wake_utc": iso(window["finish"]),
        "rhr_bpm": min(heart, default=None), "hr_avg_bpm": rounded(mean(heart), 1),
        "hrv_ms": rounded(mean(hrv), 0), "resp_rate": rounded(median(breath), 1),
        "spo2_pct": rounded(mean(spo2), 1),
        "temp_c": rounded(median(temperatures(TAG_SLEEP_TEMP) or temperatures(TAG_TEMP)), 2),
        "stages": stages_for(window, sets),
    }
    if night["stages"]:
        night.update(stage_minutes(night["stages"]))
    return night


def nights_from_ring(path, zone):
    """The longest sleep that ends on each local day, oldest first."""
    events = Events(path)
    try:
        if not events.epochs:
            return []
        sets, best = events.stage_sets(), {}
        for window in events.windows():
            day = datetime.fromtimestamp(window["finish"], zone).date()
            if day not in best or window["end"] - window["start"] > best[day]["end"] - best[day]["start"]:
                best[day] = window
        return [summarise(events, best[day], sets, zone) for day in sorted(best)]
    finally:
        events.close()
