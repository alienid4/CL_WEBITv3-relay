"""弱點報告解析與逐台對照（2026-09-21 使用者：

> 「以後每一台就可以看到有修過什麼弱點了吧? 多一個弱點管理紀錄」

## 為什麼要在後端再解析一次

那支工具（public/patch）在瀏覽器裡解析 Excel，畫的是「全站看板」。
但使用者要的是**在資產詳細頁看這一台**——那就得查得動單台，也就得一筆一筆進 DB。
整包 blob 存著（patch_store）查不了單台，兩件事不衝突：blob 給工具自己還原畫面用，
這裡解析出來的列給資產頁與差異比對用。

## 比對鍵（哪兩筆算「同一個弱點」）

`Plugin ID + Host + Protocol + Port`——Nessus 的天然主鍵。
不能只用「主機＋弱點名稱」：同一台同一個弱點開在 443 與 8443 是兩回事，
併成一筆會讓「修好了幾個」直接算錯。

沒有 Plugin ID 的表（IoT、BitSight 那幾張欄位長得不一樣）**標成無法比對**，
不硬湊一個鍵。湊出來的鍵會讓差異數字看起來很漂亮但全是假的。

## 「修過什麼」怎麼判

優先用 Excel 自己的「結案狀態／結案日期」——那是人填的、有人負責的事實。
**不從批次差異反推**「這次沒看到所以修好了」：那筆弱點消失也可能是這次根本沒掃那台
（見 scan 的未涵蓋），兩者要做的事完全不同。差異比對另外走，結論分三類不是兩類。

## Host 怎麼對回資產（U140 W-C，2026-12-21：改走全站唯一的 machine_key）

以前用「IP→第一筆登記的序號」「主機名→第一筆登記的序號」（setdefault 先到先贏）：同一個 IP 對到兩台不同機器時
隨便挑一台，等於把弱點掛錯機器；而且挑到的是「某一筆登記」，那筆之後被併走就變死連結。
現在：先把每筆登記算出 machine_key（system_stats.machine_key，全站同一台只有這一把尺），
IP／主機名只用來找「候選的機器」；**候選剛好一台**（現役優先）才掛上，掛的是那台的代表序號。
**候選兩台以上不挑、不猜**，列入「對不到」並寫原因（IP 對到多台）。對不到的原因分類見 `UNMATCH_LABELS`，
`unmatched_hosts` 每個主機都附原因。

## Host 對不回資產怎麼辦

不猜、不丟掉：標成未對應並且列得出來。「這台沒有弱點」與「這台不在弱點報告裡」
是兩件事，畫面要分得出來——不分的話，一台從沒被掃過的機器會顯示成「很乾淨」。
"""
from __future__ import annotations

import io
import re
import sqlite3
from datetime import datetime

BATCH_SQL = """
CREATE TABLE IF NOT EXISTS vuln_batch (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    file_name   TEXT,
    imported_by TEXT,
    imported_at TEXT NOT NULL,
    status      TEXT NOT NULL,        -- importing / ready / failed
    rows        INTEGER DEFAULT 0,
    matched     INTEGER DEFAULT 0,
    sheets      TEXT,
    note        TEXT
)
"""

FINDING_SQL = """
CREATE TABLE IF NOT EXISTS vuln_finding (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id      INTEGER NOT NULL,
    sheet         TEXT,
    fingerprint   TEXT,               -- plugin|host|proto|port；判不出來為 NULL
    plugin_id     TEXT,
    host          TEXT,
    protocol      TEXT,
    port          TEXT,
    name          TEXT,
    severity      TEXT,
    due_date      TEXT,
    overdue       TEXT,
    unit          TEXT,
    owner         TEXT,
    closed        INTEGER DEFAULT 0,  -- 1 = 已結案
    closed_at     TEXT,
    note          TEXT,
    asset_serial  TEXT,               -- 對回資產清冊；對不到為 NULL
    match_by      TEXT                -- ip / hostname / 對不到
)
"""

#: 嚴重度：中／英／BitSight 各種寫法統一，保留原值在 severity_raw 的概念由前端處理。
_SEV = {
    "critical": "Critical", "嚴重": "Critical", "極高": "Critical",
    "high": "High", "高": "High",
    "medium": "Medium", "中": "Medium", "中等": "Medium",
    "low": "Low", "低": "Low",
    "info": "Info", "informational": "Info", "資訊": "Info",
}

#: 欄位別名。各張表欄位不同，依名稱對應而不是依位置——依位置一改欄序就全錯。
_ALIAS: dict[str, tuple[str, ...]] = {
    "plugin_id": ("plugin id", "pluginid", "plugin_id", "弱點編號", "cve"),
    "host": ("host", "主機", "主機名稱", "ip", "ip位址", "資產ip"),
    "protocol": ("protocol", "協定"),
    "port": ("port", "埠", "通訊埠"),
    "name": ("name", "弱點名稱", "弱點", "項目", "finding", "title"),
    "severity": ("severity", "risk", "嚴重度", "嚴重性", "風險等級",
                 "發現嚴重性 finding severity", "finding severity"),
    "due_date": ("修補期限", "首次展延上限", "到期日", "期限"),
    "overdue": ("逾期狀態", "逾期"),
    "unit": ("負責單位", "部門", "權責單位"),
    "owner": ("負責人", "負責人員", "處理人"),
    "closed_status": ("結案狀態", "狀態", "處理狀態"),
    "closed_at": ("結案日期", "結案時間"),
    "note": ("備註", "說明"),
}

#: 判「已結案」。先比否定詞再比肯定詞——**「未結案」裡面有「結案」**，
#: 只做子串比對會把所有未結案都判成已結案，那是「弱點都修完了」這種最危險的誤讀。
#: 2026-09-21 實測時就是這樣被抓到的。
_OPEN_WORDS = ("未結案", "尚未", "未處理", "處理中", "未修復", "open", "not closed", "pending")
_CLOSED_WORDS = ("已結案", "結案", "已修復", "完成", "closed", "resolved", "fixed")
_IPV4 = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _ensure(conn: sqlite3.Connection) -> None:
    conn.execute(BATCH_SQL)
    conn.execute(FINDING_SQL)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_vuln_finding_asset "
                 "ON vuln_finding(asset_serial, batch_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_vuln_finding_fp "
                 "ON vuln_finding(batch_id, fingerprint)")


def _norm_header(v) -> str:
    return re.sub(r"\s+", " ", str(v or "").strip().lower())


def _severity(v) -> str:
    s = str(v or "").strip()
    return _SEV.get(s.lower(), s)


def _is_closed(v) -> int:
    s = str(v or "").strip().lower()
    if not s:
        return 0                                  # 沒填不算結案，不替人填答案
    if any(w in s for w in _OPEN_WORDS):
        return 0                                  # 否定詞優先：「未結案」不是「結案」
    return 1 if any(w in s for w in _CLOSED_WORDS) else 0


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    return str(v).strip()


def _map_columns(headers: list) -> dict[str, int]:
    """欄名 → 欄位索引。找不到的欄位就是沒有，不要硬塞第一個。"""
    got: dict[str, int] = {}
    norm = [_norm_header(h) for h in headers]
    for field, names in _ALIAS.items():
        for i, h in enumerate(norm):
            if not h:
                continue
            if h in names or any(h.startswith(n) for n in names):
                got.setdefault(field, i)
                break
    return got


def parse(blob: bytes) -> list[dict]:
    """把整份 Excel 解析成一筆一筆。只讀「數字-」開頭的工作表，跟那支工具同一條規則。"""
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(blob), read_only=True, data_only=True)
    out: list[dict] = []
    for ws in wb.worksheets:
        title = str(ws.title or "")
        if not re.match(r"^\d+\s*-", title):
            continue
        rows = ws.iter_rows(values_only=True)
        try:
            headers = list(next(rows))
        except StopIteration:
            continue
        cols = _map_columns(headers)
        if "host" not in cols:
            continue                     # 連主機欄都沒有，這張表對不回資產
        for r in rows:
            host = _cell(r[cols["host"]]) if cols["host"] < len(r) else ""
            if not host:
                continue

            def g(field):
                i = cols.get(field)
                return _cell(r[i]) if i is not None and i < len(r) else ""

            plugin = g("plugin_id")
            proto, port = g("protocol"), g("port")
            # 判不出鍵就留 None——寧可標「無法比對」，也不要湊一個假的
            fp = (f"{plugin}|{host}|{proto}|{port}".lower() if plugin else None)
            out.append({
                "sheet": title, "fingerprint": fp, "plugin_id": plugin or None,
                "host": host, "protocol": proto or None, "port": port or None,
                "name": g("name") or None, "severity": _severity(g("severity")) or None,
                "due_date": g("due_date") or None, "overdue": g("overdue") or None,
                "unit": g("unit") or None, "owner": g("owner") or None,
                "closed": _is_closed(g("closed_status")), "closed_at": g("closed_at") or None,
                "note": g("note") or None,
            })
    return out


def _is_retired(status) -> bool:
    import manage_state

    return (status or "").strip() in manage_state.RETIRED_STATUS


def _asset_index(conn: sqlite3.Connection) -> dict:
    """候選索引：IP→{machine_key}、主機名→{machine_key}，以及每個 machine_key 的代表序號與是否現役。

    machine_key＝system_stats.machine_key（全站唯一一把尺）。代表序號：現役優先（退役只備查，不與現役合併），再非帳外（CIA 正本）優先，再取序號最小者
    （固定規則，同一份資料每次結果一樣）。by_asset 會再展開成同一台的全部序號，所以代表序號只決定「存哪一筆」。"""
    import manage_state
    import system_report
    import system_stats

    by_ip: dict[str, set[str]] = {}
    by_name: dict[str, set[str]] = {}
    groups: dict[str, dict] = {}
    for r in conn.execute("SELECT asset_serial, hostname, ip, asset_status FROM hardware"):
        k = system_stats.machine_key(r["hostname"], r["ip"], r["asset_serial"])
        g = groups.setdefault(k, {"serials": [], "active": False})
        ret = _is_retired(r["asset_status"])
        g["serials"].append((ret, r["asset_serial"]))
        if not ret:
            g["active"] = True
        for ip in manage_state.ips_of(r["ip"]):
            by_ip.setdefault(ip, set()).add(k)
        for nm in _name_variants(r["hostname"]):
            by_name.setdefault(nm, set()).add(k)
    # 退役放排序鍵最前面（現役優先）：與 manage_state.same_machine_serials 的分組一致——退役與現役不算同一台，
    # 代表序號若落在退役登記，by_asset／expand_to_machines 展開後現役機器頁就看不到這筆弱點（去重規則第 4 條）
    rep = {k: sorted(g["serials"], key=lambda x: (x[0], system_report.is_off_book(x[1]), x[1] or ""))[0][1]
           for k, g in groups.items()}
    return {"ip": by_ip, "name": by_name, "rep": rep, "active": {k: g["active"] for k, g in groups.items()}}


def _name_variants(host) -> list[str]:
    """主機名比對用的寫法（小寫）：原樣、去真網域、第一段。依序嘗試，先命中先用（同舊行為的涵蓋範圍）。"""
    import system_stats

    h = (host or "").strip()
    if not h:
        return []
    out: list[str] = []
    for v in (h.lower(), system_stats.strip_domain(h).lower(), h.split(".")[0].lower()):
        if v and v not in out:
            out.append(v)
    return out


def _candidates(keys: set[str] | None, idx: dict) -> list[str]:
    """候選機器：現役優先（同一個位址同時對到現役與退役，要的是現役那台）。"""
    if not keys:
        return []
    act = [k for k in keys if idx["active"].get(k)]
    return sorted(act or keys)


def _match(host: str, idx: dict) -> tuple[str | None, str]:
    """回 (代表序號, 對照方式)。候選不是剛好一台就回 (None, '對不到')；原因另用 _why_unmatched 查。"""
    h = (host or "").strip()
    if not h:
        return None, "對不到"
    if _IPV4.match(h):
        c = _candidates(idx["ip"].get(h), idx)
        return (idx["rep"][c[0]], "ip") if len(c) == 1 else (None, "對不到")
    for v in _name_variants(h):
        keys = idx["name"].get(v)
        if keys:
            c = _candidates(keys, idx)
            return (idx["rep"][c[0]], "hostname") if len(c) == 1 else (None, "對不到")
    return None, "對不到"


#: 對不到的原因分類（代碼 → 給人看的說明）。不猜：每一類都是「查得到的事實」。
UNMATCH_LABELS = {
    "empty": "主機欄是空白",
    "not_host": "不是主機位址（網址、系統名稱或群組名）",
    "ip_multi_machine": "這個 IP 在資產清冊對到 2 台以上不同機器（machine_key 不同），不自動挑",
    "name_multi_machine": "這個主機名在資產清冊對到 2 台以上不同機器（machine_key 不同），不自動挑",
    "ip_only_in_nic": "IP 不在登記的主機 IP 欄，只出現在網卡明細（asset_nic）",
    "ip_only_in_merged": "IP 只出現在已併走的登記（hardware_merged），現存登記沒有這個 IP",
    "name_only_in_merged": "主機名只出現在已併走的登記（hardware_merged），現存登記沒有這個名字",
    "now_matchable": "現在已可對到資產（匯入後清冊有更新），需重新對照才會掛上",
    "ip_not_found": "IP 不在資產清冊（清冊漏登，或弱點單寫錯）",
    "name_not_found": "主機名不在資產清冊",
}
_NOT_HOST = re.compile(r"[\s/:@]|[\u3400-\u9fff]")


def _extras(conn: sqlite3.Connection) -> dict:
    """判斷原因用的旁證：網卡明細的 IP、已併走登記的 IP／主機名（只讀）。"""
    import json as _json

    nic: set[str] = set()
    try:
        for ip, ips in conn.execute("SELECT ip, ips FROM asset_nic"):
            for v in (ip, *(str(ips or "").split(","))):
                v = (v or "").strip()
                if v:
                    nic.add(v)
    except sqlite3.OperationalError:
        pass
    m_ip: set[str] = set()
    m_name: set[str] = set()
    try:
        for (rj,) in conn.execute("SELECT row_json FROM hardware_merged"):
            try:
                d = _json.loads(rj or "{}")
            except ValueError:
                continue
            import manage_state

            m_ip.update(manage_state.ips_of(d.get("ip")))
            m_name.update(_name_variants(d.get("hostname")))
    except sqlite3.OperationalError:
        pass
    return {"nic": nic, "m_ip": m_ip, "m_name": m_name}


def _why_unmatched(host, idx: dict, ex: dict) -> str:
    h = (host or "").strip()
    if not h:
        return "empty"
    # 原因是查詢當下重算的：匯入之後清冊可能補登了，現在其實對得到——不能再說「IP 不在清冊」
    if _match(h, idx)[0]:
        return "now_matchable"
    if _IPV4.match(h):
        if len(_candidates(idx["ip"].get(h), idx)) >= 2:
            return "ip_multi_machine"
        if h in ex["nic"]:
            return "ip_only_in_nic"
        if h in ex["m_ip"]:
            return "ip_only_in_merged"
        return "ip_not_found"
    if h.lower().startswith(("http://", "https://")) or _NOT_HOST.search(h):
        return "not_host"
    for v in _name_variants(h):
        if len(_candidates(idx["name"].get(v), idx)) >= 2:
            return "name_multi_machine"
    if any(v in ex["m_name"] for v in _name_variants(h)):
        return "name_only_in_merged"
    return "name_not_found"


def import_workbook(conn: sqlite3.Connection, blob: bytes,
                    file_name: str | None = None, by: str | None = None) -> dict:
    """解析並存成一個批次。

    原子化：先寫 status='importing'，全部寫完才改 'ready'。差異比對只看 ready 的批次——
    不然匯入到一半掛掉，那半批會被當成「本週」拿去比，差異整個是錯的。
    """
    _ensure(conn)
    now = _now()
    cur = conn.execute(
        "INSERT INTO vuln_batch (file_name, imported_by, imported_at, status) VALUES (?,?,?,?)",
        (file_name, by, now, "importing"))
    batch_id = cur.lastrowid
    conn.commit()
    try:
        rows = parse(blob)
        idx = _asset_index(conn)
        matched = 0
        payload = []
        sheets = []
        unmatched_hosts_seen: dict[str, int] = {}
        for d in rows:
            serial, how = _match(d["host"], idx)
            if serial:
                matched += 1
            else:
                unmatched_hosts_seen[d["host"]] = unmatched_hosts_seen.get(d["host"], 0) + 1
            if d["sheet"] not in sheets:
                sheets.append(d["sheet"])
            payload.append((
                batch_id, d["sheet"], d["fingerprint"], d["plugin_id"], d["host"],
                d["protocol"], d["port"], d["name"], d["severity"], d["due_date"],
                d["overdue"], d["unit"], d["owner"], d["closed"], d["closed_at"],
                d["note"], serial, how))
        conn.executemany(
            "INSERT INTO vuln_finding (batch_id, sheet, fingerprint, plugin_id, host, "
            "protocol, port, name, severity, due_date, overdue, unit, owner, closed, "
            "closed_at, note, asset_serial, match_by) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", payload)
        conn.execute(
            "UPDATE vuln_batch SET status='ready', rows=?, matched=?, sheets=? WHERE id=?",
            (len(payload), matched, "、".join(sheets), batch_id))
        conn.commit()
        ex = _extras(conn)
        reasons: dict[str, dict] = {}
        for h, n in unmatched_hosts_seen.items():
            r = reasons.setdefault(_why_unmatched(h, idx, ex), {"rows": 0, "hosts": 0})
            r["rows"] += n
            r["hosts"] += 1
        return {"batch_id": batch_id, "rows": len(payload), "matched": matched,
                "unmatched": len(payload) - matched, "sheets": sheets,
                "unmatched_reasons": reasons}
    except Exception as exc:  # noqa: BLE001 - 失敗要留下痕跡，不可以裝作沒發生
        conn.execute("UPDATE vuln_batch SET status='failed', note=? WHERE id=?",
                     (str(exc)[:500], batch_id))
        conn.execute("DELETE FROM vuln_finding WHERE batch_id=?", (batch_id,))
        conn.commit()
        raise


def latest_batch(conn: sqlite3.Connection) -> dict | None:
    _ensure(conn)
    r = conn.execute(
        "SELECT * FROM vuln_batch WHERE status='ready' ORDER BY id DESC LIMIT 1").fetchone()
    return dict(r) if r else None


def batches(conn: sqlite3.Connection, limit: int = 20) -> list[dict]:
    _ensure(conn)
    return [dict(r) for r in conn.execute(
        "SELECT * FROM vuln_batch ORDER BY id DESC LIMIT ?", (limit,))]


def by_asset(conn: sqlite3.Connection, asset_serial: str) -> dict:
    """某一台的弱點：現在還沒結的、以及修過的。

    「這台沒有弱點」與「這台不在弱點報告裡」要分得出來——不分的話，
    一台從沒被掃過的機器會顯示成很乾淨，那是最危險的誤讀。
    """
    _ensure(conn)
    b = latest_batch(conn)
    if not b:
        return {"has_report": False, "batch": None, "open": [], "closed": [],
                "in_report": False}
    import manage_state

    serials = manage_state.expand_to_machines(conn, [asset_serial]) or [asset_serial]
    # 已併走的舊序號（hardware_merged）：補搬（serial_relink）還沒跑、或衝突沒搬的列，也算這台的
    try:
        mph = ",".join("?" for _ in serials)
        serials = [*serials, *(r[0] for r in conn.execute(
            f"SELECT asset_serial FROM hardware_merged WHERE merged_into IN ({mph})", serials))]
    except sqlite3.OperationalError:
        pass            # 舊庫沒有 hardware_merged：沒有併走過的序號
    ph = ",".join("?" for _ in serials)
    rows = [dict(r) for r in conn.execute(
        f"SELECT * FROM vuln_finding WHERE batch_id=? AND asset_serial IN ({ph}) "
        "ORDER BY closed, severity, due_date", (b["id"], *serials))]
    return {
        "has_report": True,
        "batch": {"id": b["id"], "file_name": b["file_name"],
                  "imported_by": b["imported_by"], "imported_at": b["imported_at"],
                  "rows": b["rows"], "matched": b["matched"]},
        "in_report": bool(rows),
        "open": [r for r in rows if not r["closed"]],
        "closed": [r for r in rows if r["closed"]],
    }


def diff(conn: sqlite3.Connection, new_id: int, old_id: int) -> dict:
    """兩個批次的差異。三類不是兩類——見模組說明。

    「這次沒看到」不等於「修好了」：那台這次可能根本沒被掃。所以只有**同一台在新批次
    仍然出現過**（代表這次有掃到它），它身上消失的弱點才算修復；整台都不見的另外列。
    """
    _ensure(conn)
    def fps(bid):
        return {r[0]: r for r in conn.execute(
            "SELECT fingerprint, host, name, severity, asset_serial, closed "
            "FROM vuln_finding WHERE batch_id=? AND fingerprint IS NOT NULL", (bid,))}

    new, old = fps(new_id), fps(old_id)
    hosts_new = {r[1] for r in new.values()}
    added = [new[k] for k in new.keys() - old.keys()]
    gone = [old[k] for k in old.keys() - new.keys()]
    fixed = [r for r in gone if r[1] in hosts_new]        # 那台這次有出現＝有掃到
    unknown = [r for r in gone if r[1] not in hosts_new]  # 整台都沒出現＝無法判定
    def pack(rs):
        return [{"fingerprint": r[0], "host": r[1], "name": r[2],
                 "severity": r[3], "asset_serial": r[4]} for r in rs]
    return {
        "new_id": new_id, "old_id": old_id,
        "added": pack(added), "fixed": pack(fixed), "unknown": pack(unknown),
        "counts": {"added": len(added), "fixed": len(fixed), "unknown": len(unknown),
                   "new_total": len(new), "old_total": len(old)},
        "no_fingerprint": conn.execute(
            "SELECT COUNT(*) FROM vuln_finding WHERE batch_id=? AND fingerprint IS NULL",
            (new_id,)).fetchone()[0],
    }


def unmatched_hosts(conn: sqlite3.Connection, batch_id: int | None = None) -> list[dict]:
    """對不回資產清冊的主機。這本身就是發現——清冊少一台，或弱點單寫錯主機名。
    每個主機附原因分類（reason／reason_label，見 UNMATCH_LABELS）：不同原因要做的事不一樣。"""
    _ensure(conn)
    if batch_id is None:
        b = latest_batch(conn)
        if not b:
            return []
        batch_id = b["id"]
    rows = [dict(r) for r in conn.execute(
        "SELECT host, COUNT(*) AS findings, SUM(CASE WHEN closed=0 THEN 1 ELSE 0 END) AS open_n "
        "FROM vuln_finding WHERE batch_id=? AND asset_serial IS NULL "
        "GROUP BY host ORDER BY open_n DESC, findings DESC", (batch_id,))]
    if rows:
        idx, ex = _asset_index(conn), _extras(conn)
        for r in rows:
            r["reason"] = _why_unmatched(r["host"], idx, ex)
            r["reason_label"] = UNMATCH_LABELS[r["reason"]]
    return rows
