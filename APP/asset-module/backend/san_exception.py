"""G9-R13 SAN 單點例外（2.109.0，U41 批 3）：某台主機的某個單點設備，經核准「刻意設計」或「暫時容忍」。

設計：AI/設計_U41_G8HA對_G9資料新鮮度與例外_2026-12-11.md（R13＋Antigravity 檢核 7、8、9、12、13）。
- 例外不改任何判定口徑，只改呈現：單點列移到「已列例外」、高風險單點數不算它；核心系統零單點照實不算達成（另顯示含例外 N）。
- device_key 必填、逐項（不准整台空白支票）；(machine_key, device_key) 未結案唯一。
- 種類：design（刻意設計，下次覆核日 ≤365 天）／temporary（暫時容忍，工單必填，到期日 ≤180 天）。核准依據必填。
- 過期（到期日 < 今天，台灣本地日期）→ 回主清單標「例外已過期」＋要你處理；到期前 14 天＝即將到期。
- 單點已經不存在（修好了）→「待結案」，不計任何數字；主機認不回（machine_key 變了且序號也找不到）→ 孤兒。
- 寫入只有管理員（端點擋＋管理密碼關卡）；結案是軟刪除；每次異動寫稽核（改前改後全文），同一個交易。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta

KINDS = {"design": ("刻意設計", 365), "temporary": ("暫時容忍", 180)}
ONE_PATH = "只剩一條活路徑"
ONE_PATH_MAX = 30          # 只剩一條活路徑風險最高：不論種類最長 30 天（審查 1）
EXTEND_WARN = 2            # 展延 2 次以上標紅、進要你處理（審查 8）
SOON_DAYS = 14

TABLE_SQL = """CREATE TABLE IF NOT EXISTS san_exception (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    machine_key TEXT NOT NULL, serial TEXT, hostname TEXT,
    device_key TEXT NOT NULL, device_name TEXT,
    kind TEXT NOT NULL, ticket TEXT, basis TEXT NOT NULL, until TEXT NOT NULL, reason TEXT NOT NULL,
    disks_json TEXT,
    extend_count INTEGER NOT NULL DEFAULT 0,
    created_by TEXT, created_at TEXT NOT NULL, updated_by TEXT, updated_at TEXT,
    closed_by TEXT, closed_at TEXT, close_reason TEXT
)"""
AUDIT_SQL = """CREATE TABLE IF NOT EXISTS san_exception_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    exc_id INTEGER, action TEXT NOT NULL, before_json TEXT, after_json TEXT, actor TEXT, ip TEXT, at TEXT NOT NULL
)"""


class ExcError(ValueError):
    """給使用者看的拒收原因。"""


def ensure_tables(conn) -> None:
    conn.execute(TABLE_SQL)
    conn.execute(AUDIT_SQL)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_san_exception_open ON san_exception(machine_key, device_key) WHERE closed_at IS NULL")


def _has_table(conn) -> bool:
    """讀取路徑不建表（1.3／verify_numbers 可能是唯讀連線）。"""
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'san_exception'").fetchone() is not None


def _now() -> datetime:
    import san_path
    return san_path._now()          # 跟 G9 新鮮度同一個時鐘（測試可固定）


def _today() -> date:
    return _now().date()            # 221 系統時區＝台北；過期用本地日期（檢核 13）


def _stamp() -> str:
    return _now().strftime("%Y-%m-%d %H:%M:%S")


def _row(r) -> dict:
    return {k: r[k] for k in r.keys()}


def list_open(conn) -> list[dict]:
    if not _has_table(conn):
        return []
    return [_row(r) for r in conn.execute("SELECT * FROM san_exception WHERE closed_at IS NULL ORDER BY until, id")]


def audit_log(conn, limit: int = 500) -> list[dict]:
    if not _has_table(conn):
        return []
    return [_row(r) for r in conn.execute("SELECT * FROM san_exception_audit ORDER BY id DESC LIMIT ?", (limit,))]


def _audit(conn, exc_id, action, before, after, actor, ip) -> None:
    conn.execute("INSERT INTO san_exception_audit (exc_id, action, before_json, after_json, actor, ip, at) VALUES (?,?,?,?,?,?,?)",
                 (exc_id, action, json.dumps(before, ensure_ascii=False) if before else None,
                  json.dumps(after, ensure_ascii=False) if after else None, actor, ip, _stamp()))


def _validate(body: dict, device_key: str = "") -> dict:
    kind = str(body.get("kind") or "").strip()
    if kind not in KINDS:
        raise ExcError("種類只能是刻意設計或暫時容忍")
    label, max_days = KINDS[kind]
    ticket = str(body.get("ticket") or "").strip()[:100]
    basis = str(body.get("basis") or "").strip()[:200]
    reason = str(body.get("reason") or "").strip()[:500]
    try:
        until = date.fromisoformat(str(body.get("until") or "").strip())
    except ValueError as exc:
        raise ExcError("到期日格式要是 YYYY-MM-DD") from exc
    today = _today()
    if kind == "temporary" and not ticket:
        raise ExcError("暫時容忍要填工單號")
    if not basis:
        raise ExcError("要填核准依據（簽核、工單或會議文號）")
    if len(reason) < 4:
        raise ExcError("原因至少 4 個字")
    if until < today:
        raise ExcError("到期日不能早於今天")
    if device_key == ONE_PATH and max_days > ONE_PATH_MAX:
        label, max_days = f"{label}（只剩一條活路徑）", ONE_PATH_MAX
    if until > today + timedelta(days=max_days):
        raise ExcError(f"{label}最長 {max_days} 天（到 {(today + timedelta(days=max_days)).isoformat()}）")
    return {"kind": kind, "ticket": ticket or None, "basis": basis, "reason": reason, "until": until.isoformat()}


def _current_single(inv: dict) -> dict:
    """現在的單點：{(machine_key, device_key): (hostname, serial, device_name, disks)}，跟 spof() 同一份判定。"""
    import san_impact
    out = {}
    for r in san_impact.spof({**inv, "san_exceptions": []})["rows"]:
        out[(r["machine_key"], r["device"])] = (r["hostname"], r["serial"], r["name"], list(r["disks"]))
    return out


def resolve_key(e: dict, inv: dict) -> tuple[str | None, str | None]:
    """例外現在對到哪台：(machine_key, 問題)。machine_key 不在就用序號認回；在但序號不符＝換機（審查 5）。"""
    hosts = {h["machine_key"]: h for h in inv["hosts"]}
    by_serial = {s: h["machine_key"] for h in inv["hosts"] for s in h["serials"]}
    mk, ser = e["machine_key"], e.get("serial")
    if mk in hosts:
        if ser and ser not in hosts[mk]["serials"]:
            return None, "主機已換機（序號不同），請重新確認"
        return mk, None
    if ser in by_serial:
        return by_serial[ser], None                  # 改名／換 IP：用序號認回（檢核 9）
    return None, "主機已不是現役 AIX 或認不回"


def add(conn, body: dict, inv: dict, actor: str, ip: str | None) -> dict:
    """只能對「現在清單上真的有的單點」列例外（避免打錯鍵、空白支票）；存下當時涵蓋的碟（審查 1）。"""
    ensure_tables(conn)
    mk, dk = str(body.get("machine_key") or "").strip(), str(body.get("device_key") or "").strip()
    if not mk or not dk:
        raise ExcError("要指定主機與單點設備")
    v = _validate(body, dk)
    cur = _current_single(inv)
    if (mk, dk) not in cur:
        raise ExcError("這台主機現在沒有這個 SAN 單點（可能已修好，或資料已更新），請重新整理")
    host, serial, dname, disks = cur[(mk, dk)]
    # 重複檢查用「認回後」的主機比（主機改名後舊例外仍算同一個單點；審查 4）
    for e in list_open(conn):
        if e["device_key"] == dk and resolve_key(e, inv)[0] == mk:
            raise ExcError(f"這個單點已經列過例外（#{e['id']}），要延期請改那一筆")
    row = {"machine_key": mk, "serial": serial, "hostname": host, "device_key": dk, "device_name": dname, "disks": disks, **v}
    try:
        c = conn.execute("INSERT INTO san_exception (machine_key, serial, hostname, device_key, device_name, disks_json, kind, ticket, basis, "
                         "until, reason, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (mk, serial, host, dk, dname, json.dumps(disks), v["kind"], v["ticket"], v["basis"], v["until"], v["reason"],
                          actor, _stamp()))
        _audit(conn, c.lastrowid, "新增", None, row, actor, ip)
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise ExcError("這個單點已經列過例外，請重新整理") from exc
    except Exception:
        conn.rollback()
        raise
    return {"id": c.lastrowid, **row}


def edit(conn, exc_id: int, body: dict, actor: str, ip: str | None) -> dict:
    """改內容或延期；到期日往後延算一次展延（檢核 12：記次數，不准無聲無限展延）。"""
    ensure_tables(conn)
    old = conn.execute("SELECT * FROM san_exception WHERE id = ? AND closed_at IS NULL", (exc_id,)).fetchone()
    if not old:
        raise ExcError("找不到這筆例外（可能已結案）")
    v = _validate(body, old["device_key"])
    ext = old["extend_count"] + (1 if v["until"] > old["until"] else 0)
    try:
        conn.execute("UPDATE san_exception SET kind=?, ticket=?, basis=?, until=?, reason=?, extend_count=?, updated_by=?, updated_at=? WHERE id=?",
                     (v["kind"], v["ticket"], v["basis"], v["until"], v["reason"], ext, actor, _stamp(), exc_id))
        _audit(conn, exc_id, "延期" if ext > old["extend_count"] else "修改", _row(old), {**v, "extend_count": ext}, actor, ip)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"id": exc_id, **v, "extend_count": ext}


def close(conn, exc_id: int, reason: str, actor: str, ip: str | None) -> dict:
    ensure_tables(conn)
    old = conn.execute("SELECT * FROM san_exception WHERE id = ? AND closed_at IS NULL", (exc_id,)).fetchone()
    if not old:
        raise ExcError("找不到這筆例外（可能已結案）")
    why = (reason or "").strip()[:200] or "手動結案"
    try:
        conn.execute("UPDATE san_exception SET closed_by = ?, closed_at = ?, close_reason = ? WHERE id = ?", (actor, _stamp(), why, exc_id))
        _audit(conn, exc_id, "結案", _row(old), {"close_reason": why}, actor, ip)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"id": exc_id, "closed": True}


# ---------------------------------------------------------------- 套到 spof 結果（只改呈現分組）
def apply(result: dict, inv: dict, exceptions: list[dict]) -> None:
    """就地改 spof() 結果（只改呈現分組，判定與核心零單點照實）：
    rows        → 沒有有效例外的單點；例外已過期、例外範圍外的新碟也留在這裡並標 exc_state
    excepted    → 有效例外的單點（不計高風險單點數）
    exc_pending → 單點已不存在：主機收齊＝待結案（要你處理）；主機判不出或過舊＝暫無法確認（不叫人結案，審查 2）
    exc_orphan  → 主機認不回、換機、重複（要你處理）
    """
    today = _today()
    unsure = {x["machine_key"] for x in result.get("unknown") or []} | {x["machine_key"] for x in result.get("stale") or []}
    live: dict[tuple, dict] = {}
    pending, orphan = [], []
    for e in exceptions:
        mk, why = resolve_key(e, inv)
        x = {**e, "cur_key": mk, "kind_label": KINDS.get(e["kind"], (e["kind"],))[0],
             "disks": json.loads(e.get("disks_json") or "[]"), "ext_warn": (e.get("extend_count") or 0) >= EXTEND_WARN}
        if mk is None:
            orphan.append({**x, "why": why, "cat": "主機認不回"})
            continue
        if (mk, e["device_key"]) in live:              # 同一個單點兩筆（改名前後各列一筆）：第二筆不覆蓋，列出來（審查 4）
            orphan.append({**x, "why": f"跟 #{live[(mk, e['device_key'])]['id']} 重複，請結案其中一筆", "cat": "重複"})
            continue
        live[(mk, e["device_key"])] = x
    keep, excepted, seen = [], [], set()
    for r in result["rows"]:
        e = live.get((r["machine_key"], r["device"]))
        if not e:
            keep.append(r)
            continue
        seen.add((r["machine_key"], r["device"]))
        until = date.fromisoformat(e["until"])
        new = [x for x in r["disks"] if x not in e["disks"]]
        if until < today:
            keep.append({**r, "exc_state": "例外已過期", "exc": e})
        elif new:                                       # 新碟走同一個單點：不准被舊例外蓋掉（審查 1）
            keep.append({**r, "exc_state": f"例外範圍外的新碟 {len(new)} 顆", "exc": e, "new_disks": new})
        else:
            excepted.append({**r, "exc_state": "即將到期" if (until - today).days <= SOON_DAYS else "有效", "exc": e})
    for k, e in live.items():
        if k in seen:
            continue
        if k[0] in unsure:
            pending.append({**e, "why": "主機路徑判不出或資料過舊，暫無法確認單點還在不在", "cat": "暫無法確認"})
        else:
            pending.append({**e, "why": "這個單點已經不存在（可能已修好），請結案", "cat": "待結案"})
    result["rows"] = keep
    result["excepted"] = excepted
    result["exc_pending"] = pending
    result["exc_orphan"] = orphan
    result["kpi"]["high_risk"] = sum(1 for r in keep if r["severity"] == "重大")
    result["kpi"]["high_risk_all"] = result["kpi"]["high_risk"] + sum(1 for r in excepted if r["severity"] == "重大")
    result["kpi"]["excepted"] = len(excepted)
    keep_hosts = {r["machine_key"] for r in keep}
    for c in result["core"]:
        c["exc_only"] = bool(not c["ok"] and c.get("only_spof") and not (set(c.get("keys") or []) & keep_hosts))
    # 核心零單點照實（例外不算達成）；另數「只因列了例外的單點才沒達成」的套數（檢核 7）
    result["kpi"]["core_with_exc"] = sum(1 for c in result["core"] if c["exc_only"])
    in_exc = [r["exc"] for r in keep if r.get("exc")] + [r["exc"] for r in excepted]
    result["exc_todo"] = (sum(1 for r in keep if r.get("exc_state"))
                          + sum(1 for r in excepted if r["exc_state"] == "即將到期")
                          + sum(1 for p in pending if p["cat"] == "待結案") + len(orphan)
                          + sum(1 for e in in_exc if e["ext_warn"]))
