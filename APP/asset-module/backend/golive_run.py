"""新機上線在網頁按 A（NB-Q6，交辦單 W3DRD）：鎖定／解鎖、可不可以按、排隊、執行紀錄。

這一份**不含任何檢查或設定邏輯**——那些全在上線前檢查工具（golive_check）裡。這裡只管：
  · 這台現在能不能按 A（鎖定四種原因、解鎖票、名單、盤中、工單號）；
  · 把一次執行排進背景、記下誰在何時對哪台做了什麼、把工具交回的報告存起來。
真正連主機的那一段是「執行器」（executor），由呼叫端傳進來：示範執行器（不連線，結果標 simulated，**不會**拿來改鎖定狀態）
或正式執行器（golive_executor，第二批；系統設定選「正式」且工具包 golive_toolkit 備齊才用得到）。

硬規則（使用者 2026-12-04）：
  · 密碼交 PAM 之後只能檢查，不改任何設定；判斷不出來一律當已回收（鎖）。
  · 不拿存的 root 密碼去試登；這一份不保存任何密碼，密碼只在記憶體裡交給執行器。
  · 解鎖要管理員手動解、留紀錄。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
import ipaddress
import sqlite3
import threading
import time
from pathlib import Path

import db

MODULE_KEY = "golive_run"
PENDING_STATUS = "待上線"
MODES = ("a", "check")
MODE_LABEL = {"a": "A 自動設定＋檢查", "check": "只檢查"}
PW_STATES = ("set_by_golive", "changed_since", "unknown")
# 工具裁定：pass＝可以上線（GO）、check＝需確認後上線（CHECK）、fail＝不可上線（NOGO）、autofix_failed＝有自動設定失敗（結束碼 10）
VERDICTS = ("pass", "check", "fail", "autofix_failed", "gated", "unknown")   # gated＝結束碼 11：已交 PAM、只檢查沒改設定

# 鎖住原因（固定四種，畫面分開顯示）
LOCK_TEXT = {
    "pam_marked": "已標記交 PAM",
    "pw_changed": "root 密碼在工具設定之後變過",
    "pw_unknown": "無法判斷 root 密碼狀態（保守鎖住）",
    "in_use": "這台不是「待上線」",
}
# 一次執行的狀態
ACTIVE = ("queued", "running")
KEEP_AUDIT_DAYS = 3 * 365

DEFAULTS = {
    "unlock_minutes": 120,        # 解鎖票有效時間
    "login_fail_max": 3,          # 同一台連續登入失敗幾次就暫停
    "login_fail_pause_min": 30,
    "default_reboot": 1,          # A 跑完預設重開機
    "block_market_hours": 1,      # 盤中正式環境不能按 A
    "reboot_wait_min": 15,
}
SYNC = False                      # 測試用：背景工作改成同步跑
DEMO_QUEUE_SEC = 3.0              # 送出後先排隊幾秒（還沒碰主機，可取消）
DEMO_STEP_SEC = 1.5               # 示範執行器每個階段停幾秒（讓畫面看得到進度）
_PROC_START = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")   # 這個行程啟動的時間（recover_stale 用）

_LOCKS_GUARD = threading.Lock()


class Denied(Exception):
    """不能做（原因給人看）。code 給畫面決定顯示方式。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class Busy(Denied):
    pass


# ================================================================== 資料表
def ensure(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS golive_run_lock (
        asset_serial TEXT PRIMARY KEY, pam_marked INTEGER NOT NULL DEFAULT 0,
        pam_marked_by TEXT, pam_marked_at TEXT, pam_note TEXT,
        tool_pw_state TEXT, tool_pw_state_at TEXT, tool_pw_job_id INTEGER)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS golive_run_unlock (
        id INTEGER PRIMARY KEY AUTOINCREMENT, asset_serial TEXT NOT NULL,
        granted_by TEXT NOT NULL, granted_to TEXT NOT NULL, ticket TEXT NOT NULL, reason TEXT NOT NULL,
        granted_at TEXT NOT NULL, expires_at TEXT NOT NULL, used_at TEXT, used_job_id INTEGER, revoked_at TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS golive_run_job (
        id INTEGER PRIMARY KEY AUTOINCREMENT, asset_serial TEXT NOT NULL, ip TEXT, hostname TEXT,
        mode TEXT NOT NULL, env_group TEXT, ticket TEXT, note TEXT, options_json TEXT,
        login_account TEXT, by_user TEXT, src_ip TEXT, unlock_id INTEGER,
        status TEXT NOT NULL, phase TEXT, verdict TEXT, summary_json TEXT, error_kind TEXT, error TEXT,
        simulated INTEGER NOT NULL DEFAULT 0, tool_version TEXT, tool_sha256 TEXT,
        reboot INTEGER NOT NULL DEFAULT 0, reboot_back INTEGER, cleaned INTEGER,
        report_dir TEXT, reports_json TEXT,
        queued_at TEXT NOT NULL, started_at TEXT, finished_at TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_golive_run_job_serial ON golive_run_job (asset_serial, id)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_golive_run_job_queued ON golive_run_job (queued_at)")
    # 同一台同時只會有一個排隊／執行中的工作：資料庫層再擋一次（檢核 8；多個請求同時送出時程式的鎖之外的保險）
    try:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_golive_run_job_active ON golive_run_job (asset_serial) "
                     "WHERE status IN ('queued','running')")
    except sqlite3.IntegrityError:
        pass  # 舊資料已有重複的進行中工作（只會發生在開發機）：沒有這道保險，程式端的檢查照常
    conn.execute("""CREATE TABLE IF NOT EXISTS golive_run_audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT, asset_serial TEXT,
        action TEXT NOT NULL, detail_json TEXT)""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_golive_run_audit_at ON golive_run_audit (at)")


def _begin(conn) -> None:
    """寫入前先拿寫入鎖（BEGIN IMMEDIATE）：鎖定、解鎖票、送出、收尾彼此序列化，不會讀到一半被別人改（裁判 12-06 爭議 1）。"""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")


def _ts(d: _dt.datetime) -> str:
    return d.strftime("%Y-%m-%d %H:%M:%S")


def _now(now: _dt.datetime | None = None) -> _dt.datetime:
    return now or _dt.datetime.now()


def _clean(s, n: int = 200) -> str:
    return "".join(ch for ch in str(s or "") if ch >= " " and ch != "\x7f").strip()[:n]


def audit(conn, actor: str | None, asset_serial: str | None, action: str, detail: dict | None = None,
          now: _dt.datetime | None = None) -> None:
    conn.execute("INSERT INTO golive_run_audit (at, actor, asset_serial, action, detail_json) VALUES (?,?,?,?,?)",
                 (_ts(_now(now)), actor, asset_serial, action, json.dumps(detail or {}, ensure_ascii=False, default=str)))


# ================================================================== 設定（全部在設定頁改，不用設定檔）
def get_config(conn) -> dict:
    out = dict(DEFAULTS)
    for k in DEFAULTS:
        raw = db.get_setting(conn, f"{MODULE_KEY}.{k}")
        if raw is not None:
            try:
                out[k] = int(raw)
            except ValueError:
                pass
    try:
        ops = json.loads(db.get_setting(conn, f"{MODULE_KEY}.operators") or "[]")
    except ValueError:
        ops = []
    out["operators"] = sorted({str(x).strip() for x in ops if str(x).strip()})
    out["supported_os"] = supported_os(conn)
    out["executor_mode"] = executor_mode(conn)
    return out


_LIMITS = {"unlock_minutes": (10, 240), "login_fail_max": (1, 10), "login_fail_pause_min": (5, 240),
           "default_reboot": (0, 1), "block_market_hours": (0, 1), "reboot_wait_min": (3, 60)}


def _validate_config(changes) -> dict:
    """先整份檢查型別與範圍，全部過了才寫（不會改一半）。"""
    if not isinstance(changes, dict):
        raise Denied("bad_value", "設定格式不對")
    out = {}
    for k, v in changes.items():
        if k == "operators":
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise Denied("bad_value", "可操作人員要是帳號清單")
            out[k] = sorted({_clean(x, 64) for x in v if _clean(x, 64)})
        elif k == "supported_os":
            if not isinstance(v, dict) or not all(isinstance(vs, list) for vs in v.values()):
                raise Denied("bad_value", "支援版本清單格式不對")
            new = {}
            for fam, vs in v.items():
                fam = str(fam).strip().lower()
                if fam not in FAMILIES:
                    raise Denied("bad_value", f"不認得的發行版：{fam}（只能是 {'、'.join(FAMILIES)}）")
                if not all(isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= 99 for x in vs):
                    raise Denied("bad_value", f"{fam} 的版本要是 1～99 的整數")
                new[fam] = sorted(set(vs))
            out[k] = new
        elif k == "executor_mode":
            if v not in EXECUTOR_MODES:
                raise Denied("bad_value", "執行器只能是示範（demo）或正式（real）")
            out[k] = v
        elif k in _LIMITS:
            if isinstance(v, bool) or not isinstance(v, (int, str)):
                raise Denied("bad_value", f"{k} 要是數字")
            try:
                iv = int(v)
            except ValueError:
                raise Denied("bad_value", f"{k} 要是數字") from None
            lo, hi = _LIMITS[k]
            if not lo <= iv <= hi:
                raise Denied("bad_value", f"{k} 要在 {lo}～{hi} 之間")
            out[k] = iv
        else:
            raise Denied("bad_key", f"沒有這個設定：{k}")
    return out


def set_config(conn, changes: dict, actor: str, now: _dt.datetime | None = None) -> dict:
    """改設定（只有管理員；路由層把關）。每一項異動都留紀錄（改前、改後）。整份先驗，失敗不寫任何一項。"""
    ensure(conn)
    clean = _validate_config(changes)
    before = get_config(conn)
    if clean.get("executor_mode") == "real" and before["executor_mode"] != "real":
        import golive_toolkit
        if not golive_toolkit.ready(conn):
            raise Denied("toolkit_not_ready", "工具包還沒備齊（選單、主程式、正式與測試設定檔都要已啟用），不能切到正式執行器")
    try:
        for k, v in clean.items():
            if k == "executor_mode":
                if v != before["executor_mode"]:
                    db.set_setting(conn, f"{MODULE_KEY}.executor_mode", v, commit=False)
                    audit(conn, actor, None, "config_change", {"key": k, "before": before[k], "after": v}, now)
            elif k == "operators":
                if v != before["operators"]:
                    db.set_setting(conn, f"{MODULE_KEY}.operators", json.dumps(v, ensure_ascii=False), commit=False)
                    audit(conn, actor, None, "config_operators",
                          {"added": sorted(set(v) - set(before["operators"])),
                           "removed": sorted(set(before["operators"]) - set(v))}, now)
            elif k == "supported_os":
                if v != before["supported_os"]:
                    db.set_setting(conn, f"{MODULE_KEY}.supported_os", json.dumps(v), commit=False)
                    audit(conn, actor, None, "config_change", {"key": k, "before": before["supported_os"], "after": v}, now)
            elif v != before[k]:
                db.set_setting(conn, f"{MODULE_KEY}.{k}", str(v), commit=False)
                audit(conn, actor, None, "config_change", {"key": k, "before": before[k], "after": v}, now)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return get_config(conn)


def enabled(conn) -> bool:
    r = conn.execute("SELECT enabled FROM feature_flags WHERE module_key = ?", (MODULE_KEY,)).fetchone()
    return bool(r and r[0])


# ================================================================== 這台是什麼
def _asset(conn, asset_serial: str) -> dict:
    r = conn.execute("SELECT * FROM hardware WHERE asset_serial = ?", (asset_serial,)).fetchone()
    if r is None:
        raise Denied("not_found", "找不到這台資產")
    return dict(r)


def _platform(asset: dict) -> str:
    import os_class
    return os_class.classify_row(asset)


# 工具適用的發行版與大版號（golive_check v1.6.18 檔頭「適用」＋使用者 2026-12-04：「RHEL 10 在支援列當中」）。
# 清單在設定頁可改（supported_os）。
DEFAULT_SUPPORTED_OS = {"rhel": [8, 9, 10], "debian": [10, 11, 12], "ubuntu": [20, 22, 24]}
_OS_PATTERNS = (
    ("rhel", re.compile(r"(?:red\s*hat|rhel|rocky|alma\s*linux|almalinux|centos|oracle\s*linux)\D{0,40}?(?<!\d)(\d{1,2})(?!\d)(?:\.\d+)?", re.I)),
    ("ubuntu", re.compile(r"ubuntu\D{0,20}?(?<!\d)(\d{2})(?!\d)(?:\.\d+)?", re.I)),
    ("debian", re.compile(r"debian\D{0,20}?(?<!\d)(\d{1,2})(?!\d)", re.I)),
    ("sles", re.compile(r"(?:suse|sles)\D{0,30}?(?<!\d)(\d{2})(?!\d)", re.I)),
)
FAMILIES = ("rhel", "debian", "ubuntu", "sles")


def os_info(os_text: str | None) -> dict:
    """從資產登記的作業系統文字拆出發行版家族與大版號。拆不出來就是 None——不猜。
    這只是送出前的第一道；真正改設定前，執行器還要連上去讀主機自己的版本再核對一次。"""
    t = os_text or ""
    # 「64-bit」「x86_64」這類是架構不是版本，先拿掉免得被當成版號（檢核 13；拆不出來＝不能按 A，保守）
    t_ver = re.sub(r"x86[_-]64|\(?\b(?:32|64)[- ]?bit\)?|aarch64|ppc64(?:le)?", " ", t, flags=re.I)
    for fam, pat in _OS_PATTERNS:
        m = pat.search(t_ver)
        if m:
            return {"family": fam, "major": int(m.group(1)), "text": t.strip()}
    return {"family": None, "major": None, "text": t.strip()}


def supported_os(conn) -> dict:
    try:
        raw = json.loads(db.get_setting(conn, f"{MODULE_KEY}.supported_os") or "null")
    except ValueError:
        raw = None
    if not isinstance(raw, dict):
        return {k: list(v) for k, v in DEFAULT_SUPPORTED_OS.items()}
    return {str(k): sorted({int(x) for x in v}) for k, v in raw.items() if isinstance(v, list)}


def os_support(conn, asset: dict) -> dict:
    info = os_info(asset.get("os"))
    sup = supported_os(conn)
    if info["family"] is None:
        info.update(ok=False, why="登記的作業系統看不出發行版與版本")
    elif info["major"] not in sup.get(info["family"], []):
        info.update(ok=False, why=f"上線工具不支援這個版本（{info['text']}）")
    else:
        info.update(ok=True, why=None)
    return info


def env_group(asset: dict) -> str:
    import manage_state
    return manage_state.group_environment(asset.get("environment"))


def is_test_env(asset: dict) -> bool:
    """只有明確歸在「測試」那一組才算測試；沒填、認不得一律當正式（保守）。"""
    return env_group(asset) == "測試"


# ================================================================== 鎖定
def lock_state(conn, asset_serial: str, user: str | None = None, now: _dt.datetime | None = None) -> dict:
    """這台的 A 現在有沒有鎖、為什麼。user 有給就順便看他手上有沒有還有效的解鎖票。"""
    ensure(conn)
    asset = _asset(conn, asset_serial)
    row = conn.execute("SELECT * FROM golive_run_lock WHERE asset_serial = ?", (asset_serial,)).fetchone()
    row = dict(row) if row else {}
    reasons = []
    pw = row.get("tool_pw_state")
    if row.get("pam_marked"):
        reasons.append({"code": "pam_marked", "by": row.get("pam_marked_by"), "at": row.get("pam_marked_at")})
    if pw == "changed_since":
        reasons.append({"code": "pw_changed", "by": None, "at": row.get("tool_pw_state_at")})
    elif pw and pw != "set_by_golive":                      # unknown 或認不得的值一律當判斷不出（保守鎖）
        reasons.append({"code": "pw_unknown", "by": None, "at": row.get("tool_pw_state_at")})
    if (asset.get("asset_status") or "") != PENDING_STATUS:
        reasons.append({"code": "in_use", "by": None, "at": None})
    for r in reasons:
        r["text"] = LOCK_TEXT[r["code"]]
    code = reasons[0]["code"] if reasons else None
    who = reasons[0]["by"] if reasons else None
    at = reasons[0]["at"] if reasons else None
    out = {"locked": code is not None, "code": code, "text": LOCK_TEXT.get(code) if code else None,
           "by": who, "at": at, "note": row.get("pam_note") if code == "pam_marked" else None,
           "tool_pw_state": row.get("tool_pw_state"), "tool_pw_state_at": row.get("tool_pw_state_at"),
           "asset_status": asset.get("asset_status"), "unlock": None, "reasons": reasons}
    if code and user:
        t = _valid_unlock(conn, asset_serial, user, _now(now))
        if t:
            out["unlock"] = {"id": t["id"], "expires_at": t["expires_at"], "ticket": t["ticket"],
                             "granted_by": t["granted_by"]}
    return out


def mark_pam(conn, asset_serial: str, actor: str, note: str = "", now: _dt.datetime | None = None) -> dict:
    """標記「已交 PAM」＝鎖 A。重複標不出錯（維持第一次的人與時間）。未用的解鎖票一併作廢。"""
    ensure(conn)
    _asset(conn, asset_serial)
    n = _ts(_now(now))
    _begin(conn)
    cur = conn.execute("SELECT pam_marked FROM golive_run_lock WHERE asset_serial = ?", (asset_serial,)).fetchone()
    if cur and cur[0]:
        _void_pending(conn, asset_serial, n, actor, "pam_mark_again")
        conn.commit()
        return lock_state(conn, asset_serial)
    conn.execute("INSERT INTO golive_run_lock (asset_serial, pam_marked, pam_marked_by, pam_marked_at, pam_note) "
                 "VALUES (?,1,?,?,?) ON CONFLICT(asset_serial) DO UPDATE SET pam_marked = 1, "
                 "pam_marked_by = excluded.pam_marked_by, pam_marked_at = excluded.pam_marked_at, pam_note = excluded.pam_note",
                 (asset_serial, actor, n, _clean(note) or None))
    _void_pending(conn, asset_serial, n, actor, "pam_mark")
    audit(conn, actor, asset_serial, "pam_mark", {"note": _clean(note)}, now)
    conn.commit()
    return lock_state(conn, asset_serial)


def _void_pending(conn, asset_serial: str, n: str, actor: str | None, why: str) -> None:
    """這台變成鎖住時：沒用掉的解鎖票作廢、還在排隊的 A 取消（還沒碰主機）。"""
    conn.execute("UPDATE golive_run_unlock SET revoked_at = ? WHERE asset_serial = ? AND used_at IS NULL AND revoked_at IS NULL",
                 (n, asset_serial))
    ids = [r[0] for r in conn.execute("SELECT id FROM golive_run_job WHERE asset_serial = ? AND status = 'queued' AND mode = 'a'",
                                      (asset_serial,))]
    for jid in ids:
        conn.execute("UPDATE golive_run_job SET status = 'cancelled', phase = '已取消（這台被鎖住）', finished_at = ? "
                     "WHERE id = ? AND status = 'queued'", (n, jid))
        audit(conn, actor, asset_serial, "cancel", {"job_id": jid, "why": why})


def _valid_unlock(conn, asset_serial: str, user: str, now: _dt.datetime):
    return conn.execute("SELECT * FROM golive_run_unlock WHERE asset_serial = ? AND granted_to = ? AND used_at IS NULL "
                        "AND revoked_at IS NULL AND expires_at > ? ORDER BY id DESC LIMIT 1",
                        (asset_serial, user, _ts(now))).fetchone()


def grant_unlock(conn, asset_serial: str, admin: str, granted_to: str, ticket: str, reason: str,
                 now: _dt.datetime | None = None) -> dict:
    """管理員開一張解鎖票：單次、限時、綁工單與指定的人。**不改鎖定狀態本身**——票用掉或過期，這台照樣是鎖的。"""
    ensure(conn)
    _asset(conn, asset_serial)
    ticket, reason, granted_to = _clean(ticket, 64), _clean(reason), _clean(granted_to, 64)
    if not ticket:
        raise Denied("need_ticket", "解鎖一定要填工單號")
    if len(reason) < 4:
        raise Denied("need_reason", "解鎖一定要寫原因")
    if not granted_to:
        raise Denied("need_user", "要指定給誰用")
    _begin(conn)
    st = lock_state(conn, asset_serial)
    cfg = get_config(conn)
    if not st["locked"] or granted_to not in cfg["operators"]:
        conn.rollback()
        if not st["locked"]:
            raise Denied("not_locked", "這台沒有鎖，不用解鎖")
        raise Denied("not_operator", f"{granted_to} 不在可操作人員名單上")
    n = _now(now)
    conn.execute("UPDATE golive_run_unlock SET revoked_at = ? WHERE asset_serial = ? AND used_at IS NULL AND revoked_at IS NULL",
                 (_ts(n), asset_serial))
    exp = n + _dt.timedelta(minutes=cfg["unlock_minutes"])
    cur = conn.execute("INSERT INTO golive_run_unlock (asset_serial, granted_by, granted_to, ticket, reason, granted_at, expires_at) "
                       "VALUES (?,?,?,?,?,?,?)", (asset_serial, admin, granted_to, ticket, reason, _ts(n), _ts(exp)))
    audit(conn, admin, asset_serial, "unlock_grant",
          {"id": cur.lastrowid, "to": granted_to, "ticket": ticket, "reason": reason, "expires_at": _ts(exp),
           "lock_code": st["code"]}, now)
    conn.commit()
    return {"id": cur.lastrowid, "expires_at": _ts(exp)}


def revoke_unlock(conn, unlock_id: int, admin: str, now: _dt.datetime | None = None) -> bool:
    ensure(conn)
    _begin(conn)
    r = conn.execute("SELECT asset_serial FROM golive_run_unlock WHERE id = ?", (unlock_id,)).fetchone()
    cur = conn.execute("UPDATE golive_run_unlock SET revoked_at = ? WHERE id = ? AND used_at IS NULL AND revoked_at IS NULL",
                       (_ts(_now(now)), unlock_id))
    if not cur.rowcount:                               # 已用掉／已撤銷／不存在：照實回「沒撤到」
        conn.rollback()
        return False
    audit(conn, admin, r[0], "unlock_revoke", {"id": unlock_id}, now)
    conn.commit()
    return True


# ================================================================== 能不能按
def _login_paused(conn, asset_serial: str, ip: str, cfg: dict, now: _dt.datetime) -> str | None:
    """同一台（資產或位址）最近連續登入失敗達上限 → 暫停一段時間（不讓這裡變成試密碼的工具）。回傳可再試的時間或 None。
    只算真的去登入過的工作：取消、中斷、示範都不算，不能用「送出再取消」把次數歸零（檢核 1）。"""
    rows = conn.execute("SELECT error_kind, finished_at FROM golive_run_job WHERE (asset_serial = ? OR TRIM(ip) = ?) "
                        "AND status IN ('ok','failed') AND simulated = 0 AND finished_at IS NOT NULL "
                        "ORDER BY id DESC LIMIT ?", (asset_serial, ip, cfg["login_fail_max"])).fetchall()
    if len(rows) < cfg["login_fail_max"] or any(r[0] != "login" for r in rows):
        return None
    until = _dt.datetime.strptime(rows[0][1], "%Y-%m-%d %H:%M:%S") + _dt.timedelta(minutes=cfg["login_fail_pause_min"])
    return _ts(until) if until > now else None


def _check_ip(ip: str) -> str:
    """登記的位址要是單一、可以連的主機位址（檢核 4：防止把 127.0.0.1、169.254.x、參數字串送進連線）。"""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        raise Denied("bad_ip", f"登記的位址不是單一 IP（{ip[:40]}），不連線") from None
    if a.is_loopback or a.is_link_local or a.is_multicast or a.is_unspecified or a.is_reserved:
        raise Denied("bad_ip", f"登記的位址 {ip} 不是可連的主機位址，不連線")
    return str(a)


#: R8（P4d）：判斷出錯／判不出來另一個代碼——不是 VMware。前端照 message 顯示（GoliveRun.vue 讀 detail.message／why），
#: 不認得這個代碼也會顯示後端的白話原因；_golive_denied 不認得的代碼一律 400。
VMWARE_UNKNOWN_CODE = "vmware_unknown"
#: W-FIX-U136（3）：疑似設備（作業系統只寫泛稱）——不是 VMware、也不是判不出來
APPLIANCE_SUSPECT_CODE = "appliance_suspect"
#: R8（P2）：鎖外看到的登記跟鎖內不一樣——不放行、不寫入
CHANGED_CODE = "changed"
CHANGED_WHY = "登記在送出過程中有變動，請重新送出"


def _vmware_denied(refused) -> "Denied":
    if refused[0] == "vmware":
        return Denied("vmware", "VMware 設備不連線執行（只能透過 vCenter 取得資訊）")
    if refused[0] == "appliance":
        return Denied(APPLIANCE_SUSPECT_CODE, refused[1])
    return Denied(VMWARE_UNKNOWN_CODE, refused[1])


def _snapshot(row) -> tuple | None:
    """R8（P2）：鎖外判斷時看到的登記（有沒有這筆、位址、主機名、作業系統）。"""
    if row is None:
        return None
    r = dict(row)
    return tuple(str(r.get(k) or "") for k in ("asset_serial", "ip", "hostname", "os"))


def check_allowed(conn, asset_serial: str, mode: str, user: str, ticket: str = "", note: str = "",
                  now: _dt.datetime | None = None, market_hours: bool | None = None, preview: bool = False,
                  resolve: bool | str = True) -> dict:
    """可不可以對這台做這件事。不可以就丟 Denied（code＋白話原因）；可以回 {asset, env_group, unlock_id}。
    送出時跟畫面顯示按鈕時走同一支（畫面不可以自己再判一次）。
    resolve：交給 vmware_connect_refusal。submit 在全域鎖內用 "cached"（R8 P2：只用鎖外同一個 judge_scope 查過的名稱與位址，不另外查）。"""
    ensure(conn)
    n = _now(now)
    if mode not in MODES:
        raise Denied("bad_mode", "不認得的動作")
    if not enabled(conn):
        raise Denied("disabled", "這個功能還沒開啟（管理員在系統設定開）")
    asset = _asset(conn, asset_serial)
    if executor_mode(conn) == "real":
        if mode == "check":
            raise Denied("check_not_ready", "只檢查尚未接上（主程式的呼叫參數還沒跟工具端確認）")
        import golive_toolkit
        if not golive_toolkit.ready(conn):
            raise Denied("toolkit_not_ready", "正式執行器的工具包還沒備齊（請管理員到系統設定上傳並啟用）")
    plat = _platform(asset)
    if plat == "虛擬化平台":
        raise Denied("vmware", "VMware 設備不連線執行（只能透過 vCenter 取得資訊）")
    # W-B122-BE-R6（守門測試抓到）：上面只看這一筆的分類；同一位址另一筆是 ESXi、vCenter 名單上有這台也要擋，
    # 判斷出錯一律不連線（跟組態檢核、收集帳號探測同一支）
    import onboard_eligibility

    _vm = onboard_eligibility.vmware_connect_refusal(conn, row=asset, resolve=resolve)
    if _vm is not None:
        raise _vmware_denied(_vm)
    if plat != "Linux":
        raise Denied("not_linux", f"第一版只支援 Linux（這台是 {plat}）")
    if not (asset.get("ip") or "").strip():
        raise Denied("no_ip", "這台沒有登記位址")
    ip = _check_ip((asset.get("ip") or "").strip())
    cfg = get_config(conn)
    if user not in cfg["operators"]:
        raise Denied("not_operator", "你不在可操作人員名單上（請管理員在系統設定加入）")
    ticket, note = _clean(ticket, 64), _clean(note)
    test_env = is_test_env(asset)
    unlock_id = None
    osi = os_support(conn, asset)
    if mode == "a" and not osi["ok"]:
        raise Denied("os_unsupported", f"{osi['why']}，不能自動設定（可以只檢查）")
    if mode == "a":
        st = lock_state(conn, asset_serial, user, n)
        if st["locked"]:
            if not st["unlock"]:
                raise Denied("locked", f"A 已鎖住：{st['text']}。只能檢查；要解鎖請找管理員。")
            # 解鎖票綁工單：送出的工單號要跟開票時的一樣（檢核 2）
            if not preview and ticket != st["unlock"]["ticket"]:
                raise Denied("unlock_ticket", f"這次解鎖是給工單 {st['unlock']['ticket']} 用的，工單號要一樣")
            unlock_id = st["unlock"]["id"]
        # 同一個位址還登記在別的現役資產上（不是待上線）→ 不按 A，免得用一筆測試資產繞過正式機的護欄（檢核 4）
        import lifecycle
        others = [r for r in conn.execute("SELECT asset_serial, asset_status FROM hardware WHERE TRIM(ip) = ? AND asset_serial <> ?",
                                          (ip, asset_serial)).fetchall()
                  if (r[1] or "").strip() not in lifecycle.RETIRED_STATUS]
        for o in others:
            oa = _asset(conn, o[0])
            if (o[1] or "") != PENDING_STATUS or lock_state(conn, o[0])["locked"] or not is_test_env(oa):
                raise Denied("ip_shared", f"這個位址也登記在資產 {o[0]}（{o[1] or '狀態未填'}、{env_group(oa) or '環境未填'}），"
                                          "不能按 A；請先確認資產登記")
        if not test_env and not ticket:
            raise Denied("need_ticket", "正式環境按 A 一定要填工單號")
        if not ticket and len(note) < 2:
            raise Denied("need_ticket", "請填工單號或測試備註")
        if market_hours is None:
            import quiet_window
            market_hours = quiet_window.is_market_hours(conn, n)
        if market_hours and not test_env and cfg["block_market_hours"]:
            raise Denied("market_hours", "盤中時段，正式環境不能按 A（收盤後再做，或改用只檢查）")
    elif not ticket and len(note) < 2:
        raise Denied("need_ticket", "請填工單號或備註")
    # 同一台（資產或位址）同時只一個。不設時間窗：上個行程留下的由 recover_stale 收（路由在讀狀態與送出前呼叫），
    # 這個行程的工作要等它真的結束（檢核 8）
    busy = conn.execute("SELECT by_user, queued_at FROM golive_run_job WHERE (asset_serial = ? OR TRIM(ip) = ?) "
                        "AND status IN ('queued','running')", (asset_serial, ip)).fetchone()
    if busy:
        raise Busy("busy", f"{busy[0] or '有人'} 正在對這台執行（{busy[1]} 開始）")
    paused = _login_paused(conn, asset_serial, ip, cfg, n)
    if paused:
        raise Denied("login_paused", f"這台連續登入失敗 {cfg['login_fail_max']} 次，暫停到 {paused}")
    return {"asset": asset, "env_group": env_group(asset), "test_env": test_env, "unlock_id": unlock_id, "config": cfg,
            "os": osi}


def buttons(conn, asset_serial: str, user: str, now: _dt.datetime | None = None,
            market_hours: bool | None = None) -> dict:
    """畫面用：兩顆按鈕各自能不能按、不能按的原因；外加鎖定狀態。"""
    out = {"lock": None, "a": {"ok": True}, "check": {"ok": True}}
    try:
        out["lock"] = lock_state(conn, asset_serial, user, now)
    except Denied as e:
        return {"lock": None, "a": {"ok": False, "code": e.code, "why": e.message},
                "check": {"ok": False, "code": e.code, "why": e.message}}
    import onboard_eligibility

    with onboard_eligibility.judge_scope():     # R7 M-2：兩顆按鈕同一台，VMware 判斷（含名稱解析）只做一次
        for mode in MODES:
            try:
                # 工單號在表單才填，這裡先帶一個佔位值，只看其他條件
                check_allowed(conn, asset_serial, mode, user, ticket="-", now=now, market_hours=market_hours, preview=True)
            except Denied as e:
                out[mode] = {"ok": False, "code": e.code, "why": e.message}
    return out


# ================================================================== 排隊與執行
def submit(conn, asset_serial: str, mode: str, user: str, *, ticket: str = "", note: str = "",
           options: dict | None = None, login_account: str = "root", src_ip: str | None = None,
           now: _dt.datetime | None = None, market_hours: bool | None = None) -> int:
    """排一個工作。密碼**不經過這裡**（不落地）；由呼叫端直接交給 run_job。同一台同時只會有一個。"""
    ensure(conn)
    # R7 M-2：VMware 判斷要做名稱正反解（查不到時一次可能等好幾秒）——放在全域鎖與 BEGIN IMMEDIATE **之外**先做；
    # 鎖內的 check_allowed 只比登記與名單（resolve=False），不做名稱解析，不會讓別人的送出跟著卡住。
    # R8（P2）：鎖外留下當時看到的登記快照；鎖內重讀，跟快照不一樣（含原本沒有、現在有）就不放行、不寫入。
    # 一樣的話鎖內仍不做名稱查詢，但鎖外查到的名稱與位址（同一個 judge_scope）照樣拿去比鎖內讀到的名單與登記（resolve="cached"）。
    import onboard_eligibility

    with onboard_eligibility.judge_scope():
        row = conn.execute("SELECT * FROM hardware WHERE asset_serial = ?", (asset_serial,)).fetchone()
        snap = _snapshot(row)
        pre = onboard_eligibility.vmware_connect_refusal(conn, row=row) if row is not None else None
        if pre is not None:
            raise _vmware_denied(pre)
        with _LOCKS_GUARD:
            _begin(conn)
            try:
                row2 = conn.execute("SELECT * FROM hardware WHERE asset_serial = ?", (asset_serial,)).fetchone()
                if _snapshot(row2) != snap and not (snap is None and row2 is None):
                    raise Denied(CHANGED_CODE, CHANGED_WHY)
                ok = check_allowed(conn, asset_serial, mode, user, ticket, note, now, market_hours, resolve="cached")
            except Exception:
                conn.rollback()
                raise
            return _submit_locked(conn, asset_serial, mode, user, ok, ticket, note, options, login_account, src_ip, now)


def _submit_locked(conn, asset_serial, mode, user, ok, ticket, note, options, login_account, src_ip, now) -> int:
    """submit 的寫入段（已在 _LOCKS_GUARD 與 BEGIN IMMEDIATE 之內、check_allowed 已過）。"""
    n = _now(now)
    asset, opts = ok["asset"], dict(options or {})
    if mode == "check":
        opts["reboot"] = False                      # 只檢查不重開機、不改設定
    elif "reboot" not in opts:
        opts["reboot"] = bool(ok["config"]["default_reboot"])
    try:
        cur = conn.execute(
        "INSERT INTO golive_run_job (asset_serial, ip, hostname, mode, env_group, ticket, note, options_json, "
        "login_account, by_user, src_ip, unlock_id, status, phase, reboot, queued_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (asset_serial, asset.get("ip"), asset.get("hostname"), mode, ok["env_group"], _clean(ticket, 64) or None,
         _clean(note) or None, json.dumps(opts, ensure_ascii=False), _clean(login_account, 64) or "root",
         user, src_ip, ok["unlock_id"], "queued", "排隊中", 1 if opts.get("reboot") else 0, _ts(n)))
    except sqlite3.IntegrityError:
        conn.rollback()
        raise Busy("busy", "有人正在對這台執行") from None
    job_id = cur.lastrowid
    if ok["unlock_id"]:
        u = conn.execute("UPDATE golive_run_unlock SET used_at = ?, used_job_id = ? WHERE id = ? AND used_at IS NULL "
                         "AND revoked_at IS NULL AND expires_at > ?", (_ts(n), job_id, ok["unlock_id"], _ts(n)))
        if u.rowcount != 1:                              # 同時被撤銷或過期（檢核 6）
            conn.rollback()
            raise Denied("locked", "解鎖票剛被撤銷或已過期，A 仍鎖住")
    audit(conn, user, asset_serial, "submit",
          {"job_id": job_id, "mode": mode, "ticket": _clean(ticket, 64), "reboot": bool(opts.get("reboot")),
           "unlock_id": ok["unlock_id"], "login_account": _clean(login_account, 64) or "root", "src_ip": src_ip}, now)
    conn.commit()
    return job_id


def set_phase(conn, job_id: int, phase: str) -> None:
    """進度回報。用自己的短連線寫（執行器從別的執行緒回報也不會撞到共用連線，裁判 12-06 爭議 3）；
    寫不進去只少一次進度顯示，不可以打斷執行器（打斷會讓主機上的工具檔沒清，檢核 10）。"""
    c = None
    try:
        path = next((r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main" and r[2]), None)
    except sqlite3.Error:
        path = None
    try:
        c = db.get_connection(Path(path)) if path else conn
        c.execute("UPDATE golive_run_job SET phase = ? WHERE id = ? AND status = 'running'", (_clean(phase, 80), job_id))
        c.commit()
    except sqlite3.Error as exc:
        try:
            c.rollback() if c is not None else None
        except sqlite3.Error:
            pass  # 連線已壞：下面已印出原因，進度少一筆不影響執行
        print(f"[golive_run] 進度寫入失敗（不影響執行）：job {job_id} {exc}")
    finally:
        if c is not None and c is not conn:
            c.close()


def cancel(conn, job_id: int, user: str, now: _dt.datetime | None = None) -> bool:
    """只有還在排隊（還沒開始改設定）的可以取消。"""
    cur = conn.execute("UPDATE golive_run_job SET status = 'cancelled', phase = '已取消', finished_at = ? "
                       "WHERE id = ? AND status = 'queued'", (_ts(_now(now)), job_id))
    if cur.rowcount:
        r = conn.execute("SELECT asset_serial FROM golive_run_job WHERE id = ?", (job_id,)).fetchone()
        audit(conn, user, r[0], "cancel", {"job_id": job_id}, now)
    conn.commit()
    return bool(cur.rowcount)


def report_root() -> Path:
    return db.get_db_path().parent / "golive_reports"


_WIN_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
REPORT_MAX_FILES = 20
REPORT_MAX_FILE = 20 * 1024 * 1024        # 單檔 20 MB
REPORT_MAX_TOTAL = 50 * 1024 * 1024       # 一次工作合計 50 MB


def _safe_name(name: str) -> str:
    base = Path(str(name).replace("\\", "/")).name
    keep = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in base)[:120].lstrip(".")
    if keep.split(".")[0].lower() in _WIN_RESERVED:
        keep = "_" + keep
    return keep or "report"


def _mask(text, secrets_values: list[str]) -> str:
    """錯誤訊息寫進資料庫前把這次的密碼遮掉（例外訊息、工具 stderr 可能夾帶，檢核 5）。"""
    t = str(text or "")
    for v in sorted({x for x in secrets_values if x}, key=len, reverse=True):     # 長的先遮（檢核 14）
        t = t.replace(v, "＊＊＊")
    return t


def _recheck_before_start(conn, job: dict) -> str | None:
    """排隊到真的開始之間情況可能變了（被標記交 PAM、移出名單、進盤中）：A 開始前再看一次，不行就不碰主機（檢核 6）。"""
    if job["mode"] != "a":
        return None
    try:
        st = lock_state(conn, job["asset_serial"])
        if st["locked"] and not job.get("unlock_id"):
            return f"開始前這台被鎖住：{st['text']}"
        cfg = get_config(conn)
        if job.get("by_user") not in cfg["operators"]:
            return "開始前送出的人已不在可操作人員名單上"
        if cfg["block_market_hours"] and job.get("env_group") != "測試":
            import quiet_window
            if quiet_window.is_market_hours(conn):
                return "開始前進入盤中時段，正式環境不按 A"
    except Exception as exc:  # noqa: BLE001 —— 判斷不出來就不開始（保守）
        import logging
        logging.getLogger("golive_run").warning("開始前的檢查出錯，沒有執行：工作=%s 例外=%s: %s", job.get("id"), type(exc).__name__, exc)
        return "開始前的檢查出錯，沒有執行；請稍後再試"
    return None


def run_job(conn, job_id: int, executor, secrets: dict | None = None, now_fn=None) -> dict:
    """跑一個排隊中的工作。executor(job, secrets, progress) → 結果 dict：
      ok（工具有沒有跑完）、verdict（VERDICTS：pass／check／fail／autofix_failed／unknown）、summary（各狀態件數等）、
      root_pw_state、reports {檔名: bytes}、tool_version、tool_sha256、cleaned、reboot_back、simulated、
      失敗時 error_kind（login／connect／identity／busy／toolkit／args／not_ready／tool／timeout）＋error。
      正式執行器（golive_executor）回傳前已自己遮罩密碼與設定檔秘密值；這裡再遮一次登入密碼。
    secrets 只存在這次呼叫的記憶體裡，結束（含失敗）就清掉；任何欄位都不寫進資料庫。
    執行器必須自己有逾時（真的執行器接上時做；示範執行器不連線）。"""
    now_fn = now_fn or _dt.datetime.now
    secrets = secrets if secrets is not None else {}
    sv = [str(v) for v in secrets.values() if v]
    job = None
    try:
        cur = conn.execute("UPDATE golive_run_job SET status = 'running', phase = '連線中', started_at = ? "
                           "WHERE id = ? AND status = 'queued'", (_ts(now_fn()), job_id))
        conn.commit()
        if not cur.rowcount:
            raise Denied("not_queued", "這個工作不是排隊中")
        job = dict(conn.execute("SELECT * FROM golive_run_job WHERE id = ?", (job_id,)).fetchone())
        job["options"] = json.loads(job.get("options_json") or "{}")
        why = _recheck_before_start(conn, job)
        if why:
            res = {"ok": False, "error_kind": "precheck", "error": why}
        else:
            try:
                res = executor(job, secrets, lambda p: set_phase(conn, job_id, p)) or {}
            except Exception as exc:  # noqa: BLE001 —— 執行器壞掉也要留紀錄，不可以讓工作卡在「執行中」
                res = {"ok": False, "error_kind": "tool", "error": f"{type(exc).__name__}: {exc}"}
    finally:
        for k in list(secrets):
            secrets[k] = None
        secrets.clear()
    try:
        return _finish(conn, job, job_id, res, sv, now_fn)
    except Exception as exc:  # noqa: BLE001 —— 收尾出錯（磁碟滿、資料庫鎖住）也要收斂成失敗，不可卡在執行中（檢核 7）
        try:
            conn.rollback()
            conn.execute("UPDATE golive_run_job SET status = 'failed', phase = '失敗', error_kind = 'store', error = ?, "
                         "finished_at = ? WHERE id = ? AND status = 'running'",
                         (_clean(_mask(f"收回結果時出錯：{type(exc).__name__}: {exc}", sv), 500), _ts(now_fn()), job_id))
            conn.commit()
        except sqlite3.Error as exc2:
            print(f"[golive_run] 工作 {job_id} 收尾失敗，留給 recover_stale：{type(exc2).__name__}")
        return get_job(conn, job_id)
    finally:
        sv.clear()


def _finish(conn, job: dict, job_id: int, res: dict, sv: list[str], now_fn) -> dict:
    simulated = bool(res.get("simulated"))
    _begin(conn)
    files = {}
    rdir = None
    if res.get("reports"):
        rdir = report_root() / f"{job_id:06d}"
        rdir.mkdir(parents=True, exist_ok=True)
        total = 0
        for name, blob in list(res["reports"].items())[:REPORT_MAX_FILES]:
            fn = _safe_name(name)
            if fn in files:
                continue                                   # 檔名清理後撞名：留第一份
            data = blob if isinstance(blob, (bytes, bytearray)) else str(blob).encode("utf-8")
            if len(data) > REPORT_MAX_FILE or total + len(data) > REPORT_MAX_TOTAL:
                continue                                   # 超過上限不存（不讓一台主機塞爆伺服器磁碟）
            (rdir / fn).write_bytes(data)
            files[fn] = len(data)
            total += len(data)
    ok = bool(res.get("ok"))
    verdict = res.get("verdict") if ok else None
    if ok and verdict not in VERDICTS:
        verdict = "unknown"                               # 工具沒講清楚 → 無法判斷，不當通過
    err_kind = None if ok else (res.get("error_kind") or "tool")
    conn.execute(
        "UPDATE golive_run_job SET status = ?, phase = ?, verdict = ?, summary_json = ?, error_kind = ?, error = ?, "
        "simulated = ?, tool_version = ?, tool_sha256 = ?, reboot_back = ?, cleaned = ?, report_dir = ?, reports_json = ?, "
        "finished_at = ? WHERE id = ? AND status = 'running'",
        ("ok" if ok else "failed",
         ("完成，但有警告" if (res.get("summary") or {}).get("warnings") else "完成") if ok else "失敗", verdict,
         _mask(json.dumps(res.get("summary") or {}, ensure_ascii=False, default=str), sv),
         err_kind, None if ok else _clean(_mask(res.get("error"), sv), 1000),
         1 if simulated else 0, _clean(res.get("tool_version"), 80) or None, _clean(res.get("tool_sha256"), 80) or None,
         None if res.get("reboot_back") is None else int(bool(res["reboot_back"])),
         None if res.get("cleaned") is None else int(bool(res["cleaned"])),
         str(rdir) if rdir else None, json.dumps(files, ensure_ascii=False), _ts(now_fn()), job_id))
    # 工具回報的 root 密碼狀態 → 鎖定依據（檢核 3）。示範結果不算。
    #   · 真的跑完卻沒回報或值認不得 → unknown（判斷不出一律當鎖）；
    #   · 用解鎖票跑的，不可以把原本「變過／判斷不出」降回「工具設定的」（票不改鎖定本身，跑完要重交 PAM）；
    #   · 變成鎖住時，沒用掉的解鎖票作廢、排隊中的 A 取消；只接受比目前紀錄新的工作回報。
    #   · 工具已開始執行後才失敗（逾時、連不回、結果檔不對…）→ 不知道它改到哪裡、root 密碼可能已改 → 一律 unknown（鎖，檢核二輪 2）。
    tool_started_fail = not ok and bool(res.get("tool_started"))
    if not simulated and (ok or tool_started_fail):
        state = res.get("root_pw_state") if ok else "unknown"
        state = state if state in PW_STATES else "unknown"
        cur = conn.execute("SELECT tool_pw_state, tool_pw_job_id FROM golive_run_lock WHERE asset_serial = ?",
                           (job["asset_serial"],)).fetchone()
        old_state, old_job = (cur[0], cur[1]) if cur else (None, None)
        if job.get("unlock_id") and state == "set_by_golive" and old_state in ("changed_since", "unknown"):
            state = old_state
        if old_job is None or job_id > old_job:
            conn.execute("INSERT INTO golive_run_lock (asset_serial, tool_pw_state, tool_pw_state_at, tool_pw_job_id) VALUES (?,?,?,?) "
                         "ON CONFLICT(asset_serial) DO UPDATE SET tool_pw_state = excluded.tool_pw_state, "
                         "tool_pw_state_at = excluded.tool_pw_state_at, tool_pw_job_id = excluded.tool_pw_job_id",
                         (job["asset_serial"], state, _ts(now_fn()), job_id))
            if state != "set_by_golive":
                _void_pending(conn, job["asset_serial"], _ts(now_fn()), None, f"root_pw_state={state}")
    audit(conn, job.get("by_user"), job["asset_serial"], "finish",
          {"job_id": job_id, "mode": job["mode"], "status": "ok" if ok else "failed", "verdict": verdict,
           "error_kind": err_kind, "simulated": simulated,
           "cleaned": res.get("cleaned"), "used_unlock": job.get("unlock_id"),
           "tool_started": bool(res.get("tool_started"))}, now_fn())
    conn.commit()
    return get_job(conn, job_id)


def spawn(job_id: int, executor, secrets: dict | None = None, db_path=None, queue_sec: float | None = None) -> None:
    """背景跑（瀏覽器關掉也照跑）。自己開一條連線。
    開始前先等 queue_sec 秒（排隊中＝還沒碰主機，這段時間可以取消）；等完已被取消就什麼都不做。
    注意：工作只在這個行程的記憶體裡跑；多個 worker（WEB_CONCURRENCY>1）時排隊與「同一台只能一個」只在單一行程內成立。"""
    wait = DEMO_QUEUE_SEC if queue_sec is None else queue_sec

    def work():
        c = None
        try:
            if wait and not SYNC:
                time.sleep(wait)
            c = db.get_connection(db_path)
            run_job(c, job_id, executor, secrets)
        except Denied:
            pass  # 等待期間被取消（不再是排隊中）＝正常結束；密碼已在 run_job 的 finally 清掉
        except Exception as exc:  # noqa: BLE001 —— 背景執行緒不可以默默死掉：印出來，工作留給 recover_stale 收
            print(f"[golive_run] 工作 {job_id} 背景執行失敗：{type(exc).__name__}")   # 不印例外內容（可能夾帶密碼，檢核二輪 9）
        finally:
            if secrets:
                secrets.clear()
            if c is not None:
                c.close()
    if SYNC:
        work()
        return
    threading.Thread(target=work, daemon=True, name=f"golive-run-{job_id}").start()


def recover_after_restart(conn, now: _dt.datetime | None = None) -> int:
    """服務重啟：密碼只在記憶體，排隊中／執行中的都接不回去 → 標「中斷」，讓人重新送（不自動重跑）。"""
    ensure(conn)
    cur = conn.execute("UPDATE golive_run_job SET status = 'interrupted', phase = '服務重啟，已中斷', error_kind = 'interrupted', "
                       "finished_at = ? WHERE status IN ('queued','running')", (_ts(_now(now)),))
    conn.commit()
    return cur.rowcount


def recover_stale(conn) -> int:
    """這個行程啟動前就排進去、還標著排隊中／執行中的工作＝上一個行程留下的（密碼只在記憶體，接不回去）→ 標中斷並留紀錄。
    讀狀態與送出前都會呼叫，不用改服務啟動流程；只會動「比這個行程還早」的工作，不會誤收這個行程正在跑的。"""
    ensure(conn)
    rows = conn.execute("SELECT id, asset_serial, by_user FROM golive_run_job WHERE status IN ('queued','running') AND queued_at < ?",
                        (_PROC_START,)).fetchall()
    for r in rows:
        cur = conn.execute("UPDATE golive_run_job SET status = 'interrupted', phase = '服務重啟，已中斷', error_kind = 'interrupted', "
                           "finished_at = ? WHERE id = ? AND status IN ('queued','running')", (_ts(_now()), r[0]))
        if cur.rowcount:
            audit(conn, None, r[1], "interrupted", {"job_id": r[0], "by": r[2]})
    if rows:
        conn.commit()
    return len(rows)


# ================================================================== 讀
def _job_row(r) -> dict:
    d = dict(r)
    d["options"] = json.loads(d.pop("options_json") or "{}")
    d["summary"] = json.loads(d.pop("summary_json") or "{}")
    d["reports"] = json.loads(d.pop("reports_json") or "{}")
    d.pop("report_dir", None)
    d["mode_label"] = MODE_LABEL.get(d["mode"], d["mode"])
    return d


def get_job(conn, job_id: int) -> dict | None:
    ensure(conn)
    r = conn.execute("SELECT * FROM golive_run_job WHERE id = ?", (job_id,)).fetchone()
    return _job_row(r) if r else None


def list_jobs(conn, asset_serial: str | None = None, month: str | None = None, limit: int = 500) -> list[dict]:
    """執行紀錄（新的在前）。month＝'YYYY-MM'。"""
    ensure(conn)
    sql, args = "SELECT * FROM golive_run_job WHERE 1=1", []
    if asset_serial:
        sql += " AND asset_serial = ?"
        args.append(asset_serial)
    if month:
        sql += " AND substr(queued_at, 1, 7) = ?"
        args.append(month)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(max(1, min(int(limit), 5000)))
    return [_job_row(r) for r in conn.execute(sql, args).fetchall()]


def list_audit(conn, asset_serial: str | None = None, month: str | None = None, limit: int = 500) -> list[dict]:
    """鎖定與設定異動紀錄（標記、解鎖、撤銷、改設定、送出、完成）。"""
    ensure(conn)
    sql, args = "SELECT * FROM golive_run_audit WHERE 1=1", []
    if asset_serial:
        sql += " AND asset_serial = ?"
        args.append(asset_serial)
    if month:
        sql += " AND substr(at, 1, 7) = ?"
        args.append(month)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(max(1, min(int(limit), 5000)))
    out = []
    for r in conn.execute(sql, args).fetchall():
        d = dict(r)
        d["detail"] = json.loads(d.pop("detail_json") or "{}")
        out.append(d)
    return out


def report_path(conn, job_id: int, name: str) -> Path | None:
    """報告檔的實際位置；只認這個工作登記過的檔名（擋路徑穿越）。"""
    r = conn.execute("SELECT report_dir, reports_json FROM golive_run_job WHERE id = ?", (job_id,)).fetchone()
    if not r or not r[0]:
        return None
    if name not in json.loads(r[1] or "{}"):
        return None
    p = Path(r[0]) / name
    return p if p.is_file() else None


# ================================================================== 示範執行器（工具介面定案前用）
def demo_executor(job: dict, secrets: dict, progress) -> dict:
    """**不連任何主機**。只為了讓畫面、排隊、紀錄先走得通；結果標 simulated，不會影響鎖定。
    階段照真的流程排（重開機前先收回報告、清掉工具檔；重開機後只確認主機回來、不再登入）。"""
    reboot = bool(job.get("options", {}).get("reboot"))
    steps = ["核對主機身分（示範）", "放工具（示範）", "執行工具（示範）", "收回報告（示範）", "清除主機上的工具檔（示範）"]
    if reboot:
        steps += ["主機重開機中，斷線是正常的（示範）", "等主機開機回來（示範）"]
    for p in steps:
        progress(p)
        if DEMO_STEP_SEC and not SYNC:
            time.sleep(DEMO_STEP_SEC)
    counts = {"pass": 41, "fail": 2, "autofix_failed": 0, "skipped": 3, "unknown": 1}
    opts = job.get("options") or {}
    result = {"schema": 1, "simulated": True, "verdict": "fail", "counts": counts, "mode": job["mode"],
              "hostname_target": opts.get("hostname"), "ip": job.get("ip"), "tool_version": "示範"}
    rj = json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")
    html_body = ("<!doctype html><meta charset='utf-8'><title>示範報告</title>"
                 "<h1>示範結果（沒有連線到主機）</h1><p>動作：" + _html_escape(MODE_LABEL.get(job["mode"], "")) +
                 "</p><p>主機：" + _html_escape(f"{job.get('hostname') or ''} {job.get('ip') or ''}") + "</p>")
    rh = html_body.encode("utf-8")
    sums = "".join(f"{hashlib.sha256(b).hexdigest()}  {n}\n" for n, b in (("report.html", rh), ("result.json", rj)))
    return {"ok": True, "simulated": True, "verdict": "fail", "summary": {"counts": counts},
            "reports": {"report.html": rh, "result.json": rj, "SHA256SUMS": sums.encode("utf-8")},
            "tool_version": "示範", "cleaned": True, "reboot_back": True if reboot else None}


def _html_escape(s: str) -> str:
    import html
    return html.escape(str(s or ""))


# 現在接的是哪一個執行器（第二批起由系統設定決定：demo＝示範、不連線；real＝正式，要有已啟用的工具包才能選）。
# 畫面一律用 executor_mode(conn) 照實標示。沒有資料庫連線時（舊呼叫）回預設 EXECUTOR_MODE。
EXECUTOR_MODE = "demo"
EXECUTOR_MODES = ("demo", "real")


def executor_mode(conn=None) -> str:
    if conn is None:
        return EXECUTOR_MODE
    v = db.get_setting(conn, f"{MODULE_KEY}.executor_mode")
    return v if v in EXECUTOR_MODES else EXECUTOR_MODE


def get_executor(conn=None, mode: str | None = None, snapshot: dict | None = None):
    """拿這一次要用的執行器。mode／snapshot 由送出那一支傳進來：模式只讀一次、驗過檢查碼的那一份快照就是執行器用的那一份
    （檢核 11）。沒傳就自己讀。正式執行器工具包沒備齊丟 Denied（不排隊）。"""
    mode = mode or executor_mode(conn)
    if mode == "demo":
        return demo_executor
    import golive_executor
    import golive_toolkit
    if snapshot is None:
        if not golive_toolkit.ready(conn):
            raise Denied("toolkit_not_ready", "正式執行器的工具包還沒備齊（請管理員到系統設定上傳並啟用）")
        snapshot = golive_toolkit.snapshot(conn)
    cfg = get_config(conn)
    return golive_executor.make(snapshot, {"supported_os": cfg["supported_os"], "reboot_wait_min": cfg["reboot_wait_min"]})
