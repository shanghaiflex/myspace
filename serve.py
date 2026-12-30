#!/usr/bin/env python3
"""Local server for the catalog: static files + a tiny JSON API used by index.html.

  GET    /api/ping                → {"ok": true}
  PATCH  /api/movie/<imdbId>      body: {rating?, status?, note?, watchedAt?}
  DELETE /api/movie/<imdbId>
  POST   /api/mix                 body: {url}   → resolves metadata and adds the mix
  PATCH  /api/mix/<id>            body: {position}  → remembers where the mix was left off
  DELETE /api/mix/<id>
  PATCH  /api/lecture/<id>        body: {status?, position?, note?}
  POST   /v1/app/log              {entries:[{at,event,detail}]} — the app's journal, appended to logs/bow.log
  GET    /app/login?t=<bearer>&next=/   the BoW app trades its bearer token for the session cookie (WebView)
  GET    /api/lectures/preload    the lectures the phone keeps offline (the one in progress + one per channel); kicks off audio downloads
  PATCH  /api/book/<id>           body: {status?, rating?, comment?}
  DELETE /api/book/<id>
  GET    /api/weather             today's weather (Open-Meteo, or Yandex when YANDEX_WEATHER_KEY is set), cached 20 min
  GET    /api/schedule            дела на сегодня из Яндекс.Календаря (scripts/schedule.py day_plan), cached 10 min
  GET    /api/fit                 чем занять ближайшее свободное окно (scripts/fit.py), cached 5 min
  GET    /api/spend               траты по чекам ФНС (scripts/spend.py), cached 15 min
  GET    /api/invest              стратегия из ~/invest: счета, позиции, план, заявки (scripts/invest.py), cached 1 min
  POST   /api/lecture/<id>/audio  start audio download in the background; GET the same URL for status
  GET    /audio/<file>            audio files with HTTP Range support (needed by iOS)
  GET    /healthz                 200 "ok" (no auth; the Health Bridge iOS app pings it)
  POST   /v1/ingest/health/<workouts|sleep|metrics>   Apple Health batches from the iOS app, Authorization: Bearer <HEALTH_TOKENS>
  GET    /api/mix-recs            Claude's daily mix advice (mix_recs.json) + job status
  PATCH  /api/mix-rec/<id>        body: {verdict: liked|dismissed|played}  liked also adds the mix
  POST   /api/mix-recs/refresh    ask for a fresh batch now (scripts/mix_recs.sh --force) in the background
  GET    /api/recs/<film|book|lecture>   Claude's film / book / lecture advice (taste_recs.json) + job status
  PATCH  /api/rec/<kind>/<id>     body: {verdict: liked|dismissed}  liked also adds it to the catalog
  POST   /api/recs/<kind>/refresh ask for a fresh batch now (scripts/taste_recs.sh) in the background
  GET    /api/reads               Claude's article picks from real RSS feeds (reads.json) + job status
  GET, POST /api/reading/guide    private book guide, bookmark and pause state
  PATCH  /api/read/<id>           body: {verdict: saved|dismissed|read}  saved goes to the reading list
  POST   /api/reads/refresh       fetch the feeds and ask for fresh picks (scripts/reads.sh)
  GET    /api/french              французский: материалы с разборами, колода слов, ошибки (scripts/french.py)
  GET    /api/french/one          один вопрос на полку главной; POST /api/french/answer {id,i,given} — ответ
  GET    /api/recs/race           советы по стартам (races.json) + планы; PATCH /api/rec/race/<id> {verdict: liked|dismissed}
                           (liked заводит старт в Яндекс.Календарь), POST /api/recs/race/refresh — scripts/races.sh
  GET    /api/inbox               самый старый неотвеченный совет (фильм/книга/лекция) для полки главной
  PATCH  /api/french/<id>         body: {verdict: done|dismissed, answers:[{i,given}]}  закрыть материал
  POST   /api/french/cards        body: {results:[{id,correct}]}  итог сессии карточек
  POST   /api/french/level        body: {level: A1..C1}
  POST   /api/french/refresh      найти новые материалы и собрать разборы (scripts/french.sh)
  GET    /api/health              latest Claude note + daily table (scripts/health.py summary)
  GET    /api/year/2026           private year-in-review snapshot, outside the document root
  GET    /api/updates             что показать уведомлением на телефоне и часах (scripts/notify.py)
  GET    /api/selfcheck           что сломалось по самопроверке (scripts/selfcheck.py); пусто, когда всё хорошо
  PATCH  /api/health/review/<id>  body: {verdict: good|bad|null}  отклик на заметку, уходит в следующий промпт
  POST   /api/health/review       run the review now (scripts/health_review.sh --force) in the background
  POST   /api/health/week         итоги недели сейчас (scripts/week_review.sh); результат — `week` в /api/health
  GET    /api/pantry              food stock: Claude note + what runs out / spoils (pantry.json)
  POST   /api/pantry/review       refresh receipts and the note now (scripts/pantry_review.sh --force)
  GET    /api/home                the lamps and the plug as Zigbee2MQTT reports them (scripts/home.py) + scenes
  POST   /api/home/<lamps|lamp|lamp2|plug>   body: {state?, brightness?, color_temp?, color?, transition?} → MQTT set
  POST   /api/home/scene/<name>   a static scene on the lamps (cozy, amber, tv, …)
  GET    /api/vacuum              робот-пылесос Roborock: состояние, заряд, комнаты (scripts/vacuum.py), кэш 15 с
  POST   /api/vacuum/<start|rooms|pause|dock|find>   body: {rooms?: [id…], mode?: vacuum|vac_and_mop|vac_then_mop|mop}

Run: python3 serve.py [port]   (default 8787, binds to 127.0.0.1 only)

Auth: if MOVIES_PASSWORD is set (env or .env file next to this script) every page and API call
requires a login; the session is a signed cookie valid for 90 days. Without a password the server
is open, which is fine for localhost.
"""
import datetime as dt
import hashlib, hmac, json, os, secrets, sys, threading, time, urllib.parse
from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import movies as M  # noqa: E402
import mixes as X  # noqa: E402
import lectures as L  # noqa: E402
import books as B  # noqa: E402
import weather as W  # noqa: E402
from contextlib import closing
import reading
import training
import health as H  # noqa: E402
import mix_recs as R  # noqa: E402
import taste_recs as T  # noqa: E402
import races as RC  # noqa: E402
import reads as RD  # noqa: E402
import french as FR  # noqa: E402
import home as HM  # noqa: E402
import schedule as S  # noqa: E402
import notify as NT  # noqa: E402
import sensors as SN  # noqa: E402
import fit as FIT  # noqa: E402
import spend as SP  # noqa: E402
import invest as INV  # noqa: E402
import vacuum as VC  # noqa: E402
import vacuum_schedule as VS  # noqa: E402

# Робот отвечает за 1–5 с (подключение на каждый запрос), а страница «Дом» спрашивает его вместе с лампами:
# кэш держит ответ 15 с, замок не даёт двум запросам подключаться к нему одновременно.
VACUUM = {"at": 0, "data": None}
VACUUM_LOCK = threading.Lock()
VACUUM_TTL = 15
AUDIO_JOBS = {}  # video id -> "running" | "done" | "error: ..."
REVIEW_JOB = {"status": "idle", "started": 0}  # manual health review run
APP_SEEN = {}   # device → last X-Profile-Expires written to health.db
# A finished workout is the one health event worth a note right away instead of waiting for the hourly agent.
# The pause lets the rest of that sync land first: the app sends workouts and their calories in separate batches,
# and a note written between the two would talk about a workout that burned nothing.
WORKOUT_REVIEW_DELAY = 90
RECS_JOB = {"status": "idle", "started": 0}    # manual mix-advice run
TASTE_JOBS = {k: {"status": "idle", "started": 0} for k in T.KINDS}  # manual film / book / lecture advice runs
RACES_JOB = {"status": "idle", "started": 0}   # советы по стартам (scripts/races.sh)
READS_JOB = {"status": "idle", "started": 0}   # manual article run (feeds + Claude)
FRENCH_JOB = {"status": "idle", "started": 0}  # французский: подбор материалов + разборы
WEEK_JOB = {"status": "idle", "started": 0}   # итоги недели (scripts/week_review.sh)
PANTRY_JOB = {"status": "idle", "started": 0}  # manual pantry refresh (mail + note)
# The calendar itself is cached on disk for half an hour; this keeps the home page from re-parsing 350 events
# on every reload, and holds the last good answer when Yandex (or the VPN) is down.
SCHEDULE_CACHE = {"ts": 0.0, "data": None}
SCHEDULE_TTL = 600
SPEND_CACHE = {"ts": 0.0, "data": None}
SPEND_TTL = 900      # чеки приезжают раз в сутки, пересчитывать чаще незачем
FIT_CACHE = {"ts": 0.0, "data": None}
INVEST_CACHE = {"ts": 0.0, "data": None}
INVEST_TTL = 60     # прогон пишет файлы дважды в день; минута — чтобы видеть его сразу после 18:30
FIT_TTL = 300        # окно съезжает вместе со временем, но не быстрее, чем на пять минут

STATUSES = set(M.STATUSES)
LOCK = threading.Lock()  # load-modify-save must not interleave


# ---------------------------------------------------------------- auth
def load_dotenv():
    p = os.path.join(ROOT, ".env")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_dotenv()
PASSWORD = os.environ.get("MOVIES_PASSWORD") or ""
# Bearer tokens for the Health Bridge iOS app: HEALTH_TOKENS="iphone=abc,ipad=def" or a single HEALTH_TOKEN.
HEALTH_TOKENS = {}
for _pair in (os.environ.get("HEALTH_TOKENS") or "").split(","):
    if "=" in _pair:
        _n, _, _t = _pair.partition("=")
        HEALTH_TOKENS[_t.strip()] = _n.strip()
if os.environ.get("HEALTH_TOKEN"):
    HEALTH_TOKENS[os.environ["HEALTH_TOKEN"].strip()] = "default"
SESSION_DAYS = 90
COOKIE = "movies_session"
FAILS = {}  # ip -> [count, first_ts]


def session_secret():
    p = os.path.join(ROOT, ".session_secret")
    if not os.path.exists(p):
        with open(p, "w") as f:
            f.write(secrets.token_hex(32))
        os.chmod(p, 0o600)
    return open(p).read().strip()


SECRET = session_secret() if PASSWORD else ""


def make_token():
    exp = str(int(time.time()) + SESSION_DAYS * 86400)
    sig = hmac.new(SECRET.encode(), exp.encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def token_ok(tok):
    try:
        exp, sig = tok.split(".", 1)
        good = hmac.new(SECRET.encode(), exp.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, good) and int(exp) > time.time()
    except Exception:
        return False


# Only the visual assets used by /login are public. Keep page, data and API routes private.
LOGIN_ASSETS = {
    "/theme.css", "/assets/mitosis.svg", "/assets/cell.svg",
    "/assets/tissue.svg", "/assets/optics.svg", "/assets/manrope-latin.woff2", "/assets/manrope-cyrillic.woff2",
}
with open(os.path.join(ROOT, "theme.css"), "rb") as css:
    THEME_VERSION = hashlib.md5(css.read()).hexdigest()[:8]  # same cache key as scripts/deploy.sh

LOGIN_HTML = """<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Вход · Body Without Organs</title>
<link rel="icon" type="image/svg+xml" href="/assets/cell.svg?v=33162c15">
<link rel="stylesheet" href="/theme.css?v={theme}">
</head><body class="login">
<form method="post" action="/login">
  <div class="mitosis" aria-hidden="true"></div>
  <h1>Body Without Organs</h1>
  <label for="password">Пароль</label>
  <input id="password" type="password" name="password" autofocus required autocomplete="current-password">
  <input type="hidden" name="next" value="{next}">
  <div class="err" role="alert">{error}</div>
  <button>Войти</button>
</form>
</body></html>""".replace("{theme}", THEME_VERSION)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def end_headers(self):
        # HTML/JS/CSS must not be cached: after a deploy the browser has to pick up the new page immediately.
        if self.command in ("GET", "HEAD") and self.path.split("?")[0].rsplit(".", 1)[-1] in ("html", "js", "css", "") and "/api/" not in self.path:
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, fmt, *args):
        first = args[0] if args and isinstance(args[0], str) else ""
        if "/api/" in first or "/v1/" in first:
            # Requests from the BoW app carry a bearer token: tag them so the app and the browser can be told apart.
            dev = self.health_device() if (self.headers.get("Authorization") or "").lower().startswith("bearer ") else None
            super().log_message(fmt + (f" [{dev}]" if dev else ""), *args)

    # ---- auth helpers ----
    def client_ip(self):
        return self.headers.get("CF-Connecting-IP") or self.headers.get("X-Forwarded-For", "").split(",")[0].strip() or self.client_address[0]

    def is_https(self):
        return self.headers.get("X-Forwarded-Proto") == "https" or '"scheme":"https"' in (self.headers.get("CF-Visitor") or "")

    def logged_in(self):
        if not PASSWORD:
            return True
        c = SimpleCookie(self.headers.get("Cookie") or "")
        if COOKIE in c and token_ok(c[COOKIE].value):
            return True
        # The BoW iOS app has no cookie jar: its bearer token (HEALTH_TOKENS) opens the same door as the password.
        return bool(HEALTH_TOKENS) and self.health_device() is not None

    def send_html(self, code, html, extra=None):
        body = html.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def login_page(self, error="", nxt="/"):
        self.send_html(200 if not error else 401, LOGIN_HTML.replace("{error}", error).replace("{next}", nxt.replace('"', "")))

    def require_login(self):
        """Returns True if the request may proceed; otherwise a login redirect / 401 has been sent."""
        if self.logged_in():
            return True
        if self.path.startswith("/api/"):
            self.send_json(401, {"error": "login required"})
        else:
            self.send_response(302)
            self.send_header("Location", "/login?next=" + urllib.parse.quote(self.path))
            self.end_headers()
        return False

    def health_device(self):
        """Name of the device whose bearer token matches, or None. Open when no password and no tokens (localhost dev)."""
        auth = self.headers.get("Authorization") or ""
        tok = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if HEALTH_TOKENS:
            for t, name in HEALTH_TOKENS.items():
                if hmac.compare_digest(tok.encode(), t.encode()):
                    exp = self.headers.get("X-Profile-Expires")
                    if exp and APP_SEEN.get(name) != exp:   # срок профиля приложения — см. health.app_seen
                        try:
                            H.app_seen(name, exp)
                            APP_SEEN[name] = exp
                        except Exception as e:
                            print(f"app profile: {e}", flush=True)
                    return name
            return None
        return "open" if not PASSWORD else None

    def handle_login_post(self):
        ip = self.client_ip()
        cnt, first = FAILS.get(ip, [0, 0])
        if cnt >= 10 and time.time() - first < 900:
            return self.login_page("Слишком много попыток, подожди 15 минут")
        n = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(n).decode())
        pw = (form.get("password") or [""])[0]
        nxt = (form.get("next") or ["/"])[0]
        if not nxt.startswith("/") or nxt.startswith("//"):
            nxt = "/"
        if hmac.compare_digest(pw.encode(), PASSWORD.encode()):
            FAILS.pop(ip, None)
            cookie = f"{COOKIE}={make_token()}; Path=/; Max-Age={SESSION_DAYS * 86400}; HttpOnly; SameSite=Lax" + ("; Secure" if self.is_https() else "")
            self.send_response(302)
            self.send_header("Set-Cookie", cookie)
            self.send_header("Location", nxt)
            self.end_headers()
            return
        time.sleep(1)
        FAILS[ip] = [cnt + 1, first or time.time()] if time.time() - first < 900 else [1, time.time()]
        self.login_page("Неверный пароль", nxt)

    def send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def path_id(self, prefix):
        if not self.path.startswith(prefix):
            return None
        return urllib.parse.unquote(self.path[len(prefix):].split("?")[0])

    def movie_id(self):
        return self.path_id("/api/movie/")

    def do_GET(self):
        route = self.path.split("?")[0]
        if route in LOGIN_ASSETS:
            return super().do_GET()
        if route == "/login":
            if self.logged_in():
                self.send_response(302); self.send_header("Location", "/"); self.end_headers(); return
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return self.login_page("", (q.get("next") or ["/"])[0])
        if route == "/app/login":
            # The BoW app opens the site in a WebView: it has the bearer token but no password, so it trades the
            # token for the same signed session cookie the login form sets, then lands on `next`.
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            tok = (q.get("t") or [""])[0]
            nxt = (q.get("next") or ["/"])[0]
            if not nxt.startswith("/") or nxt.startswith("//"):
                nxt = "/"
            ok = not PASSWORD or any(hmac.compare_digest(tok.encode(), t.encode()) for t in HEALTH_TOKENS)
            if not ok:
                return self.send_json(401, {"error": "bad token"})
            self.send_response(302)
            if PASSWORD:
                self.send_header("Set-Cookie", f"{COOKIE}={make_token()}; Path=/; Max-Age={SESSION_DAYS * 86400}; HttpOnly; SameSite=Lax" + ("; Secure" if self.is_https() else ""))
            self.send_header("Location", nxt)
            self.end_headers()
            return
        if route == "/logout":
            self.send_response(302)
            self.send_header("Set-Cookie", f"{COOKIE}=; Path=/; Max-Age=0")
            self.send_header("Location", "/login")
            self.end_headers()
            return
        if route == "/api/ping":
            return self.send_json(200, {"ok": True, "auth": bool(PASSWORD)})
        if route == "/healthz":
            return self.send_json(200, {"ok": True})
        if not self.require_login():
            return
        if route in ("/api/training", "/api/reading", "/api/reading/guide"):
            args = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            try:
                if route != "/api/training":
                    with closing(reading.connect()) as db:
                        result = (reading.guide(db) if route == "/api/reading/guide"
                                  else reading.summary(db, args.get("id", [None])[0]))
                else:
                    with closing(H.connect()) as db:
                        result = training.journal(db, args.get("day", [None])[0])
            except (TypeError, ValueError, OverflowError):
                return self.send_json(400, {"error": "Проверьте дату или номер материала"})
            except Exception:
                return self.send_json(503, {"error": "Журнал временно недоступен"})
            return self.send_json(200, result)
        if route == "/api/year/2026":
            try:
                with open(os.path.expanduser("~/.bow/year-2026.json"), encoding="utf-8") as f:
                    story = json.load(f)
            except FileNotFoundError:
                return self.send_json(404, {"error": "year unavailable"})
            except (OSError, ValueError):
                return self.send_json(503, {"error": "cannot read year"})
            return self.send_json(200, story)
        if route == "/api/health":
            try:
                out = H.summary()
            except Exception as e:
                return self.send_json(500, {"error": f"{type(e).__name__}: {e}"})
            out["reviewJob"] = REVIEW_JOB["status"]
            out["weekJob"] = WEEK_JOB["status"]
            return self.send_json(200, out)
        if route == "/api/updates":
            # Уведомления ставит сам телефон: пуша у Personal Team нет. Здесь только то, о чём стоит
            # звонить прямо сейчас — правила в scripts/notify.py.
            return self.send_json(200, {"items": NT.items()})
        if route == "/api/selfcheck":
            return self.send_json(200, NT.SC.current())
        if route == "/api/home":
            out = HM.summary()
            try:
                # Разброс за сутки: у самих датчиков истории нет, её ведёт launchd (scripts/sensors.py).
                out["day"] = SN.today()
            except Exception as e:
                out["day"] = {}
                print(f"sensors day: {type(e).__name__}: {e}", flush=True)
            return self.send_json(200, out)
        if route == "/api/vacuum":
            return self.vacuum_get()
        if route == "/api/pantry":
            path = os.path.join(ROOT, "pantry.json")
            try:
                with open(path, encoding="utf-8") as f:
                    out = json.load(f)
            except FileNotFoundError:
                out = {"proposal": [], "spoiling": [], "recent": [], "stats": {}}
            except Exception as e:
                return self.send_json(500, {"error": f"{type(e).__name__}: {e}"})
            out["job"] = PANTRY_JOB["status"]
            return self.send_json(200, out)
        if self.path.startswith("/movies.json"):
            return self.send_json(200, M.load())
        if self.path.startswith("/mixes.json"):
            return self.send_json(200, X.load())
        if route == "/api/mix-recs":
            db = R.load()
            db["job"] = RECS_JOB["status"]
            return self.send_json(200, db)
        if route == "/api/reads":
            db = reading.catalog()
            db.pop("cache", None)      # сотни кандидатов из лент странице не нужны
            db["job"] = READS_JOB["status"]
            return self.send_json(200, db)
        if route == "/api/french":
            out = FR.summary()
            out["job"] = FRENCH_JOB["status"]
            return self.send_json(200, out)
        if route == "/api/french/one":
            return self.send_json(200, {"question": FR.one_question()})
        if route == "/api/inbox":
            # Советы по фильмам, книгам и лекциям на своих страницах умирали неувиденными — на полке
            # главной лежит одна карточка, самая старая, с кнопками; вердикт идёт в PATCH /api/rec/…
            # Старты в инбокс не идут: у них своя строка на полке (index.html, raceItem).
            return self.send_json(200, T.inbox())
        if route == "/api/recs/race":
            out = RC.public()
            out["job"] = RACES_JOB["status"]
            return self.send_json(200, out)
        if route.startswith("/api/recs/"):
            kind = route[len("/api/recs/"):]
            if kind not in T.KINDS:
                return self.send_json(404, {"error": "no such kind"})
            out = T.load()[kind]
            out["job"] = TASTE_JOBS[kind]["status"]
            return self.send_json(200, out)
        if self.path.startswith("/books.json"):
            return self.send_json(200, B.load())
        if route == "/api/weather":
            try:
                return self.send_json(200, W.today())
            except Exception as e:
                return self.send_json(502, {"error": f"{type(e).__name__}: {e}"})
        if route == "/api/schedule":
            try:
                if not SCHEDULE_CACHE["data"] or time.time() - SCHEDULE_CACHE["ts"] > SCHEDULE_TTL:
                    SCHEDULE_CACHE.update(ts=time.time(), data=S.day_plan())
                return self.send_json(200, SCHEDULE_CACHE["data"])
            except Exception as e:
                if SCHEDULE_CACHE["data"]:
                    return self.send_json(200, SCHEDULE_CACHE["data"])
                return self.send_json(502, {"error": f"{type(e).__name__}: {e}"})
        if route == "/api/spend":
            # Траты по чекам из lkdr.nalog.ru (scripts/spend.py). Данные машинные: на ноутбуке и на mini
            # свои, в git и rsync не ездят.
            try:
                if not SPEND_CACHE["data"] or time.time() - SPEND_CACHE["ts"] > SPEND_TTL:
                    SPEND_CACHE.update(ts=time.time(), data=SP.summary())
                return self.send_json(200, SPEND_CACHE["data"])
            except Exception as e:
                return self.send_json(500, {"error": f"{type(e).__name__}: {e}"})
        if route == "/api/invest":
            # Стратегия из ~/invest на этой же машине (scripts/invest.py): только её файлы, в T-Invest не ходим.
            try:
                if not INVEST_CACHE["data"] or time.time() - INVEST_CACHE["ts"] > INVEST_TTL:
                    INVEST_CACHE.update(ts=time.time(), data=INV.summary())
                return self.send_json(200, INVEST_CACHE["data"])
            except Exception as e:
                return self.send_json(500, {"error": f"{type(e).__name__}: {e}"})
        if route == "/api/fit":
            # Что влезает в ближайшее свободное окно (scripts/fit.py): календарь + погода + закат + длины.
            try:
                if not FIT_CACHE["data"] or time.time() - FIT_CACHE["ts"] > FIT_TTL:
                    FIT_CACHE.update(ts=time.time(), data=FIT.plan())
                return self.send_json(200, FIT_CACHE["data"])
            except Exception as e:
                if FIT_CACHE["data"]:
                    return self.send_json(200, FIT_CACHE["data"])
                return self.send_json(502, {"error": f"{type(e).__name__}: {e}"})
        if self.path.startswith("/lectures.json"):
            db = L.load()
            for l in db["lectures"]:
                l["audio"] = L.has_audio(l["id"])
            return self.send_json(200, db)
        if route.startswith("/api/lecture/") and route.endswith("/audio"):
            vid = urllib.parse.unquote(route.split("/")[3])
            st = "done" if L.has_audio(vid) else AUDIO_JOBS.get(vid, "none")
            return self.send_json(200, {"id": vid, "status": st})
        if route == "/api/lectures/preload":
            # What the phone should hold offline. Asking is enough to make the mini fetch the audio it lacks,
            # so the next lecture is usually ready by the time the app comes back for it.
            db = L.load()
            items = []
            for l in L.preload(db):
                it = L.preload_item(db, l)
                it["audioStatus"] = self.start_audio_job(l["id"]) if not it["audio"] else "done"
                items.append(it)
            return self.send_json(200, {"items": items, "count": L.PRELOAD_COUNT})
        if route.startswith("/audio/"):
            # The phone's background downloads: one line per request, so the mini's log shows them (Range = a resume).
            print(f"audio {os.path.basename(route)} → {self.health_device() or 'browser'} {self.headers.get('Range') or ''}".rstrip(), flush=True)
            return self.send_range_file(L.audio_path(urllib.parse.unquote(os.path.basename(route)).rsplit(".", 1)[0]) or "")
        if self.path.startswith("/api/backgrounds"):
            d = os.path.join(ROOT, "backgrounds")
            files = sorted(f for f in os.listdir(d) if f.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))) if os.path.isdir(d) else []
            return self.send_json(200, ["backgrounds/" + f for f in files])
        return super().do_GET()

    def do_HEAD(self):
        if self.path.split("?", 1)[0] in LOGIN_ASSETS or self.require_login():
            super().do_HEAD()

    def send_range_file(self, path):
        if not os.path.isfile(path):
            return self.send_json(404, {"error": "no such audio"})
        size = os.path.getsize(path)
        ctype = {"m4a": "audio/mp4", "mp3": "audio/mpeg", "webm": "audio/webm", "opus": "audio/ogg"}.get(path.rsplit(".", 1)[-1], "application/octet-stream")
        start, end = 0, size - 1
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            try:
                start = int(a) if a else max(0, size - int(b))
                end = int(b) if (b and a) else size - 1
            except ValueError:
                return self.send_json(416, {"error": "bad range"})
            if start > end or start >= size:
                self.send_response(416); self.send_header("Content-Range", f"bytes */{size}"); self.end_headers(); return
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "private, max-age=86400")
        # ETag + Last-Modified are what lets the phone resume a broken download instead of starting over:
        # without a validator URLSession throws the partial file away.
        mtime = int(os.path.getmtime(path))
        self.send_header("ETag", f'"{size}-{mtime}"')
        self.send_header("Last-Modified", __import__("email.utils").utils.formatdate(mtime, usegmt=True))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 16, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    return
                left -= len(chunk)
        if end == size - 1 and (end - start + 1) > (1 << 20):
            print(f"audio {os.path.basename(path)} → {self.health_device() or 'browser'} complete", flush=True)

    def start_audio_job(self, vid):
        if L.has_audio(vid):
            return "done"
        if AUDIO_JOBS.get(vid) == "running":
            return "running"
        AUDIO_JOBS[vid] = "running"

        def run():
            try:
                L.download_audio(vid)
                AUDIO_JOBS[vid] = "done"
            except Exception as e:
                AUDIO_JOBS[vid] = f"error: {e}"
        threading.Thread(target=run, daemon=True).start()
        return "running"

    def start_recs_job(self):
        if RECS_JOB["status"] == "running" and time.time() - RECS_JOB["started"] < 900:
            return "running"
        RECS_JOB.update(status="running", started=time.time())

        def run():
            import subprocess
            try:
                r = subprocess.run(["/bin/sh", os.path.join(ROOT, "scripts", "mix_recs.sh"), "--force"], cwd=ROOT,
                                   capture_output=True, text=True, timeout=900)
                RECS_JOB["status"] = "done" if r.returncode == 0 else f"error: {(r.stderr or r.stdout).strip()[-300:]}"
            except Exception as e:
                RECS_JOB["status"] = f"error: {type(e).__name__}: {e}"

        threading.Thread(target=run, daemon=True).start()
        return "running"

    def start_job(self, job, script, timeout=900, args=("--force",)):
        """Run a scripts/*.sh refresher in the background, one at a time."""
        if job["status"] == "running" and time.time() - job["started"] < timeout:
            return "running"
        job.update(status="running", started=time.time())

        def run():
            import subprocess
            try:
                r = subprocess.run(["/bin/sh", os.path.join(ROOT, "scripts", script), *args],
                                   cwd=ROOT, capture_output=True, text=True, timeout=timeout)
                job["status"] = ("done" if r.returncode == 0
                                 else f"error: {(r.stderr or r.stdout).strip()[-300:]}")
            except Exception as e:
                job["status"] = f"error: {type(e).__name__}: {e}"

        threading.Thread(target=run, daemon=True).start()
        return "running"

    def start_review_job(self, delay=0, force=True):
        if REVIEW_JOB["status"] == "running" and time.time() - REVIEW_JOB["started"] < 900:
            return "running"
        REVIEW_JOB.update(status="running", started=time.time())

        def run():
            import subprocess
            if delay:
                time.sleep(delay)
            try:
                r = subprocess.run(["/bin/sh", os.path.join(ROOT, "scripts", "health_review.sh")] + (["--force"] if force else []), cwd=ROOT,
                                   capture_output=True, text=True, timeout=900)
                REVIEW_JOB["status"] = "done" if r.returncode == 0 else f"error: {(r.stderr or r.stdout).strip()[-300:]}"
            except Exception as e:
                REVIEW_JOB["status"] = f"error: {type(e).__name__}: {e}"

        threading.Thread(target=run, daemon=True).start()
        return "running"

    def do_POST(self):
        route = self.path.split("?")[0]
        if route == "/login":
            return self.handle_login_post() if PASSWORD else self.send_json(404, {"error": "auth disabled"})
        if route == "/v1/app/log":
            # The BoW app mirrors its journal here (logs/bow.log): the only way to see what it did on the phone
            # — background launches, sync errors, downloads — without a cable and Console.app.
            dev = self.health_device()
            if not dev:
                return self.send_json(401, {"error": "bad token"})
            try:
                entries = self.read_json().get("entries") or []
            except Exception:
                return self.send_json(400, {"error": "bad json"})
            os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
            with open(os.path.join(ROOT, "logs", "bow.log"), "a", encoding="utf-8") as f:
                for e in entries[:500]:
                    f.write(f"{e.get('at', '?')} [{dev}] {e.get('event', '')}" + (f" — {e['detail']}" if e.get("detail") else "") + "\n")
            return self.send_json(200, {"ok": True, "n": len(entries)})
        if route.startswith("/v1/ingest/health/"):
            kind = route.rsplit("/", 1)[1]
            dev = self.health_device()
            if not dev:
                return self.send_json(401, {"error": "bad token"})
            if kind not in ("workouts", "sleep", "metrics"):
                return self.send_json(404, {"error": "unknown sample type"})
            try:
                batch = self.read_json()
                stats = H.ingest(kind, batch)
            except (ValueError, TypeError) as e:
                return self.send_json(400, {"error": f"bad payload: {e}"})
            except Exception as e:
                return self.send_json(500, {"error": f"{type(e).__name__}: {e}"})
            trigger = self.headers.get("X-Trigger") or "?"
            print(f"health ingest {kind} from {dev} ({trigger}): {stats}", flush=True)
            # Only genuinely new workouts: a re-send updates existing rows and must not trigger anything.
            if kind == "workouts" and stats["inserted"]:
                print(f"health: {stats['inserted']} new workout(s) → review in {WORKOUT_REVIEW_DELAY}s", flush=True)
                # Без --force: решает health.pending() — трёхминутная запись или дорога на велосипеде тренировкой
                # не считается (health.trivial) и заметку не пишет.
                self.start_review_job(delay=WORKOUT_REVIEW_DELAY, force=False)
            return self.send_json(200, {"ok": True, **stats})
        if not self.require_login():
            return
        if route in ("/api/training", "/api/reading", "/api/reading/guide"):
            if self.headers.get_content_type() != "application/json":
                return self.send_json(415, {"error": "Нужен JSON"})
            try:
                if int(self.headers.get("Content-Length", "0")) > 8192:
                    return self.send_json(413, {"error": "Слишком длинная запись"})
                data = self.read_json()
                if not isinstance(data, dict):
                    raise ValueError()
                if route != "/api/training":
                    with closing(reading.connect()) as db:
                        result = reading.update_guide(db, data) if route == "/api/reading/guide" else reading.update(db, data)
                else:
                    with closing(H.connect()) as db:
                        training.update(db, data, dt.datetime.now(H.tz()).date())
                    result = {"ok": True}
            except (ValueError, TypeError, OverflowError):
                return self.send_json(400, {"error": "Проверьте данные записи"})
            except Exception:
                return self.send_json(503, {"error": "Не удалось записать. Повторите позже"})
            return self.send_json(200, result)
        if route == "/api/mix-recs/refresh":
            return self.send_json(200, {"status": self.start_recs_job()})
        if route == "/api/reads/refresh":
            return self.send_json(200, {"status": self.start_job(READS_JOB, "reads.sh")})
        if route == "/api/french/refresh":
            return self.send_json(200, {"status": self.start_job(FRENCH_JOB, "french.sh")})
        if route == "/api/french/cards":
            try:
                body = self.read_json()
            except Exception:
                return self.send_json(400, {"error": "bad json"})
            with LOCK:
                out = FR.review(body.get("results") or [])
                out["french"] = FR.summary()
            return self.send_json(200, out)
        if route == "/api/french/answer":
            try:
                body = self.read_json()
            except Exception:
                return self.send_json(400, {"error": "bad json"})
            try:
                with LOCK:
                    out = FR.answer_one(body.get("id"), body.get("i"), body.get("given"))
                    out["next"] = FR.one_question()
            except SystemExit as e:
                return self.send_json(400, {"error": str(e)})
            return self.send_json(200, out)
        if route == "/api/french/level":
            try:
                body = self.read_json()
            except Exception:
                return self.send_json(400, {"error": "bad json"})
            try:
                with LOCK:
                    level = FR.set_level((body.get("level") or "").strip())
            except SystemExit as e:
                return self.send_json(400, {"error": str(e)})
            return self.send_json(200, {"level": level})
        if route == "/api/recs/race/refresh":
            return self.send_json(200, {"status": self.start_job(RACES_JOB, "races.sh", timeout=1800)})
        if route.startswith("/api/recs/") and route.endswith("/refresh"):
            kind = route[len("/api/recs/"):-len("/refresh")]
            if kind not in T.KINDS:
                return self.send_json(404, {"error": "no such kind"})
            return self.send_json(200, {"status": self.start_job(
                TASTE_JOBS[kind], "taste_recs.sh", args=[kind, "--force"])})
        if route.startswith("/api/home/"):
            return self.home_post(route[len("/api/home/"):])
        if route.startswith("/api/vacuum/"):
            return self.vacuum_post(route[len("/api/vacuum/"):])
        if route == "/api/health/week":
            return self.send_json(202, {"job": self.start_job(WEEK_JOB, "week_review.sh", timeout=900, args=())})
        if route == "/api/health/review":
            return self.send_json(200, {"status": self.start_review_job()})
        if route == "/api/pantry/review":
            return self.send_json(200, {"status": self.start_job(
                PANTRY_JOB, "pantry_review.sh")})
        if route.startswith("/api/lecture/") and route.endswith("/audio"):
            vid = urllib.parse.unquote(route.split("/")[3])
            if not any(l["id"] == vid for l in L.load()["lectures"]):
                return self.send_json(404, {"error": "no such lecture"})
            return self.send_json(200, {"id": vid, "status": self.start_audio_job(vid)})
        if route != "/api/mix":
            return self.send_json(404, {"error": "not found"})
        try:
            url = (self.read_json().get("url") or "").strip()
        except Exception:
            return self.send_json(400, {"error": "bad json"})
        if not url.startswith("http"):
            return self.send_json(400, {"error": "url required"})
        with LOCK:
            try:
                mix = X.add_mix(url)
            except SystemExit as e:
                return self.send_json(400, {"error": str(e)})
            except Exception as e:
                return self.send_json(500, {"error": f"{type(e).__name__}: {e}"})
        return self.send_json(200, mix)

    def home_post(self, what):
        """/api/home/<device> | scene/<name> — publishes to Zigbee2MQTT and answers at once; home.py verifies
        after the transition and resends to any bulb that missed the broadcast."""
        try:
            if what.startswith("scene/"):
                out = {"sent": HM.scene(what[6:])}
            else:
                out = {"sent": HM.set_device(what, self.read_json())}
        except (ValueError, FileNotFoundError) as e:
            return self.send_json(400, {"error": str(e)})
        except Exception as e:
            return self.send_json(502, {"error": f"{type(e).__name__}: {e}"})
        print(f"home {what} {json.dumps(out, ensure_ascii=False)}", flush=True)
        return self.send_json(200, {"ok": True, **out})

    def vacuum_get(self):
        with VACUUM_LOCK:
            if VACUUM["data"] is None or time.time() - VACUUM["at"] > VACUUM_TTL:
                try:
                    VACUUM["data"] = VC.state()
                except FileNotFoundError as e:
                    return self.send_json(200, {"error": str(e), "setup": True})
                except Exception as e:
                    return self.send_json(502, {"error": f"{type(e).__name__}: {e}"})
                VACUUM["at"] = time.time()
            return self.send_json(200, {**VACUUM["data"], "schedule": self.vacuum_schedule()})

    @staticmethod
    def vacuum_schedule():
        try:
            return VS.describe()
        except Exception as e:
            return f"расписание: {type(e).__name__}"

    def vacuum_post(self, action):
        try:
            body = self.read_json()
        except Exception:
            return self.send_json(400, {"error": "bad json"})
        with VACUUM_LOCK:
            try:
                out = VC.command(action, rooms=body.get("rooms"), mode=body.get("mode"))
            except ValueError as e:
                return self.send_json(400, {"error": str(e)})
            except Exception as e:
                return self.send_json(502, {"error": f"{type(e).__name__}: {e}"})
            VACUUM.update(at=time.time(), data=out)
        print(f"vacuum {action} {json.dumps(body, ensure_ascii=False)} → {out.get('state')}", flush=True)
        return self.send_json(200, {**out, "schedule": self.vacuum_schedule()})

    def do_PATCH(self):
        if not self.require_login():
            return
        with LOCK:
            return self._patch()

    def _patch(self):
        rid = self.path_id("/api/health/review/")
        if rid:
            try:
                v = self.read_json().get("verdict")
                ok = H.review_verdict(int(rid), v)
            except (ValueError, TypeError) as e:
                return self.send_json(400, {"error": str(e)})
            return self.send_json(200 if ok else 404, {"ok": ok})
        bid = self.path_id("/api/book/")
        if bid:
            try:
                body = self.read_json()
            except Exception:
                return self.send_json(400, {"error": "bad json"})
            books = B.load()
            b = next((x for x in books if x["id"] == bid), None)
            if not b:
                return self.send_json(404, {"error": "no such book"})
            if "status" in body:
                if body["status"] not in B.STATUSES:
                    return self.send_json(400, {"error": "bad status"})
                b["status"] = body["status"]
                if body["status"] == "read":
                    b["finishedAt"] = b.get("finishedAt") or __import__("datetime").date.today().isoformat()
            if "rating" in body:
                r = body["rating"]
                if r is not None:
                    try:
                        r = float(r)
                    except (TypeError, ValueError):
                        return self.send_json(400, {"error": "bad rating"})
                    if not 0.5 <= r <= 10:
                        return self.send_json(400, {"error": "rating must be 0.5–10"})
                    r = round(r * 2) / 2
                    r = int(r) if r == int(r) else r
                b["rating"] = r
            if "comment" in body:
                b["comment"] = (body["comment"] or "").strip() or None
            B.save(books)
            return self.send_json(200, b)
        rid = self.path_id("/api/mix-rec/")
        if rid:
            try:
                body = self.read_json()
            except Exception:
                return self.send_json(400, {"error": "bad json"})
            try:
                out = R.verdict(rid, (body.get("verdict") or "").strip())
            except SystemExit as e:
                return self.send_json(400, {"error": str(e)})
            return self.send_json(200, {**out, "recs": R.load()})
        rdid = self.path_id("/api/read/")
        if rdid:
            try:
                body = self.read_json()
            except Exception:
                return self.send_json(400, {"error": "bad json"})
            try:
                out = RD.verdict(rdid, (body.get("verdict") or "").strip())
            except SystemExit as e:
                return self.send_json(400, {"error": str(e)})
            db = reading.catalog()
            db.pop("cache", None)
            return self.send_json(200, {**out, "reads": db})
        fid = self.path_id("/api/french/")
        if fid:
            try:
                body = self.read_json()
            except Exception:
                return self.send_json(400, {"error": "bad json"})
            try:
                # do_PATCH уже держит LOCK — второй раз его брать нельзя, threading.Lock не рекурсивный.
                out = FR.finish(fid, body.get("answers") or [],
                                (body.get("verdict") or "done").strip())
            except SystemExit as e:
                return self.send_json(400, {"error": str(e)})
            # Материалы кончились — ищем новые прямо сейчас, не дожидаясь утреннего агента:
            # «закончил предыдущее» и есть самый честный повод за ними пойти. Кончились одни
            # упражнения (урок, перевод) — хватит третьего прохода: видео и статьи на месте.
            if not out["left"]:
                out["job"] = self.start_job(FRENCH_JOB, "french.sh", timeout=1800)
            elif not out.get("drills"):
                out["job"] = self.start_job(FRENCH_JOB, "french.sh", timeout=1800,
                                            args=("--drills",))
            return self.send_json(200, {**out, "french": FR.summary()})
        parts = self.path_id("/api/rec/")
        if parts and parts.startswith("race/"):
            try:
                body = self.read_json()
            except Exception:
                return self.send_json(400, {"error": "bad json"})
            try:
                with LOCK:
                    out = RC.verdict(parts[len("race/"):], (body.get("verdict") or "").strip())
            except SystemExit as e:
                return self.send_json(400, {"error": str(e)})
            return self.send_json(200, {**out, "recs": RC.public()})
        if parts and "/" in parts:
            kind, rid = parts.split("/", 1)
            if kind not in T.KINDS:
                return self.send_json(404, {"error": "no such kind"})
            try:
                body = self.read_json()
            except Exception:
                return self.send_json(400, {"error": "bad json"})
            try:
                out = T.verdict(kind, rid, (body.get("verdict") or "").strip())
            except SystemExit as e:
                return self.send_json(400, {"error": str(e)})
            return self.send_json(200, {**out, "recs": T.load()[kind]})
        xid = self.path_id("/api/mix/")
        if xid:
            try:
                body = self.read_json()
            except Exception:
                return self.send_json(400, {"error": "bad json"})
            mixes = X.load()
            m = next((x for x in mixes if x["id"] == xid), None)
            if not m:
                return self.send_json(404, {"error": "no such mix"})
            if "position" in body:
                try:
                    m["position"] = max(0, int(float(body["position"])))
                except (TypeError, ValueError):
                    return self.send_json(400, {"error": "bad position"})
                m["playedAt"] = int(time.time())
            X.save(mixes)
            return self.send_json(200, m)
        lid = self.path_id("/api/lecture/")
        if lid:
            try:
                body = self.read_json()
            except Exception:
                return self.send_json(400, {"error": "bad json"})
            db = L.load()
            l = next((x for x in db["lectures"] if x["id"] == lid), None)
            if not l:
                return self.send_json(404, {"error": "no such lecture"})
            if "status" in body:
                if body["status"] not in L.STATUSES:
                    return self.send_json(400, {"error": "bad status"})
                l["status"] = body["status"]
                if body["status"] == "listened":
                    l["listenedAt"] = l.get("listenedAt") or __import__("datetime").date.today().isoformat()
                if body["status"] == "queued":
                    l["queuedAt"] = l.get("queuedAt") or int(time.time())
                if body["status"] == "new":
                    l["position"] = 0
            if "position" in body:
                try:
                    pos = max(0, int(float(body["position"])))
                except (TypeError, ValueError):
                    return self.send_json(400, {"error": "bad position"})
                # A position past the end (the legionnaires lecture once sat at 4:08 of 2:51) is a player glitch, not progress.
                if l.get("duration"):
                    pos = min(pos, l["duration"])
                l["position"] = pos
                l["touchedAt"] = int(time.time())
                if l["status"] == "new" and l["position"] > 60:
                    l["status"] = "listening"
            if "note" in body:
                l["note"] = (body["note"] or "").strip() or None
            L.save(db)
            l["audio"] = L.has_audio(lid)
            return self.send_json(200, l)
        mid = self.movie_id()
        if not mid:
            return self.send_json(404, {"error": "not found"})
        try:
            body = self.read_json()
        except Exception:
            return self.send_json(400, {"error": "bad json"})
        movies = M.load()
        m = next((x for x in movies if x["id"] == mid), None)
        if not m:
            return self.send_json(404, {"error": "no such movie"})

        if "rating" in body:
            r = body["rating"]
            if r is not None:
                try:
                    r = float(r)
                except (TypeError, ValueError):
                    return self.send_json(400, {"error": "bad rating"})
                if not 0.5 <= r <= 10:
                    return self.send_json(400, {"error": "rating must be 0.5–10"})
                r = round(r * 2) / 2
                r = int(r) if r == int(r) else r
            m["rating"] = r
        if "status" in body:
            if body["status"] not in STATUSES:
                return self.send_json(400, {"error": "bad status"})
            m["status"] = body["status"]
        if "note" in body:
            note = (body["note"] or "").strip()
            m["note"] = note or None
        if "watchedAt" in body:
            m["watchedAt"] = body["watchedAt"] or None
        if m["status"] == "to-watch":
            m["rating"] = None
        M.save(movies)
        return self.send_json(200, m)

    def do_DELETE(self):
        if not self.require_login():
            return
        with LOCK:
            return self._delete()

    def _delete(self):
        bid = self.path_id("/api/book/")
        if bid:
            books = B.load()
            b = next((x for x in books if x["id"] == bid), None)
            if not b:
                return self.send_json(404, {"error": "no such book"})
            books.remove(b)
            p = os.path.join(ROOT, b.get("cover") or "")
            if b.get("cover") and os.path.isfile(p):
                os.remove(p)
            B.save(books)
            return self.send_json(200, {"ok": True})
        xid = self.path_id("/api/mix/")
        if xid:
            mixes = X.load()
            m = next((x for x in mixes if x["id"] == xid), None)
            if not m:
                return self.send_json(404, {"error": "no such mix"})
            mixes.remove(m)
            X.save(mixes)
            return self.send_json(200, {"ok": True})
        mid = self.movie_id()
        if not mid:
            return self.send_json(404, {"error": "not found"})
        movies = M.load()
        m = next((x for x in movies if x["id"] == mid), None)
        if not m:
            return self.send_json(404, {"error": "no such movie"})
        movies.remove(m)
        p = os.path.join(ROOT, m.get("poster") or "")
        if m.get("poster") and os.path.isfile(p):
            os.remove(p)
        M.save(movies)
        return self.send_json(200, {"ok": True})


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8787
    host = os.environ.get("MOVIES_BIND", "127.0.0.1")
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"Movies → http://localhost:{port}" + ("  (password protected)" if PASSWORD else "  (no password: open)"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
