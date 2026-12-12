"""1.4 追蹤處理／1.3 設備風險「標已處理」（2.066.24）。

一筆＝追蹤處理的一列（id 跟 v2_today.track 的列 id 同一把，例 hardware:<machine_key>、capacity:ds:<id>）。
- 標已處理：記誰、何時、備註、幾天後再看（1～30 天，預設 7）。期間內畫面預設不列，「已處理」可看。
- 到期後如果問題還在，自動回到清單（不用人去取消）；問題消失就自然不出現。
- 取消：寫 cleared_at，不刪原紀錄（稽核要看得到誰標過）。
- 只記處理狀態，不改任何資產／風險資料；台數口徑（track 的 total／high）不受影響。

2026-12-04（戰情室「每件預警都追到解決」）：**不能人工結案，要系統再檢查轉綠才算結案**。
- mode=verify（預設）「處理完，請系統再檢查」：下一次排程快照（每小時）重算追蹤清單，這一項不見了＝轉綠、結案（result=green）；
  還在＝處理後仍未轉綠（result=still），回到清單並標記。至少等 VERIFY_MIN 分鐘才判（資料要有機會更新）；「現在再檢查」按鈕不等。
- mode=observe「延遲生效，觀察中 N 天」：期間內每次再檢查不見了就結案；到期還在＝未轉綠，回到清單。
- 舊紀錄 mode 空白＝observe（原本「幾天後再看」的行為）。
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta

DEFAULT_DAYS = 7
MAX_DAYS = 30
_ID_RE = re.compile(r"^[a-z_]+:[^\s]{1,300}$")

SQL = """CREATE TABLE IF NOT EXISTS track_ack (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item TEXT NOT NULL,              -- 追蹤處理列 id
    cat TEXT,
    target TEXT,
    note TEXT,
    acked_by TEXT NOT NULL,
    acked_at TEXT NOT NULL,
    until TEXT NOT NULL,             -- YYYY-MM-DD：這一天起回到清單
    cleared_by TEXT,
    cleared_at TEXT,
    mode TEXT,                       -- verify（系統再檢查）／observe（觀察中）；NULL＝舊紀錄，當 observe
    result TEXT,                     -- green（再檢查已轉綠＝結案）／still（再檢查仍在，回到清單）
    result_at TEXT)"""
MODES = ("verify", "observe")
VERIFY_MIN = 30
SYSTEM_ACTOR = "系統再檢查"


def ensure(conn: sqlite3.Connection) -> None:
    conn.execute(SQL)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(track_ack)")}
    for c in ("mode", "result", "result_at"):
        if c not in cols:
            try:
                conn.execute(f"ALTER TABLE track_ack ADD COLUMN {c} TEXT")
            except sqlite3.OperationalError as exc:     # 兩個連線同時升級：另一邊已加好＝正常；其他錯照丟
                if "duplicate column" not in str(exc).lower():
                    raise
    conn.execute("CREATE INDEX IF NOT EXISTS ix_track_ack_item ON track_ack(item)")


def _has(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='track_ack'").fetchone() is not None


def _now() -> datetime:
    return datetime.now()


def active(conn, now: datetime | None = None) -> dict[str, dict]:
    """目前有效的標記：item → {by, at, note, until}。同一列多筆取最新。表不存在＝沒有標記（只讀，不建表）。"""
    if not _has(conn):
        return {}
    today = (now or _now()).strftime("%Y-%m-%d")
    out: dict[str, dict] = {}
    has_mode = "mode" in {r[1] for r in conn.execute("PRAGMA table_info(track_ack)")}
    sel = "mode" if has_mode else "NULL AS mode"
    for r in conn.execute(f"SELECT item, note, acked_by, acked_at, until, {sel} FROM track_ack "
                          "WHERE cleared_at IS NULL AND until > ? ORDER BY id", (today,)):
        mode = r["mode"] or "observe"
        out[r["item"]] = {"by": r["acked_by"], "at": r["acked_at"], "note": r["note"] or "", "until": r["until"], "mode": mode,
                          "mode_label": "待系統再檢查" if mode == "verify" else "觀察中"}
    return out


def still_red(conn, since_days: int = 30, now: datetime | None = None) -> dict[str, dict]:
    """最近一次處理後「系統再檢查仍未轉綠」的項目：item → {by, at, result_at}（之後又標了新的就不算）。"""
    if not _has(conn) or "result" not in {r[1] for r in conn.execute("PRAGMA table_info(track_ack)")}:
        return {}
    cut = ((now or _now()) - timedelta(days=since_days)).strftime("%Y-%m-%d %H:%M:%S")
    out: dict[str, dict] = {}
    for r in conn.execute("SELECT item, acked_by, acked_at, result, result_at FROM track_ack WHERE id IN "
                          "(SELECT MAX(id) FROM track_ack GROUP BY item)"):
        if r["result"] == "still" and (r["result_at"] or "") >= cut:
            out[r["item"]] = {"by": r["acked_by"], "at": r["acked_at"], "result_at": r["result_at"]}
    return out


def recheck(conn, current_ids: set[str], now: datetime | None = None, wait: bool = True, only: str | None = None,
            hold: set[str] | None = None) -> dict:
    """系統再檢查（不 commit）：current_ids＝剛重算出來的追蹤清單 id。
    不在清單＝轉綠，結案；verify 等滿 VERIFY_MIN 分（wait=False 不等）還在＝未轉綠；observe 到期還在＝未轉綠。
    只處理 2026-12-04 之後標的（mode 有值）；舊紀錄（mode 空白）照舊規則到期自動失效，不回頭改寫，稽核紀錄保持原樣。"""
    if not _has(conn):
        return {"green": [], "still": []}
    ensure(conn)
    now = now or _now()
    ts = now.strftime("%Y-%m-%d %H:%M:%S")
    today = now.strftime("%Y-%m-%d")
    cut = (now - timedelta(minutes=VERIFY_MIN)).strftime("%Y-%m-%d %H:%M:%S")
    green, still = [], []
    for r in conn.execute("SELECT id, item, cat, mode, acked_at, until FROM track_ack WHERE cleared_at IS NULL AND result IS NULL AND mode IS NOT NULL").fetchall():
        mode = r["mode"]
        if (only is not None and r["item"] != only) or (hold and (r["cat"] or r["item"].split(":", 1)[0]) in hold):
            continue                                    # hold＝這一類現在算不出來／沒資料：不判（不見了不代表轉綠）
        if r["item"] not in current_ids:
            green.append(r["item"])
            conn.execute("UPDATE track_ack SET result='green', result_at=?, cleared_by=?, cleared_at=? WHERE id=?", (ts, SYSTEM_ACTOR, ts, r["id"]))
        elif (mode == "verify" and (not wait or r["acked_at"] <= cut)) or (mode == "observe" and r["until"] <= today):
            still.append(r["item"])
            conn.execute("UPDATE track_ack SET result='still', result_at=?, cleared_by=?, cleared_at=? WHERE id=?", (ts, SYSTEM_ACTOR, ts, r["id"]))
    return {"green": green, "still": still}


def mark(conn, item: str, actor: str, note: str | None = None, days: int | None = None,
         cat: str | None = None, target: str | None = None, now: datetime | None = None, mode: str | None = "verify") -> dict:
    """標已處理（不 commit）。同一列已有有效標記＝蓋過（舊的寫 cleared）。
    mode=verify：等系統再檢查（until＝2 天後當保險：排程沒跑也會回到清單）；observe：觀察 days 天。"""
    item = (item or "").strip()
    if not _ID_RE.match(item):
        raise ValueError("項目代號不正確")
    mode = mode or "verify"
    if mode not in MODES:
        raise ValueError("處理方式只能是 verify 或 observe")
    d = (2 if mode == "verify" else DEFAULT_DAYS) if days in (None, "") else int(days)
    if not 1 <= d <= MAX_DAYS:
        raise ValueError(f"天數要在 1～{MAX_DAYS} 天")
    note = (note or "").strip()[:500]
    now = now or _now()
    ensure(conn)
    ts = now.strftime("%Y-%m-%d %H:%M:%S")
    conn.execute("UPDATE track_ack SET cleared_by = ?, cleared_at = ? WHERE item = ? AND cleared_at IS NULL", (actor, ts, item))
    until = (now.date() + timedelta(days=d)).isoformat()
    conn.execute("INSERT INTO track_ack (item, cat, target, note, acked_by, acked_at, until, mode) VALUES (?,?,?,?,?,?,?,?)",
                 (item, (cat or "")[:40] or None, (target or "")[:200] or None, note or None, actor, ts, until, mode))
    return {"item": item, "by": actor, "at": ts, "note": note, "until": until, "mode": mode}


def clear(conn, item: str, actor: str, now: datetime | None = None) -> int:
    """取消標記（不 commit）。回取消幾筆；0＝本來就沒有。"""
    if not _has(conn):
        return 0
    ts = (now or _now()).strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute("UPDATE track_ack SET cleared_by = ?, cleared_at = ? WHERE item = ? AND cleared_at IS NULL", (actor, ts, item))
    return cur.rowcount
