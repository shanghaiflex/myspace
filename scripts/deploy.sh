#!/bin/sh
# One command to ship a change to production (the mini at https://bodywithoutorgans.cc).
#   scripts/deploy.sh ["commit message"]
# Steps: fold in any live in-site edits for JSON files you did NOT touch, commit, push to GitHub,
# rsync the whole site to the mini, and restart serve so code changes take effect.
# The mini is the live server; its JSON can also be edited through the site, so we never blindly
# overwrite a data file you didn't change this session.
set -e
cd "$(dirname "$0")/.."
HOST="${MINI_HOST:-mini}"
MSG="${1:-Update site}"
DATA="movies.json mixes.json lectures.json books.json mix_recs.json taste_recs.json reads.json french.json races.json"

reach() { ssh -o BatchMode=yes -o ConnectTimeout=6 "$HOST" true 2>/dev/null; }
if ! reach; then echo "mini ($HOST) unreachable — committing + pushing only, NOT deploying"; NOMINI=1; fi

# Scoped release from a shared checkout. No bulk staging, JSON pulls or remote deletion.
if [ "$2" = "--only" ]; then
  shift 2
  [ "$#" -gt 0 ] || { echo "expected explicit paths"; exit 1; }
  SCOPED=1
  for f in "$@"; do
    [ -f "$f" ] || { echo "missing file: $f"; exit 1; }
  done
  git --literal-pathspecs add -- "$@"
  if ! git --literal-pathspecs diff --cached --quiet -- "$@"; then
    git --literal-pathspecs commit -q -m "$MSG" -- "$@"
  fi
else
  SCOPED=
# 1. pull live site-edits for JSON files that are clean locally (not edited this session)
if [ -z "$NOMINI" ]; then
  for f in $DATA; do
    if git diff --quiet -- "$f" && git diff --cached --quiet -- "$f"; then
      rsync -az "$HOST:movies/$f" "./$f" 2>/dev/null || true
    else
      echo "keeping local $f (changed this session)"
    fi
  done
fi

# 1b. pull images the mini fetched itself (posters/covers of Claude's suggestions): the rsync below
# runs with --delete, so anything that exists only on the mini would be wiped on every deploy.
if [ -z "$NOMINI" ]; then
  for d in posters covers; do
    rsync -az --ignore-existing "$HOST:movies/$d/" "./$d/" 2>/dev/null || true
  done
fi

# 1c. cache-bust the shared stylesheet and navigation script. Cloudflare кэширует .css на четыре часа и подменяет наш
# `Cache-Control: no-cache` своим `max-age=14400` — после правки theme.css браузер несколько часов
# держит старую копию. Однажды это стоило страницы «Траты»: разметка приехала новая, палитра осталась
# старая, `var(--c1)` не разрешался, и столбики стали прозрачными. Версия в ссылке = md5 файла, так
# что новый адрес появляется ровно тогда, когда файл изменился.
python3 - <<'BUST'
import glob, hashlib, re
versions = {name: hashlib.md5(open(name, "rb").read()).hexdigest()[:8]
            for name in ("theme.css", "app.js")}
for f in glob.glob("*.html"):
    s = new = open(f, encoding="utf-8").read()
    for name, ver in versions.items():
        new = re.sub(rf'((?:href|src)="{re.escape(name)})(?:\?v=[0-9a-f]+)?"', rf'\1?v={ver}"', new)
    if new != s:
        open(f, "w", encoding="utf-8").write(new)
        print(f"  cache-bust: {f}")
BUST

# 2. commit everything
git add -A
if git diff --cached --quiet; then echo "nothing to commit"; else git commit -q -m "$MSG"; echo "committed: $MSG"; fi

fi

# 3. push to GitHub
git push -q origin main
echo "pushed to github"

# 4. deploy to the mini
if [ -z "$NOMINI" ]; then
  if [ "$SCOPED" ]; then
    rsync -azR -- "$@" "$HOST:movies/"
  else
    rsync -az --delete --exclude /generated_images/ --exclude .git --exclude audio --exclude .env --exclude .session_secret --exclude logs --exclude "health.db*" --exclude backups --exclude pantry.json --exclude dishes --exclude reads/img --exclude french/img --exclude data/calendar.ics --exclude data/calendar-deleted --exclude data/lamp-phase.json --exclude data/vacuum-day.json --exclude data/invest.json --exclude "data/avito-watch.json*" --exclude avito/watches --exclude "data/selfcheck.json*" --exclude data/me.md --exclude data/races --exclude "data/lkdr-*.json" --exclude "data/roborock-*.json" --exclude commons_cache --exclude "scripts/pantrylib/data/receipts.json" --exclude __pycache__ --exclude .DS_Store ./ "$HOST:movies/"
  fi
  # Профиль «обо мне» (context.py me) — вне репозитория, он публичный: источник — ~/.claude/me.md ноутбука.
  [ -f "$HOME/.claude/me.md" ] && rsync -az "$HOME/.claude/me.md" "$HOST:movies/data/me.md" 2>/dev/null || true
  [ -z "$SCOPED" ] && [ -d audio ] && rsync -az --exclude '*.part' audio/ "$HOST:movies/audio/" 2>/dev/null || true
  ssh "$HOST" 'launchctl kickstart -k gui/$(id -u)/cc.bodywithoutorgans.serve >/dev/null 2>&1; sleep 1; curl -s -o /dev/null -w "mini origin: %{http_code}\n" http://127.0.0.1:8787/login'
  echo "deployed to $HOST"
fi
