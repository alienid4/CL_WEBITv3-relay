"""業務系統營運持續資訊（U76，2026-12-12）：從「資訊資產清冊_軟體類資產合併版本」匯入、畫面可改。

使用者原話：「目前先把資訊放入系統內，以後有變更人可以更改」。
設計與 Antigravity 檢核／裁判紀錄：docs/設計_U76_業務系統營運持續資訊_2026-12-12.md

做法照 rack_field_edit（機櫃現場更正）：
- 清冊的值存 `bs_sys_info`／`bs_orig_info`（只取代本次命中分頁負責的欄位，沒命中的保留）；
- 人改的值存 `bs_info_override`，**匯入永不碰**；顯示時人改的優先；
- 人改的跟新一版清冊一樣 → status='synced' 退場；清冊那列不見了 → status='orphaned'（仍顯示，標孤兒）；
- 每次改／還原／匯入都寫 `bs_info_audit`；每批匯入寫 `bs_info_batch`（檔名、SHA-256、摘要、匯入前快照＝還原依據）。

兩層：
- 合併後系統（level='sys'，鍵 api_id）：核心、核心判斷邏輯、演練頻率、2025 下半年演練。
- 原系統（level='orig'，鍵 api_id＋orig_id）：原名稱、用途、最小服務、核心狀態、MTPD/RTO/RPO、替代方案、備援、備份、演練週期。
核心正本＝「核心系統」分頁：在名單＝是；有這分頁但不在＝否；從沒匯過這分頁＝空白（未知）。
清空一格＝還原成清冊值（裁判 12-12 判定）；要表示沒有就填「無」。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

VALUE_MAX = 300

SYS_FIELDS = {
    "is_core": "核心系統",
    "core_reason": "核心判斷邏輯",
    "drill_freq": "演練頻率",
    "drill_2025h2": "2025 下半年演練",
}
ORIG_FIELDS = {
    "orig_name": "原資產名稱",
    "purpose": "資產用途",
    "min_service": "最小服務水準",
    "core_status": "核心系統狀態",
    "drill_priority": "優先演練程度",
    "mtpd": "MTPD",
    "rto": "RTO",
    "rpo": "RPO",
    "alt_plan": "中斷替代方案",
    "ap_local_dr": "AP 本地備援",
    "ap_remote_dr": "AP 異地備援",
    "db_local_dr": "DB 本地備援",
    "db_remote_dr": "DB 異地備援",
    "ap_backup": "AP 備份頻率",
    "ap_data_backup": "AP 資料備份頻率",
    "db_backup": "DB 備份頻率",
    "drill_cycle": "復原演練週期",
    "futures_shared": "與期貨共用",
}
FIELDS = {"sys": SYS_FIELDS, "orig": ORIG_FIELDS}

#: 下拉選項（人改時只能選這些；清冊匯入的原字串照存）
CHOICES = {
    "is_core": ("是", "否"),
    "ap_local_dr": ("Y", "N", "N/A"), "ap_remote_dr": ("Y", "N", "N/A"),
    "db_local_dr": ("Y", "N", "N/A"), "db_remote_dr": ("Y", "N", "N/A"),
    "drill_priority": ("高: 關鍵", "中: 一般", "低: 其他"),
    "drill_freq": ("每年", "每三年"),
}
#: 改這些要填變更說明（裁判前檢核第 10 點）
NOTE_REQUIRED = {"is_core", "rto", "rpo", "mtpd"}
#: 匯出時只給可編輯角色（裁判 12-12 第 3 題：替代方案含內部 IP）
RESTRICTED_EXPORT = {"alt_plan"}

#: 每個分頁負責哪些欄位——這次沒命中的分頁，那些欄位保留舊值（不誤刪）
SHEET_FIELDS = {
    "清冊": ("orig", ("orig_name", "purpose")),
    "核心": ("sys", ("is_core", "core_reason")),
    "RTO": ("orig", ("min_service", "core_status", "drill_priority", "mtpd", "rto", "rpo", "alt_plan",
                     "ap_local_dr", "ap_remote_dr", "db_local_dr", "db_remote_dr",
                     "ap_backup", "ap_data_backup", "db_backup", "drill_cycle", "futures_shared")),
    "演練": ("sys", ("drill_freq", "drill_2025h2")),
}
SHEET_LABEL = {"清冊": "核定版軟體清冊", "核心": "核心系統", "RTO": "核心系統 RTO 檢視", "演練": "營運持續演練計畫表"}


def _norm(s: Any) -> str:
    return (str(s or "").strip().lower().replace(" ", "").replace("　", "")
            .replace("\n", "").replace("\r", "").replace("\t", ""))


def norm_value(v: Any) -> str:
    """比對用正規化：去頭尾空白、連續空白（含全形）併成一個半形空白。存值也用它，免得『1小時 』跟『1小時』對不上。"""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"[\s　]+", " ", str(v)).strip()


_DUR = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(分鐘|分|小時|hr|h|天|日)", re.I)


def duration_minutes(s: str | None) -> float | None:
    """『0.5小時』『24小時』『30分鐘』『1天』→ 分鐘數，排序與「最短 RTO」用。看不懂回 None（照原字串顯示，不猜）。"""
    m = _DUR.search(s or "")
    if not m:
        return None
    try:
        n, unit = float(m.group(1)), m.group(2).lower()
    except ValueError:      # 檢核 12-12 第 7 點：看不懂就不排，不可以讓 3.1 主表 500
        return None
    return n * (1 if unit in ("分鐘", "分") else 1440 if unit in ("天", "日") else 60)


_TABLES = ("bs_sys_info", "bs_orig_info", "bs_info_override", "bs_info_audit", "bs_info_batch")


def ready(conn: sqlite3.Connection) -> bool:
    """表都在嗎（只讀查 sqlite_master）。讀取路徑用這個，不在 GET 裡建表（檢核 12-12 第 6 點）。"""
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'bs%'")}
    return all(t in have for t in _TABLES)


def ensure_tables(conn: sqlite3.Connection) -> None:
    """只在寫入路徑（匯入、人改）呼叫；表都在就不執行 DDL。"""
    if ready(conn):
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS bs_sys_info ("
        " api_id TEXT PRIMARY KEY, data_json TEXT NOT NULL, batch_id TEXT)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS bs_orig_info ("
        " api_id TEXT NOT NULL, orig_id TEXT NOT NULL, data_json TEXT NOT NULL, batch_id TEXT,"
        " PRIMARY KEY (api_id, orig_id))")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS bs_info_override ("
        " level TEXT NOT NULL, api_id TEXT NOT NULL, orig_id TEXT NOT NULL DEFAULT '', field TEXT NOT NULL,"
        " value TEXT NOT NULL, import_value_at_edit TEXT, status TEXT NOT NULL DEFAULT 'active', note TEXT,"
        " updated_by TEXT, updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),"
        " PRIMARY KEY (level, api_id, orig_id, field))")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS bs_info_audit ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT, level TEXT NOT NULL, api_id TEXT, orig_id TEXT, field TEXT,"
        " action TEXT NOT NULL, before_value TEXT, after_value TEXT, note TEXT, batch_id TEXT, updated_by TEXT,"
        " updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS bs_info_batch ("
        " batch_id TEXT PRIMARY KEY, filename TEXT, sha256 TEXT, summary_json TEXT, snapshot_json TEXT NOT NULL,"
        " created_by TEXT, created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))")


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ───────────────────────── 讀檔 ─────────────────────────

def _find_header(rows: list[list], need: tuple[str, ...], max_scan: int = 5) -> int | None:
    for i, r in enumerate(rows[:max_scan]):
        cells = [_norm(c) for c in r]
        if all(any(n in c for c in cells) for n in need):
            return i
    return None


def _col(header: list, *keys: str, exact: bool = False, nth: int = 0) -> int | None:
    hits = []
    for i, h in enumerate(header):
        nh = _norm(h)
        if nh and any((nh == _norm(k)) if exact else (_norm(k) in nh) for k in keys):
            hits.append(i)
    return hits[nth] if len(hits) > nth else None


def _cell(row: list, i: int | None) -> str:
    return norm_value(row[i]) if i is not None and i < len(row) else ""


def _classify(rows: list[list]) -> tuple[str, int] | None:
    """互斥判斷（檢核第 2 點）：RTO（復原時間目標＋RPO）→ 演練（演練頻率）→ 清冊（原系統編號）→ 核心（核心系統判斷邏輯）。"""
    for kind, need, scan in (("RTO", ("復原時間目標", "rpo"), 5),
                             ("演練", ("合併後系統編號", "演練頻率"), 3),
                             ("清冊", ("合併後系統編號", "原系統編號"), 3),
                             ("核心", ("合併後系統編號", "核心系統判斷邏輯"), 3)):
        h = _find_header(rows, need, scan)
        if h is not None:
            return kind, h
    return None


def _sheet_rows(ws) -> list[list]:
    """讀整頁，並把合併儲存格的值填進範圍內每一格（檢核第 4 點：只在實際合併範圍內補，未合併的空白維持空白）。"""
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    for rng in ws.merged_cells.ranges:
        r0, c0 = rng.min_row - 1, rng.min_col - 1
        top = rows[r0][c0] if r0 < len(rows) and c0 < len(rows[r0]) else None
        for r in range(rng.min_row - 1, min(rng.max_row, len(rows))):
            for c in range(rng.min_col - 1, rng.max_col):
                while c >= len(rows[r]):
                    rows[r].append(None)
                rows[r][c] = top
    return rows


def parse_workbook(path: Path) -> dict:
    """回 {"sys": {api: {f: v}}, "orig": {(api, orig): {f: v}}, "sheets": {種類: (分頁名, 資料列數)}, "warnings": [...]}"""
    import openpyxl

    try:
        wb = openpyxl.load_workbook(path, data_only=True)     # 不用 read_only：要讀 merged_cells
    except Exception as exc:  # noqa: BLE001 - 壞檔／加密檔：回看得懂的 400，不是 500
        raise ValueError(f"讀不了這個 Excel（{type(exc).__name__}），請確認不是加密或損毀的檔") from exc
    try:
        chosen: dict[str, tuple[str, int, list[list], int]] = {}
        for ws in wb.worksheets:
            rows = _sheet_rows(ws)
            c = _classify(rows)
            if not c:
                continue
            kind, hi = c
            filled = sum(1 for r in rows[hi + 1:] if any(v not in (None, "") for v in r))
            if kind not in chosen or filled > chosen[kind][3]:
                chosen[kind] = (ws.title, hi, rows, filled)
    finally:
        wb.close()

    sys_d: dict[str, dict] = {}
    orig_d: dict[tuple[str, str], dict] = {}
    warnings: list[str] = []
    touched: dict[str, list[str]] = {}     # 分頁 → 這次真的有讀到欄的欄位（沒讀到的欄保留舊值，檢核 12-12 第 2 點）
    got: dict[str, int] = {}               # 分頁 → 讀到幾列有系統編號（0＝整頁略過，檢核第 3 點）

    def need(kind: str, cols: dict[str, int | None]) -> None:
        touched[kind] = [f for f, ci in cols.items() if ci is not None]
        for f, ci in cols.items():
            if ci is None:
                warnings.append(f"「{SHEET_LABEL[kind]}」找不到「{(SYS_FIELDS | ORIG_FIELDS)[f]}」欄，這欄保留舊值")

    def put(d: dict, key, field: str, value: str, label: str) -> None:
        cur = d.setdefault(key, {})
        if not value:
            return
        if cur.get(field) and cur[field] != value:
            warnings.append(f"{label} 的「{(SYS_FIELDS | ORIG_FIELDS)[field]}」有兩種值：{cur[field]}／{value}，用第一個")
            return
        cur[field] = value

    if "清冊" in chosen:
        _, hi, rows, _n = chosen["清冊"]
        hd = rows[hi]
        ci_m, ci_o = _col(hd, "合併後系統編號", exact=True), _col(hd, "原系統編號", exact=True)
        ci_on, ci_p = _col(hd, "原資產名稱", exact=True), _col(hd, "資產用途")
        need("清冊", {"orig_name": ci_on, "purpose": ci_p})
        got["清冊"] = 0
        for r in rows[hi + 1:]:
            m = _cell(r, ci_m)
            if not m:
                continue
            got["清冊"] += 1
            k = (m, _cell(r, ci_o) or m)
            put(orig_d, k, "orig_name", _cell(r, ci_on), f"{k[0]}／{k[1]}")
            put(orig_d, k, "purpose", _cell(r, ci_p), f"{k[0]}／{k[1]}")

    if "核心" in chosen:
        _, hi, rows, _n = chosen["核心"]
        hd = rows[hi]
        ci_m, ci_r = _col(hd, "合併後系統編號", exact=True), _col(hd, "核心系統判斷邏輯")
        need("核心", {"is_core": ci_m, "core_reason": ci_r})
        got["核心"] = 0
        for r in rows[hi + 1:]:
            m = _cell(r, ci_m)
            if m:
                got["核心"] += 1
                put(sys_d, m, "is_core", "是", m)
                put(sys_d, m, "core_reason", _cell(r, ci_r), m)

    if "RTO" in chosen:
        _, hi, rows, _n = chosen["RTO"]
        hd = rows[hi]
        ci_m, ci_o = _col(hd, "系統編號", exact=True, nth=0), _col(hd, "系統編號", exact=True, nth=1)
        cols = {
            "min_service": _col(hd, "最小服務水準"), "core_status": _col(hd, "核心系統", exact=True),
            "drill_priority": _col(hd, "優先排定"), "mtpd": _col(hd, "mtpd"), "rto": _col(hd, "復原時間目標"),
            "rpo": _col(hd, "rpo"), "alt_plan": _col(hd, "替代方案"),
            "ap_local_dr": _col(hd, "ap本地"), "ap_remote_dr": _col(hd, "ap異地"),
            "db_local_dr": _col(hd, "db本地"), "db_remote_dr": _col(hd, "db異地"),
            "ap_backup": _col(hd, "ap備份", exact=True), "ap_data_backup": _col(hd, "ap上的檔案"),
            "db_backup": _col(hd, "db備份", exact=True), "drill_cycle": _col(hd, "演練週期"),
            "futures_shared": _col(hd, "期貨共用"),
        }
        need("RTO", cols)
        got["RTO"] = 0
        for r in rows[hi + 1:]:
            m, o = _cell(r, ci_m), _cell(r, ci_o)
            if not m or not o:
                continue
            got["RTO"] += 1
            for f, ci in cols.items():
                put(orig_d, (m, o), f, _cell(r, ci), f"{m}／{o}")

    if "演練" in chosen:
        _, hi, rows, _n = chosen["演練"]
        hd = rows[hi]
        ci_m, ci_f, ci_d = _col(hd, "合併後系統編號", exact=True), _col(hd, "演練頻率"), _col(hd, "演練之系統")
        need("演練", {"drill_freq": ci_f, "drill_2025h2": ci_d})
        got["演練"] = 0
        for r in rows[hi + 1:]:
            m = _cell(r, ci_m)
            if m:
                got["演練"] += 1
                put(sys_d, m, "drill_freq", _cell(r, ci_f), m)
                put(sys_d, m, "drill_2025h2", _cell(r, ci_d), m)

    # 核心正本＝核心分頁：有這分頁時，不在名單的合併後系統一律「否」（在 plan() 對照現有系統補）
    for k in list(chosen):
        if not got.get(k):
            warnings.append(f"「{SHEET_LABEL[k]}」分頁（{chosen[k][0]}）讀不到任何系統編號，整頁略過、舊資料保留")
            chosen.pop(k)
            touched.pop(k, None)
    return {"sys": sys_d, "orig": orig_d, "warnings": warnings, "touched": touched,
            "sheets": {k: (v[0], got[k]) for k, v in chosen.items()}}


# ───────────────────────── 預覽與寫入（同一份計算） ─────────────────────────

def plan(conn: sqlite3.Connection, parsed: dict) -> dict:
    ensure_tables(conn)
    existing = {r[0] for r in conn.execute("SELECT api_id FROM business_system")}
    with_hosts = {r[0].strip(" ") for r in conn.execute(
        "SELECT DISTINCT api_id FROM hardware WHERE api_id IS NOT NULL AND TRIM(api_id) != ''")}
    found = set(parsed["sheets"])
    touched = {"sys": set(), "orig": set()}
    for s in found:
        lv, fs = SHEET_FIELDS[s]
        touched[lv].update(f for f in fs if f in parsed.get("touched", {}).get(s, fs))

    old_sys = {r[0]: json.loads(r[1]) for r in conn.execute("SELECT api_id, data_json FROM bs_sys_info")}
    old_orig = {(r[0], r[1]): json.loads(r[2]) for r in conn.execute("SELECT api_id, orig_id, data_json FROM bs_orig_info")}

    def merge(old: dict, incoming: dict, level: str, api_of) -> tuple[dict, set]:
        new = {}
        for k, d in old.items():          # 沒命中的分頁負責的欄位：保留舊值
            keep = {f: v for f, v in d.items() if f not in touched[level]}
            if keep:
                new[k] = keep
        miss = set()
        for k, d in incoming.items():
            if api_of(k) not in existing:
                miss.add(api_of(k))
                continue
            cur = dict(new.get(k, {}))
            cur.update({f: v for f, v in d.items() if f in FIELDS[level] and v})
            new[k] = cur
        return new, miss

    new_sys, miss1 = merge(old_sys, parsed["sys"], "sys", lambda k: k)
    new_orig, miss2 = merge(old_orig, parsed["orig"], "orig", lambda k: k[0])
    in_file = ({k for k in parsed["sys"]} | {k[0] for k in parsed["orig"]}) & existing
    if "核心" in found:                    # 核心正本：核心分頁有讀到 → 這份檔裡有、但不在核心名單的系統標「否」
        for api in in_file:               # 檔裡沒出現的系統不標（不知道≠否，檢核 12-12 第 1 點）
            d = new_sys.setdefault(api, {})
            d.setdefault("is_core", "否")

    # 人改的三方比對（檢核第 5 點）
    conflicts, synced, orphaned, revived = [], [], [], []
    orig_sheet = bool(found & {"清冊", "RTO"})
    for o in conn.execute("SELECT * FROM bs_info_override WHERE status != 'synced'"):
        if o["level"] == "sys":
            row = new_sys.get(o["api_id"])
        else:
            row = new_orig.get((o["api_id"], o["orig_id"]))
        if row is None:
            if o["level"] == "orig" and orig_sheet and o["status"] != "orphaned":   # 只在有讀原系統分頁時判孤兒
                orphaned.append(dict(o))
            continue
        nv = row.get(o["field"], "")
        if norm_value(nv) == norm_value(o["value"]):
            synced.append(dict(o))
            continue
        if o["status"] == "orphaned":
            revived.append(dict(o))        # 原系統回到清冊：孤兒標記拿掉（檢核第 11 點）
        if norm_value(nv) != norm_value(o["import_value_at_edit"]):
            conflicts.append({**dict(o), "new_import_value": nv})   # 清冊改了（含改成空白），而且跟人改的不同

    systems = {k for k in new_sys if new_sys[k]} | {k[0] for k in new_orig}
    return {
        "new_sys": new_sys, "new_orig": new_orig, "synced": synced, "orphaned": orphaned, "conflicts": conflicts,
        "revived": revived,
        "summary": {
            "matched": len(in_file),
            "sheets": [{"kind": SHEET_LABEL[k], "sheet": v[0], "rows": v[1]} for k, v in parsed["sheets"].items()],
            "missing_sheets": [SHEET_LABEL[k] for k in SHEET_FIELDS if k not in found],
            "systems": len(systems),
            "orig_rows": len(new_orig),
            "core_systems": sum(1 for d in new_sys.values() if d.get("is_core") == "是"),
            "not_in_table": sorted(miss1 | miss2),
            "no_hosts": sorted(s for s in systems if s not in with_hosts),   # 3.1 清單看不到（0 台）
            "manual_conflicts": len(conflicts), "manual_synced": len(synced), "manual_orphaned": len(orphaned),
            "warnings": parsed["warnings"][:50],
        },
    }


def apply(conn: sqlite3.Connection, parsed: dict, user: str | None, filename: str, sha256: str,
          batch_id: str, commit: bool = True) -> dict:
    """寫入。commit=False 讓呼叫端把系統分級一起包在同一個交易（檢核第 8 點）。"""
    p = plan(conn, parsed)
    s = p["summary"]
    if not parsed["sheets"]:
        return {**s, "skipped": "這份檔案沒有清冊分頁，營運持續資訊沒更新"}
    if not s["matched"]:                 # 檢核第 1 點：以「檔案裡對得上幾個系統」判斷，不被核心標否灌水
        raise ValueError(f"檔案裡的系統編號，對照表一個都對不上（例：{'、'.join(s['not_in_table'][:5])}）。"
                         "這次沒有套用，原本的資料保留。請先匯入「業務系統對照表」。")
    snap = {"sys": [dict(r) for r in conn.execute("SELECT * FROM bs_sys_info")],
            "orig": [dict(r) for r in conn.execute("SELECT * FROM bs_orig_info")]}
    conn.execute("INSERT INTO bs_info_batch (batch_id, filename, sha256, summary_json, snapshot_json, created_by) "
                 "VALUES (?,?,?,?,?,?)", (batch_id, filename, sha256, json.dumps(s, ensure_ascii=False),
                                          json.dumps(snap, ensure_ascii=False), user))
    conn.execute("DELETE FROM bs_sys_info")
    conn.execute("DELETE FROM bs_orig_info")
    conn.executemany("INSERT INTO bs_sys_info (api_id, data_json, batch_id) VALUES (?,?,?)",
                     [(k, json.dumps(d, ensure_ascii=False), batch_id) for k, d in p["new_sys"].items() if d])
    conn.executemany("INSERT INTO bs_orig_info (api_id, orig_id, data_json, batch_id) VALUES (?,?,?,?)",
                     [(k[0], k[1], json.dumps(d, ensure_ascii=False), batch_id) for k, d in p["new_orig"].items()])
    for o in p["synced"]:
        conn.execute("UPDATE bs_info_override SET status='synced' WHERE level=? AND api_id=? AND orig_id=? AND field=?",
                     (o["level"], o["api_id"], o["orig_id"], o["field"]))
        conn.execute("INSERT INTO bs_info_audit (level, api_id, orig_id, field, action, before_value, after_value, note, batch_id, updated_by) "
                     "VALUES (?,?,?,?,'synced',?,?,?,?,?)", (o["level"], o["api_id"], o["orig_id"], o["field"], o["value"],
                                                            o["value"], "清冊已同步：跟人改的值一樣", batch_id, user))
    for o in p["revived"]:
        conn.execute("UPDATE bs_info_override SET status='active' WHERE level=? AND api_id=? AND orig_id=? AND field=?",
                     (o["level"], o["api_id"], o["orig_id"], o["field"]))
    for o in p["orphaned"]:
        conn.execute("UPDATE bs_info_override SET status='orphaned' WHERE level=? AND api_id=? AND orig_id=? AND field=?",
                     (o["level"], o["api_id"], o["orig_id"], o["field"]))
    conn.execute("INSERT INTO bs_info_audit (level, api_id, action, after_value, batch_id, updated_by) "
                 "VALUES ('batch', NULL, 'import', ?, ?, ?)", (json.dumps(s, ensure_ascii=False), batch_id, user))
    if commit:
        conn.commit()
    return {**s, "batch_id": batch_id}


# ───────────────────────── 查詢與人改 ─────────────────────────

def _ovr_map(conn: sqlite3.Connection, api_id: str | None = None) -> dict[tuple, dict]:
    q = "SELECT * FROM bs_info_override WHERE status != 'synced'" + (" AND api_id = ?" if api_id else "")
    return {(r["level"], r["api_id"], r["orig_id"], r["field"]): dict(r)
            for r in conn.execute(q, (api_id,) if api_id else ())}


def _cells(level: str, api: str, orig: str, data: dict, ovr: dict, can_see_restricted: bool = True) -> dict:
    out = {}
    for f, label in FIELDS[level].items():
        o = ovr.get((level, api, orig, f))
        v = o["value"] if o else data.get(f, "")
        if f in RESTRICTED_EXPORT and not can_see_restricted:
            continue
        out[f] = {"label": label, "value": v, "import_value": data.get(f, ""), "manual": bool(o),
                  "status": o["status"] if o else None, "updated_by": o["updated_by"] if o else None,
                  "updated_at": o["updated_at"] if o else None, "choices": list(CHOICES.get(f, ())),
                  "note_required": f in NOTE_REQUIRED}
    return out


def system_info(conn: sqlite3.Connection, api_id: str) -> dict:
    if not ready(conn):
        return {"api_id": api_id, "system": _cells("sys", api_id, "", {}, {}), "orig": []}
    ovr = _ovr_map(conn, api_id)
    srow = conn.execute("SELECT data_json FROM bs_sys_info WHERE api_id=?", (api_id,)).fetchone()
    origs = {r["orig_id"]: json.loads(r["data_json"]) for r in conn.execute(
        "SELECT orig_id, data_json FROM bs_orig_info WHERE api_id=? ORDER BY orig_id", (api_id,))}
    for (lv, a, o, _f) in ovr:                      # 只有人加、清冊沒有的原系統列，或孤兒
        if lv == "orig" and o not in origs:
            origs[o] = {}
    return {"api_id": api_id,
            "system": _cells("sys", api_id, "", json.loads(srow[0]) if srow else {}, ovr),
            "orig": [{"orig_id": o, "cells": _cells("orig", api_id, o, d, ovr),
                      "orphaned": any(v["status"] == "orphaned" for k, v in ovr.items() if k[2] == o)}
                     for o, d in sorted(origs.items())]}


def summary_by_system(conn: sqlite3.Connection) -> dict[str, dict]:
    """主表用（唯一一支，主表與下鑽共用）：{api_id: {is_core, rto_min_text, rto_min_minutes, orig_count, rto_missing}}。"""
    if not ready(conn):
        return {}
    ovr = _ovr_map(conn)
    out: dict[str, dict] = {}
    for r in conn.execute("SELECT api_id, data_json FROM bs_sys_info"):
        d = json.loads(r["data_json"])
        o = ovr.get(("sys", r["api_id"], "", "is_core"))
        out.setdefault(r["api_id"], {})["is_core"] = o["value"] if o else d.get("is_core", "")
    rtos: dict[str, list] = {}
    seen: set[tuple] = set()
    for r in conn.execute("SELECT api_id, orig_id, data_json FROM bs_orig_info"):
        d = json.loads(r["data_json"])
        seen.add((r["api_id"], r["orig_id"]))
        o = ovr.get(("orig", r["api_id"], r["orig_id"], "rto"))
        rtos.setdefault(r["api_id"], []).append(o["value"] if o else d.get("rto", ""))
    for (lv, a, oid, f), o in ovr.items():      # 只有人改、清冊沒有的原系統（系統履歷看得到，主表也要算，檢核第 12 點）
        if lv == "orig" and f == "rto" and (a, oid) not in seen:
            rtos.setdefault(a, []).append(o["value"])
    for (lv, a, _o, f), o in ovr.items():
        if lv == "sys" and f == "is_core":
            out.setdefault(a, {})["is_core"] = o["value"]
    for a, vals in rtos.items():
        parsed = [(duration_minutes(v), v) for v in vals if v]
        known = [p for p in parsed if p[0] is not None]
        best = min(known) if known else None
        e = out.setdefault(a, {})
        e.update({"rto_min_text": best[1] if best else "", "rto_min_minutes": best[0] if best else None,
                  "orig_count": len(vals), "rto_missing": sum(1 for v in vals if not v)})
    for e in out.values():
        e.setdefault("is_core", "")
        e.setdefault("rto_min_text", "")
        e.setdefault("rto_min_minutes", None)
        e.setdefault("orig_count", 0)
        e.setdefault("rto_missing", 0)
    return out


def set_field(conn: sqlite3.Connection, level: str, api_id: str, orig_id: str, field: str, value: str | None,
              user: str | None, note: str | None = None, commit: bool = True) -> None:
    """人改一格。value 空白＝還原成清冊值（裁判 12-12 第 1 題）。commit=False：呼叫端一列多欄包成一個交易。"""
    ensure_tables(conn)
    if level not in FIELDS or field not in FIELDS[level]:
        raise ValueError("這個欄位不能改")
    api_id, orig_id = (api_id or "").strip(), (orig_id or "").strip() if level == "orig" else ""
    if not conn.execute("SELECT 1 FROM business_system WHERE api_id=?", (api_id,)).fetchone():
        raise ValueError(f"業務系統對照表沒有 {api_id}，不能掛資料")
    if level == "orig" and not orig_id:
        raise ValueError("缺原系統編號")
    v = norm_value(value)
    if len(v) > VALUE_MAX:
        raise ValueError(f"最多 {VALUE_MAX} 字")
    if v and field in CHOICES and v not in CHOICES[field]:
        raise ValueError(f"「{FIELDS[level][field]}」只能選：{'、'.join(CHOICES[field])}")
    if level == "sys":
        row = conn.execute("SELECT data_json FROM bs_sys_info WHERE api_id=?", (api_id,)).fetchone()
    else:
        row = conn.execute("SELECT data_json FROM bs_orig_info WHERE api_id=? AND orig_id=?", (api_id, orig_id)).fetchone()
    imported = json.loads(row[0]).get(field, "") if row else ""
    cur = conn.execute("SELECT value FROM bs_info_override WHERE level=? AND api_id=? AND orig_id=? AND field=? "
                       "AND status != 'synced'", (level, api_id, orig_id, field)).fetchone()
    before = cur[0] if cur else imported
    key = (level, api_id, orig_id, field)
    if (not v and not cur) or (v and v == norm_value(before)):
        return                              # 值沒變：不要求說明、不寫人改與紀錄（檢核第 14 點）
    if field in NOTE_REQUIRED and not (note or "").strip():
        raise ValueError(f"改「{FIELDS[level][field]}」要填變更說明")
    if not v or v == norm_value(imported):
        conn.execute("DELETE FROM bs_info_override WHERE level=? AND api_id=? AND orig_id=? AND field=?", key)
        action, after = "revert", imported
    else:
        conn.execute(
            "INSERT INTO bs_info_override (level, api_id, orig_id, field, value, import_value_at_edit, status, note, updated_by, updated_at) "
            "VALUES (?,?,?,?,?,?,'active',?,?,datetime('now','localtime')) "
            "ON CONFLICT(level, api_id, orig_id, field) DO UPDATE SET value=excluded.value, "
            "import_value_at_edit=excluded.import_value_at_edit, status='active', note=excluded.note, "
            "updated_by=excluded.updated_by, updated_at=excluded.updated_at",
            (*key, v, imported, note, user))
        action, after = "set", v
    if before != after:
        conn.execute("INSERT INTO bs_info_audit (level, api_id, orig_id, field, action, before_value, after_value, note, updated_by) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", (*key, action, before, after, note, user))
    if commit:
        conn.commit()


def pending_corrections(conn: sqlite3.Connection, can_see_restricted: bool) -> list[dict]:
    """「清冊待更正」：生效中的人改＋清冊目前的值，給清冊負責人照改（檢核第 9 點的回寫閉環）。"""
    if not ready(conn):
        return []
    sys_now = {r[0]: json.loads(r[1]) for r in conn.execute("SELECT api_id, data_json FROM bs_sys_info")}
    orig_now = {(r[0], r[1]): json.loads(r[2]) for r in conn.execute("SELECT api_id, orig_id, data_json FROM bs_orig_info")}
    out = []
    for o in conn.execute("SELECT * FROM bs_info_override WHERE status IN ('active','orphaned') ORDER BY api_id, orig_id, field"):
        if o["field"] in RESTRICTED_EXPORT and not can_see_restricted:
            continue
        now = (sys_now.get(o["api_id"]) if o["level"] == "sys" else orig_now.get((o["api_id"], o["orig_id"]))) or {}
        out.append({"api_id": o["api_id"], "orig_id": o["orig_id"], "field": FIELDS[o["level"]][o["field"]],
                    "value": o["value"], "import_value": now.get(o["field"], ""),     # 清冊目前的值（檢核第 13 點）
                    "import_value_at_edit": o["import_value_at_edit"], "status": o["status"],
                    "note": o["note"], "updated_by": o["updated_by"], "updated_at": o["updated_at"]})
    return out


def audit(conn: sqlite3.Connection, api_id: str | None = None, limit: int = 200) -> list[dict]:
    if not ready(conn):
        return []
    if api_id:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM bs_info_audit WHERE api_id=? ORDER BY id DESC LIMIT ?", (api_id, limit))]
    return [dict(r) for r in conn.execute("SELECT * FROM bs_info_audit ORDER BY id DESC LIMIT ?", (limit,))]
