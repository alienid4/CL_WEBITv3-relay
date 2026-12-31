"""掛在「資產序號」底下的子表：掃描、搬遷、記錄（U140 W-C，2026-12-21，危險區 D4）。

## 為什麼要有

掃描空殼（DYN-）併回 CIA 正本時，舊做法只搬 3 張表（host_package／host_service／host_account，寫死在
dyn_shell.INVENTORY_TABLES）。其他掛序號的資料留在已不存在的舊序號上：複本實量 vuln_finding 2,072 列、
account_finding 9,306 列、collect_dispatch_result 1,468 列……（調查 B，X05／X19）。

## 這裡做什麼

* `discover`：執行時掃描資料庫，找出**所有**有 `asset_serial` 欄位的表，不寫死名單。
  新表有這個欄位就自動被搬，不會再因為沒人記得加名單而留孤兒。
* `registry` 三份名單（MOVE／EXEMPT／FK_BLOCK）是**人的判斷紀錄**，不是執行時的來源：
  守門測試 `test_u140c_serial_children.py` 要求資料庫（含各模組懶建的表）裡每一張有序號欄位的表都在名單裡，
  新增表沒登記就紅——逼人當場決定「併回時要不要搬」。
* `collect_rowids` / `move_rows`：先記下每張表要搬的列（rowid），再改序號；
  碰到唯一鍵衝突（例：正本自己已有一列 host_spec）**不覆蓋、不刪**，留在原處並回報筆數。
* 只改 `asset_serial` 這一欄，不 DELETE、不改其他欄；還原時只改回「現在仍掛在正本序號」的那幾列。

類似的先例：`host_release.py` 的 `_catalog`（釋放序號用的表目錄）。兩邊判斷的目的不同
（釋放＝刪，併回＝搬），所以名單各自獨立，不共用。
"""
from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable

SERIAL_COL = "asset_serial"

#: 掛序號但**併回時不搬**的表，與理由（人的判斷；改動要補測試）。
#: 原則：這些是併回機制本身、推算表、或「當時發生了什麼」的歷程／批次紀錄，序號字串留著是證據。
EXEMPT: dict[str, str] = {
    "hardware": "主表本身",
    "hardware_merged": "合併紀錄本身（記舊序號→新序號，搬了就找不回來）",
    "shell_merge_audit": "併回稽核（記當時的空殼與正本序號）",
    "lifecycle_migration_log": "狀態遷移歷程（記當時序號）",
    "ci_node": "推算表：archive_merged 併回時清掉、ci_graph.rebuild 重建",
    "correction_log": "欄位校正歷程（記當時序號）",
    "golive_run_audit": "上線執行稽核（記當時序號）",
    "count_role_override_audit": "台數角色覆寫稽核（記當時序號）",
    "cia_fix_item": "9.3 CIA 修正包逐筆紀錄（稽核證據，同 host_release.KEEP_TABLES）",
    "host_ops_note": "事件備註（帶 machine_key，序號是寫入當下的；有作廢／更正歷程，同 host_release.KEEP_TABLES）",
    "collect_account_switch": "收集帳號切換紀錄（誰在何時把這台從哪個帳號切到哪個，記當時序號）",
    "account_collect_host": "帳號收集逐台結果（當時那一輪記的序號，歷程不改寫；併號後稽核讀端靠 hardware_merged 追到接手的序號）",
    "os_type_override": "人工 OS 類型覆寫會影響台數口徑（D3，B 張範圍）：調查 B 已用 machine_key 重算、24 筆現役全對得上，"
                        "不自動搬；孤兒清單列出，待主管拍板",
}

#: **有搬的價值、但搬了會改變使用者現在看到的數字，所以先不搬、等主管／使用者拍板**的表，與理由。
#: 要搬：把它從這裡移除（一行），並補上對應測試。守門測試釘住這份名單，不能偷偷增減。
_R_OVERRIDE = ("人工覆寫／豁免／放行狀態：搬到正本會改變正本的台數、待納管或放行結果（D3 口徑），"
               "與 os_type_override 同待遇——維持現狀（不搬），孤兒清單列出，待主管／使用者拍板")
_R_QUEUE = ("待處理佇列／工作紀錄：搬到正本會讓正本多出（或少掉）待處理項目與工作歷程，改變使用者現在看到的待處理數字；"
            "維持現狀（不搬），孤兒清單列出，待拍板")
HOLD_FOR_DECISION: dict[str, str] = {
    "account_finding": "健檢「帳號稽核發現」（health_check._count_by）不分盤點輪次直接 COUNT：複本實量搬了會讓 102 台各多算舊輪次的"
                       "發現共 9,306 筆（0 筆屬最新輪，最新輪畫面不受影響）。要先決定：health_check 改只算最新一輪，再搬",
    # 審查 1 輪（2026-12-21）指出 os_type_override 與下列同類卻不同待遇：逐張用「搬過去會不會改變台數、待處理、權限或帳務數字」重判
    "count_role_override": "台數角色覆寫（count_bridge）：" + _R_OVERRIDE,
    "onboard_exempt": "納管豁免（manage_state／onboard_eligibility）：" + _R_OVERRIDE,
    "golive_run_lock": "上線執行鎖定：" + _R_OVERRIDE,
    "golive_run_unlock": "上線執行解鎖：" + _R_OVERRIDE,
    "golive_check": "上線檢查通過狀態（passed_at／passed_by，放行判斷）：" + _R_OVERRIDE,
    "provision_request": "開通申請單（核准流程）：" + _R_OVERRIDE,
    "win_onboard_state": "Windows 納管授權狀態（opted_in／revoked，權限）：" + _R_OVERRIDE,
    "ocp_cluster_override": "OCP 叢集歸屬人工覆寫：" + _R_OVERRIDE,
    "rack_position_override": "機櫃位置人工覆寫：" + _R_OVERRIDE,
    "cia_pending_change": "待同步到 CIA 的變更佇列：" + _R_QUEUE,
    "onboard_paste_pending": "貼上納管待辦：" + _R_QUEUE,
    "inv_task_row": "盤點任務逐筆：" + _R_QUEUE,
    "collect_account_probe": "收集帳號遷移探測狀態（收集記帳，A 張範圍）：" + _R_QUEUE,
    "alert_event": "告警事件（告警頻率／門檻統計的原料）：" + _R_QUEUE,
    "ft_job_host": "檔案傳送工作的逐主機紀錄（稽核／帳務歷程）：" + _R_QUEUE,
    "golive_run_job": "上線執行工作佇列：" + _R_QUEUE,
    "baseline_drift": "基線偏離項（status=open 待處理、decided_by／decided_at 人工判斷欄位）：空殼併回沒有基線的正本會讓正本亮"
                      "「基線失效」（health_check），而 golive_check 暫不搬、正本不在每日回檢名單，open 列會一直掛著沒人回檢；" + _R_OVERRIDE,
    "hk_scan": "目錄清理掃描佇列：" + _R_QUEUE,
    "checklist_item": "變更影響清單逐項（可編輯的處理狀態，blast_radius）：" + _R_QUEUE,
}

#: 以外鍵指向 hardware(asset_serial) 的表：空殼被這些表引用時 lifecycle.archive_merged 本來就拒絕併回
#: （代表那不是單純空殼，要人看），所以不在搬遷範圍。
FK_BLOCK = frozenset({"host_api_key", "personnel", "software", "host_metric_latest"})

#: 併回時會搬的表（人的判斷紀錄，供守門測試對照；執行時以 discover 掃描為準）。
MOVE_EXPECTED = frozenset({
    "aix_hdisk", "aix_hdisk_path", "aix_nic_port", "aix_path_collect", "alive_check_item", "asset_hba", "asset_nic", "collect_dispatch_result", "collect_ssh_trace", "config_audit_run",
    "doc_archive", "host_account", "host_connection", "host_iis",
    "host_package", "host_rebuild", "host_schedule", "host_service", "host_spec", "host_winservice",
    "package_change", "storage_host", "vuln_finding",
    "capacity_device_map", "win_collect_session", })

#: 名稱含 serial 但**不是**資產序號鍵的欄位（不在併回範圍），與理由。
#: 守門測試要求資料庫裡所有「欄名含 serial 又不叫 asset_serial」的欄位都在這裡登記過。
OTHER_SERIAL_COLUMNS: dict[tuple[str, str], str] = {
    ("hardware", "hw_serial"): "機器硬體序號（不是資產序號）",
    ("host_spec", "serial"): "收集到的機器硬體序號",
    ("cert_observation", "serial"): "憑證序號",
    ("cert_probe_observation", "serial"): "憑證序號",
    ("contract_row", "serial"): "合約清冊上的序號文字",
    ("contract_row", "matched_serials"): "多值文字（逗號分隔），歷史對照結果",
    ("daily_snapshot", "serials"): "多值文字，每日摘要（歷史）",
    ("cia_reg_item", "cia_serial"): "CIA 補登批次逐筆紀錄（批次證據；主鍵是 machine_key）",
    ("rack_diff_item", "serial"): "機櫃差異處理單的序號文字（帶 sys_key／bind_key；是否資產序號待查）",
    ("san_exception", "serial"): "SAN 例外單的序號文字（主鍵 machine_key；是否資產序號待查）",
    ("srv_sheet_off", "serial"): "匯入的下線表內容（原樣文字）",
    ("biz_ha_pair", "serial_a"): "HA 配對的輔助欄（主要鍵是 key_a／key_b＝machine_key）；併回不改，列待查",
    ("biz_ha_pair", "serial_b"): "HA 配對的輔助欄（主要鍵是 key_a／key_b＝machine_key）；併回不改，列待查",
    ("device_scope_mark", "serials"): "多值文字（標記當時涵蓋的序號）；主鍵是 machine_key，併回不改",
    ("rack_diagram_row", "serials"): "多值文字，機櫃圖列（可能指向已併走序號，併回不改；列為待查）",
    ("rack_diagram_review", "sys_serial"): "機櫃圖審核的系統序號（待查是否資產序號；併回不改）",
    ("flash_node", "enclosure_serial"): "儲存設備機箱序號",
    ("flash_system", "serial"): "儲存設備序號",
    ("storage_array", "serial"): "儲存設備序號",
    ("storage_fs", "serial"): "儲存設備序號",
    ("storage_fs_daily", "serial"): "儲存設備序號",
    ("storage_fs_status", "serial"): "儲存設備序號",
    ("storage_host", "serial"): "儲存設備序號",
    ("storage_host_map", "serial"): "儲存設備序號",
    ("storage_lun", "serial"): "儲存設備序號",
    ("storage_pool", "serial"): "儲存設備序號",
    ("storage_pool_daily", "serial"): "儲存設備序號",
    ("storage_relay_alert", "serial"): "儲存設備序號",
    ("storage_relay_health", "serial"): "儲存設備序號",
    ("aix_hdisk", "volume_serial"): "磁碟 volume 序號",
    ("merge_audit", "released_serial"): "釋放序號稽核（歷史）",
    ("merge_audit", "kept_serials"): "釋放序號稽核（歷史）",
    ("shell_merge_audit", "shell_serial"): "併回稽核（歷史）",
    ("shell_merge_audit", "target_serial"): "併回稽核（歷史）",
    ("serial_relink_log", "old_serial"): "補搬紀錄本身（記搬之前的序號）",
    ("serial_relink_log", "new_serial"): "補搬紀錄本身（記搬之後的序號）",
}


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def list_tables(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def serial_tables(conn: sqlite3.Connection) -> list[str]:
    """資料庫裡所有有 asset_serial 欄的表（不分要不要搬）。識別字比對不分大小寫。"""
    out = []
    for t in list_tables(conn):
        cols = {r[1].lower() for r in conn.execute(f"PRAGMA table_info({_q(t)})")}
        if SERIAL_COL in cols:
            out.append(t)
    return out


def discover(conn: sqlite3.Connection) -> list[str]:
    """併回時要搬的表：有 asset_serial 欄、不在 EXEMPT／HOLD_FOR_DECISION、不是外鍵指向 hardware 的表。執行時掃描，不寫死。"""
    skip = {t.lower() for t in EXEMPT} | {t.lower() for t in FK_BLOCK} | {t.lower() for t in HOLD_FOR_DECISION}
    return [t for t in serial_tables(conn) if t.lower() not in skip and not _fk_to_hardware(conn, t)]


def _fk_to_hardware(conn: sqlite3.Connection, table: str) -> bool:
    for fk in conn.execute(f"PRAGMA foreign_key_list({_q(table)})"):
        if str(fk[2]).lower() == "hardware" and str(fk[4] or "").lower() == SERIAL_COL:
            return True
    return False


def unregistered(conn: sqlite3.Connection, extra_tables: dict[str, Iterable[str]] | None = None) -> dict:
    """還沒進名單的表／欄（守門測試用）。

    extra_tables：{表名: 欄名們}，給「各模組程式碼裡懶建、但這個連線資料庫還沒建出來」的表（測試靜態掃描原始碼後傳入）。
    回 {"asset_serial_tables": [...], "other_serial_columns": [(表, 欄)...]}；兩者都空＝名單完整。
    """
    known = set(MOVE_EXPECTED) | set(EXEMPT) | set(FK_BLOCK) | set(HOLD_FOR_DECISION)
    cols_by_table: dict[str, set[str]] = {}
    for t in list_tables(conn):
        cols_by_table[t] = {r[1] for r in conn.execute(f"PRAGMA table_info({_q(t)})")}
    for t, cols in (extra_tables or {}).items():
        cols_by_table.setdefault(t, set()).update(cols)
    new_tables = sorted(t for t, cs in cols_by_table.items()
                        if SERIAL_COL in {c.lower() for c in cs} and t not in known)
    other = sorted((t, c) for t, cs in cols_by_table.items() for c in cs
                   if "serial" in c.lower() and c.lower() != SERIAL_COL and (t, c) not in OTHER_SERIAL_COLUMNS)
    return {"asset_serial_tables": new_tables, "other_serial_columns": other}


# ---------------------------------------------------------------- 搬遷

def collect_rowids(conn: sqlite3.Connection, tables: Iterable[str], serials: list[str]) -> dict[str, dict[str, list[int]]]:
    """{表: {序號: [rowid…]}}：這些序號在各表有哪幾列。一張表一次查詢（不是每個序號各查一次）。"""
    out: dict[str, dict[str, list[int]]] = {}
    if not serials:
        return out
    for t in tables:
        per: dict[str, list[int]] = {}
        for chunk in _chunks(serials, 500):
            ph = ",".join("?" for _ in chunk)
            for rid, s in conn.execute(
                    f"SELECT rowid, {SERIAL_COL} FROM {_q(t)} WHERE {SERIAL_COL} IN ({ph})", chunk):
                per.setdefault(s, []).append(rid)
        if per:
            out[t] = per
    return out


def _chunks(seq: list, n: int):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def move_rows(conn: sqlite3.Connection, table: str, rowids: list[int], old_serial: str,
              new_serial: str) -> tuple[int, list[int]]:
    """把 rowids 這幾列的序號從 old 改成 new。回 (搬了幾列, 因唯一鍵衝突而沒搬的 rowid)。

    只動 `asset_serial` 一欄；`AND asset_serial = old` 擋住「這幾列期間被別人改掉」的情況（不波及別的）。
    衝突＝正本那邊已有同鍵的列：**不覆蓋、不刪**，留在原處（序號仍是舊的），由呼叫端回報。"""
    moved = 0
    conflicts: list[int] = []
    for chunk in _chunks(list(rowids), 500):
        ph = ",".join("?" for _ in chunk)
        try:
            cur = conn.execute(
                f"UPDATE {_q(table)} SET {SERIAL_COL} = ? WHERE rowid IN ({ph}) AND {SERIAL_COL} = ?",
                (new_serial, *chunk, old_serial))
            moved += cur.rowcount
        except sqlite3.IntegrityError:
            for rid in chunk:          # 整批失敗（語句層級回滾，沒有半套）→ 逐列試，找出衝突的那幾列
                try:
                    cur = conn.execute(
                        f"UPDATE {_q(table)} SET {SERIAL_COL} = ? WHERE rowid = ? AND {SERIAL_COL} = ?",
                        (new_serial, rid, old_serial))
                    moved += cur.rowcount
                except sqlite3.IntegrityError:
                    conflicts.append(rid)
    return moved, conflicts


def table_counts(conn: sqlite3.Connection, tables: Iterable[str]) -> dict[str, int]:
    """各表總筆數（改前改後對帳用：只改序號欄，總筆數必須不變）。"""
    return {t: conn.execute(f"SELECT COUNT(*) FROM {_q(t)}").fetchone()[0] for t in tables}


def lazily_created_tables(source_dir) -> dict[str, set[str]]:
    """靜態掃描後端原始碼裡的 CREATE TABLE，回 {表: 欄名們}（守門測試用：各模組懶建的表不在 schema.sql 裡）。"""
    from pathlib import Path

    out: dict[str, set[str]] = {}
    pat = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`]?(\w+)[\"`]?\s*\(", re.I)
    for p in Path(source_dir).glob("*.py"):
        text = p.read_text(encoding="utf-8", errors="replace")
        for m in pat.finditer(text):
            body = _balanced(text, m.end() - 1)
            if body is None:
                continue
            cols = out.setdefault(m.group(1), set())
            for line in body.splitlines():
                line = line.split("--", 1)[0]
                for part in line.split(","):         # 同一行可能有好幾個欄位（key_a TEXT, key_b TEXT）
                    mm = re.match(r"^\s*[\"`]?([A-Za-z_]\w*)[\"`]?\s+(?:TEXT|INTEGER|REAL|BLOB|NUMERIC|VARCHAR|DATETIME)\b",
                                  part, re.I)
                    if mm:
                        cols.add(mm.group(1))
    return out


def _balanced(text: str, start: int) -> str | None:
    """text[start] 是 '('，回與它配對的 ')' 之前的內容（略過 -- 註解行裡的括號）。"""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "-" and text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[start + 1:i]
        i += 1
    return None
