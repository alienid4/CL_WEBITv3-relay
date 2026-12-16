"""CPU／記憶體持續吃緊預警（影子模式，2026-12-04 戰情室「預防中心」第 2 線）：只記錄、**不寄信、不送 Teams、不連任何主機**。

資料：WhatsUp「上次輪循」群組快照（wug_lp_batch／wug_lp_value，9.26 每 30 分鐘一批，保留約 30 天）。
  · 只用完整批次（complete=1）、只取盤中（平日 transfer_policy.MARKET_OPEN～MARKET_CLOSE，台北時間；左閉右開）。
  · 一批裡同一台的值：CPU 取所有項目最大；記憶體排除 SWAP／虛擬記憶體（daily_check._is_swap）後取最大。
    同一台出現在多個群組＝同一批只算一次（取最大）。單位判不出的群組（groups_json 的 unit_err）不採用；
    輪詢時間超過 STALE_S 秒的舊值不採用（上次輪循會一直帶著舊值，拿來算會把一個舊值算成整天高）。
  · 同一台＝disk_alert.ident_of（machine_key；對不到資產＝'ip:<IP>'；連 IP 都沒有＝'wug:<裝置 ID>'）。
每台每天：盤中高峰（最大）與 P95（nearest-rank）。
規則（戰情室定位討論 2026-12-04 §3「P95 連續上升，且超過 80%」＋第 2 線派工「看盤中高峰，連續上升，或長期超過 80%」）：
  · long（長期吃緊）：最近 LONG_WINDOW 個有資料的盤中日裡，至少 LONG_MIN 天盤中高峰 ≥ 門檻。
  · rising（連續上升）：最近 RISE_DAYS 個有資料的盤中日 P95 逐日上升，且最新一天 P95 ≥ 門檻。
  兩條都中就寫在同一列（reasons＝long,rising）。門檻預設 80%，在系統設定頁改（perf_pressure_threshold）。
開關 perf_pressure_shadow_enabled 預設關閉；關閉時連表都不建、不寫。純本機計算（B 類，跟硬碟通知影子同一個登記 disk_notice_shadow_tick）。
"""
from __future__ import annotations

import json
import logging
import math
import sqlite3
from datetime import date, datetime, timedelta, timezone

KEY_ENABLED = "perf_pressure_shadow_enabled"
KEY_THRESHOLD = "perf_pressure_threshold"
KEY_LAST_RUN = "perf_pressure_shadow_last_run"
RULE_VER = "pressure-1"
DEFAULT_THRESHOLD = 80.0
LOOKBACK_DAYS = 14                  # 回看幾個日曆天的批次
LONG_WINDOW, LONG_MIN = 7, 5        # 最近 7 個盤中日裡 ≥5 天高峰 ≥ 門檻
RISE_DAYS = 4                       # 最近 4 個盤中日 P95 逐日上升
STALE_S = 3600                      # 輪詢超過 1 小時的舊值不採用
RUN_AFTER = (15, 30)                # 台北 15:30 收盤後算當天
KEEP_DAYS = 90
METRICS = ("cpu", "mem")
METRIC_LABEL = {"cpu": "CPU", "mem": "記憶體"}
LONG, RISING = "long", "rising"
REASON_LABEL = {LONG: "長期吃緊", RISING: "連續上升"}
TPE = timezone(timedelta(hours=8))
FMT = "%Y-%m-%d %H:%M:%S"
log = logging.getLogger("perf_pressure_shadow")

SQL = [
    """CREATE TABLE IF NOT EXISTS perf_pressure_shadow (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        day TEXT NOT NULL,                  -- 最新一個盤中日
        machine TEXT NOT NULL,              -- 同一台：'mk:<machine_key>'／'ip:<IP>'／'wug:<裝置 ID>'
        ip TEXT, host TEXT,
        metric TEXT NOT NULL,               -- cpu／mem
        reasons TEXT NOT NULL,              -- long、rising（逗號分隔）
        peak REAL NOT NULL, p95 REAL NOT NULL,   -- 最新一天的盤中高峰／P95
        days_over INTEGER NOT NULL,         -- 最近 LONG_WINDOW 天裡高峰 ≥ 門檻的天數
        n_days INTEGER NOT NULL,            -- 用了幾個盤中日
        threshold REAL NOT NULL,
        points_json TEXT NOT NULL,          -- 依據：[[日期, 高峰, P95, 批次數], ...]
        note TEXT, rule_ver TEXT NOT NULL, created_at TEXT NOT NULL,
        UNIQUE (day, machine, metric))""",
    "CREATE INDEX IF NOT EXISTS ix_perf_pressure_shadow_day ON perf_pressure_shadow(day)",
]


def _has(conn, t: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone() is not None


def _get(conn, key: str):
    try:
        r = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    except sqlite3.Error:
        return None
    return r[0] if r else None


def _put(conn, key: str, value: str) -> None:
    conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


# ── 設定 ───────────────────────────────────────────────────────────────
def is_enabled(conn) -> bool:
    """預設關。讀不到、值壞掉＝關。"""
    v = _get(conn, KEY_ENABLED)
    return bool(v is not None and str(v).strip() in ("1", "true", "True"))


def save_enabled(conn, on: bool) -> bool:
    """存開關（不 commit）。"""
    _put(conn, KEY_ENABLED, "1" if on else "0")
    return bool(on)


def threshold(conn) -> float:
    """門檻（%）。沒設、壞值、不在 50～100 ＝預設 80。"""
    try:
        v = float(_get(conn, KEY_THRESHOLD))
    except (TypeError, ValueError):
        return DEFAULT_THRESHOLD
    return v if math.isfinite(v) and 50.0 <= v <= 100.0 else DEFAULT_THRESHOLD


def save_threshold(conn, v) -> float:
    """存門檻（不 commit）。不是 50～100 的數字丟 ValueError（路由回 400）。"""
    if isinstance(v, bool):
        raise ValueError("門檻要是 50～100 的數字")
    f = float(v)
    if not math.isfinite(f) or not 50.0 <= f <= 100.0:
        raise ValueError("門檻要是 50～100 的數字")
    _put(conn, KEY_THRESHOLD, f"{round(f, 1):g}")
    return round(f, 1)


# ── 純函式 ─────────────────────────────────────────────────────────────
def p95(vals: list[float]) -> float | None:
    """nearest-rank P95；空＝None。"""
    v = sorted(vals)
    if not v:
        return None
    return v[max(0, math.ceil(0.95 * len(v)) - 1)]


def judge(days: list[dict], th: float) -> dict | None:
    """一台一個指標的每日 [{day, peak, p95, n}]（日期由舊到新）→ {reasons, days_over} 或 None。"""
    if not days:
        return None
    win = days[-LONG_WINDOW:]
    over = sum(1 for d in win if d["peak"] >= th)
    reasons = []
    if over >= LONG_MIN:
        reasons.append(LONG)
    tail = days[-RISE_DAYS:]
    if len(tail) == RISE_DAYS and all(tail[i]["p95"] > tail[i - 1]["p95"] for i in range(1, RISE_DAYS)) and tail[-1]["p95"] >= th:
        reasons.append(RISING)
    return {"reasons": reasons, "days_over": over} if reasons else None


def in_market(t: datetime) -> bool:
    import transfer_policy as tp
    return t.weekday() < 5 and tp.MARKET_OPEN <= t.time() < tp.MARKET_CLOSE


# ── 讀資料 ─────────────────────────────────────────────────────────────
def _unit_bad(groups_json) -> set[tuple[str, str]]:
    """這一批裡單位判不出的 (群組, 指標)：不採用。"""
    bad = set()
    try:
        for g in json.loads(groups_json or "[]"):
            for m in METRICS:
                if (g.get(m) or {}).get("unit_err"):
                    bad.add((g.get("path"), m))
    except (ValueError, TypeError, AttributeError):
        pass                            # 摘要壞掉＝當作沒有單位問題；值本身還會再檢查 0～100
    return bad


def daily(conn, now: datetime) -> dict:
    """{(machine, metric): {"ip", "name", "days": [{day, peak, p95, n}]}}，只算盤中、完整批次、新鮮值。"""
    import daily_check
    import disk_alert
    if not (_has(conn, "wug_lp_batch") and _has(conn, "wug_lp_value")):
        return {}
    edge = (now.date() - timedelta(days=LOOKBACK_DAYS)).isoformat()
    batches = []
    for r in conn.execute("SELECT batch_id, collected_at, groups_json FROM wug_lp_batch WHERE complete = 1 AND collected_at >= ? ORDER BY collected_at, batch_id", (edge,)):
        try:
            t = datetime.strptime(str(r[1])[:19], FMT)
        except ValueError:
            continue
        if in_market(t):
            batches.append((r[0], t, _unit_bad(r[2])))
    ident: dict[str, str] = {}
    per: dict[tuple, dict] = {}                      # (machine, metric) → {"ip","name","b": {day: {batch: max}}}
    for bid, t, bad in batches:
        day = t.date().isoformat()
        for v in conn.execute("SELECT group_path, device_id, ip, name, metric, item, pct, age_s FROM wug_lp_value "
                              "WHERE batch_id = ? AND metric IN ('cpu','mem')", (bid,)):
            pct = v["pct"]
            if pct is None or isinstance(pct, bool) or not (0 <= float(pct) <= 100):
                continue
            if (v["group_path"], v["metric"]) in bad:
                continue
            if v["age_s"] is not None and v["age_s"] > STALE_S:
                continue
            if v["metric"] == "mem" and daily_check._is_swap(v["item"]):
                continue
            ip = (v["ip"] or "").strip()
            if ip:
                if ip not in ident:
                    ident[ip] = disk_alert.ident_of(conn, ip)
                m = ident[ip]
            else:
                m = f"wug:{v['device_id']}"
            e = per.setdefault((m, v["metric"]), {"ip": ip or None, "name": v["name"], "b": {}})
            bd = e["b"].setdefault(day, {})
            bd[bid] = max(bd.get(bid, -1.0), float(pct))
    out = {}
    for k, e in per.items():
        days = []
        for day in sorted(e["b"]):
            vals = list(e["b"][day].values())
            days.append({"day": day, "peak": round(max(vals), 1), "p95": round(p95(vals), 1), "n": len(vals)})
        out[k] = {"ip": e["ip"], "name": e["name"], "days": days}
    return out


# ── 執行 ───────────────────────────────────────────────────────────────
def run(conn, now: datetime | None = None) -> dict:
    """算一次，寫 perf_pressure_shadow（同一個資料日重跑＝整天重建）。關閉＝什麼都不做（不建表）。自己 commit。"""
    if not is_enabled(conn):
        return {"status": "disabled"}
    now = now or datetime.now(TPE)
    if now.tzinfo is not None:
        now = now.astimezone(TPE).replace(tzinfo=None)
    data = daily(conn, now)
    if not data:
        return {"status": "no_data"}
    day = max(d["days"][-1]["day"] for d in data.values())
    th = threshold(conn)
    for s in SQL:
        conn.execute(s)
    import disk_alert
    now_s = now.strftime(FMT)
    stat = {"series": len(data), "few": 0, "hit": 0}
    conn.execute("SAVEPOINT perf_pressure_run")
    try:
        conn.execute("DELETE FROM perf_pressure_shadow WHERE day = ?", (day,))
        for (machine, metric), e in sorted(data.items()):
            days = e["days"]
            if days[-1]["day"] != day:
                continue                 # 這台最新一天沒資料：不拿舊的當今天
            if len(days) < RISE_DAYS:
                stat["few"] += 1
                continue
            j = judge(days, th)
            if j is None:
                continue
            stat["hit"] += 1
            host = None
            if e["ip"]:
                label = disk_alert.host_label(conn, e["ip"])
                host = label.split("（", 1)[0] if label != e["ip"] else None
            host = host or e["name"]
            last = days[-1]
            parts = []
            if LONG in j["reasons"]:
                parts.append(f"最近 {min(len(days), LONG_WINDOW)} 個盤中日有 {j['days_over']} 天高峰 ≥{th:g}%")
            if RISING in j["reasons"]:
                parts.append("P95 連 {} 天上升：".format(RISE_DAYS) + "→".join(f"{d['p95']:g}" for d in days[-RISE_DAYS:]))
            pts = [[d["day"], d["peak"], d["p95"], d["n"]] for d in days[-LONG_WINDOW:]]
            conn.execute(
                "INSERT INTO perf_pressure_shadow (day, machine, ip, host, metric, reasons, peak, p95, days_over, n_days, threshold, points_json, note, rule_ver, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (day, machine, e["ip"], host, metric, ",".join(j["reasons"]), last["peak"], last["p95"], j["days_over"], len(pts), th,
                 json.dumps(pts), "；".join(parts), RULE_VER, now_s))
        conn.execute("DELETE FROM perf_pressure_shadow WHERE day < ?", ((date.fromisoformat(day) - timedelta(days=KEEP_DAYS)).isoformat(),))
        _put(conn, KEY_LAST_RUN, json.dumps({"at": now_s, "day": day, "threshold": th, **stat}))
    except BaseException:
        conn.execute("ROLLBACK TO perf_pressure_run")
        conn.execute("RELEASE perf_pressure_run")
        raise
    conn.execute("RELEASE perf_pressure_run")
    conn.commit()
    return {"status": "ok", "day": day, **stat}


def tick(conn, now: datetime | None = None) -> dict:
    """排程器每分鐘呼叫：關閉不動；台北 15:30 收盤後、當天還沒跑過才算一次。純本機（B 類）。"""
    if not is_enabled(conn):
        return {"status": "disabled"}
    now = now or datetime.now(TPE)
    if (now.hour, now.minute) < RUN_AFTER:
        return {"status": "early"}
    try:
        last = json.loads(_get(conn, KEY_LAST_RUN) or "{}").get("at", "")[:10]
    except (ValueError, TypeError, AttributeError):
        last = ""                       # 標記壞掉＝當作沒跑過，重算一次（同日重建是冪等的）
    if last == now.date().isoformat():
        return {"status": "done_today"}
    return run(conn, now)


# ── 畫面用 ─────────────────────────────────────────────────────────────
def view(conn) -> dict:
    """最近一個資料日的明細（唯讀；表不存在回空）。台數＝machine 去重。項次 __no：兩條都中→長期→上升，再依高峰高→低。"""
    try:
        last = json.loads(_get(conn, KEY_LAST_RUN) or "null")
    except (ValueError, TypeError):
        last = None                     # 讀不到上次執行紀錄只是少一行「上次算的時間」，不影響明細
    rows: list[dict] = []
    day = None
    if _has(conn, "perf_pressure_shadow"):
        day = conn.execute("SELECT MAX(day) FROM perf_pressure_shadow").fetchone()[0]
        if day:
            for x in conn.execute("SELECT * FROM perf_pressure_shadow WHERE day = ?", (day,)):
                d = dict(x)
                try:
                    d["points"] = json.loads(d.pop("points_json") or "[]")
                except (ValueError, TypeError):
                    d["points"] = []
                rs = [r for r in (d["reasons"] or "").split(",") if r]
                d["reason_list"] = rs
                d["reason_text"] = "＋".join(REASON_LABEL.get(r, r) for r in rs)
                d["metric_text"] = METRIC_LABEL.get(d["metric"], d["metric"])
                d["basis"] = (d["note"] or "") + "；每日盤中高峰／P95：" + "、".join(f"{p[0][5:]} {p[1]:g}／{p[2]:g}" for p in d["points"])
                rows.append(d)
    rows.sort(key=lambda d: (-len(d["reason_list"]), 0 if LONG in d["reason_list"] else 1, -d["peak"], d["machine"], d["metric"]))
    for i, d in enumerate(rows, 1):
        d["__no"] = i
    summary = {}
    for k, f in (("total", lambda d: True), (LONG, lambda d: LONG in d["reason_list"]), (RISING, lambda d: RISING in d["reason_list"]),
                 ("cpu", lambda d: d["metric"] == "cpu"), ("mem", lambda d: d["metric"] == "mem")):
        sub = [d for d in rows if f(d)]
        summary[k] = {"rows": len(sub), "machines": len({d["machine"] for d in sub})}
    return {"enabled": is_enabled(conn), "threshold": threshold(conn), "day": day, "rows": rows, "summary": summary, "last_run": last, "rule_ver": RULE_VER,
            "rule": {"long_window": LONG_WINDOW, "long_min": LONG_MIN, "rise_days": RISE_DAYS, "stale_s": STALE_S}}
