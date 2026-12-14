#!/usr/bin/env python3
"""Lecture tracker for YouTube lecture channels. Data lives in lectures.json; audio files in audio/ (gitignored).

Usage:
  lectures.py sync                       refresh the channel list (videos + streams + playlists), keep statuses
  lectures.py import-likes [--pick 1,4,<id>]   my YouTube likes → lectures marked as already listened
  lectures.py set <id|title> --status new|queued|listening|listened [--position SEC]
  lectures.py series "<name>" <id|title> ...   put lectures into a named (custom) series
  lectures.py audio <id|title> [...]     download audio-only (m4a) for offline/phone listening
  lectures.py list [--status ...]
  lectures.py preload [-n 3]             what the phone app keeps downloaded (the one being listened + one per channel)
  lectures.py reserve ["<series>"] [--off]   series that always keeps one lecture on the phone on top of preload
  lectures.py add-channel <url>          add another channel to track
"""
import argparse, datetime, glob, json, os, re, subprocess, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "lectures.json")
AUDIO = os.path.join(ROOT, "audio")
STATUSES = ("new", "queued", "listening", "listened")
DOWNLOAD_ATTEMPTS = int(os.environ.get("AUDIO_ATTEMPTS", 8))
# Два канала без канала: лекции, пришедшие не из подписки, а поштучно. `likes` — разовый импорт
# моих лайков с YouTube (их слушали давно, статус сразу `listened`: они нужны как вкус, а не как план),
# `claude` — принятые советы. У обоих type не youtube/soundcloud, поэтому sync их не трогает.
LIKES_CHANNEL = {"id": "likes", "name": "Лайки на YouTube", "type": "manual", "label": "Лайки · YouTube"}
RECS_CHANNEL = {"id": "claude", "name": "Советы Codex", "type": "manual", "label": "Совет Codex"}
MAKAROV_CHANNEL = "UCFJjfwRP5CaKWxpbxjMzjsw"
DEFAULT_CHANNELS = [
    {"id": MAKAROV_CHANNEL, "name": "Семинары по истории Александра Макарова", "type": "youtube", "label": "Макаров · Средневековье"},
    {"id": "sc:589577313", "name": "Serj Bushwacker", "type": "soundcloud", "url": "https://soundcloud.com/serj-bushwacker", "label": "Bushwacker · Древний Египет"},
]


def ytdlp():
    """Путь к yt-dlp. На mini он лежит в ~/bin, которого нет в PATH у неинтерактивного ssh
    и у launchd, поэтому ищем сами; переопределяется переменной YTDLP."""
    import shutil
    return (os.environ.get("YTDLP") or shutil.which("yt-dlp")
            or os.path.expanduser("~/bin/yt-dlp"))

def load():
    if not os.path.exists(DATA):
        return {"channels": DEFAULT_CHANNELS, "series": {}, "lectures": []}
    with open(DATA, encoding="utf-8") as f:
        db = json.load(f)
    # Keep the historical channel ID so saved queues and playback still match.
    for channel in db.get("channels", []):
        if channel["id"] == RECS_CHANNEL["id"]:
            channel.update(RECS_CHANNEL)
    return db


def save(db):
    db["lectures"].sort(key=lambda l: (l.get("channel", ""), l.get("order", 0)))
    with open(DATA, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)
        f.write("\n")


def ytdlp_json(url, extra=()):
    r = subprocess.run([ytdlp(), "--flat-playlist", "-J", *extra, url], capture_output=True, text=True)
    if not r.stdout.strip():
        raise SystemExit(f"yt-dlp failed for {url}: {r.stderr.strip()[-300:]}")
    return json.loads(r.stdout)


def safe_id(vid):
    return vid.replace(":", "_")


def audio_path(vid):
    for ext in ("m4a", "webm", "opus", "mp3"):
        p = os.path.join(AUDIO, f"{safe_id(vid)}.{ext}")
        if os.path.exists(p):
            return p
    return None


def sync_soundcloud(db, ch, known, today):
    """Tracks of a SoundCloud user become lectures with ids sc:<trackid>."""
    import mixes as X
    import urllib.parse
    uid = ch["id"].split(":", 1)[1]
    href = f"https://api-v2.soundcloud.com/users/{uid}/tracks"
    params = {"limit": 200, "client_id": X.sc_client_id()}
    tracks = []
    while href:
        d = X.get_json(href + ("&" if "?" in href else "?") + urllib.parse.urlencode(params))
        tracks += d.get("collection", [])
        href = d.get("next_href")
    print(f"{ch['name']}: {len(tracks)} tracks")
    added = 0
    for i, t in enumerate(tracks):
        vid = f"sc:{t['id']}"
        l = known.get(vid)
        if not l:
            l = {"id": vid, "status": "new", "position": 0, "listenedAt": None, "addedAt": today, "note": None, "series": []}
            db["lectures"].append(l); known[vid] = l; added += 1
        art = (t.get("artwork_url") or t["user"].get("avatar_url") or "")
        l.update({"title": (t.get("title") or "").strip(), "duration": round((t.get("full_duration") or t.get("duration") or 0) / 1000),
                  "channel": ch["id"], "order": i, "source": "soundcloud", "url": t["permalink_url"],
                  "artwork": art.replace("-large.", "-t500x500.") if art else None,
                  "published": (t.get("created_at") or "")[:10] or None})
    print(f"  new: {added}")


def has_audio(vid):
    return audio_path(vid) is not None


PRELOAD_COUNT = 3
# Слова, которые стоят в половине названий канала и потому о сходстве ничего не говорят (из rec.js).
STOP_STEMS = {"средн", "веках", "истор", "часть", "европ", "жизнь", "повсе"}


def stems(title):
    return {w[:5] for w in re.sub(r"[^0-9a-zа-яё ]+", " ", (title or "").lower()).split() if len(w) >= 5}


def recommend(db, channel=None, limit=12):
    """Что слушать дальше — порт rec.js, которым страница считает «рекомендую»: лекция тем выше,
    чем ближе она по серии и по словам названия к тому, что уже слушалось."""
    ls = [l for l in db["lectures"] if not l.get("live") and (channel is None or l.get("channel") == channel)]
    done = [l for l in ls if l["status"] in ("listening", "listened")]
    done_series = {}
    for l in done:
        for s in l.get("series") or []:
            done_series[s] = done_series.get(s, 0) + 1
    done_stems = set()
    for l in done:
        done_stems |= stems(l["title"]) - STOP_STEMS
    scored = []
    for l in ls:
        if l["status"] not in ("new", "queued"):
            continue
        score = 100 if l["status"] == "queued" else 0
        score += 3 * sum(done_series.get(s, 0) for s in l.get("series") or [])
        score += min(len(stems(l["title"]) & done_stems), 3)
        if re.search(r"средн|medieval|middle ages|dark ages", l.get("title") or "", re.I):
            score += 2
        score += 2 if re.search(r"[а-яё]", l.get("title") or "", re.I) else -3
        scored.append(((-score, l.get("queuedAt") or 0, l.get("order", 0)), l))
    scored.sort(key=lambda x: x[0])
    return [l for _, l in scored[:limit]]


def channel_next(db, ls, channel, taken):
    """Следующая лекция канала: начатая, иначе первая из планов, иначе — совет rec. Канал, который
    ещё ни разу не слушали, не предлагает ничего: качать наугад из трёхсот новых нечего."""
    pool = [l for l in ls if l.get("channel") == channel and l["id"] not in taken]
    started = sorted((l for l in pool if l["status"] == "listening"), key=lambda l: -(l.get("touchedAt") or 0))
    if started:
        return started[0]
    queued = sorted((l for l in pool if l["status"] == "queued"), key=lambda l: (l.get("queuedAt") or 0, l.get("order", 0)))
    if queued:
        return queued[0]
    if not any(l["status"] in ("listening", "listened") for l in ls if l.get("channel") == channel):
        return None
    return next((l for l in recommend(db, channel=channel, limit=len(taken) + 1)
                 if l["id"] not in taken), None)


def reserve_next(ls, sid, taken):
    """Следующая лекция серии «про запас»: начатая, иначе первая непрослушанная в порядке очереди."""
    pool = [l for l in ls if sid in (l.get("series") or []) and l["status"] != "listened" and l["id"] not in taken]
    started = sorted((l for l in pool if l["status"] == "listening"), key=lambda l: -(l.get("touchedAt") or 0))
    rest = sorted(pool, key=lambda l: (l.get("queuedAt") or float("inf"), l.get("order", 0)))
    return (started or rest or [None])[0]


def preload(db, n=PRELOAD_COUNT):
    """Какие лекции телефон держит скачанными: сначала та, что слушается (последняя тронутая), потом
    по одной следующей из каждого канала — чтобы в дороге был и Макаров, и Bushwacker, а не две серии
    подряд из одного канала (просьба пользователя 18.09.2026). Каналы идут в порядке планов: где
    очередь поставлена раньше, тот и первый, каналы без планов — следом.

    Сверх этих `n` — по одной лекции из каждой серии в `db["reserve"]` (23.09.2026).
    Если вместе с сериями выбрано меньше двух лекций Макарова, дополняем запас из его канала."""
    ls = [l for l in db["lectures"] if not l.get("live")]
    listening = sorted((l for l in ls if l["status"] == "listening"),
                       key=lambda l: (-(l.get("touchedAt") or 0), -(l.get("position") or 0)))
    out = listening[:1]
    taken = {l["id"] for l in out}
    reserve = []
    for sid in db.get("reserve") or []:
        l = reserve_next(ls, sid, taken)
        if l:
            reserve.append(l)
            taken.add(l["id"])
    rank = {}
    for i, c in enumerate(db["channels"]):
        q = [l.get("queuedAt") or 0 for l in ls if l.get("channel") == c["id"] and l["status"] == "queued"]
        rank[c["id"]] = (0, min(q), i) if q else (1, 0, i)
    for cid in sorted(rank, key=lambda c: rank[c]):
        if len(out) >= n:
            break
        l = channel_next(db, ls, cid, taken)
        if l:
            out.append(l)
            taken.add(l["id"])
    # Каналов может не хватить (один канал, всё остальное прослушано) — добираем очередью.
    for l in sorted((l for l in ls if l["status"] == "queued" and l["id"] not in taken),
                    key=lambda l: (l.get("queuedAt") or 0, l.get("order", 0))):
        if len(out) >= n:
            break
        out.append(l)
        taken.add(l["id"])
    items = out[:n] + reserve
    makarov_count = sum(l.get("channel") == MAKAROV_CHANNEL for l in items)
    if n > 0 and MAKAROV_CHANNEL in rank:
        for _ in range(2 - makarov_count):
            l = channel_next(db, ls, MAKAROV_CHANNEL, taken)
            if l is None:
                break
            items.append(l)
            taken.add(l["id"])
    return items


def preload_item(db, l):
    """Плоская запись для приложения: всё, что нужно, чтобы показать карточку и скачать звук."""
    ch = next((c for c in db["channels"] if c["id"] == l.get("channel")), {})
    series = next((db["series"].get(s) for s in (l.get("series") or []) if db["series"].get(s)), None)
    p = audio_path(l["id"])
    art = l.get("artwork") or (None if l.get("source") == "soundcloud" else f"https://i.ytimg.com/vi/{l['id']}/hqdefault.jpg")
    return {"id": l["id"], "title": l["title"], "status": l["status"], "position": l.get("position") or 0,
            "duration": l.get("duration") or 0, "channel": l.get("channel"), "channelLabel": ch.get("label") or ch.get("name"),
            "series": (series or "").rstrip("."), "source": l.get("source"), "url": l.get("url"), "artwork": art,
            "touchedAt": l.get("touchedAt"), "queuedAt": l.get("queuedAt"),
            "audio": ("/audio/" + os.path.basename(p)) if p else None, "size": os.path.getsize(p) if p else None}


def ensure_channel(db, ch):
    if not any(c["id"] == ch["id"] for c in db["channels"]):
        db["channels"].append(dict(ch))


def add_external(db, ch, l):
    """Лекция не из подписки: лайк с YouTube или принятый совет. Канал заводится по требованию,
    `order` — следующий свободный внутри него (save сортирует по каналу и order)."""
    ensure_channel(db, ch)
    known = next((x for x in db["lectures"] if x["id"] == l["id"]), None)
    if known:
        return known, False
    order = max((x.get("order", 0) for x in db["lectures"] if x.get("channel") == ch["id"]), default=-1) + 1
    rec = {"id": l["id"], "status": l.get("status") or "new", "position": 0, "listenedAt": None,
           "addedAt": datetime.date.today().isoformat(), "note": l.get("note"), "series": [],
           "title": l["title"], "duration": round(l.get("duration") or 0), "channel": ch["id"],
           "author": l.get("author"), "order": order, "live": False,
           "source": "youtube", "url": l.get("url") or f"https://www.youtube.com/watch?v={l['id']}",
           "artwork": l.get("artwork")}
    if rec["status"] == "queued":
        rec["queuedAt"] = int(datetime.datetime.now().timestamp())
    db["lectures"].append(rec)
    return rec, True


# ---------------------------------------------------------------- commands
def cmd_import_likes(args):
    """Лайки на YouTube — не каталог лекций: там же музыка, лет'с плеи и Мэддисон. Поэтому команда
    никогда не добавляет пачкой: печатает длинные незнакомые видео с номерами, а кладёт только то,
    что названо в --pick. Всё добавленное сразу `listened` — это прошлое, а не планы, и нужно оно
    затем, чтобы советам было на чём стоять."""
    db = load()
    known = {l["id"]: l for l in db["lectures"]}
    url = args.playlist if "://" in args.playlist else f"https://www.youtube.com/playlist?list={args.playlist}"
    cmd = [ytdlp(), "--flat-playlist", "-J"]
    if args.browser:
        cmd += ["--cookies-from-browser", args.browser]
    r = subprocess.run(cmd + [url], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        raise SystemExit(f"yt-dlp failed for {url}:\n{r.stderr.strip()[-400:]}")
    entries = json.loads(r.stdout).get("entries") or []
    cands = [e for e in entries if e.get("id") and (e.get("duration") or 0) >= args.min_minutes * 60]
    want = {w.strip() for w in (args.pick or "").split(",") if w.strip()}
    picked, added, marked = [], 0, 0
    for i, e in enumerate(cands, 1):
        take = str(i) in want or e["id"] in want
        d = round(e.get("duration") or 0)
        flag = "=" if e["id"] in known else " "
        print(f"{'+' if take else ' '}{flag}{i:3} {d // 3600}:{d % 3600 // 60:02d}  {e['id']}  "
              f"{(e.get('channel') or '?')[:30]:<30} {(e.get('title') or '')[:70]}")
        if take:
            picked.append(e)
    unknown = want - {str(i) for i in range(1, len(cands) + 1)} - {e["id"] for e in cands}
    if unknown:
        raise SystemExit("нет среди кандидатов: " + ", ".join(sorted(unknown)))
    if not picked:
        print(f"\n{len(cands)} кандидатов (= уже в каталоге). Добавить: --pick 1,4,7 (номера или id).")
        return
    tracked = {c["id"] for c in db["channels"]}
    for e in picked:
        # Лайк на ролике канала, за которым я и так слежу, принадлежит этому каналу, а не «лайкам»:
        # иначе он выпал бы из серий и из фильтра по каналу.
        ch = next((c for c in db["channels"] if c["id"] == e.get("channel_id")), LIKES_CHANNEL) \
            if e.get("channel_id") in tracked else LIKES_CHANNEL
        l, is_new = add_external(db, ch, {
            "id": e["id"], "title": (e.get("title") or "").strip(), "duration": e.get("duration"),
            "author": e.get("channel") or e.get("uploader"), "url": e.get("url"), "status": "listened"})
        if is_new:
            added += 1
        elif l["status"] != "listened":
            marked += 1
        l["status"] = "listened"
    save(db)
    print(f"\nдобавлено {added}, отмечено прослушанными из каталога {marked}")


def cmd_sync(args):
    db = load()
    known = {l["id"]: l for l in db["lectures"]}
    today = datetime.date.today().isoformat()
    for ch in db["channels"]:
        if ch.get("type") == "manual":
            continue
        if ch.get("type") == "soundcloud":
            sync_soundcloud(db, ch, known, today)
            continue
        base = f"https://www.youtube.com/channel/{ch['id']}"
        entries = []
        for tab in ("videos", "streams"):
            try:
                entries += ytdlp_json(f"{base}/{tab}").get("entries") or []
            except SystemExit as e:
                print(f"  {tab}: {e}", file=sys.stderr)
        print(f"{ch['name']}: {len(entries)} videos")
        series_of = {}
        if not args.no_playlists:
            pls = ytdlp_json(f"{base}/playlists").get("entries") or []
            for pl in pls:
                pid, title = pl.get("id"), (pl.get("title") or "").strip()
                if not pid:
                    continue
                db["series"][pid] = title
                try:
                    items = ytdlp_json(f"https://www.youtube.com/playlist?list={pid}").get("entries") or []
                except SystemExit:
                    continue
                for it in items:
                    series_of.setdefault(it.get("id"), []).append(pid)
            print(f"  playlists: {len(pls)}")
        added = 0
        for i, e in enumerate(entries):
            vid = e.get("id")
            if not vid:
                continue
            l = known.get(vid)
            if not l:
                l = {"id": vid, "status": "new", "position": 0, "listenedAt": None, "addedAt": today, "note": None}
                db["lectures"].append(l); known[vid] = l; added += 1
            l.update({"title": (e.get("title") or "").strip(), "duration": round(e.get("duration") or 0),
                      "channel": ch["id"], "order": i, "live": (e.get("live_status") == "is_live"), "source": "youtube",
                      "url": f"https://www.youtube.com/watch?v={vid}"})
            if series_of:
                l["series"] = series_of.get(vid, [])
        print(f"  new: {added}")
    save(db)


def find(db, q):
    q = q.strip()
    m = re.search(r"(?:v=|youtu\.be/|/live/)([\w-]{11})", q)
    if m:
        q = m.group(1)
    if "soundcloud.com/" in q:
        hit = next((l for l in db["lectures"] if l.get("url", "").rstrip("/") == q.split("?")[0].rstrip("/")), None)
        if hit:
            return hit
    for l in db["lectures"]:
        if l["id"] == q or l["title"].lower() == q.lower():
            return l
    hits = [l for l in db["lectures"] if q.lower() in l["title"].lower()]
    if len(hits) == 1:
        return hits[0]
    if hits:
        raise SystemExit("Ambiguous: " + "; ".join(f"{l['title']} ({l['id']})" for l in hits[:8]))
    raise SystemExit(f"Not found: {q}")


def cmd_set(args):
    db = load()
    l = find(db, args.query)
    if args.status:
        l["status"] = args.status
        if args.status == "listened":
            l["listenedAt"] = l.get("listenedAt") or datetime.date.today().isoformat()
        if args.status == "queued":
            l["queuedAt"] = l.get("queuedAt") or int(datetime.datetime.now().timestamp())
        if args.status == "new":
            l["position"] = 0
    if args.position is not None:
        l["position"] = max(0, int(args.position))
        l["touchedAt"] = int(datetime.datetime.now().timestamp())
    if args.note is not None:
        l["note"] = args.note or None
    save(db)
    print(f"{l['status']:9} {l['title']}")


def download_audio(vid):
    os.makedirs(AUDIO, exist_ok=True)
    if has_audio(vid):
        return audio_path(vid)
    if vid.startswith("sc:"):
        url, fmt = f"https://api.soundcloud.com/tracks/{vid[3:]}", "bestaudio"
    else:
        url, fmt = f"https://www.youtube.com/watch?v={vid}", "140/bestaudio[ext=m4a]/bestaudio"
    cmd = [ytdlp(), "-f", fmt, "--no-playlist", "--no-progress", "--continue",
           "--socket-timeout", "20", "--retries", "10", "--fragment-retries", "10",
           "-o", os.path.join(AUDIO, f"{safe_id(vid)}.%(ext)s"), url]
    # YouTube рвёт длинные загрузки (часовые лекции — сотни мегабайт), десяти внутренних
    # ретраев yt-dlp не хватает. Каждый новый заход продолжает .part с места обрыва,
    # поэтому просто пробуем ещё несколько раз.
    err = ""
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0:
            return audio_path(vid)
        err = r.stderr.strip()[-400:]
        if attempt < DOWNLOAD_ATTEMPTS:
            print(f"  обрыв ({attempt}/{DOWNLOAD_ATTEMPTS}), докачиваю …", flush=True)
            time.sleep(5)
    raise RuntimeError(err)


def cmd_audio(args):
    db = load()
    for q in args.query:
        l = find(db, q)
        print(f"downloading {l['title']} …", flush=True)
        try:
            p = download_audio(l["id"])
            print(f"  → {os.path.relpath(p, ROOT)} ({os.path.getsize(p) // 1_000_000} MB)")
        except RuntimeError as e:
            print(f"  failed: {e}", file=sys.stderr)


def cmd_series(args):
    db = load()
    sid = "custom:" + re.sub(r"[^a-z0-9а-яё]+", "-", args.name.lower()).strip("-")
    db["series"][sid] = args.name
    for q in args.query:
        l = find(db, q)
        l.setdefault("series", [])
        if sid not in l["series"]:
            l["series"].append(sid)
        print(f"  {l['title']}")
    save(db)
    print(f"series '{args.name}' ({sid})")


def cmd_reserve(args):
    db = load()
    res = db.setdefault("reserve", [])
    if args.name:
        sid = args.name if args.name in db["series"] else next(
            (k for k, v in db["series"].items() if v.lower().rstrip(".") == args.name.lower().rstrip(".")), None)
        if not sid:
            sys.exit(f"нет такой серии: {args.name}")
        if args.off:
            res[:] = [s for s in res if s != sid]
        elif sid not in res:
            res.append(sid)
        save(db)
    ls = [l for l in db["lectures"] if not l.get("live")]
    for sid in res:
        l = reserve_next(ls, sid, set())
        print(f"{db['series'].get(sid)}: {l['title'] if l else '— серия дослушана'}")


def cmd_list(args):
    db = load()
    for l in db["lectures"]:
        if args.status and l["status"] != args.status:
            continue
        d = l.get("duration") or 0
        a = "♪" if has_audio(l["id"]) else " "
        print(f"{l['status']:9} {a} {d // 3600}:{d % 3600 // 60:02d}  {l['id']:<14} {l['title']}")


def cmd_preload(args):
    db = load()
    for l in preload(db, args.n):
        it = preload_item(db, l)
        d = it["duration"]
        print(f"{it['status']:9} {'♪' if it['audio'] else ' '} {d // 3600}:{d % 3600 // 60:02d}  {it['id']:<14} {it['title']}  [{it['channelLabel']}]")


def cmd_add_channel(args):
    db = load()
    info = ytdlp_json(args.url, ("--playlist-items", "0"))
    cid, name = info.get("channel_id") or info.get("id"), info.get("channel") or info.get("title")
    if any(c["id"] == cid for c in db["channels"]):
        raise SystemExit("already tracked")
    db["channels"].append({"id": cid, "name": name})
    save(db)
    print(f"added {name} ({cid}); run sync")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync"); s.add_argument("--no-playlists", action="store_true"); s.set_defaults(fn=cmd_sync)
    il = sub.add_parser("import-likes", help="мои лайки на YouTube → лекции со статусом «прослушано»")
    il.add_argument("playlist", nargs="?", default="LL", help="плейлист или URL; LL — мои лайки")
    il.add_argument("--browser", default="firefox", help="откуда взять куки, '' — без них")
    il.add_argument("--min-minutes", type=int, default=20)
    il.add_argument("--pick", help="номера или id видео через запятую")
    il.set_defaults(fn=cmd_import_likes)
    st = sub.add_parser("set"); st.add_argument("query"); st.add_argument("--status", choices=STATUSES)
    st.add_argument("--position", type=int); st.add_argument("--note"); st.set_defaults(fn=cmd_set)
    a = sub.add_parser("audio"); a.add_argument("query", nargs="+"); a.set_defaults(fn=cmd_audio)
    se = sub.add_parser("series"); se.add_argument("name"); se.add_argument("query", nargs="+"); se.set_defaults(fn=cmd_series)
    l = sub.add_parser("list"); l.add_argument("--status", choices=STATUSES); l.set_defaults(fn=cmd_list)
    rs = sub.add_parser("reserve"); rs.add_argument("name", nargs="?"); rs.add_argument("--off", action="store_true"); rs.set_defaults(fn=cmd_reserve)
    pr = sub.add_parser("preload"); pr.add_argument("-n", type=int, default=PRELOAD_COUNT); pr.set_defaults(fn=cmd_preload)
    c = sub.add_parser("add-channel"); c.add_argument("url"); c.set_defaults(fn=cmd_add_channel)
    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
