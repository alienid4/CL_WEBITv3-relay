"""1.4 追蹤處理：每一項從出現到轉綠的時間軸（戰情室 60 天項目第 3 線，2026-12-04）。

長官 12-04：每件預警都要追到解決、不再發生；成效看「同類問題的復發率」，不跟個人績效掛鉤。

* track_follow：每一項（追蹤處理列 id）一列——第一次出現（first_seen）、最後一次在清單（last_seen）、開著／已轉綠、
  逾期升級時間、轉綠後又出現幾次（reopen_count）。
* track_follow_log：每次「轉綠結案」與「結案後又出現（復發）」各記一筆，處理時效統計只讀這張。
* 排程快照（v2_today.write_snapshot，每小時）重算清單後呼叫 sync：寫時間軸、跑系統再檢查（track_ack.recheck）、判逾期升級。
  GET 只讀（overdue 由 first_seen 當場算），不寫入。

## 逾期升級主管
等級「高」的項目從第一次出現起滿 ESC_WORKDAYS（預設 2）個工作日還在清單（不含正在「觀察中／待再檢查」的）＝逾期，
畫面標紅、記 escalated_at。工作日＝週一到週五扣掉休市日（quiet_window 的 capacity_holidays，同一份）。
通知（Teams 佇列）**預設關閉**；開了才送，一輪合成一則，同一項只送一次。關著時只在畫面標「應升級」，之後打開也不補發舊的。

## 處理時效
最近 days 天轉綠結案的項目：出現→結案小時數（平均、中位數）、2 個工作日內結案比例；復發＝結案後 RECUR_DAYS 天內又出現。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

FMT = "%Y-%m-%d %H:%M:%S"
SETTING_KEY = "track_escalate"
DEFAULTS = {"enabled": False, "workdays": 2, "supervisor": ""}
RECUR_DAYS = 30
STATS_DAYS = 30

SQL = [
    """CREATE TABLE IF NOT EXISTS track_follow (
        item TEXT PRIMARY KEY, cat TEXT, cat_label TEXT, level TEXT, target TEXT,
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
        open INTEGER NOT NULL DEFAULT 1, closed_at TEXT,
        reopen_count INTEGER NOT NULL DEFAULT 0,
        escalated_at TEXT, esc_notice TEXT)""",
    """CREATE TABLE IF NOT EXISTS track_follow_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, item TEXT NOT NULL, kind TEXT NOT NULL,   -- closed／reopen
        cat TEXT, cat_label TEXT, level TEXT, target TEXT,
        first_seen TEXT, at TEXT NOT NULL, hours REAL, acked_at TEXT, acked_by TEXT, via TEXT, escalated INTEGER)""",
    "CREATE INDEX IF NOT EXISTS ix_track_follow_log_at ON track_follow_log(at)",
]


BASELINE = "baseline"


def ensure(conn) -> None:
    for s in SQL:
        conn.execute(s)
    # 舊版（2026-12-04 第一批）寫的結案紀錄：基線項目結案時 escalated 記成 1。用時間軸上同一次結案的 esc_notice 補正（可重複執行）
    conn.execute("UPDATE track_follow_log SET escalated = 0 WHERE kind = 'closed' AND escalated = 1 AND EXISTS "
                 "(SELECT 1 FROM track_follow f WHERE f.item = track_follow_log.item AND f.esc_notice = ? AND f.open = 0 "
                 "AND f.closed_at = track_follow_log.at)", (BASELINE,))


def is_escalated(f) -> bool:
    """真的升級過（基線＝上線當下就已逾期的舊積案，不算升級）。"""
    return bool(f["escalated_at"]) and f["esc_notice"] != BASELINE


def mark_baseline(conn, now: datetime) -> int:
    """把「現在開著、高、已逾期、還沒升級／標基線」的項目標成基線（不通知）。不看觀察中與 hold：只是記下舊積案，不是升級。
    用在：首跑回補當下、以及升級通知從關改開的那一刻（舊庫若曾跑過舊版首跑，開通知前補標一次，不會一開就洗版）。不 commit。"""
    if not _has(conn):
        return 0
    cfg = load_settings(conn)
    hol = _holidays(conn)
    ts = now.strftime(FMT)
    n = 0
    for f in conn.execute("SELECT item, first_seen FROM track_follow WHERE open=1 AND level='高' AND escalated_at IS NULL").fetchall():
        fs = _p(f["first_seen"])
        if fs is not None and deadline(fs, int(cfg["workdays"]), hol) <= now:
            conn.execute("UPDATE track_follow SET escalated_at=?, esc_notice=? WHERE item=?", (ts, BASELINE, f["item"]))
            n += 1
    return n


def _has(conn, t: str = "track_follow") -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone() is not None


def _p(t) -> datetime | None:
    try:
        return datetime.strptime(str(t)[:19], FMT) if t else None
    except ValueError:
        return None


# ── 設定（系統設定 → 通知設定 → 追蹤逾期升級；管理員）────────────────────────
def load_settings(conn) -> dict:
    cfg = dict(DEFAULTS)
    try:
        r = conn.execute("SELECT value FROM app_settings WHERE key = ?", (SETTING_KEY,)).fetchone()
    except sqlite3.OperationalError:
        return cfg
    if r and r[0]:
        try:
            cfg.update({k: v for k, v in json.loads(r[0]).items() if k in DEFAULTS})
        except (ValueError, AttributeError):
            pass
    return cfg


def validate(body: dict) -> dict:
    cfg = dict(DEFAULTS)
    cfg["enabled"] = bool(body.get("enabled", False))
    try:
        w = int(body.get("workdays", DEFAULTS["workdays"]))
    except (TypeError, ValueError):
        raise ValueError("工作日數要是整數")
    if not 1 <= w <= 10:
        raise ValueError("工作日數要在 1～10")
    cfg["workdays"] = w
    cfg["supervisor"] = str(body.get("supervisor") or "").strip()[:100]
    return cfg


def save_settings(conn, body: dict, now: datetime | None = None) -> dict:
    """不 commit（路由與稽核同一交易）。通知從關改開：先把現有的逾期積案標成基線，只通知之後才新逾期的。"""
    cfg = validate(body)
    if cfg["enabled"] and not load_settings(conn)["enabled"]:
        import v2_today
        cfg["baseline_marked"] = mark_baseline(conn, now or v2_today._now())
    conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (SETTING_KEY, json.dumps({k: cfg[k] for k in DEFAULTS}, ensure_ascii=False)))
    return cfg


# ── 工作日 ───────────────────────────────────────────────────────────────
def _holidays(conn) -> set[str]:
    try:
        import quiet_window as qw
        return qw._holidays(conn)
    except Exception:  # noqa: BLE001 - 休市日設定壞掉時只扣週末（期限只會更早到，不會漏升級）
        return set()


def deadline(first_seen: datetime, workdays: int, holidays: set[str]) -> datetime:
    """first_seen 之後第 workdays 個工作日的同一時刻（週末、休市日不算）。"""
    d, left = first_seen, workdays
    while left > 0:
        d += timedelta(days=1)
        if d.weekday() < 5 and d.date().isoformat() not in holidays:
            left -= 1
    return d


def workdays_between(a: datetime, b: datetime, holidays: set[str]) -> int:
    n, d = 0, a
    while True:
        d += timedelta(days=1)
        if d > b:
            return n
        if d.weekday() < 5 and d.date().isoformat() not in holidays:
            n += 1


# ── 排程：寫時間軸＋系統再檢查＋逾期升級 ─────────────────────────────────
def _backfill_first_seen(conn, item: str) -> str | None:
    """首跑回補：這一項「最後一次沒出現在快照」之後的第一份快照時間（曾解決又出現的，不會被回填成幾個月前）。"""
    last_gap = conn.execute(
        "SELECT MAX(s.id) FROM track_snapshot s WHERE NOT EXISTS "
        "(SELECT 1 FROM track_snapshot_item i WHERE i.snapshot_id = s.id AND i.item = ?)", (item,)).fetchone()[0]
    r = conn.execute("SELECT MIN(s.taken_at) FROM track_snapshot s JOIN track_snapshot_item i ON i.snapshot_id = s.id "
                     "WHERE i.item = ? AND s.id > ?", (item, last_gap or 0)).fetchone()
    return r[0] if r and r[0] else None


VIA_VERIFIED = "處理後再檢查轉綠"
VIA_SELF = "自行消失（沒有標處理）"
VIA_STILL_THEN_GONE = "再檢查未轉綠，之後自行消失"
VIA_UNVERIFIED = "有標處理、沒等再檢查"


def _closed_via(conn, item: str, first_seen: str | None) -> tuple[dict, str]:
    """這一輪結案的方式，看這次出現以來（標記時間或判定時間 ≥ first_seen）最近一次處理標記：
    result=green＝處理後再檢查轉綠（含先標、之後才被判轉綠）；result=still＝再檢查未轉綠、之後自行消失；
    沒有判定（標著還沒判、或被取消）＝有標處理、沒等再檢查；完全沒標＝自行消失。"""
    import track_ack
    if not track_ack._has(conn):
        return {}, VIA_SELF
    cols = {r[1] for r in conn.execute("PRAGMA table_info(track_ack)")}
    if not {"result", "result_at"} <= cols:
        a = conn.execute("SELECT acked_at, acked_by FROM track_ack WHERE item = ? AND acked_at >= ? ORDER BY id DESC LIMIT 1",
                         (item, first_seen or "")).fetchone()
        return (dict(a), VIA_UNVERIFIED) if a else ({}, VIA_SELF)
    a = conn.execute("SELECT acked_at, acked_by, result, result_at FROM track_ack WHERE item = ? AND (acked_at >= ? OR COALESCE(result_at, '') >= ?) "
                     "ORDER BY id DESC LIMIT 1", (item, first_seen or "", first_seen or "")).fetchone()
    if a is None:
        return {}, VIA_SELF
    a = dict(a)
    return a, {"green": VIA_VERIFIED, "still": VIA_STILL_THEN_GONE}.get(a.get("result"), VIA_UNVERIFIED)


def sync(conn, rows: list[dict], now: datetime, hold: set[str] | None = None) -> dict:
    """排程快照後呼叫（不 commit，由 write_snapshot 一起提交）。rows＝剛重算的追蹤清單。
    hold＝這一輪算不出來或沒資料的類別：那些類別的項目不結案、不判轉綠（不見了不代表解決），下一輪來源正常再算。
    首跑（track_follow 沒有資料）只建時間軸、回補第一次出現，不觸發逾期升級。"""
    import track_ack
    hold = set(hold or ())
    ensure(conn)
    fresh = conn.execute("SELECT 1 FROM track_follow LIMIT 1").fetchone() is None
    ts = now.strftime(FMT)
    cur = {r["id"]: r for r in rows}
    rc = track_ack.recheck(conn, set(cur), now, hold=hold) if track_ack._has(conn) else {"green": [], "still": []}
    old = {r["item"]: dict(r) for r in conn.execute("SELECT * FROM track_follow")}
    can_backfill = fresh and _has(conn, "track_snapshot_item")
    opened = reopened = closed = 0
    for k, r in cur.items():
        f = old.get(k)
        tgt = str(r.get("target") or "")[:200]
        if f is None:
            fs = (_backfill_first_seen(conn, k) if can_backfill else None) or ts
            conn.execute("INSERT INTO track_follow (item, cat, cat_label, level, target, first_seen, last_seen) VALUES (?,?,?,?,?,?,?)",
                         (k, r.get("cat"), r.get("cat_label"), r.get("level"), tgt, fs, ts))
            opened += 1
        elif f["open"]:
            conn.execute("UPDATE track_follow SET last_seen=?, level=?, target=?, cat_label=? WHERE item=?", (ts, r.get("level"), tgt, r.get("cat_label"), k))
        else:
            reopened += 1
            recur = (_p(f["closed_at"]) or now) >= now - timedelta(days=RECUR_DAYS)
            conn.execute("UPDATE track_follow SET open=1, first_seen=?, last_seen=?, closed_at=NULL, escalated_at=NULL, esc_notice=NULL, "
                         "reopen_count=reopen_count+?, level=?, target=? WHERE item=?", (ts, ts, 1 if recur else 0, r.get("level"), tgt, k))
            if recur:
                conn.execute("INSERT INTO track_follow_log (item, kind, cat, cat_label, level, target, first_seen, at) VALUES (?,?,?,?,?,?,?,?)",
                             (k, "reopen", r.get("cat"), r.get("cat_label"), r.get("level"), tgt, f["closed_at"], ts))
    for k, f in old.items():
        if not f["open"] or k in cur or (f["cat"] or k.split(":", 1)[0]) in hold:
            continue
        closed += 1
        fs = _p(f["first_seen"]) or now
        a, via = _closed_via(conn, k, f["first_seen"])
        conn.execute("UPDATE track_follow SET open=0, closed_at=? WHERE item=?", (ts, k))
        conn.execute("INSERT INTO track_follow_log (item, kind, cat, cat_label, level, target, first_seen, at, hours, acked_at, acked_by, via, escalated) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (k, "closed", f["cat"], f["cat_label"], f["level"], f["target"], f["first_seen"], ts,
                      round((now - fs).total_seconds() / 3600, 1), a.get("acked_at"), a.get("acked_by"), via, 1 if is_escalated(f) else 0))
    # 首跑：回補當下已經逾期的舊積案標成「基線」（不算升級、不通知）；之後只升級上線後才新達門檻的
    esc = {"escalated": 0, "notice": None, "baseline": mark_baseline(conn, now)} if fresh else {**escalate(conn, now, hold=hold), "baseline": 0}
    return {"opened": opened, "reopened": reopened, "closed": closed, "green": len(rc["green"]), "still": len(rc["still"]), "held": sorted(hold), **esc}


def escalate(conn, now: datetime, hold: set[str] | None = None) -> dict:
    """逾期升級：高、開著、滿 workdays 個工作日、沒有在觀察中／待再檢查、還沒升級過（基線也算已處理過）→ 記 escalated_at；通知開著才送。
    hold 類別（來源算不出來／沒資料）略過。"""
    hold = set(hold or ())
    import track_ack
    cfg = load_settings(conn)
    hol = _holidays(conn)
    acks = track_ack.active(conn, now)
    ts = now.strftime(FMT)
    due = []
    for f in conn.execute("SELECT * FROM track_follow WHERE open=1 AND level='高' AND escalated_at IS NULL").fetchall():
        fs = _p(f["first_seen"])
        if fs is None or f["item"] in acks or (f["cat"] or f["item"].split(":", 1)[0]) in hold \
                or now < deadline(fs, int(cfg["workdays"]), hol):
            continue
        due.append(dict(f))
    if not due:
        return {"escalated": 0, "notice": None}
    status = "off"
    if cfg["enabled"]:
        status = _notify(conn, due, cfg, now)
    for f in due:
        conn.execute("UPDATE track_follow SET escalated_at=?, esc_notice=? WHERE item=?", (ts, status, f["item"]))
    return {"escalated": len(due), "notice": status}


def _notify(conn, due: list[dict], cfg: dict, now: datetime) -> str:
    """排進 Teams 佇列（沿用 teams_notify：啟用、對外確認、登入停用 fail-closed、重試）。回 queued／off_teams／error。"""
    try:
        import notice_fmt as nf
        import teams_notify as tn
        tn.ensure(conn)
        tcfg = tn.load_settings(conn)
        if not tcfg.get("enabled") or tn.missing(conn, tcfg):
            return "off_teams"
        who = f"請 {cfg['supervisor']} 關注" if cfg["supervisor"] else "請主管關注"
        title = f"追蹤逾期 {len(due)} 件（高風險滿 {cfg['workdays']} 個工作日未轉綠）・{who}"
        lines = [f"{f['cat_label'] or f['cat']}｜{f['target'] or f['item']}｜{str(f['first_seen'])[:16]} 起" for f in due[:30]]
        if len(due) > 30:
            lines.append(f"…另 {len(due) - 30} 件，請到 1.4 追蹤處理看")
        key = f"track_escalate:{now.strftime('%Y%m%d%H%M')}"
        tn._enqueue(conn, key, "track_escalate", "track", "warning", title, nf.card(title, lines, tn._link(tcfg, "/v2/track?over=1")), now)
        return "queued"
    except Exception as exc:  # noqa: BLE001 - 通知失敗不可擋住時間軸；畫面照樣標逾期，狀態寫 error 查得到
        import logging
        logging.getLogger("track_follow").error("逾期升級通知失敗：%s: %s", type(exc).__name__, exc)
        return "error"


# ── 讀（GET 用，只讀）──────────────────────────────────────────────────
def annotate(conn, rows: list[dict], acks: dict, now: datetime) -> dict:
    """每列帶 first_seen、deadline、overdue、escalated_at、recheck_failed。回 {overdue: 件數}。"""
    import track_ack
    cfg = load_settings(conn)
    hol = _holidays(conn)
    fol = {r["item"]: dict(r) for r in conn.execute("SELECT * FROM track_follow")} if _has(conn) else {}
    still = track_ack.still_red(conn, now=now)
    n = 0
    for r in rows:
        f = fol.get(r["id"])
        fs = _p(f["first_seen"]) if f else None
        r["first_seen"] = f["first_seen"] if f else None
        r["age_days"] = (now - fs).days if fs else None
        dl = deadline(fs, int(cfg["workdays"]), hol) if (fs and r.get("level") == "高") else None
        r["deadline"] = dl.strftime(FMT)[:16] if dl else None
        r["overdue"] = bool(dl and now >= dl and r["id"] not in acks)
        r["escalated_at"] = f["escalated_at"] if (f and is_escalated(f)) else None
        r["baseline"] = bool(f and f["esc_notice"] == BASELINE)
        r["reopen_count"] = int(f["reopen_count"]) if f else 0
        r["recheck_failed"] = still.get(r["id"]) if r["id"] not in acks else None
        n += 1 if r["overdue"] else 0
    return {"overdue": n, "escalate_enabled": bool(cfg["enabled"]), "workdays": int(cfg["workdays"]), "tracked": bool(fol)}


def _count(xs) -> dict:
    out: dict = {}
    for x in xs:
        out[x] = out.get(x, 0) + 1
    return out


def stats(conn, days: int = STATS_DAYS, now: datetime | None = None) -> dict:
    """處理時效：最近 days 天結案的（每類一列＋全部）＋復發。closed 明細給下鑽（同一份清單）。"""
    if not 1 <= int(days) <= 365:
        raise ValueError("天數要在 1～365")
    import v2_today
    now = now or v2_today._now()
    cut = (now - timedelta(days=int(days))).strftime(FMT)
    hol = _holidays(conn)
    cfg = load_settings(conn)
    base = {"days": int(days), "since": cut, "workdays": int(cfg["workdays"]), "generated_at": now.strftime(FMT)}
    if not _has(conn, "track_follow_log"):
        return {**base, "known": False, "rows": [], "closed": [], "reopened": [], "total": None}
    closed = [dict(r) for r in conn.execute("SELECT * FROM track_follow_log WHERE kind='closed' AND at >= ? ORDER BY at DESC, id DESC", (cut,))]
    # 復發＝期間內結案的那幾件，之後又出現（reopen 的 first_seen＝那次結案時間）；只算這幾件，所以復發率不會超過 100%
    reopen = [dict(r) for r in conn.execute("SELECT * FROM track_follow_log WHERE kind='reopen' AND first_seen >= ? ORDER BY at DESC, id DESC", (cut,))]
    closed_keys = {(x["item"], x["at"]) for x in closed}
    reopen = [x for x in reopen if (x["item"], x["first_seen"]) in closed_keys]
    for i, x in enumerate(closed, 1):
        fs, at = _p(x["first_seen"]), _p(x["at"])
        x["__no"] = i
        x["in_time"] = bool(fs and at and at <= deadline(fs, int(cfg["workdays"]), hol))
        x["in_time_text"] = "是" if x["in_time"] else "否"
        x["verified"] = x["via"] == VIA_VERIFIED
    for i, x in enumerate(reopen, 1):
        x["__no"] = i

    def agg(key, label, cs, rs):
        hs = sorted(float(x["hours"] or 0) for x in cs)
        med = (hs[len(hs) // 2] if len(hs) % 2 else (hs[len(hs) // 2 - 1] + hs[len(hs) // 2]) / 2) if hs else None
        return {"key": key, "label": label, "closed": len(cs), "verified": sum(1 for x in cs if x["verified"]),
                "via": [{"via": v, "n": n} for v, n in sorted(_count(x["via"] or "—" for x in cs).items(), key=lambda kv: (-kv[1], kv[0]))],
                "avg_h": round(sum(hs) / len(hs), 1) if hs else None, "median_h": round(med, 1) if med is not None else None,
                "in_time": sum(1 for x in cs if x["in_time"]), "in_time_pct": round(100 * sum(1 for x in cs if x["in_time"]) / len(cs)) if cs else None,
                "escalated": sum(1 for x in cs if x["escalated"]), "reopened": len(rs),
                "recur_pct": round(100 * len(rs) / len(cs)) if cs else None}
    cats = sorted({x["cat"] for x in closed + reopen if x["cat"]})
    label_of = {x["cat"]: x["cat_label"] or x["cat"] for x in closed + reopen}
    rows = [agg(c, label_of.get(c, c), [x for x in closed if x["cat"] == c], [x for x in reopen if x["cat"] == c]) for c in cats]
    rows.sort(key=lambda r: (-r["closed"], r["key"]))
    for i, r in enumerate(rows, 1):
        r["__no"] = i
    return {**base, "known": True, "rows": rows, "total": agg("", "全部", closed, reopen), "closed": closed, "reopened": reopen}
