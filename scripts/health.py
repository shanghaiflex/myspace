#!/usr/bin/env python3
"""Apple Health data for the site: samples from the Health Bridge iOS app land in health.db (SQLite, stdlib only),
and an hourly Claude review turns them into a short note for the home page.

The iPhone app posts HealthKit batches (see healthbridge/openapi.yaml) to serve.py:
  POST /v1/ingest/health/workouts | sleep | metrics   Authorization: Bearer <token from HEALTH_TOKENS>
Every sample carries its HealthKit UUID, so re-sends are idempotent and deletions are soft (deleted_at).

  python3 scripts/health.py digest [--days 7]        # text digest of the last N days (what the review model reads)
  python3 scripts/health.py pending                  # exit 0 if samples arrived since the last review, else 1
  python3 scripts/health.py review-save --model opus --file note.txt [--digest-file d.txt]
  python3 scripts/health.py reviews [--limit 10]     # past notes
  python3 scripts/health.py summary                  # JSON used by /api/health
  python3 scripts/health.py ingest <workouts|sleep|metrics> <batch.json>   # manual import (same JSON the app sends)
  python3 scripts/health.py stats                    # row counts per kind
  python3 scripts/health.py backup [--keep 7]        # snapshot health.db into backups/ (the phone is the only other copy)

Env: HEALTH_DB (default health.db next to serve.py), HEALTH_TZ (default WEATHER_TZ, then Europe/Moscow),
HEALTH_BACKUP_DIR (default backups/ next to health.db).
"""
import argparse, datetime as dt, json, os, re, sqlite3, statistics, sys
from contextlib import closing
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.environ.get("HEALTH_DB") or os.path.join(ROOT, "health.db")
BACKUP_DIR = os.environ.get("HEALTH_BACKUP_DIR") or os.path.join(ROOT, "backups")
METRIC_KINDS = ("hrv_sdnn", "resting_heart_rate", "steps", "active_energy",
                # с 29.09.2026, их разбирает scripts/vitals.py
                "wrist_temperature", "respiratory_rate", "oxygen_saturation", "vo2_max", "body_mass")
NO_WATCH_KCAL = 50   # below this, with no sleep and no HRV, the watch simply was not on the wrist that day
MORNING_HOUR = 6     # local hour that starts a new day for the note shown on the page
WORKOUT_RU = {"running": "бег", "cycling": "велосипед", "walking": "ходьба", "swimming": "плавание", "yoga": "йога",
              "functionalStrengthTraining": "силовая", "functional_strength_training": "силовая", "traditionalStrengthTraining": "силовая",
              "hiking": "поход", "elliptical": "эллипс", "rowing": "гребля", "coreTraining": "кор", "other": "другое",
              "tennis": "теннис", "tableTennis": "настольный теннис", "crossTraining": "кросс-тренинг", "pilates": "пилатес",
              "highIntensityIntervalTraining": "HIIT", "swimBikeRun": "триатлон", "mixedCardio": "кардио", "dance": "танцы",
              "stairClimbing": "лестница", "climbing": "скалолазание", "boxing": "бокс", "martialArts": "единоборства",
              "flexibility": "растяжка", "cooldown": "заминка", "preparationAndRecovery": "разминка", "jumpRope": "скакалка",
              "basketball": "баскетбол", "soccer": "футбол", "volleyball": "волейбол", "badminton": "бадминтон",
              "skatingSports": "коньки", "snowSports": "лыжи", "crossCountrySkiing": "беговые лыжи", "downhillSkiing": "горные лыжи",
              "waterFitness": "аквафитнес", "surfingSports": "сёрфинг", "paddleSports": "гребля на каяке", "golf": "гольф",
              "mindAndBody": "тело и дыхание", "taiChi": "тайцзи", "barre": "барре", "stepTraining": "степ", "play": "игра"}
# The app translates only a handful of HealthKit types (HealthKitManager.swift) and sends the rest verbatim as
# "HKWorkoutActivityType(rawValue: 48)". Half of what is actually trained — tennis, силовая, кор, HIIT, триатлон —
# reached the note as a rawValue, so it could neither name a workout nor notice that one kind of them is missing.
HK_RAW = {3: "australianFootball", 6: "basketball", 8: "boxing", 9: "climbing", 11: "crossTraining", 13: "cycling",
          14: "dance", 16: "elliptical", 20: "functionalStrengthTraining", 21: "golf", 24: "hiking", 28: "martialArts",
          29: "mindAndBody", 31: "paddleSports", 32: "play", 33: "preparationAndRecovery", 35: "rowing", 37: "running",
          39: "skatingSports", 40: "snowSports", 41: "soccer", 44: "stairClimbing", 45: "surfingSports", 46: "swimming",
          47: "tableTennis", 48: "tennis", 50: "traditionalStrengthTraining", 51: "volleyball", 52: "walking",
          53: "waterFitness", 57: "yoga", 58: "barre", 59: "coreTraining", 60: "crossCountrySkiing", 61: "downhillSkiing",
          62: "flexibility", 63: "highIntensityIntervalTraining", 64: "jumpRope", 66: "pilates", 69: "stepTraining",
          72: "taiChi", 73: "mixedCardio", 80: "cooldown", 82: "swimBikeRun", 3000: "other"}
DOW = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
  id TEXT PRIMARY KEY, type TEXT NOT NULL, kind TEXT NOT NULL,
  start TEXT NOT NULL, "end" TEXT NOT NULL, value REAL, unit TEXT,
  data TEXT NOT NULL, ingested_at TEXT NOT NULL, deleted_at TEXT);
CREATE INDEX IF NOT EXISTS idx_samples_kind_start ON samples(type, kind, start);
CREATE INDEX IF NOT EXISTS idx_samples_ingested ON samples(ingested_at);
CREATE TABLE IF NOT EXISTS training (
  day TEXT NOT NULL, kind TEXT NOT NULL, confirmed INTEGER NOT NULL,
  minutes INTEGER, tip TEXT NOT NULL, separate INTEGER NOT NULL, PRIMARY KEY(day,kind));
CREATE TABLE IF NOT EXISTS app (
  device TEXT PRIMARY KEY, profile_expires TEXT, seen TEXT);
CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, model TEXT, text TEXT NOT NULL,
  digest TEXT, samples_until TEXT);
"""


# ---------------------------------------------------------------- db
def connect():
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    # Две колонки поверх старой схемы (20.09.2026): `kind` — часовая заметка (note) или итоги недели (week),
    # `snapshot` — цифры дня на момент заметки, по ним pending() решает, изменилось ли что-то существенное.
    cols = {r[1] for r in db.execute("PRAGMA table_info(reviews)")}
    with db:
        if "kind" not in cols:
            db.execute("ALTER TABLE reviews ADD COLUMN kind TEXT NOT NULL DEFAULT 'note'")
        if "snapshot" not in cols:
            db.execute("ALTER TABLE reviews ADD COLUMN snapshot TEXT")
        # Отклик на заметку (16.10.2026): good — в точку, bad — мимо. У советов петля обратной связи была с первого
        # дня, а у заметки её не было вовсе — 250 заметок, и ни одной оценки, какие из них полезны.
        if "verdict" not in cols:
            db.execute("ALTER TABLE reviews ADD COLUMN verdict TEXT")
    return db


def tz():
    return ZoneInfo(os.environ.get("HEALTH_TZ") or os.environ.get("WEATHER_TZ") or "Europe/Moscow")


def utcnow():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(s):
    """RFC3339 from the app (Z or offset, optional fraction) → aware UTC datetime."""
    s = str(s).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    t = dt.datetime.fromisoformat(s)
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.astimezone(dt.timezone.utc)


def local(s):
    return parse_ts(s).astimezone(tz())


# ---------------------------------------------------------------- ingest
def ingest(sample_type, batch):
    """sample_type: workouts | sleep | metrics. batch: {"items": [...], "deleted": [...]} as sent by the app."""
    if sample_type not in ("workouts", "sleep", "metrics"):
        raise ValueError("unknown sample type " + sample_type)
    items, deleted = batch.get("items") or [], batch.get("deleted") or []
    now = iso(utcnow())
    stats = {"inserted": 0, "updated": 0, "deleted": 0, "skipped": 0}
    with closing(connect()) as db, db:
        for it in items:
            try:
                if sample_type == "workouts":
                    row = ("workout", str(it["workoutType"]), float(it["durationMinutes"]), "min")
                elif sample_type == "sleep":
                    # Since 2026-09-14 the app sends HealthKit's stage samples as they are (kind = rem/deep/core/
                    # awake/inBed, one stretch each); older builds sent one summary per day under the kind "sleep".
                    row = (("sleep", str(it["stage"]), float(it["minutes"]), "min") if it.get("stage")
                           else ("sleep", "sleep", float(it["totalMinutes"]), "min"))
                else:
                    row = ("metric", str(it["kind"]), float(it["value"]), str(it.get("unit") or ""))
                sid, start, end = str(it["id"]), iso(parse_ts(it["start"])), iso(parse_ts(it["end"]))
            except (KeyError, ValueError, TypeError):
                stats["skipped"] += 1
                continue
            cur = db.execute("SELECT 1 FROM samples WHERE id=?", (sid,)).fetchone()
            db.execute("""INSERT INTO samples(id,type,kind,start,"end",value,unit,data,ingested_at,deleted_at) VALUES(?,?,?,?,?,?,?,?,?,NULL)
                          ON CONFLICT(id) DO UPDATE SET type=excluded.type, kind=excluded.kind, start=excluded.start, "end"=excluded."end",
                          value=excluded.value, unit=excluded.unit, data=excluded.data, ingested_at=excluded.ingested_at, deleted_at=NULL""",
                       (sid, *row[:2], start, end, row[2], row[3], json.dumps(it, ensure_ascii=False), now))
            stats["updated" if cur else "inserted"] += 1
        for d in deleted:
            sid = str(d.get("id") or "")
            if sid and db.execute("UPDATE samples SET deleted_at=? WHERE id=? AND deleted_at IS NULL", (now, sid)).rowcount:
                stats["deleted"] += 1
    return stats


# ---------------------------------------------------------------- backup
def backup(keep=7, db=None):
    """Snapshot health.db into BACKUP_DIR, keeping the last `keep` days. The samples only exist here and on the
    phone, and the phone re-sends nothing it has already delivered (anchors in UserDefaults), so this is the copy
    that survives the database being lost."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    dest = os.path.join(BACKUP_DIR, "health-%s.db" % dt.datetime.now(tz()).strftime("%Y-%m-%d"))
    src = db or connect()
    out = sqlite3.connect(dest)
    with out:
        src.backup(out)  # online backup: consistent even while serve.py is writing
    out.close()
    old = sorted(f for f in os.listdir(BACKUP_DIR) if f.startswith("health-") and f.endswith(".db"))
    dropped = old[:-keep] if keep > 0 else []
    for f in dropped:
        os.remove(os.path.join(BACKUP_DIR, f))
    return {"file": dest, "bytes": os.path.getsize(dest),
            "rows": src.execute("SELECT COUNT(*) c FROM samples").fetchone()["c"],
            "kept": len(old) - len(dropped), "dropped": dropped}


# ---------------------------------------------------------------- aggregation
def rows(db, since_utc, type_=None, kind=None):
    q, args = "SELECT * FROM samples WHERE deleted_at IS NULL AND \"end\" >= ?", [iso(since_utc)]
    if type_:
        q += " AND type=?"; args.append(type_)
    if kind:
        q += " AND kind=?"; args.append(kind)
    return db.execute(q + " ORDER BY start", args).fetchall()


def lane_sum(samples):
    """Cumulative metrics (steps, kcal) arrive from both the watch and the phone as overlapping intervals; HealthKit itself
    picks one source per moment. Approximate that: pack intervals into non-overlapping lanes and take the biggest lane."""
    lanes = []  # [end, total]
    for s in sorted(samples, key=lambda r: r["start"]):
        for lane in lanes:
            if lane[0] <= s["start"]:
                lane[0], lane[1] = s["end"], lane[1] + (s["value"] or 0)
                break
        else:
            lanes.append([s["end"], s["value"] or 0])
    return max((l[1] for l in lanes), default=0)


def workout_kind(kind):
    """Canonical name for a workout type the app did not translate (see HK_RAW)."""
    m = re.fullmatch(r"HKWorkoutActivityType\(rawValue: (\d+)\)", (kind or "").strip())
    return HK_RAW.get(int(m.group(1)), kind) if m else kind


def pace_text(kind, value):
    if kind == "cycling":
        return f"{value:.1f} км/ч".replace(".", ",")
    minutes, seconds = divmod(round(value * 60), 60)
    return f"{minutes}:{seconds:02d}" + ("/100м" if kind == "swimming" else "/км")


def pace(kind, minutes, meters):
    """Темп так, как его говорят вслух: бег — мин/км, плавание — мин/100 м, велосипед — км/ч. Без дистанции — None."""
    if not meters or not minutes or meters < 50:
        return None
    if kind == "running":
        p = minutes / (meters / 1000)
        return pace_text(kind, p) if 2.5 < p < 15 else None
    if kind == "swimming":
        p = minutes / (meters / 100)
        return pace_text(kind, p) if 0.8 < p < 6 else None
    if kind == "cycling":
        v = meters / 1000 / (minutes / 60)
        return pace_text(kind, v) if 5 < v < 60 else None
    return None


# Скорость, которой ногами при таком пульсе не бывает: 05.10.2026 «велосипед» 26 км со средней 39,5 км/ч при пульсе
# 107 — часы не остановили в машине. Заметка похвалила темп, а медиана формы подскочила с 18,7 до 26,4 км/ч.
FAST_KMH, FAST_HR, FAST_KMH_NOHR = 35, 120, 45


def implausible(kind, minutes, meters, hr):
    """Тренировка, у которой скорость не сходится с пульсом, — скорее транспорт, чем езда."""
    if kind != "cycling" or not meters or not minutes:
        return False
    v = meters / 1000 / (minutes / 60)
    return v > FAST_KMH and (hr or 0) < FAST_HR if hr else v > FAST_KMH_NOHR


# Не тренировка, а дорога или случайно включённая запись (16.10.2026): три минуты «велосипеда», городской
# велосипед 12 км/ч при пульсе 95. В таблице они остаются, но тренировкой в счёте, нагрузкой и поводом для
# заметки не считаются — иначе «5 тренировок за неделю», а настоящих было два тенниса.
MIN_WORKOUT = 10
COMMUTE_KMH, COMMUTE_HR = 18, 110


def trivial(kind, minutes, raw):
    """Запись, которая не тренировка: короче MIN_WORKOUT, транспорт или неспешная езда по городу."""
    if (minutes or 0) < MIN_WORKOUT:
        return True
    meters, hr = raw.get("distanceMeters"), raw.get("averageHeartRate")
    if implausible(kind, minutes, meters, hr):
        return True
    if kind == "cycling" and meters:
        v = meters / 1000 / (minutes / 60)
        return v < COMMUTE_KMH and (hr or 0) < COMMUTE_HR
    return False


def workout_detail(kind, minutes, raw):
    """То, что приложение шлёт с 29.09.2026 сверх минут и ккал: темп, макс. пульс, набор высоты, где плавал."""
    if implausible(kind, minutes, raw.get("distanceMeters"), raw.get("averageHeartRate")):
        return {"pace": None, "maxHr": None, "elev": None, "where": None, "suspect": True}
    where = {"pool": "бассейн", "openWater": "открытая вода"}.get(raw.get("swimLocation")) \
        or ("в помещении" if raw.get("indoor") and kind in ("running", "cycling") else None)
    return {"pace": pace(kind, minutes, raw.get("distanceMeters")),
            "maxHr": round(raw["maxHeartRate"]) if raw.get("maxHeartRate") else None,
            "elev": round(raw["elevationMeters"]) if (raw.get("elevationMeters") or 0) >= 30 else None,
            "where": where}


def sleep_stretch(s):
    """How much longer the payload's interval is than the sleep inside it. A record of one stretch of sleep is
    tight (the two agree to a minute); a payload the app rebuilt around several nights covers a whole day."""
    return (parse_ts(s["end"]) - parse_ts(s["start"])).total_seconds() / 60 - (s["value"] or 0)


def merge_sleep(samples):
    """One night can sit in the database several times over. The app groups a night's stages into a single payload
    with a fresh UUID on every sync (SleepAssembler), so a re-sync after a reinstall stores the same night again,
    and a night later regrouped together with the next evening's dozing arrives as one interval covering both.
    Summed blindly that gave 20 hours of sleep a night and a 7-day average of 17. Cluster the payloads by
    overlapping time and keep the tightest of each cluster — the copy that describes one stretch of sleep and
    nothing else, which also throws away the day-long regroupings. Stretches that really are separate (a nap, an
    awakening in the middle of the night) do not overlap and all of them are kept."""
    clusters = []  # [cluster end, tightest sample]
    for s in sorted(samples, key=lambda r: (r["start"], r["end"])):
        if clusters and s["start"] < clusters[-1][0]:
            c = clusters[-1]
            c[0] = max(c[0], s["end"])
            if (sleep_stretch(s), -(s["value"] or 0)) < (sleep_stretch(c[1]), -(c[1]["value"] or 0)):
                c[1] = s
        else:
            clusters.append([s["end"], s])
    return [c[1] for c in clusters]


def union_minutes(intervals):
    """Length of the union of time intervals. Two sources (watch and phone) can describe the same stretch of
    sleep at once; adding them up would double it."""
    total, cur = 0.0, None
    for s, e in sorted(intervals):
        if cur is None or s > cur[1]:
            if cur:
                total += (cur[1] - cur[0]).total_seconds() / 60
            cur = [s, e]
        else:
            cur[1] = max(cur[1], e)
    return total + ((cur[1] - cur[0]).total_seconds() / 60 if cur else 0)


def night_from_stages(ss):
    """One night out of HealthKit's own stage samples: asleep is rem + deep + core, the minutes awake in bed are
    not sleep, and a phone without a watch only ever knows «in bed»."""
    def mins(kinds):
        return union_minutes([(parse_ts(r["start"]), parse_ts(r["end"])) for r in ss if r["kind"] in kinds])
    asleep = [r for r in ss if r["kind"] in ASLEEP_STAGES]
    span = asleep or [r for r in ss if r["kind"] == "inBed"]
    if not span:
        return None
    return {"start": min(r["start"] for r in span), "end": max(r["end"] for r in span),
            "total": mins(ASLEEP_STAGES) or mins(("inBed",)), "deep": mins(("deep",)), "rem": mins(("rem",)),
            "core": mins(("core", "asleep")), "awake": mins(("awake",)), "sessions": 1}


def stage_nights(ss):
    """Stage samples grouped into nights: stretches less than SLEEP_GAP apart are one night, so waking at four and
    falling asleep again is still one night, while an afternoon nap is its own."""
    nights, cur, cur_end = [], [], None
    for r in sorted(ss, key=lambda r: r["start"]):
        if cur and parse_ts(r["start"]) - cur_end > dt.timedelta(minutes=SLEEP_GAP):
            nights.append(cur); cur = []
        cur.append(r)
        end = parse_ts(r["end"])
        cur_end = end if cur_end is None or len(cur) == 1 else max(cur_end, end)
    if cur:
        nights.append(cur)
    return [n for n in (night_from_stages(c) for c in nights) if n]


def legacy_night(s):
    """A night as the app used to send it: one payload per local day with the stages already added up."""
    b = json.loads(s["data"]).get("breakdown") or {}
    awake = b.get("awakeMinutes") or 0
    return {"start": s["start"], "end": s["end"], "total": (s["value"] or 0) - awake, "deep": b.get("deepMinutes") or 0,
            "rem": b.get("remMinutes") or 0, "core": b.get("coreMinutes") or 0, "awake": awake, "sessions": 1}


def nights(ss):
    """Every night the database knows about, newest format first. The app sent day-long summaries until 2026-09-14
    and sends the stage samples themselves since; a summary is used only where no stage sample covers it, so the
    two never count the same night twice."""
    out = stage_nights([r for r in ss if r["kind"] != "sleep"])
    covered = [(n["start"], n["end"]) for n in out]
    # The old payloads are compared only within the morning they belong to: one of them can span a whole day and
    # would otherwise bridge two separate nights into a single cluster and swallow one of them.
    legacy = {}
    for r in ss:
        if r["kind"] == "sleep":
            legacy.setdefault(sleep_key(r["end"]), []).append(r)
    for group in legacy.values():
        kept = merge_sleep(group)
        # A payload stretched over a whole day holds the previous night as well as this one and there is no way to
        # tell them apart; where the same morning also has a payload describing one stretch of sleep, trust that one.
        tight = [s for s in kept if sleep_stretch(s) <= SLEEP_STRETCH_MAX]
        for s in (tight or kept):
            if not any(s["start"] < e and b < s["end"] for b, e in covered):
                out.append(legacy_night(s))
    return out


def day_key(s):
    return local(s).strftime("%Y-%m-%d")


SLEEP_EVENING = 18   # a stretch of sleep ending at or after this local hour belongs to the night now beginning
SLEEP_GAP = 180      # minutes between two stretches of sleep that still count as one night
SLEEP_STRETCH_MAX = 120   # minutes a payload may exceed the sleep inside it before it is a regrouping, not a night
ASLEEP_STAGES = ("rem", "deep", "core", "asleep")


def sleep_key(s):
    """The morning a stretch of sleep counts towards. Falling asleep at 22:40 and waking at 23:55 is not a nap and
    not a night of its own: it is the first hour of the night that ends tomorrow morning, and the app files it
    under today because that is the day it ended. Counted as its own night it read as «сон 1ч17»."""
    end = local(s)
    return (end.date() + dt.timedelta(days=1 if end.hour >= SLEEP_EVENING else 0)).strftime("%Y-%m-%d")


def daily(db, days, today=None, *, workouts_only=False):
    """Per-day table for the last `days` local days (newest first). Sleep counts on the morning it ended."""
    today = today or dt.datetime.now(tz()).date()
    first = today - dt.timedelta(days=days - 1)
    since = dt.datetime.combine(first, dt.time(0), tz()) - dt.timedelta(hours=12)  # sleep that started the evening before
    out = {}
    for i in range(days):
        d = first + dt.timedelta(days=i)
        out[d.strftime("%Y-%m-%d")] = {"date": d.strftime("%Y-%m-%d"), "dow": DOW[d.weekday()], "sleep": None, "rhr": None,
                                      "hrv": None, "hrvN": 0, "steps": None, "kcal": None, "workouts": []}
    buckets, sleep_rows = {}, []
    for r in rows(db, since, "workout" if workouts_only else None):
        if r["type"] == "sleep":
            sleep_rows.append(r)
        elif day_key(r["start"]) in out:
            buckets.setdefault((day_key(r["start"]), r["type"], r["kind"]), []).append(r)
    for n in nights(sleep_rows):
        key = sleep_key(n["end"])
        if key not in out:
            continue
        d = out[key]
        tot = d["sleep"] or {"total": 0, "deep": 0, "rem": 0, "core": 0, "awake": 0, "sessions": 0, "main": 0, "last": ""}
        for k in ("total", "deep", "rem", "core", "awake"):
            tot[k] += n[k]
        tot["sessions"] += 1
        tot["last"] = max(tot["last"], n["end"])
        if n["total"] >= tot["main"]:   # bed and wake describe the main stretch, not the dozing around it
            tot["main"] = n["total"]
            tot["bed"] = local(n["start"]).strftime("%H:%M"); tot["wake"] = local(n["end"]).strftime("%H:%M")
        d["sleep"] = tot
    for d in out.values():
        if d["sleep"]:
            # A night ends in the morning. If everything recorded for this one ends late in the evening, the record
            # breaks off where sleep went on — the watch stopped writing, or the app filed the rest under the next
            # day — and the hour and a half before midnight is not a night to report as «спал 1ч24».
            if local(d["sleep"]["last"]).hour >= SLEEP_EVENING:
                d["sleep"] = None
                continue
            d["sleep"] = {k: (round(v) if isinstance(v, float) else v) for k, v in d["sleep"].items() if k not in ("main", "last")}
    for (key, type_, kind), ss in buckets.items():
        d = out[key]
        if type_ == "workout":
            for s in ss:
                raw = json.loads(s["data"])
                k = workout_kind(kind)
                d["workouts"].append({"type": k, "ru": WORKOUT_RU.get(k, k), "start": local(s["start"]).strftime("%H:%M"),
                                      "min": round(s["value"] or 0), "km": round((raw.get("distanceMeters") or 0) / 1000, 2) or None,
                                      "kcal": round(raw["calories"]) if raw.get("calories") else None,
                                      "hr": round(raw["averageHeartRate"]) if raw.get("averageHeartRate") else None,
                                      "trivial": trivial(k, s["value"] or 0, raw),
                                      **workout_detail(k, s["value"] or 0, raw)})
        elif kind == "resting_heart_rate":
            d["rhr"] = round(sum(s["value"] for s in ss) / len(ss))
        elif kind == "hrv_sdnn":
            d["hrv"] = round(sum(s["value"] for s in ss) / len(ss)); d["hrvN"] = len(ss)
        elif kind == "steps":
            d["steps"] = round(lane_sum(ss))
        elif kind == "active_energy":
            d["kcal"] = round(lane_sum(ss))
    for d in out.values():
        d["workouts"].sort(key=lambda w: w["start"])
        # The watch is not worn every day. Sleep, HRV and resting heart rate come only from it, and without it
        # active energy falls to the handful of kilocalories the phone estimates. Such a day is a hole in the
        # record, not a health event — it must not be read as an anomaly nor averaged in with the rest.
        # Only a day the phone did record counts: a day with nothing at all is an empty day, not a bare wrist.
        recorded = d["steps"] is not None or d["kcal"] is not None or d["workouts"]
        d["noWatch"] = bool(recorded) and d["sleep"] is None and d["hrv"] is None and (d["kcal"] or 0) < NO_WATCH_KCAL
    import training
    measured = {(d["date"], training.group(w["type"])) for d in out.values() for w in real_workouts(d)}
    for r in training.additional(db, first, today, measured):
        out[r["day"]]["workouts"].append({
            "type": r["kind"], "ru": WORKOUT_RU[r["kind"]], "min": r["minutes"], "manual": True,
            "start": None, "km": None, "kcal": None, "hr": None, "trivial": False})
    return list(out.values())[::-1]


def workout_text(x):
    if x.get("manual"):
        return x["ru"] + (f" {x['min']} мин" if x["min"] else "") + " (отмечено вручную)"
    return (f"{x['ru']} {x['min']} мин" + (f" {x['km']} км" if x['km'] else "") + (f" ({x['where']})" if x.get("where") else "")
            + (f" {x['pace']}" if x.get("pace") else "") + (f" пульс {x['hr']}" if x['hr'] else "")
            + (f"/макс {x['maxHr']}" if x['hr'] and x.get("maxHr") else "") + (f" +{x['elev']} м" if x.get("elev") else "")
            + (" — скорость не сходится с пульсом, похоже на транспорт: темп не обсуждай" if x.get("suspect")
               else " — дорога или короткая запись, не тренировка" if x.get("trivial") else ""))


def real_workouts(d):
    """Тренировки в счёт: без дороги и коротких записей и без ходьбы — как в нагрузке (load.py)."""
    return [w for w in d["workouts"] if not w.get("trivial") and w["type"] != "walking"]


NORM_DAYS = 28
HRV_MIN_N = 4   # меньше замеров за день — HRV дня это шум, а не состояние


def sport_counts(days):
    """Confirmed sessions only. `days` is newest first, including days without records."""
    import training
    counts = {k: {"n7": 0, "n28": 0, "last": None} for k in
              ("tennis", "crossCountrySkiing", "running", "cycling", "swimming", "traditionalStrengthTraining")}
    for i, d in enumerate(days):
        for w in real_workouts(d):
            item = counts.get(training.group(w["type"]))
            if item is not None:
                item["last"] = item["last"] or d["date"]
                item["n7"] += i < 7
                item["n28"] += i < 28
    return counts


def last_sports(db, end):
    counts = sport_counts(daily(db, 90, end, workouts_only=True))
    latest = ", ".join(WORKOUT_RU[k] + " — " + (s["last"] or "нет записи за 90 дней") for k, s in counts.items())
    totals = ", ".join(f"{WORKOUT_RU[k]} {s['n7']}/{s['n28']}" for k, s in counts.items())
    return f"Последние подтверждения: {latest}\nОтметки за 7/28 дней (нет записи ≠ пропуск): {totals}"


def norms(db, today=None, days=NORM_DAYS):
    """Моя норма: медиана `days` полных дней до `today`. Одна цифра на метрику — для заметки, vitals и страницы."""
    today = today or dt.datetime.now(tz()).date()
    tbl = daily(db, days + 1, today)[1:]
    worn = [d for d in tbl if not d["noWatch"]]

    def med(vals):
        vals = [v for v in vals if v is not None]
        return round(statistics.median(vals)) if vals else None
    return {"sleep": med([d["sleep"]["total"] for d in worn if d["sleep"]]), "deep": med([d["sleep"]["deep"] for d in worn if d["sleep"]]),
            "rhr": med([d["rhr"] for d in worn]), "hrv": med([d["hrv"] for d in worn]),
            "steps": med([d["steps"] for d in tbl]), "kcal": med([d["kcal"] for d in worn]),
            "perWeek": round(sum(len(real_workouts(d)) for d in tbl) / days * 7, 1), "noWatch": len(tbl) - len(worn)}


def avg(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals)) if vals else None


def hm(minutes):
    if minutes is None:
        return "—"
    return f"{int(minutes) // 60}ч{int(minutes) % 60:02d}"


def last_ingest(db):
    r = db.execute("SELECT MAX(ingested_at) m FROM samples").fetchone()
    return r["m"] if r else None


def last_review(db, kind="note"):
    return db.execute("SELECT * FROM reviews WHERE kind=? ORDER BY id DESC LIMIT 1", (kind,)).fetchone()


# Часовая заметка в спокойный день писалась трижды подряд одно и то же («Так держать, шагов выше
# недельных» в 16:02, 17:33 и 18:33): образцы приходят каждый час, а нового в них ничего. Теперь заметка
# пишется на существенное изменение: пришёл сон, добавилась тренировка, шаги выросли на STEP_DELTA,
# наступил вечер — или прошло QUIET_HOURS без заметки (день всё-таки идёт).
STEP_DELTA = 2500
STEP_STILL = 500    # меньше — день стоит на месте, и поводы «по часам» заметку не пишут
QUIET_HOURS = 4
# Ночью заметку никто не читает, а утром она и так скрыта как ночная (daybreak): 16.10 в 00:43 и 04:42 ушли
# два вызова Opus впустую. С 01 до 06 часовой агент молчит; кнопка «Обновить» (--force) работает всегда.
NIGHT_SILENT = (1, MORNING_HOUR)
EVENING_HOUR = 20
GOAL_WORDS = {"плавание": r"плава|заплыв|бассейн", "силовые": r"силов",
              "теннис": r"теннис|\bкорт", "беговые лыжи": r"лыж"}
GOAL_REMIND_DAYS = 7
RACE_PREP_HOUR = 19   # вечером накануне старта нужна заметка про подготовку, даже если день спокойный


def snapshot(db, now=None):
    """Цифры сегодняшнего дня одной строкой — то, с чем сравнивается следующая заметка."""
    now = now or dt.datetime.now(tz())
    d = daily(db, 1, now.date())[0]
    try:
        import vitals
        ns = vitals.night_status(db, now.date())
        sick = bool(ns and ns["sick"])
    except Exception:
        sick = False
    return {"date": d["date"], "hour": now.hour, "steps": d["steps"] or 0, "workouts": len(real_workouts(d)),
            "sleep": bool(d["sleep"]), "sick": sick}


def changed(prev, cur, hours_since):
    """Почему стоит писать новую заметку — или None, если ничего существенного."""
    if not prev:
        return "первая заметка"
    if cur["date"] != prev.get("date") and cur["sleep"]:
        return "новый день, есть сон"
    if cur["sleep"] and not prev.get("sleep"):
        return "пришёл сон"
    if cur.get("sick") and not (prev.get("sick") and cur["date"] == prev.get("date")):
        return "признаки болезни по ночи"
    if cur["workouts"] > (prev.get("workouts") or 0):
        return "новая тренировка"
    if cur["steps"] - (prev.get("steps") or 0) >= STEP_DELTA:
        return f"шаги +{cur['steps'] - (prev.get('steps') or 0)}"
    # «Вечер» и «давно не писал» — поводы по часам, а не по данным. Если с прошлой заметки не прибавилось
    # и STEP_STILL шагов, новая повторит прошлую (15.10: «12193 шага, так держать» в 18:43 и снова в 20:43).
    if cur["date"] == prev.get("date") and cur["steps"] - (prev.get("steps") or 0) < STEP_STILL:
        return None
    if cur["hour"] >= EVENING_HOUR > (prev.get("hour") or 0) and cur["date"] == prev.get("date"):
        return "наступил вечер"
    if hours_since >= QUIET_HOURS:
        return f"{hours_since:.0f} ч без заметки"
    return None


def goal_mentions(db, days=30):
    """Когда заметка в последний раз напоминала про каждую пропавшую дисциплину: «заплывов нет с августа»
    повторялось в каждой заметке подряд, а напоминание работает раз в неделю, не раз в час."""
    since = iso(utcnow() - dt.timedelta(days=days))
    out = {}
    for r in db.execute("SELECT ts, text FROM reviews WHERE kind='note' AND ts >= ? ORDER BY id DESC", (since,)):
        for name, pat in GOAL_WORDS.items():
            if name not in out and re.search(pat, r["text"] or "", re.I):
                out[name] = r["ts"]
    return out


def fmt_local(s):
    return local(s).strftime("%d.%m %H:%M") if s else "—"


def daybreak(now=None):
    """Start of the current day for the note: today at MORNING_HOUR, or yesterday's if it is still night."""
    now = now or dt.datetime.now(tz())
    mark = now.replace(hour=MORNING_HOUR, minute=0, second=0, microsecond=0)
    return mark if now >= mark else mark - dt.timedelta(days=1)


def digest(db=None, days=7):
    """Human-readable digest for the review model: daily table, averages, workouts, freshness."""
    db = db or connect()
    now = dt.datetime.now(tz())
    li = last_ingest(db)
    n_all = db.execute("SELECT COUNT(*) c FROM samples WHERE deleted_at IS NULL").fetchone()["c"]
    lines = [f"Сейчас: {now.strftime('%Y-%m-%d')} ({DOW[now.weekday()]}) {now.strftime('%H:%M')} {tz().key}",
             f"Последние данные с телефона: {fmt_local(li)}" + (f" ({int((utcnow() - parse_ts(li)).total_seconds() // 60)} мин назад)" if li else "") + f", всего образцов в базе: {n_all}", ""]
    table = daily(db, days, now.date())
    lines.append("Дни (сон засчитан на утро пробуждения; шаги/ккал приблизительно, если часы и телефон считали одновременно).")
    lines.append("«Без часов» означает неполные данные. Отсутствие записи ничего не говорит об отдыхе.")
    lines.append("дата       сон    глуб/REM    отбой–подъём  RHR  HRV(n)   шаги   ккал  тренировки")
    for d in table:
        s = d["sleep"]
        sl = f"{hm(s['total']):6} {hm(s['deep'])}/{hm(s['rem'])}  {s['bed']}–{s['wake']}" if s else f"{'—':6} {'—':10} {'—':12}"
        w = "; ".join(workout_text(x) for x in d["workouts"]) or "—"
        lines.append(f"{d['date'][5:]} {d['dow']}  {sl}  {d['rhr'] or '—':>3}  {(str(d['hrv']) + '(' + str(d['hrvN']) + ')') if d['hrv'] else '—':7} {d['steps'] if d['steps'] is not None else '—':>6} {d['kcal'] if d['kcal'] is not None else '—':>5}  {w}"
                     + ("   ← без часов" if d["noWatch"] else ""))
    lines.append("")
    # Одна норма на метрику (16.10.2026). Раньше рядом стояли средние за 7 и за 28 дней, а vitals считал свою
    # медиану, и заметки сравнивали сон то с «6ч42», то с «7ч08», а HRV — то с 60, то с 62. Теперь норма одна —
    # медиана 28 полных дней до сегодня (без дней без часов), её же берёт vitals; 7 дней — только тренд.
    nm = norms(db, now.date())
    wk = daily(db, 8, now.date())[1:]
    worn = [d for d in wk if not d["noWatch"]]
    lines.append(f"Последние 7 полных дней (среднее, для тренда): сон {hm(avg([d['sleep']['total'] for d in worn if d['sleep']]))}, "
                 f"RHR {avg([d['rhr'] for d in worn]) or '—'}, HRV {avg([d['hrv'] for d in worn]) or '—'}, шаги {avg([d['steps'] for d in wk]) or '—'}; "
                 f"тренировок за эти 7 дней: {sum(len(real_workouts(d)) for d in wk)}")
    lines.append(f"МОЯ НОРМА (медиана {NORM_DAYS} дней до сегодня — сравнивай с ней, другой «обычной» цифры нет): сон {hm(nm['sleep'])}, "
                 f"глубокий {hm(nm['deep'])}, RHR {nm['rhr'] or '—'}, HRV {nm['hrv'] or '—'}, шаги {nm['steps'] or '—'}, ккал {nm['kcal'] or '—'}; "
                 f"тренировок в неделю обычно {nm['perWeek']}".replace(".", ",")
                 + (f" (дней без часов: {nm['noWatch']}, в норму по сну/HRV/RHR/ккал не вошли)" if nm["noWatch"] else ""))
    t = table[0]
    if t["hrv"] and t["hrvN"] < HRV_MIN_N:
        lines.append(f"HRV сегодня — по {t['hrvN']} замер{'у' if t['hrvN'] == 1 else 'ам'} с полуночи. Часы меряют HRV в случайные часы, "
                     "и от часа к часу он скачет на ±20 мс: по такому числу о дне не суди.")
    lines.append("")
    try:
        import vitals
        vt = vitals.digest(db, now.date())
    except Exception as e:   # новый модуль не должен ронять заметку
        vt = ""
        print(f"vitals: {e}", file=sys.stderr)
    if vt:
        lines.append("Ночь, форма и вес:")
        lines.append(vt)
        lines.append("")
    lines.append(last_sports(db, now.date()))
    gm = goal_mentions(db)
    if gm:
        bits = []
        for name, ts in gm.items():
            ago = (now.date() - local(ts).date()).days
            bits.append(f"{name} — {fmt_local(ts)[:5]}" + (" (сегодня)" if ago == 0 else f" ({ago} дн. назад)"))
        lines.append("Про пропавшие дисциплины из целей ты уже напоминал: " + "; ".join(bits)
                     + f". Раньше чем через {GOAL_REMIND_DAYS} дней не повторяй.")
        lines.append("")
    rated = db.execute("SELECT ts, text, verdict FROM reviews WHERE kind='note' AND verdict IS NOT NULL ORDER BY id DESC LIMIT 6").fetchall()
    if rated:
        lines.append("Как я оценил прошлые заметки (пиши как те, что «в точку», и не так, как «мимо»):")
        for r in rated:
            lines.append(f"- {'В ТОЧКУ' if r['verdict'] == 'good' else 'МИМО'} [{fmt_local(r['ts'])}] {r['text'].strip()}")
        lines.append("")
    prev = db.execute("SELECT ts, text FROM reviews WHERE kind='note' ORDER BY id DESC LIMIT 3").fetchall()
    if prev:
        lines.append("Предыдущие заметки (не повторяй их дословно, если ничего не изменилось — просто подтверди коротко):")
        for r in prev:
            lines.append(f"- [{fmt_local(r['ts'])}] {r['text'].strip()}")
    return "\n".join(lines)


def pending(db=None):
    db = db or connect()
    li, lr = last_ingest(db), last_review(db)
    new = db.execute("SELECT COUNT(*) c FROM samples WHERE ingested_at > ?", (lr["samples_until"] if lr and lr["samples_until"] else "",)).fetchone()["c"]
    out = {"lastIngest": li, "lastReview": lr["ts"] if lr else None, "newSamples": new, "ok": False, "why": None}
    if not li or new <= 0:
        out["why"] = "нет новых образцов"
        return out
    if NIGHT_SILENT[0] <= dt.datetime.now(tz()).hour < NIGHT_SILENT[1]:
        out["why"] = "ночь — заметку прочтут только утром"
        return out
    prev = None
    if lr and lr["snapshot"]:
        try:
            prev = json.loads(lr["snapshot"])
        except ValueError:
            prev = None
    hours = (utcnow() - parse_ts(lr["ts"])).total_seconds() / 3600 if lr else 999
    why = changed(prev, snapshot(db), hours) or race_eve(lr)
    out.update(ok=bool(why), why=why or "ничего существенного не изменилось")
    return out


def race_eve(lr, now=None):
    """Завтра старт, уже вечер, а заметки про вечер ещё нет — повод написать её, ничего другого не дожидаясь."""
    now = now or dt.datetime.now(tz())
    if now.hour < RACE_PREP_HOUR:
        return None
    if lr and local(lr["ts"]) >= now.replace(hour=RACE_PREP_HOUR, minute=0, second=0, microsecond=0):
        return None
    try:
        import load
        evs = load.calendar(now.date() + dt.timedelta(days=1), 1)
    except Exception:
        return None
    race = next((e for e in evs if e["race"]), None)
    return f"накануне старта: {race['title']}" if race else None


def review_save(text, model=None, digest_text=None, db=None, kind="note"):
    db = db or connect()
    snap = json.dumps(snapshot(db), ensure_ascii=False) if kind == "note" else None
    with db:
        db.execute("INSERT INTO reviews(ts, model, text, digest, samples_until, kind, snapshot) VALUES(?,?,?,?,?,?,?)",
                   (iso(utcnow()), model, text.strip(), digest_text, last_ingest(db), kind, snap))
    return last_review(db, kind)


def summary(db=None, days=14):
    db = db or connect()
    lr = last_review(db)
    tbl = daily(db, days)
    # A note written during the night ("ложись спать") is worse than no note at all over breakfast, so anything
    # older than this morning is marked stale and the pages stop showing it as current advice.
    stale = bool(lr) and parse_ts(lr["ts"]) < daybreak().astimezone(dt.timezone.utc)
    wk = last_review(db, "week")
    return {"lastIngest": last_ingest(db), "tz": tz().key, "app": app_profile(db),
            "review": {"id": lr["id"], "ts": lr["ts"], "model": lr["model"], "text": lr["text"], "verdict": lr["verdict"], "stale": stale} if lr else None,
            # Итоги недели (scripts/week.py): живут неделю, страница сама решает, показывать ли.
            "week": {"ts": wk["ts"], "model": wk["model"], "text": wk["text"]} if wk else None,
            "reviews": [{"id": r["id"], "ts": r["ts"], "model": r["model"], "text": r["text"], "verdict": r["verdict"]}
                        for r in db.execute("SELECT id, ts, model, text, verdict FROM reviews WHERE kind='note' ORDER BY id DESC LIMIT 30")],
            "days": tbl,
            # Та же норма, что видит заметка (norms): страница не должна говорить «ср. 6ч43», когда заметка — «норма 7ч12».
            "avg7": {k: v for k, v in norms(db).items() if k in ("sleep", "rhr", "hrv", "steps")}}


# Профиль подписи приложения (16.10.2026). Бесплатная команда даёт 7 дней, и истёкшее приложение молча перестаёт
# запускаться: 15.10 в 23:44 оно умерло, и данных не было до утра, пока это не заметил человек. Приложение шлёт
# срок заголовком X-Profile-Expires с каждым запросом — пока оно живо, сайт и уведомление успевают предупредить.
def app_seen(device, expires, db=None):
    if not expires:
        return
    db = db or connect()
    with db:
        db.execute("INSERT INTO app(device, profile_expires, seen) VALUES(?,?,?) "
                   "ON CONFLICT(device) DO UPDATE SET profile_expires=excluded.profile_expires, seen=excluded.seen",
                   (device, expires, iso(utcnow())))


def app_profile(db=None):
    """Самый свежий срок профиля из присланных: {"device", "expires", "seen"} или None."""
    db = db or connect()
    r = db.execute("SELECT * FROM app ORDER BY seen DESC LIMIT 1").fetchone()
    return {"device": r["device"], "expires": r["profile_expires"], "seen": r["seen"]} if r else None


def review_verdict(rid, verdict, db=None):
    """Отклик на заметку: good | bad | None (снять). Уходит в следующий промпт примером."""
    if verdict not in ("good", "bad", None):
        raise ValueError("bad verdict")
    db = db or connect()
    with db:
        n = db.execute("UPDATE reviews SET verdict=? WHERE id=?", (verdict, rid)).rowcount
    return n > 0


# ---------------------------------------------------------------- cli
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("digest"); p.add_argument("--days", type=int, default=7)
    sub.add_parser("pending")
    p = sub.add_parser("review-save"); p.add_argument("--model"); p.add_argument("--file", required=True); p.add_argument("--digest-file"); p.add_argument("--kind", default="note", choices=["note", "week"])
    p = sub.add_parser("reviews"); p.add_argument("--limit", type=int, default=10)
    sub.add_parser("summary")
    p = sub.add_parser("ingest"); p.add_argument("type", choices=["workouts", "sleep", "metrics"]); p.add_argument("file")
    sub.add_parser("stats")
    p = sub.add_parser("backup"); p.add_argument("--keep", type=int, default=7)
    a = ap.parse_args(argv)
    db = connect()
    if a.cmd == "digest":
        print(digest(db, a.days))
    elif a.cmd == "pending":
        st = pending(db)
        print(json.dumps(st, ensure_ascii=False))
        sys.exit(0 if st["ok"] else 1)
    elif a.cmd == "review-save":
        text = open(a.file, encoding="utf-8").read()
        if not text.strip():
            sys.exit("empty review, not saved")
        dg = open(a.digest_file, encoding="utf-8").read() if a.digest_file else None
        r = review_save(text, a.model, dg, db, a.kind)
        print(f"saved {a.kind} #{r['id']} at {r['ts']}")
    elif a.cmd == "reviews":
        for r in db.execute("SELECT * FROM reviews ORDER BY id DESC LIMIT ?", (a.limit,)):
            print(f"[{fmt_local(r['ts'])}] ({r['model']}{', ' + r['kind'] if r['kind'] != 'note' else ''})\n{r['text']}\n")
    elif a.cmd == "summary":
        print(json.dumps(summary(db), ensure_ascii=False, indent=1))
    elif a.cmd == "ingest":
        print(json.dumps(ingest(a.type, json.load(open(a.file, encoding="utf-8")))))
    elif a.cmd == "stats":
        for r in db.execute("SELECT type, kind, COUNT(*) n, MIN(start) first, MAX(\"end\") last FROM samples WHERE deleted_at IS NULL GROUP BY type, kind ORDER BY type, kind"):
            print(f"{r['type']:8} {r['kind']:22} {r['n']:7}  {r['first']} … {r['last']}")
        lr = last_review(db)
        print(f"reviews: {db.execute('SELECT COUNT(*) c FROM reviews').fetchone()['c']}, last at {lr['ts'] if lr else '—'}")
    elif a.cmd == "backup":
        r = backup(a.keep, db)
        print(f"{r['file']}  {r['rows']} rows, {r['bytes'] // 1024} KB, {r['kept']} kept"
              + (f", dropped {', '.join(r['dropped'])}" if r["dropped"] else ""))


if __name__ == "__main__":
    main()
