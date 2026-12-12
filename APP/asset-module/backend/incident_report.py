"""事故檢查報告（上傳看）：同仁在主機上跑獨立工具（AIX：aix_check.ksh；Linux：linux_check.sh，2.097.0 起），把產出的 .json 上傳到主機頁。

2026-12-05 使用者定案（Claude＋Antigravity 討論 A 題）：
- 工具先獨立開發到九成五，戰情室不另寫判讀；第一步＝「上傳報告看」，不在正式機放任何東西、不連線。
- 判讀在前端用釘版的同一份規則（frontend/lib/aixJudge.js、linuxJudge.js，來源 AI_note/tools/{aix,linux}_check/judge.js）。
- 只收 .json，不收 .html（不 iframe 目標機產出的網頁）。
- 存之前遮掉指令列與輸出裡的密碼／權杖（工具的 -m 只遮 IP 不夠）。
- 只給管理員；上傳留紀錄；超過保存天數自動清掉。

這支只讀寫自己的表（incident_report），不碰其他正式資料。
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timedelta

MAX_BYTES = 20 * 1024 * 1024          # 工具每支輸出上限 512KB～2MB、約 80 支：20MB 夠用
KEEP_DAYS_KEY = "incident_report_keep_days"
KEEP_DAYS_DEFAULT = 180
SCHEMAS = ("aix_check/", "linux_check/")

# 遮蔽（2026-12-05 檢核 1、2 點改寫）：只遮值、留下 key，讓人知道那裡原本有東西。
# 鍵名前面不加 \b：DB_PASSWORD=、keyStorePassword=、access_token= 這種前面黏著字的也要遮；
# 刻意不收 pass、pwd、auth 這種短字（pwd: /home、--auth --verbose 會誤遮）。
_SECRET_KEYS = r"(?:password|passwd|passphrase|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|credential)"
_PATTERNS = [
    # key=value／key: value／"key": "value"（JSON、YAML、properties）；值是 - 開頭的不算（--token --verbose）
    re.compile(r"(?i)([A-Za-z0-9_.\-]*" + _SECRET_KEYS + r"[A-Za-z0-9_]*\"?\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|(?!-)[^\s,;&\"'}]+)"),
    # --password xxx、-Dtoken xxx（旗標後面空一格接值；值不能是另一個旗標）
    re.compile(r"(?i)(--?[A-Za-z0-9_.]*" + _SECRET_KEYS + r"[A-Za-z0-9_]*\s+)(\"[^\"]*\"|'[^']*'|(?!-)[^\s\"']+)"),
    re.compile(r"(?i)(\bAuthorization:\s*(?:Bearer|Basic)\s+)(\S+)"),
    re.compile(r"(?i)(\b(?:Bearer|Basic)\s+)([A-Za-z0-9+/=._\-]{12,})"),
    re.compile(r"(?i)(://[^/\s:@]+:)([^@\s/]+)(@)"),                                   # 網址裡的 user:password@
    re.compile(r"(?i)(\b(?:sqlplus|sqlldr|exp|imp|expdp|impdp|rman)\s+[^\s/@]+/)([^\s@]+)(@?)"),   # Oracle user/pass@sid
    re.compile(r"(?i)(\b(?:mysql|mysqladmin|mysqldump)\b[^\n]*?\s-p)([^\s-]\S*)"),      # mysql -pXXXX（只在 mysql 語境）
    re.compile(r"(?i)(\b[a-z]*pass\s+-p\s*)(\S+)"),                               # 名稱結尾 pass 的密碼代填工具 -p 值
    re.compile(r"(-----BEGIN [A-Z ]*PRIVATE KEY-----)[\s\S]*?(-----END [A-Z ]*PRIVATE KEY-----)"),
]
MASK = "＊＊＊"


class ReportError(ValueError):
    pass


_READY: set[str] = set()   # 已建過表的資料庫檔（每個行程每個庫只檢查一次；裁判 12-05：讀路徑不要每次跑 DDL＋commit）


def ensure_table(conn: sqlite3.Connection) -> None:
    try:
        key = str(conn.execute("PRAGMA database_list").fetchone()[2] or ":memory:")
    except sqlite3.Error:
        key = ""
    if key and key != ":memory:" and key in _READY:
        try:   # 只讀檢查（備份還原後表可能不見）：不跑 DDL、不 commit
            # 連新欄一起查：線上還原舊備份（不重啟服務）後表還在但少欄，要重跑 _ensure 補欄（2.106.0 審查 1）
            conn.execute("SELECT stored_sha256 FROM incident_report LIMIT 0")
            return
        except sqlite3.OperationalError:
            _READY.discard(key)
    _ensure(conn)
    if key:
        _READY.add(key)


def _ensure(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS incident_report (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            machine_key TEXT NOT NULL,
            host TEXT, schema_name TEXT, tool_version TEXT, rule_version TEXT, is_root INTEGER,
            incident_date TEXT, incident_start TEXT, incident_end TEXT, run_start TEXT, run_user TEXT,
            items INTEGER, size_bytes INTEGER, sha256 TEXT, masked_n INTEGER,
            file_name TEXT, body BLOB NOT NULL,
            uploaded_by TEXT, uploaded_at TEXT NOT NULL)""")
    # 2.106.0（U5 檢核 3）：sha256＝上傳原檔（遮蔽前）的雜湊，對得上主機上那份檔；stored_sha256＝實際存進庫的
    # JSON（遮蔽後、壓縮前）的雜湊，事後拿庫存內容重算驗真。舊資料沒有這欄＝NULL（畫面寫「舊報告沒有」）。
    if "stored_sha256" not in {r[1] for r in conn.execute("PRAGMA table_info(incident_report)")}:
        conn.execute("ALTER TABLE incident_report ADD COLUMN stored_sha256 TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_incident_report_mkey ON incident_report(machine_key, uploaded_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_incident_report_at ON incident_report(uploaded_at)")
    conn.commit()


def mask_secrets(s: str) -> tuple[str, int]:
    """回 (遮好的字串, 遮了幾處)。"""
    if not isinstance(s, str) or not s:
        return s, 0
    n = 0
    for p in _PATTERNS:
        def _rep(m: re.Match) -> str:
            nonlocal n
            n += 1
            g = m.groups()
            if p.pattern.startswith("(-----BEGIN"):
                return g[0] + MASK + g[1]
            return g[0] + MASK + (g[2] if len(g) > 2 else "")
        s = p.sub(_rep, s)
    return s, n


def _mask_all(v, depth: int = 0) -> tuple[object, int]:
    """報告裡所有字串欄位都遮（不只 items 的 out／cmd）。"""
    if depth > 20:
        raise ReportError("報告結構太深，不像工具產出的檔")
    if isinstance(v, str):
        return mask_secrets(v)
    if isinstance(v, list):
        out, n = [], 0
        for x in v:
            y, k = _mask_all(x, depth + 1)
            out.append(y); n += k
        return out, n
    if isinstance(v, dict):
        out, n = {}, 0
        for kk, x in v.items():
            y, k = _mask_all(x, depth + 1)
            out[kk] = y; n += k
        return out, n
    return v, 0


def parse(raw: bytes) -> tuple[dict, int]:
    """驗格式＋遮蔽。回 (報告 dict, 遮了幾處)。格式不對丟 ReportError（訊息給人看）。"""
    if not raw:
        raise ReportError("檔案是空的")
    if len(raw) > MAX_BYTES:
        raise ReportError(f"檔案太大（上限 {MAX_BYTES // 1024 // 1024}MB）")
    try:
        d = json.loads(raw.decode("utf-8-sig"))           # Windows 存過的檔可能帶 BOM
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ReportError("不是工具產出的 .json（讀不出 JSON）；請上傳 aix_check_／linux_check_<主機>_<時間>.json，不是 .html") from exc
    if not isinstance(d, dict) or not str(d.get("schema", "")).startswith(SCHEMAS):
        raise ReportError("不是事故檢查工具的報告（schema 不對）")
    items = d.get("items")
    if not isinstance(items, list) or not items or not all(isinstance(x, dict) and "id" in x for x in items):
        raise ReportError("報告裡沒有指令結果（items）")
    for k in ("incident", "run"):
        if d.get(k) is not None and not isinstance(d.get(k), dict):
            raise ReportError(f"報告欄位 {k} 格式不對")
    d, total = _mask_all(d)
    return d, total


def keep_days(conn: sqlite3.Connection) -> int:
    try:
        r = conn.execute("SELECT value FROM app_settings WHERE key = ?", (KEEP_DAYS_KEY,)).fetchone()
        v = int(r["value"]) if r else KEEP_DAYS_DEFAULT
    except (sqlite3.Error, ValueError, TypeError):
        v = KEEP_DAYS_DEFAULT
    return max(7, min(v, 3650))


def _cut(conn: sqlite3.Connection, now: datetime | None = None) -> str:
    return ((now or datetime.now()) - timedelta(days=keep_days(conn))).strftime("%Y-%m-%d %H:%M:%S")


def purge(conn: sqlite3.Connection, now: datetime | None = None) -> int:
    n = conn.execute("DELETE FROM incident_report WHERE uploaded_at < ?", (_cut(conn, now),)).rowcount
    conn.commit()
    return n


def save(conn: sqlite3.Connection, machine_key: str, raw: bytes, file_name: str, by: str | None) -> dict:
    mk = (machine_key or "").strip()
    if not mk or len(mk) > 200:
        raise ReportError("缺少主機")
    d, masked = parse(raw)
    # 序列化、壓縮、雜湊都在開寫入交易之前做完（檢核 4：20MB 壓縮期間不佔住全站寫鎖）
    plain = json.dumps(d, ensure_ascii=False).encode("utf-8")
    body = gzip.compress(plain)
    digest = hashlib.sha256(raw).hexdigest()
    stored = hashlib.sha256(plain).hexdigest()
    ensure_table(conn)
    purge(conn)
    inc, run = d.get("incident") or {}, d.get("run") or {}
    s = lambda v, n=64: str(v)[:n] if v is not None else None  # noqa: E731
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        """INSERT INTO incident_report (machine_key, host, schema_name, tool_version, rule_version, is_root,
             incident_date, incident_start, incident_end, run_start, run_user, items, size_bytes, sha256, masked_n,
             file_name, body, uploaded_by, uploaded_at, stored_sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (mk, s(d.get("host")), s(d.get("schema")), s(d.get("tool_version")), s(d.get("rule_version")),
         1 if d.get("is_root") is True else 0 if d.get("is_root") is False else None,
         s(inc.get("date"), 8), s(inc.get("start"), 5), s(inc.get("end"), 5), s(run.get("start")), s(run.get("user")),
         len(d["items"]), len(raw), digest, masked,
         s((file_name or "").split("/")[-1].split("\\")[-1], 200), body, by, now, stored))
    conn.commit()
    return {"id": cur.lastrowid, "masked": masked, "host": d.get("host"), "items": len(d["items"]), "stored_sha256": stored}


_LIST_COLS = ("id, machine_key, host, schema_name, tool_version, rule_version, is_root, incident_date, incident_start, "
              "incident_end, run_start, run_user, items, size_bytes, sha256, masked_n, file_name, uploaded_by, uploaded_at, "
              "stored_sha256")


def list_for(conn: sqlite3.Connection, machine_key: str) -> list[dict]:
    ensure_table(conn)
    return [dict(r) for r in conn.execute(
        f"SELECT {_LIST_COLS} FROM incident_report WHERE machine_key = ? AND uploaded_at >= ? "
        "ORDER BY uploaded_at DESC, id DESC LIMIT 100", ((machine_key or "").strip(), _cut(conn)))]


def get(conn: sqlite3.Connection, rid: int) -> dict | None:
    ensure_table(conn)
    r = conn.execute(f"SELECT {_LIST_COLS}, body FROM incident_report WHERE id = ? AND uploaded_at >= ?",
                     (rid, _cut(conn))).fetchone()   # 過了保存天數就當不存在（就算還沒被清）
    if not r:
        return None
    out = dict(r)
    plain = gzip.decompress(out.pop("body"))
    # 每次讀都拿庫存內容重算一次：None＝舊報告沒記、True／False＝對得上／對不上（被改過）
    out["stored_ok"] = None if not out.get("stored_sha256") else hashlib.sha256(plain).hexdigest() == out["stored_sha256"]
    out["report"] = json.loads(plain.decode("utf-8"))
    return out


def delete(conn: sqlite3.Connection, rid: int) -> dict | None:
    """刪一份（傳錯台、發現沒遮乾淨）。回被刪那份的摘要（給稽核），沒有就回 None。"""
    ensure_table(conn)
    r = conn.execute("SELECT id, machine_key, host, file_name, uploaded_by, uploaded_at FROM incident_report WHERE id = ?",
                     (rid,)).fetchone()
    if not r:
        return None
    conn.execute("DELETE FROM incident_report WHERE id = ?", (rid,))
    conn.commit()
    return dict(r)
