"""Weekly texts and independent book guides. Content and bookmarks stay private."""
from contextlib import closing
import datetime as dt
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import urlsplit

import health as H
import reads as RD

PATH = Path(os.environ.get("BOW_READING_DB", "~/.bow/reading.db")).expanduser()
ACTIONS = ("view", "start", "fragment", "original", "finished", "later", "hard", "dismiss", "restore",
           "phrase", "used", "position", "translation", "audio")
LABELS = {"view": "увидел", "start": "начал", "return": "вернулся в другой день", "fragment": "прочитал отрывки",
          "original": "открыл оригинал", "finished": "подтвердил статью целиком", "later": "отложил",
          "hard": "тяжело", "dismiss": "неинтересно", "phrase": "взял фраз к уроку", "used": "пригодилось фраз"}


def connect():
    PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(PATH, timeout=8)
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS lessons (
      id TEXT PRIMARY KEY, created TEXT UNIQUE, content TEXT NOT NULL, pos INTEGER DEFAULT 0,
      status TEXT DEFAULT '', changed TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS events (
      id TEXT, day TEXT, action TEXT, part TEXT, n INTEGER, PRIMARY KEY(id,day,action,part,n));
    CREATE TABLE IF NOT EXISTS book_guides (
      id TEXT PRIMARY KEY, content TEXT NOT NULL, pos INTEGER DEFAULT 0, paused INTEGER DEFAULT 0);
    """)
    return db


def today():
    return dt.datetime.now(H.tz()).date()


def install_guide(db, data):
    """Local CLI only. Keep the bookmark when correcting a guide in place."""
    def require_strings(obj, fields):
        if not isinstance(obj, dict) or any(not isinstance(obj.get(k), str) or not obj[k].strip() for k in fields):
            raise ValueError("Недостаточно данных для разбора")

    require_strings(data, ("id", "title", "focus"))
    steps = data.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("Нужен хотя бы один фрагмент")
    for step in steps:
        require_strings(step, ("label", "time", "title", "where", "body", "ask", "hint"))
        if "url" in step:
            require_strings(step, ("url", "link"))
            url = urlsplit(step["url"])
            if url.scheme != "https" or not url.hostname:
                raise ValueError("Нужна ссылка HTTPS")
        if "fr" in step:
            require_strings(step, ("fr", "ru"))
        if "frAudio" in step:
            require_strings(step, ("fr", "frAudio"))
    with db:
        db.execute("""INSERT INTO book_guides(id, content) VALUES (?, ?)
            ON CONFLICT(id) DO UPDATE SET content=excluded.content, pos=min(pos, ?)""",
                   (data["id"], json.dumps(data, ensure_ascii=False), len(steps) - 1))


def guide(db):
    row = db.execute("SELECT * FROM book_guides ORDER BY rowid DESC LIMIT 1").fetchone()
    return dict(json.loads(row["content"]), pos=row["pos"], paused=bool(row["paused"])) if row else {}


def update_guide(db, data):
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = guide(db)
        if not current or data.get("id") != current["id"]:
            raise ValueError("Разбор изменился")
        if data.get("action") == "position":
            n = data.get("n")
            if type(n) is not int or not 0 <= n < len(current["steps"]):
                raise ValueError("Нет такого фрагмента")
            db.execute("UPDATE book_guides SET pos=? WHERE id=?", (n, current["id"]))
        elif data.get("action") in ("pause", "resume"):
            db.execute("UPDATE book_guides SET paused=? WHERE id=?", (data["action"] == "pause", current["id"]))
        else:
            raise ValueError("Неизвестное действие")
        return guide(db)


def guide_focus():
    if not PATH.exists():
        return []
    try:
        with closing(connect()) as db:
            current = guide(db)
    except (sqlite3.Error, OSError, ValueError):
        return []
    if not current or current["paused"]:
        return []
    question = current["steps"][current["pos"]]["ask"]
    return [f"Предложен разбор (прочтение не подтверждено). {current['focus']} Вопрос у закладки — {question}"]


def report(start, end):
    if not PATH.exists():
        return []
    with closing(connect()) as db:
        records = db.execute("""SELECT action, count(*) AS n FROM (
            SELECT DISTINCT id,action,part,n FROM events WHERE day BETWEEN ? AND ?) GROUP BY action""",
                             (str(start), str(end)))
        counts = {r["action"]: r["n"] for r in records}
    items = [f"{label} ×{counts[k]}" for k, label in LABELS.items() if k in counts]
    return ["Чтение по отрывкам (за неделю): " + ", ".join(items)] if items else []


def catalog():
    """Present completed lessons in the existing shelf without exporting the private journal."""
    catalog = RD.load()
    if not PATH.exists():
        return catalog
    with closing(connect()) as db:
        completed = db.execute("""SELECT content, min(day) AS day FROM lessons JOIN events USING(id)
            WHERE action='finished' GROUP BY id ORDER BY day DESC""").fetchall()
        hidden = {r[0] for r in db.execute("SELECT id FROM lessons WHERE status='dismiss' OR (status='later' AND changed=?)", (str(today()),))}
    done = []
    for row in completed:
        article = json.loads(row["content"])
        hidden.add(article["id"])
        done.append(RD.history_entry(dict(article, verdict="read", decidedAt=row["day"])))
    ids = {x["id"] for x in done}
    catalog["items"] = [a for a in catalog["items"] if a.get("id") not in hidden]
    catalog["saved"] = [a for a in catalog["saved"] if a.get("id") not in ids]
    catalog["history"] = sorted(done + [a for a in catalog["history"] if a.get("id") not in ids],
                                key=lambda a: a.get("at") or "", reverse=True)
    return catalog


def feedback():
    if not PATH.exists():
        return []
    with closing(connect()) as db:
        rows = db.execute("""SELECT content, action FROM events JOIN lessons USING(id)
            WHERE action IN ('hard','dismiss','fragment','finished','used') GROUP BY id,action
            ORDER BY max(day) DESC LIMIT 8""")
        return [f"{LABELS[r['action']]} — {json.loads(r['content'])['title']}" for r in rows]


def summary(db, rid=None):
    rows = db.execute("SELECT id, created, content FROM lessons ORDER BY created DESC").fetchall()
    if not rows:
        return {}
    row = db.execute("SELECT * FROM lessons WHERE id=?", (rid or rows[0]["id"],)).fetchone()
    if not row:
        raise ValueError("Материал не найден")
    data = json.loads(row["content"])
    events = db.execute("SELECT DISTINCT action,part,n FROM events WHERE id=?", (row["id"],))
    marks = [f"{e['action']}-{e['part']}-{e['n']}" for e in events]
    if any(h.get("id") == row["id"] and h.get("verdict") == "read" for h in RD.load()["history"]):
        marks.append("finished-text-0")
    status = row["status"]
    if status == "later" and row["changed"] != str(today()):
        status = ""
    return dict(data, pos=row["pos"], status=status, marks=marks, teacher=today().weekday() in (1, 3),
                archive=[{"id": r["id"], "title": json.loads(r["content"])["title"]} for r in rows])


def update(db, payload):
    rid, action = payload.get("id"), payload.get("action")
    part, n = payload.get("part"), payload.get("n")
    if not rid or action not in ACTIONS or part not in ("text", "fr") or type(n) is not int:
        raise ValueError("Некорректная отметка")
    day = str(today())
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT content FROM lessons WHERE id=?", (rid,)).fetchone()
        if not row or not 0 <= n < len(json.loads(row["content"])[part]):
            raise ValueError("Нет такого фрагмента")
        if (action in ("phrase", "used") and part != "fr") or (action in ("position", "finished", "fragment") and part != "text"):
            raise ValueError("Выберите нужную часть")
        def mark(name, idx=n):
            db.execute("INSERT OR IGNORE INTO events VALUES(?,?,?,?,?)", (rid, day, name, part, idx))
        if action in ("start", "translation", "audio", "fragment", "position", "phrase", "used"):
            if db.execute("SELECT 1 FROM events WHERE id=? AND action='start' AND part=? AND day<?",
                          (rid, part, day)).fetchone():
                mark("return", 0)
            mark("start", 0)
        if action == "position":
            db.execute("UPDATE lessons SET pos=? WHERE id=?", (n, rid))
        elif action in ("later", "dismiss", "restore"):
            db.execute("UPDATE lessons SET status=?, changed=? WHERE id=?",
                       ("" if action == "restore" else action, day, rid))
        if action != "position":
            mark(action, n if action in ("translation", "audio", "fragment", "phrase", "used", "hard") else 0)
    return summary(db, rid)


def candidates(articles):
    # Only feed hosts, never an address submitted by the browser.
    import french as FR
    hosts = {urlsplit(s["url"]).hostname.removeprefix("www.") for s in RD.SOURCES}
    choices = []
    for article in articles:
        link = urlsplit(article["url"])
        if link.scheme != "https" or (link.hostname or "").removeprefix("www.") not in hosts:
            continue
        text = FR.article_text(article["url"], verbose=False)
        if not text:
            continue
        sentences = [s for s in re.split(r"(?<=[.!?])\s+", text) if 5 <= len(s.split()) <= 43 and len(s) <= 320]
        if len(sentences) >= 4:
            choices.append((article, sentences[:65]))
        if len(choices) == 3:
            break
    return choices


def validate(answer, choices):
    def line(obj, key, limit=500):
        val = obj[key]
        if not isinstance(val, str) or not val.strip() or len(val) > limit:
            raise ValueError("Invalid field: " + key)
        return val.strip()

    index = answer["article"]
    if type(index) is not int or not 0 <= index < len(choices):
        raise ValueError("Unknown article")
    a, sentences = choices[index]
    result = {k: a.get(k) for k in ("id", "url", "source", "title", "author")}
    result.update(hook=line(answer, "hook", 180), bridge=line(answer, "bridge", 300), text=[], fr=[])
    prev = -1
    for bit in answer["text"]:
        n = bit["n"]
        if type(n) is not int or not prev < n < len(sentences):
            raise ValueError("Unknown sentence")
        prev = n
        result["text"].append(dict(original=sentences[n], ru=line(bit, "ru"), ask=line(bit, "ask", 180)))
    for bit in answer["fr"]:
        result["fr"].append({k: line(bit, k, 220) for k in ("original", "ru", "ask")})
    if not 3 <= len(result["text"]) <= 5 or len(result["fr"]) != 2:
        raise ValueError("Unexpected lesson length")
    return result


def prepare():
    import codex_ask as AI
    import context as C
    import french as FR
    with closing(connect()) as db:
        seen = db.execute("SELECT id,created FROM lessons ORDER BY created DESC").fetchall()
    if seen and (today() - dt.date.fromisoformat(seen[0]["created"])).days < 7:
        return
    used = {r["id"] for r in seen}
    catalog = RD.load()
    articles = [a for a in catalog["items"] + catalog["saved"] if a["id"] not in used]
    choices = candidates(articles)
    if not choices:
        print("Нет нового доступного текста, оставляю предыдущий")
        return
    material = [{"article": i, "title": a["title"], "sentences": dict(enumerate(sentences))}
                for i, (a, sentences) in enumerate(choices)]
    focus = "рядом с текущей книгой или начатой лекцией" if len(seen) % 2 else "новый взгляд на знакомое увлечение"
    prompt = (Path(__file__).resolve().parents[1] / "reads" / "WEEK.md").read_text()
    prompt += "\n" + json.dumps(dict(focus=focus, level=FR.load().get("level"), feedback=feedback(),
                                   interests=C.me("Учёба и интересы"), now=C.now(), choices=material), ensure_ascii=False)
    model = AI.resolve_model(os.environ.get("READS_MODEL", ""))
    answer = AI.ask(prompt, model, json_output=True, timeout=int(os.environ.get("BOW_CODEX_TIMEOUT", "600")))
    lesson = validate(json.loads(answer), choices)
    with closing(connect()) as db, db:
        db.execute("INSERT OR IGNORE INTO lessons(id,created,content) VALUES (?,?,?)",
                   (lesson["id"], str(today()), json.dumps(lesson, ensure_ascii=False)))
    print("Тема недели готова", lesson["source"])


if __name__ == "__main__":
    if sys.argv[1:] == ["prepare"]:
        prepare()
    elif sys.argv[1:] == ["guide"]:
        with closing(connect()) as db:
            install_guide(db, json.load(sys.stdin))
            print("Текущий разбор —", guide(db)["title"])
    else:
        sys.exit("reading.py prepare | guide < file.json")
