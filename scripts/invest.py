#!/usr/bin/env python3
"""Инвест: стратегия из ~/workspace/invest на этой машине (на mini — ~/invest) для страницы invest.html.

Источник — файлы, которые пишет прогон стратегии (`scripts/daily.sh` → `invest plan --execute`), сам этот скрипт
в T-Invest не ходит и токенов не знает:
  data/forward.csv        стоимость счёта после каждого прогона (time, phase, account, value, orders)
  data/flows.csv          пополнения (+) и выводы (−) рублей по счёту (time МСК, account, amount) — из операций T-Invest;
                          доходность и сравнение с ключевой считаются без них
  data/orders.csv         каждая заявка (time, mode, account, ticker, lots, filled, price, amount, status)
  data/state-<mode>.json  снимок после прогона: позиции, дивидендный план, ротация, что исполнено и что нет
  data/keyrate.csv        ключевая ставка ЦБ — для сравнения «а если бы лежало под ключевую»
  ~/.config/tinvest/mode  режим прогона (sandbox | real | both), ~/.config/tinvest/STOP — рубильник

Советов здесь нет, как и на «Тратах»: только то, что стратегия сделала и собирается сделать по своим правилам.

Usage:
  invest.py summary         то, что отдаёт /api/invest
"""
import csv
import datetime as dt
import json
import os
import re
import sys

HOME = os.path.expanduser("~")
DIR = os.environ.get("INVEST_DIR") or next(
    (p for p in (os.path.join(HOME, "invest"), os.path.join(HOME, "workspace", "invest")) if os.path.isdir(p)), "")
CONF = os.path.join(HOME, ".config", "tinvest")
KINDS = ("real", "sandbox")
ORDERS_SHOWN = 40
RUNS_SHOWN = 12
RUN_WINDOW = dt.timedelta(minutes=20)  # заявки прогона — до 20 мин раньше его строки в forward.csv (повторы, лимиты)
SCHEDULE = [("07:05", "утро", "продажи по выходу из разгона и откуп шорта фьючерса"),
            ("18:15", "вечер", "обновление данных"),
            ("18:30", "вечер", "покупки, шорт IMOEXF на исполненное, свободное — в LQDT")]


def _csv(name):
    try:
        with open(os.path.join(DIR, "data", name), encoding="utf-8", newline="") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


def _json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def mode():
    try:
        with open(os.path.join(CONF, "mode"), encoding="utf-8") as f:
            m = f.read().strip()
    except OSError:
        m = ""
    return m if m in ("real", "both") else "sandbox"


def keyrate_growth(start, end, rates):
    """Во сколько раз выросли бы деньги под ключевую ставку с даты start по end (простые дневные начисления)."""
    if not rates:
        return None
    k, rate, i = 1.0, rates[0][1], 0
    d = start
    while d < end:
        while i < len(rates) and rates[i][0] <= d:
            rate = rates[i][1]
            i += 1
        k *= 1 + rate / 365
        d += dt.timedelta(days=1)
    return k


def ts(s):
    return dt.datetime.strptime(s[:16], "%Y-%m-%d %H:%M")


def growth(series, flows):
    """Доходность без пополнений и выводов: сцеплённая по записям, деньги, пришедшие между двумя записями,
    вычитаются из второй. flows — [(datetime, ₽)]. Возвращает (доходность, чистые внесения после первой записи)."""
    k, added = 1.0, 0.0
    for (t0, v0), (t1, v1) in zip(series, series[1:]):
        f = sum(a for t, a in flows if ts(t0) < t <= ts(t1))
        added += f
        if v0 > 0:
            k *= (v1 - f) / v0
    return k - 1, added


def keyrate_path(series, flows, rates):
    """«Если бы под ключевую»: стоимость на каждую запись, где начальная сумма и каждое пополнение растут
    под ключевую со своей даты."""
    if not rates:
        return None
    t0 = ts(series[0][0]).date()
    out = []
    for t, _ in series:
        d = ts(t).date()
        v = series[0][1] * keyrate_growth(t0, max(d, t0), rates)
        v += sum(a * keyrate_growth(tf.date(), max(d, tf.date()), rates) for tf, a in flows if ts(series[0][0]) < tf <= ts(t))
        out.append(round(v))
    return out


def runs(rows, orders):
    """Лента действий: каждый прогон (строка forward.csv) с его заявками, новые сверху. Заявка вне окна прогона
    (ручной тест) — отдельной записью, чтобы не приписать её чужому прогону."""
    out = [{"at": r["time"], "phase": r["phase"], "value": float(r["value"]), "orders": []} for r in rows]
    for o in orders:
        t = ts(o["time"])
        run = next((x for x in out if ts(x["at"]) - RUN_WINDOW <= t <= ts(x["at"]) + dt.timedelta(minutes=1)), None)
        if run is None:
            run = {"at": o["time"][:16], "phase": "manual", "value": None, "orders": []}
            out.append(run)
        run["orders"].append(o)
    return sorted(out, key=lambda x: x["at"], reverse=True)[:RUNS_SHOWN]


def account(kind, acc_id, forward, orders, rates, flows):
    rows = [r for r in forward if r["account"] == acc_id]
    state = _json(os.path.join(DIR, "data", f"state-{kind}.json"))
    if state and state.get("account") != acc_id:
        state = None
    series = [[r["time"], float(r["value"])] for r in rows]
    mine = [o for o in orders if o["account"] == acc_id]
    out = {"kind": kind, "account": acc_id, "name": (state or {}).get("name"), "series": series, "state": state,
           "orders": mine[-ORDERS_SHOWN:][::-1], "runs": runs(rows, mine)}
    if series:
        first, last = series[0], series[-1]
        mine_flows = []
        for r in flows:
            try:
                if r["account"] == acc_id:
                    mine_flows.append((dt.datetime.strptime(r["time"][:19], "%Y-%m-%d %H:%M:%S"), float(r["amount"])))
            except (KeyError, ValueError):
                pass
        ret, added = growth(series, mine_flows)
        key = keyrate_path(series, mine_flows, rates)
        out.update(start={"at": first[0], "value": first[1]}, value=last[1], at=last[0], added=added,
                   pnl=last[1] - first[1] - added, pnlPct=ret * 100 if first[1] else None,
                   keyrate=key[-1] if key else None, keyrateSeries=key)
    return out


def with_profit(title, body, at):
    """Дополняем только отчёт с проверяемым снимком того же счёта на момент сообщения."""
    m = re.search(r"Счёт\s+([\d\s]+)\s*₽\s*\(.*?с начала", body)
    if not m or "чистыми" in body.lower() or not title.startswith("Инвест"):
        return body
    kind = "real" if "(РЕАЛЬНЫЙ)" in title else "sandbox"
    try:
        state = _json(os.path.join(DIR, "data", f"state-{kind}.json"))
        if not state:
            return body
        aid = state["account"]
        when = at.astimezone(dt.timezone(dt.timedelta(hours=3))).replace(tzinfo=None)
        rows = [r for r in _csv("forward.csv") if r["account"] == aid and ts(r["time"]) <= when]
        if (not rows or when - ts(rows[-1]["time"]) >= dt.timedelta(minutes=2)
                or round(float(rows[-1]["value"])) != int("".join(m[1].split()))):
            return body
        flows = _csv("flows.csv")
        if not flows and kind == "real":
            return body
        a = account(kind, aid, rows, [], [], flows)
        profit = round(a["pnl"])
        amount = f"{profit:+,}".replace(",", " ").replace("-", "−") if profit else "0"
        return f"Чистыми с начала {amount} ₽. {body}"
    except (TypeError, KeyError, ValueError, OverflowError, csv.Error):
        return body


def summary():
    forward, orders, flows = _csv("forward.csv"), _csv("orders.csv"), _csv("flows.csv")
    rates = []
    for r in _csv("keyrate.csv"):
        try:
            rates.append((dt.date.fromisoformat(r["date"]), float(r["rate"])))
        except (KeyError, ValueError):
            pass
    # какой счёт чей: снимок прогона знает точно, журнал заявок — по колонке mode (до первого снимка)
    ids = {}
    for kind in KINDS:
        s = _json(os.path.join(DIR, "data", f"state-{kind}.json"))
        if s and s.get("account"):
            ids[kind] = s["account"]
    for o in orders:
        if o.get("mode") in KINDS:
            ids.setdefault(o["mode"], o["account"])
    m = mode()
    active = {"real": m in ("real", "both"), "sandbox": m in ("sandbox", "both")}
    accounts = []
    for kind in KINDS:
        # песочница — только пока она в прогоне: выключенная остаётся в данных, но на странице не нужна
        if kind in ids and (active[kind] or kind == "real"):
            a = account(kind, ids[kind], forward, orders, rates, flows)
            a["active"] = active[kind]
            accounts.append(a)
    return {"mode": m, "stop": os.path.exists(os.path.join(CONF, "STOP")), "found": bool(DIR),
            "keyrate": rates[-1][1] if rates else None, "schedule": [dict(zip(("time", "phase", "what"), s)) for s in SCHEDULE],
            "accounts": accounts}


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["summary"]):
        sys.exit(__doc__)
    print(json.dumps(summary(), ensure_ascii=False, indent=1))
