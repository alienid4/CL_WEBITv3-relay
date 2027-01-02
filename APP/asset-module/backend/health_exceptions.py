"""完整健檢的「已知例外」登記（U12，2026-12-06 使用者＋Antigravity 討論定案）。

使用者原本想要「第二次跟第一次一樣就自動忽略」；討論後改成**人工登記、會到期、會失效**：
- 只有「失敗的服務」可以登記。CPU／記憶體／磁碟／時間同步／DNS／核心錯誤是紅線，鎖住不能登記。
- 必填原因＋歸屬（哪個專案或負責人）；到期 30 或 90 天，沒有永久。
- 主機重灌（/etc/machine-id 變了）或到期 → 自動失效，重新列回異常。
- 健檢結果與日誌照舊**不存**；這裡只存登記本身（誰、何時、哪台、哪個服務、為什麼）。
- 撤銷不刪資料，只記撤銷人與時間（稽核要查得到曾經忽略過什麼）。
- 主機燈號不因登記而變綠：登記只影響報告怎麼排（已知例外收合）。
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import sqlite3

KINDS = ("failed_unit",)            # 只開放這一類；其他類別一律拒絕（紅線）
DAYS_ALLOWED = (30, 90)
MAX_TEXT = 200
# systemd unit 名：字母數字與 @ . _ - : \ ，結尾是 .service／.timer 等類型
_UNIT_RE = re.compile(r"^[A-Za-z0-9@._:\\-]{1,255}\.(service|socket|timer|mount|path|target|swap|scope|slice|automount|device)$")
_MID_RE = re.compile(r"^[0-9a-f]{32}$")

_READY: set[str] = set()


class ExceptionError(ValueError):
    pass


def ensure_table(conn: sqlite3.Connection) -> None:
    try:
        key = str(conn.execute("PRAGMA database_list").fetchone()[2] or ":memory:")
    except sqlite3.Error:
        key = ""
    if key and key != ":memory:" and key in _READY:
        try:   # 兩張表都要在（備份還原後可能不見）
            conn.execute("SELECT 1 FROM health_exception LIMIT 0")
            conn.execute("SELECT 1 FROM health_failed_hist LIMIT 0")
            return
        except sqlite3.OperationalError:
            _READY.discard(key)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS health_exception (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ip TEXT NOT NULL,
            machine_id TEXT,
            kind TEXT NOT NULL,
            target TEXT NOT NULL,
            reason TEXT NOT NULL,
            owner TEXT NOT NULL,
            expire_at TEXT NOT NULL,
            created_by TEXT, created_at TEXT NOT NULL,
            removed_by TEXT, removed_at TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_health_exception_ip ON health_exception(ip, removed_at)")
    # 同一台同一服務只能有一筆生效中的登記（檢核 7：併發登記不能留兩筆）
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_health_exception_live ON health_exception(ip, kind, target) "
                 "WHERE removed_at IS NULL")
    # 失敗服務的出現紀錄（U13）：只存服務名稱，不存日誌／證據；每台每天一筆（同一天重按覆蓋），最多留 HIST_KEEP 天
    conn.execute(
        """CREATE TABLE IF NOT EXISTS health_failed_hist (
            ip TEXT NOT NULL, day TEXT NOT NULL, machine_id TEXT, units_json TEXT NOT NULL, taken_at TEXT NOT NULL,
            PRIMARY KEY (ip, day))""")
    conn.commit()
    if key:
        _READY.add(key)


def _now() -> _dt.datetime:
    return _dt.datetime.now().replace(microsecond=0)


def _clean_text(v, name: str) -> str:
    s = " ".join(str(v or "").split())
    if not s:
        raise ExceptionError(f"{name}必填")
    if len(s) > MAX_TEXT:
        raise ExceptionError(f"{name}最多 {MAX_TEXT} 字")
    return s


def norm_machine_id(v) -> str | None:
    s = str(v or "").strip().lower()
    # 全零＝映像檔沒初始化，多台會撞同一個值，不能拿來認主機（檢核 14）
    return s if _MID_RE.match(s) and s.strip("0") else None


def services_checked(item: dict) -> bool:
    """這次服務狀態有沒有真的查到。沒查到時 failed_units 是預設的 []，不能當「沒失敗」（檢核 1）。"""
    cov = item.get("coverage") or {}
    return not any((m or {}).get("key") == "services" for m in (cov.get("missing") or []))


def add(conn: sqlite3.Connection, *, ip: str, kind: str, target: str, reason: str, owner: str,
        days: int, machine_id: str | None, by: str | None, now: _dt.datetime | None = None) -> dict:
    ensure_table(conn)
    ip = str(ip or "").strip()
    if not ip or len(ip) > 255:
        raise ExceptionError("缺主機位址")
    if kind not in KINDS:
        raise ExceptionError("這一類不能登記為已知例外（只有失敗的服務可以；資源、時間同步、DNS、核心錯誤是紅線）")
    target = str(target or "").strip()
    if not _UNIT_RE.match(target):
        raise ExceptionError("服務名稱格式不對")
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 0
    if days not in DAYS_ALLOWED:
        raise ExceptionError("到期只能選 30 或 90 天")
    reason = _clean_text(reason, "原因")
    owner = _clean_text(owner, "歸屬（專案或負責人）")
    mid = norm_machine_id(machine_id)
    if not mid:   # 沒有識別碼就無法在重灌後自動失效（檢核 2）
        raise ExceptionError("這次讀不到主機識別碼（/etc/machine-id），不能登記；請重新檢測後再試")
    now = now or _now()
    # 同一台同一服務已有生效中的登記 → 先撤銷舊的（換成新理由／新到期），避免兩筆打架
    conn.execute(
        "UPDATE health_exception SET removed_by=?, removed_at=? WHERE ip=? AND kind=? AND target=? "
        "AND removed_at IS NULL",
        (f"{by or '?'}（重新登記取代）", now.strftime("%Y-%m-%d %H:%M:%S"), ip, kind, target))
    try:
        cur = conn.execute(
            "INSERT INTO health_exception(ip, machine_id, kind, target, reason, owner, expire_at, created_by, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (ip, mid, kind, target, reason, owner,
             (now + _dt.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S"), by, now.strftime("%Y-%m-%d %H:%M:%S")))
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise ExceptionError("剛好有人同時登記了這個服務，請重新整理後再看") from exc
    conn.commit()
    return get(conn, cur.lastrowid)


def get(conn: sqlite3.Connection, xid: int) -> dict | None:
    ensure_table(conn)
    r = conn.execute("SELECT * FROM health_exception WHERE id=?", (xid,)).fetchone()
    return _row(r) if r else None


def _row(r) -> dict:
    keys = ("id", "ip", "machine_id", "kind", "target", "reason", "owner", "expire_at",
            "created_by", "created_at", "removed_by", "removed_at")
    return {k: r[i] for i, k in enumerate(keys)}


def remove(conn: sqlite3.Connection, xid: int, by: str | None, now: _dt.datetime | None = None) -> dict | None:
    """撤銷（不刪資料）。已撤銷的再撤一次回 None。"""
    ensure_table(conn)
    now = now or _now()
    cur = conn.execute("UPDATE health_exception SET removed_by=?, removed_at=? WHERE id=? AND removed_at IS NULL",
                       (by, now.strftime("%Y-%m-%d %H:%M:%S"), xid))
    conn.commit()
    return get(conn, xid) if cur.rowcount else None


def list_for(conn: sqlite3.Connection, ip: str, include_removed: bool = False) -> list[dict]:
    ensure_table(conn)
    sql = "SELECT * FROM health_exception WHERE ip=?" + ("" if include_removed else " AND removed_at IS NULL")
    return [_row(r) for r in conn.execute(sql + " ORDER BY id DESC", (ip,)).fetchall()]


def annotate(conn: sqlite3.Connection, item: dict, now: _dt.datetime | None = None) -> None:
    """把這台的登記跟這次即時結果對起來，結果放回 item["exceptions"]：
    {"known": [登記＋target 這次仍失敗], "recovered": [登記但這次沒失敗 → 提醒撤銷],
     "invalid": [到期或主機已重灌 → 不再當例外]}
    不改 overall（燈號照實）。比對失敗不影響健檢本體。
    """
    item["exceptions"] = {"known": [], "recovered": [], "invalid": []}
    if not item.get("reachable") or item.get("platform") not in ("linux", None) or not services_checked(item):
        return
    rows = list_for(conn, str(item.get("ip") or "").strip())
    if not rows:
        return
    now_s = (now or _now()).strftime("%Y-%m-%d %H:%M:%S")
    cur_mid = norm_machine_id(item.get("machine_id"))
    failed = set(item.get("failed_units") or [])
    for x in rows:
        if x["kind"] != "failed_unit":
            continue
        why = None
        if x["expire_at"] <= now_s:
            why = "已到期"
        elif not x["machine_id"] or not cur_mid:
            why = "讀不到主機識別碼，無法確認是同一台"
        elif x["machine_id"] != cur_mid:
            why = "主機已重灌或換機（識別碼不同）"
        if why:
            # 失效＋這次仍失敗 → 列回異常（invalid）；失效但這次沒失敗 → 放已恢復，讓人撤銷（檢核 4）
            item["exceptions"]["invalid" if x["target"] in failed else "recovered"].append({**x, "invalid_why": why})
        elif x["target"] in failed:
            item["exceptions"]["known"].append(x)
        else:
            item["exceptions"]["recovered"].append(x)


# ===== 失敗服務出現模式（U13，2026-12-06 使用者＋Antigravity）=====
# 只標事實，不說「建議忽略」：新出現（上次好、這次壞）、反覆（壞→好→壞）、持續（連 N 次）。
# 次數以「天」為單位（同一天連按只算一次），30 天內、同一台（識別碼相同）才算；第一次查沒有前例就不標。
HIST_KEEP = 3
HIST_DAYS = 30


def _hist_prior(conn, ip: str, mid: str | None, today: str, since: str) -> list[tuple[str, set]]:
    if not mid:                          # 認不出是哪台就不比（檢核 3：避免混到重灌前）
        return []
    rows = conn.execute(
        "SELECT day, machine_id, units_json FROM health_failed_hist WHERE ip=? AND day<? AND day>=? "
        "ORDER BY day DESC LIMIT 2", (ip, today, since)).fetchall()
    out = []
    for day, m, uj in rows:
        if m != mid:
            break
        try:
            out.append((day, set(json.loads(uj))))
        except (TypeError, ValueError):
            break
    return out                           # [(上次日期, 服務), (上上次…)]


def pattern(prior: list[tuple[str, set]], unit: str) -> dict | None:
    """標事實＋附日期（檢核 6、15）：次數是「不同天的檢查」，不是連續天數。"""
    if not prior:
        return None
    d1, s1 = prior[0]
    p1 = unit in s1
    p2 = (unit in prior[1][1]) if len(prior) > 1 else None
    if not p1:
        if p2 is True:
            return {"key": "flap", "label": "反覆（壞→好→壞）", "since": prior[1][0],
                    "detail": f"{prior[1][0]} 失敗、{d1} 正常、這次又失敗"}
        return {"key": "new", "label": "新出現", "since": d1, "detail": f"上次檢查（{d1}）正常，這次才失敗"}
    n = 2 + (1 if p2 else 0)
    first = prior[1][0] if p2 else d1
    more = "以上" if n >= 3 else ""
    return {"key": "persist", "label": f"持續（連 {n} 次{more}）", "count": n, "since": first,
            "detail": f"從 {first} 起，連續 {n} 次{more}不同天的檢查都失敗"}


def record_and_tag(conn: sqlite3.Connection, item: dict, now: _dt.datetime | None = None) -> None:
    """先拿以前的紀錄幫這次每個失敗服務標模式（item["failed_pattern"]={unit: {...}}），再把這次記下來。"""
    item["failed_pattern"] = {}
    if not item.get("reachable") or item.get("platform") not in ("linux", None) or not services_checked(item):
        return                           # 服務沒查到就不記，免得隔天誤標「新出現」（檢核 1）
    ensure_table(conn)
    ip = str(item.get("ip") or "").strip()
    now = now or _now()
    today = now.strftime("%Y-%m-%d")
    since = (now - _dt.timedelta(days=HIST_DAYS)).strftime("%Y-%m-%d")
    mid = norm_machine_id(item.get("machine_id"))
    units = sorted(set(item.get("failed_units") or []))
    prior = _hist_prior(conn, ip, mid, today, since)
    for u in units:
        t = pattern(prior, u)
        if t:
            item["failed_pattern"][u] = t
    if mid:   # 重灌：舊紀錄整批清掉
        conn.execute("DELETE FROM health_failed_hist WHERE ip=? AND machine_id IS NOT NULL AND machine_id<>?", (ip, mid))
    conn.execute("INSERT OR REPLACE INTO health_failed_hist(ip, day, machine_id, units_json, taken_at) VALUES(?,?,?,?,?)",
                 (ip, today, mid, json.dumps(units), now.strftime("%Y-%m-%d %H:%M:%S")))
    conn.execute("DELETE FROM health_failed_hist WHERE ip=? AND day<?", (ip, since))   # 逾 30 天的清掉（檢核 15）
    conn.execute("DELETE FROM health_failed_hist WHERE ip=? AND day NOT IN "
                 "(SELECT day FROM health_failed_hist WHERE ip=? ORDER BY day DESC LIMIT ?)", (ip, ip, HIST_KEEP))
    conn.commit()

