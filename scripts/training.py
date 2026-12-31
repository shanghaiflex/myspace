"""Private confirmations. Never insert into the HealthKit sample stream."""
import datetime as dt

import health as H

KINDS = ("crossCountrySkiing", "tennis", "swimming", "traditionalStrengthTraining", "running",
         "cycling", "downhillSkiing", "yoga", "soccer", "other")


def group(kind):
    if H.WORKOUT_RU.get(kind) == "силовая":
        return "traditionalStrengthTraining"
    return "crossCountrySkiing" if kind == "snowSports" else kind


def entries(db, first, last):
    return [dict(row) for row in db.execute(
        "SELECT * FROM training WHERE day BETWEEN ? AND ? ORDER BY day DESC, kind", (str(first), str(last)))]


def update(db, data, today):
    kind, day, action = data.get("kind"), data.get("day"), data.get("action")
    if kind not in KINDS or action not in ("save", "skip", "remove"):
        raise ValueError("Выберите занятие")
    date = dt.date.fromisoformat(day)
    if date > today or date.isoformat() != day:
        raise ValueError("Можно отметить только прошедшее занятие")
    minutes, tip = data.get("minutes"), data.get("tip", "")
    if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= 1440):
        raise ValueError("Укажите минуты от 1 до 1440 или оставьте поле пустым")
    if not isinstance(tip, str) or len(tip) > 400:
        raise ValueError("Подсказка до 400 символов")
    separate = data.get("separate") is True
    with db:
        if action == "remove":
            db.execute("DELETE FROM training WHERE day=? AND kind=?", (day, kind))
        else:
            if action == "skip":
                minutes, tip, separate = None, "", False
            db.execute("""INSERT INTO training(day,kind,confirmed,minutes,tip,separate)
                          VALUES (?,?,?,?,?,?) ON CONFLICT(day,kind) DO UPDATE SET
                          confirmed=excluded.confirmed, minutes=excluded.minutes,
                          tip=excluded.tip, separate=excluded.separate""",
                       (day, kind, action == "save", minutes, tip.strip(), separate))


def additional(db, first, last, measured):
    """Match one manual confirmation per sport/day, without collapsing multiple watch samples."""
    for r in entries(db, first, last):
        if r["confirmed"] and (r["separate"] or (r["day"], r["kind"]) not in measured):
            yield r


def journal(db, day=None, now=None):
    import load as LD
    import vitals
    now = now or dt.datetime.now(H.tz())
    today = now.date()
    date = dt.date.fromisoformat(day) if day else today
    if date > today:
        raise ValueError("Выберите дату не позднее сегодняшней")
    first = date - dt.timedelta(days=6)
    history = H.daily(db, 90, date, workouts_only=True)
    days = history[:7]
    sports = H.sport_counts(history)
    for kind, form in vitals.form(db, date).items():
        sports[kind]["measured"] = vitals.measured_text(form)
    recorded = {(d["date"], group(w["type"])) for d in days for w in H.real_workouts(d) if not w.get("manual")}
    rows = entries(db, first, date)
    known = {(r["day"], r["kind"]) for r in rows} | recorded
    pending = []
    for e in LD.calendar(first, 7, cached=True):
        pair = (str(e["date"]), group(e["kind"]))
        if (pair not in known and pair[1] in KINDS and not e["allday"] and e["end"] <= now):
            pending.append({"day": pair[0], "kind": pair[1]})
            known.add(pair)
    for r in rows:
        r["watch"] = (r["day"], r["kind"]) in recorded
    tips = {}
    for r in db.execute("SELECT kind, day, tip FROM training WHERE confirmed AND tip != '' ORDER BY day DESC"):
        tips.setdefault(r["kind"], {"day": r["day"], "tip": r["tip"]})
    return {"today": str(today), "day": str(date), "kinds": {k: H.WORKOUT_RU[k] for k in KINDS},
            "rows": rows, "tips": tips, "watch": [k for d, k in recorded if d == str(date)],
            "sports": sports, "pending": pending[::-1], "count": sum(len(H.real_workouts(d)) for d in days)}
