"""主機 → 業務系統與等級（N19，2026-12-11）。

使用者：「這應該顯示類似 大洲系統 跟 L1~L3，沒有就沒有，這樣我納管才知道那些可能受影響」。
6.1 待納管／已納管、檔案傳送挑主機都用這一支，口徑只有一份。

## 怎麼對
- 一個 IP 對到資產庫裡所有「IP 欄含這個位址」的現役登記（CIA 一格常填兩個 IP，用 manage_state.ips_of 拆），
  再把同一台機器（system_stats.machine_key）的其他登記也算進來——同一台掛好幾個業務系統時全列。
- 業務系統名稱：業務系統對照表（business_system.name）；對照表沒有名稱時，跟 3.1 業務系統頁同一個退路
  （blast_radius._system_name）：用這個代碼底下登記的資產名稱（MIN(asset_name)）。連資產名稱都沒有才列代碼並標
  「對照表沒有」。（U69，2026-12-11 使用者：「應該要寫類似電子平台監控系統，不是 N-224」）
- 等級：業務系統的分級（手動覆寫 sys_class_override 優先，其次 sys_class；跟系統地圖、單點風險同一個口徑），
  對照表沒分級時看這筆登記自己的系統類別（hardware.system_category）；再看 CIA 的「群組名稱」（hardware.group_name，
  例：H2-第二類系統設備＝L2）；再看最新一份「伺服器資料彙整表」
  這台 IP 的「系統等級」欄（U73，2026-12-12 使用者：「CIA 表上都有講是什麼系統、哪個等級」；彙整表只當證據不改資產，
  這裡也只讀）。第一類＝L1、第二類＝L2、第三類＝L3。
  群組名稱不是第幾類（H4-測試設備、H9-IT 管理性系統…）且彙整表也沒有時，等級直接寫群組名稱本身（去掉 H4- 這種代碼：
  「測試設備」「IT 管理性系統」），不寫未分級（U74，2026-12-12 使用者：「照舊顯示未分級，不合理」）；排在 L3 之後、未分級之前。
  一台有好幾個系統時取最高（L1 > L2 > L3）。
- 不知道就講不知道：資產庫找不到這個 IP、或登記沒填業務系統代碼 →「未登記」；有系統但沒有分級 →「未分級」。
  不給預設值。退役的登記不算（system_stats.is_retired_row）。
"""
from __future__ import annotations

import sqlite3

LEVEL_OF = {"第一類": "L1", "第二類": "L2", "第三類": "L3"}
LEVEL_RANK = {"L1": 1, "L2": 2, "L3": 3, "未分級": 8, "未登記": 9}
OTHER_RANK = 5          # 群組名稱本身當等級（測試設備、IT 管理性系統…）：L3 之後、未分級之前


def rank(level: str | None) -> int:
    return LEVEL_RANK.get(level or UNRATED, OTHER_RANK)


def group_label(raw: str | None) -> str | None:
    """CIA 群組名稱去掉前面的代碼（H4-、H9- …）；空白回 None。"""
    import re

    s = re.sub(r"^\s*[A-Za-z]\d+\s*[-－_]\s*", "", (raw or "").strip()).strip()
    return s or None
NOT_REGISTERED = "未登記"
UNRATED = "未分級"


def _classes(conn: sqlite3.Connection) -> dict[str, tuple[str | None, dict]]:
    import system_stats

    out: dict[str, tuple[str | None, dict]] = {}
    try:
        cur = conn.execute("SELECT api_id, name, sys_class, sys_class_override FROM business_system").fetchall()
    except sqlite3.OperationalError as exc:   # 舊庫還沒有業務系統表：名稱、分級一律查不到；其他資料庫錯誤（鎖住…）要讓畫面顯示讀取失敗
        if "no such table" in str(exc):
            return out
        raise
    for b in cur:
        o = (b["sys_class_override"] or "").strip()
        # 覆寫優先、其次分級（同系統地圖／單點風險）；兩欄都過同一個認字規則。都沒填才回 None＝改看登記自己的系統類別
        raw = o or (b["sys_class"] or "").strip()
        cls = system_stats.class_from_label(raw)[0] if raw else None
        out[(b["api_id"] or "").strip()] = (LEVEL_OF.get(cls) if cls else None, {**dict(b), "_rated": bool(raw)})
    return out


def _srv_levels(conn: sqlite3.Connection) -> dict[str, str]:
    """最新一份伺服器資料彙整表：IP → 系統等級原字串。沒匯入過（沒有表）回空。"""
    import manage_state

    try:
        b = conn.execute("SELECT MAX(id) FROM srv_sheet_batch").fetchone()
        if not b or b[0] is None:
            return {}
        rows = conn.execute("SELECT ip, ips, sys_level FROM srv_sheet_row WHERE batch_id = ? "
                            "AND sys_level IS NOT NULL AND TRIM(sys_level) <> ''", (b[0],)).fetchall()
    except sqlite3.OperationalError as exc:   # 舊庫沒有彙整表＝這條退路不存在；其他錯誤要讓畫面顯示讀取失敗
        if "no such table" in str(exc) or "no such column" in str(exc):
            return {}
        raise
    out: dict[str, str] = {}
    for r in rows:
        for ip in {*manage_state.ips_of(r["ip"]), *manage_state.ips_of(r["ips"])}:
            out.setdefault(ip, r["sys_level"].strip())
    return out


def index(conn: sqlite3.Connection) -> dict[str, dict]:
    """IP → {systems:[{api_id, name, level, found}], level, text}。只含資產庫裡有登記的 IP；查不到的呼叫端用 of()。"""
    import manage_state
    import system_stats

    cls = _classes(conn)
    srv = _srv_levels(conn)
    # 對照表沒有名稱時的退路：同 3.1 業務系統頁（MIN(asset_name)，含退役那幾筆也一樣——系統頁就是這樣取的）
    fallback = {}
    for a, n in conn.execute("SELECT TRIM(api_id), MIN(NULLIF(TRIM(asset_name), '')) FROM hardware "
                             "WHERE api_id IS NOT NULL AND TRIM(api_id) <> '' GROUP BY TRIM(api_id)"):
        if n:
            fallback[a] = n
    # 不先濾掉沒填 IP 的登記：同一台（同主機名）另一筆沒填 IP 但掛了系統，也要算進這台（Antigravity 檢核 12-11）
    rows = [r for r in conn.execute(
        "SELECT asset_serial, hostname, ip, api_id, system_category, group_name, asset_status FROM hardware")
        if not system_stats.is_retired_row(r)]
    by_key: dict[str, dict[str, dict]] = {}          # 機器 → api_id → 系統
    key_of_ip: dict[str, set[str]] = {}
    seen_key: set[str] = set()
    for r in rows:
        ips = manage_state.ips_of(r["ip"])
        key = system_stats.machine_key(r["hostname"], ips[0] if ips else None, r["asset_serial"])
        seen_key.add(key)
        for ip in ips:
            key_of_ip.setdefault(ip, set()).add(key)
        api = (r["api_id"] or "").strip()
        if not api:
            continue
        lvl, b = cls.get(api, (None, None))
        if lvl is None and not (b or {}).get("_rated"):   # 對照表兩欄都沒填才看這筆登記自己的系統類別（填了但認不出＝未分級，不改看別處）
            lvl = LEVEL_OF.get(system_stats.class_from_label(r["system_category"])[0])
            if lvl is None:   # CIA 群組名稱（U73：使用者 12-12「這可以看出是哪一類」）
                lvl = LEVEL_OF.get(system_stats.class_from_label(r["group_name"])[0])
            if lvl is None:   # 再看伺服器資料彙整表這台的系統等級（任一個 IP 對到就用）
                lvl = next((LEVEL_OF.get(system_stats.class_from_label(srv[ip])[0]) for ip in ips if ip in srv
                            and LEVEL_OF.get(system_stats.class_from_label(srv[ip])[0])), None)
            if lvl is None:   # U74：群組名稱不是第幾類就寫群組名稱本身
                lvl = group_label(r["group_name"])
        sysd = by_key.setdefault(key, {})
        cur = sysd.get(api)
        name = (b or {}).get("name") or fallback.get(api) or None
        if cur is None:
            # found＝有名稱可顯示（對照表或資產名稱）；兩邊都沒有才標「對照表沒有」
            sysd[api] = {"api_id": api, "name": name or api, "found": bool(name), "level": lvl or UNRATED}
        elif rank(lvl) < rank(cur["level"]):
            cur["level"] = lvl
    out: dict[str, dict] = {}
    for ip, keys in key_of_ip.items():
        sysmap: dict[str, dict] = {}
        for k in keys:
            for api, s in (by_key.get(k) or {}).items():
                if api not in sysmap or rank(s["level"]) < rank(sysmap[api]["level"]):
                    sysmap[api] = dict(s)
        out[ip] = _pack(sorted(sysmap.values(), key=lambda s: (rank(s["level"]), s["name"])))
    return out


def scoped_index(conn: sqlite3.Connection) -> dict[str, dict]:
    """同 index，但同一個請求（fleet_cache.request_scope、同一條連線、中途沒寫過）裡只算一次（U109：6.1 待納管
    冷算時收集結果的設備證據與待納管列各算一遍）。回的是**同一個物件**：呼叫端只能讀、要改先 of() 拿副本。
    沒有請求範圍就照舊現算。"""
    import fleet_cache

    return fleet_cache.scope_memo(conn, "host_biz.index", lambda: index(conn))


def _pack(systems: list[dict]) -> dict:
    if not systems:
        return {"systems": [], "level": NOT_REGISTERED, "text": NOT_REGISTERED}
    level = min((s["level"] for s in systems), key=rank)
    text = "、".join(s["name"] + ("（對照表沒有）" if not s["found"] else "") for s in systems)
    return {"systems": systems, "level": level, "text": text}


def of(idx: dict[str, dict], ip: str | None) -> dict:
    """查一個 IP；資產庫找不到＝未登記。回傳新的 dict，呼叫端可以直接塞進列裡。"""
    got = idx.get((ip or "").strip())
    return dict(got) if got else _pack([])
