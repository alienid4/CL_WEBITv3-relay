"""SAN Fabric 整理（AIX 架構圖缺口 G6 線 E，2026-12-10）。

把每台 Brocade 交換器收到的唯讀輸出（`san_switch.raw_json`）整理成「Fabric」這一層：
- 這個 Fabric 有哪幾台交換器（`fabricshow`：domain、WWN、管理 IP、名稱、主交換器標記）
- 交換器之間怎麼串（`islshow`：本端埠 → 對端交換器／埠、速率、頻寬、TRUNK…）
- 生效 zone（`cfgactvshow`：生效設定名、zone、成員 WWPN／別名）
- 每台交換器這次收到哪幾段、哪幾段沒收到與原因（EMC／Connectrix OEM 的權限不足等）

**這支只讀資料庫、只解析文字，不連任何設備。** 指令白名單仍只有 `san_collector.READONLY_COMMANDS` 一份。

## 為什麼是「整份重建」
這幾張表全是 `san_switch` 的衍生資料（原文才是證據）。每次收集／匯入／重判讀後整份重建：
可重跑、結果只跟原文有關，不會因為收集先後殘留舊的成員或 ISL。

## WWPN／WWN 正規化（跟線 A FlashSystem、線 B VIOS 同一條規則）
小寫、去冒號、去 `0x`，必須剛好 16 個十六進位字元；不是 WWN（例：別名、`1,4` 這種 domain,port 成員）回空字串。

## 指令輸出格式出處
Brocade Fabric OS Command Reference（Dell／HP 重印版，53-1001764-02 等）：
- `fabricShow`：每列 `n: fffcNN WWN 管理IP FC-IP >"名稱"`，`>` 標的是 **principal（主）交換器**；結尾 `The Fabric has N switches`
- `islShow`：每列 `n: 本端埠-> 對端埠 對端WWN 對端domain 對端名稱 sp: 速率 bw: 頻寬 [TRUNK] [QOS]…`；
  埠號可能黏在一起（`6:162->160`）、速率可能是 `sp:--------`、不相容的寫 `41-> (incompatible)`
- `cfgActvShow`：`Effective configuration:` 之後 `cfg:` 生效設定名，`zone:` 後縮排列成員；沒有生效設定時寫 `no configuration in effect`（【推論】文字依版本可能不同）
- `Fabric Name:`（FOS 7.x 以後設了 fabric 名稱才會出現）【推論】，抓不到就退回用主交換器 WWN 辨識
"""
from __future__ import annotations

import json
import re
from datetime import datetime
import wwpn as _wwpn

WWN_RE = re.compile(r'(?:[0-9a-fA-F]{2}:){7}[0-9a-fA-F]{2}')
_IP_LIKE = re.compile(r'^(?:\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F:]*:[0-9a-fA-F:]+)$')

#: 指令 → 這段沒收到時，畫面上「缺哪一部分」要講的話
CMD_PART = {
    "switchname": "交換器名稱", "version": "韌體版本", "switchshow": "埠狀態與交換器角色",
    "fabricshow": "Fabric 成員", "nscamshow": "WWPN 對照", "nsshow": "埠上接的裝置",
    "cfgactvshow": "生效 Zone", "zoneshow": "定義過的全部 Zone", "alishow": "別名",
    "chassisshow": "機箱序號／電源風扇", "firmwareshow": "韌體主備版本", "islshow": "ISL 串接",
    "porterrshow": "埠錯誤計數", "sfpshow": "光模組",
}

#: 輸出短短幾行、內容是這些字樣＝設備拒絕或不支援（有的舊 FOS 拒絕時結束碼仍是 0）
_ERR_TEXT = re.compile(
    r'permission denied|not permitted|no chassis permission|rbac|insufficient|access denied|'
    r'unknown command|command not found|not supported|invalid command|not available|not allowed', re.I)

#: 正常一定有內容的指令：空白輸出＝沒收到（不可以當成「0 個成員／0 條 ISL／沒有 zone」）。
#: islshow 空白：fabricshow 認得出只有 1 台時算「0 條 ISL」（單台 Fabric 本來就沒有，U49）；其餘空白一律當沒收到。
MUST_OUTPUT = {"switchname", "version", "switchshow", "fabricshow", "cfgactvshow", "islshow", "chassisshow",
               "firmwareshow"}

ROLE_UNKNOWN = "查不到"   # 正式用語（v2 畫面禁用「不知道」）；意思是判不出來，不等於「沒有」


def norm_wwpn(w) -> str:
    """WWPN／WWN 正規化：一律走全站一把尺 wwpn.norm_wwpn（U52③）；不是 WWN 回空字串（這支的呼叫端吃字串）。"""
    return _wwpn.norm_wwpn(w) or ""


# ---------------------------------------------------------------- 指令收到沒有
def command_status(outputs: dict, failed: dict | None = None, commands: list[str] | None = None) -> dict:
    """每個白名單指令：收到／未收到＋原因。

    - 沒有這段輸出 → 未收到（沒跑，或離線畫面沒貼這段）
    - 結束碼非 0 → 未收到，原因取輸出第一行有字的（例：No chassis permission）
    - 結束碼 0 但輸出只有短短幾行、而且是拒絕／不支援字樣 → 未收到（舊 FOS 拒絕時結束碼也可能是 0）
    不丟例外：任何一段沒收到，其他段照收。
    """
    if commands is None:
        import san_collector
        commands = [c.split()[0] for c in san_collector.READONLY_COMMANDS]
    failed = failed or {}
    out: dict[str, dict] = {}
    for cmd in commands:
        rc = failed.get(cmd)                 # 結束碼一律保留（沒有輸出的失敗也要看得到）
        if cmd not in outputs:
            reason = f"結束碼 {rc}，沒有輸出" if rc not in (None, 0) else "沒有這段輸出（沒跑到，或離線畫面沒貼這段）"
            out[cmd] = {"state": "未收到", "reason": reason, "rc": rc}
            continue
        text = str(outputs.get(cmd) or "")
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        err_line = next((ln for ln in lines if _ERR_TEXT.search(ln)), None)
        if rc not in (None, 0):
            reason = err_line or (lines[0] if lines else "") or f"結束碼 {rc}，沒有輸出"
            out[cmd] = {"state": "未收到", "reason": reason[:200], "rc": rc}
        elif not lines and cmd == "islshow" and _single_switch(outputs):
            # 單台 Fabric（fabricshow 只有自己 1 台）本來就沒有 ISL：空白＝確定 0 條，不是「沒收到」（U49）
            out[cmd] = {"state": "收到", "reason": None, "rc": rc}
        elif not lines and cmd in MUST_OUTPUT:
            out[cmd] = {"state": "未收到", "reason": "輸出是空白（這個指令正常一定有內容），當成沒收到", "rc": rc}
        elif err_line and (len(lines) <= 6 or _ERR_TEXT.search(lines[0])):
            # 拒絕／不支援訊息可能有好幾行（例：rbac 說明＋提示），只要內容短或第一行就是拒絕字樣都算
            out[cmd] = {"state": "未收到", "reason": err_line[:200], "rc": rc}
        else:
            out[cmd] = {"state": "收到", "reason": None, "rc": rc}
    return out


def _single_switch(outputs: dict) -> bool:
    """fabricshow 有收到、認出剛好 1 台、而且（有寫的話）自報台數也是 1 → 單台 Fabric。認不出來一律 False（保守）。"""
    text = str((outputs or {}).get("fabricshow") or "")
    if not text.strip() or _ERR_TEXT.search(text):
        return False
    fab = parse_fabricshow(text)
    return len(fab["members"]) == 1 and fab.get("reported_count") in (None, 1)


def missing_parts(status: dict) -> list[str]:
    """沒收到的指令 → 「缺哪一部分」（畫面用）。"""
    return [f"{CMD_PART[c]}（{c}）" if c in CMD_PART else c
            for c, s in (status or {}).items() if s.get("state") != "收到"]


# ---------------------------------------------------------------- 解析（容錯：認不出來回空，不丟例外）
def parse_fabricshow(text: str) -> dict:
    """fabricshow → {"members": [...], "fabric_name": str|None, "reported_count": int|None}。

    每列欄寬各版不同，所以先用 `n: 交換器ID WWN` 定位，再從尾巴抓名稱（有引號或沒引號都可），
    中間的 IP 依序當管理 IP／FC IP。`>` 標的是 principal（主）交換器。IPv6 續行（只有一個位址）略過。
    """
    members: list[dict] = []
    for ln in (text or "").splitlines():
        m = re.match(r'^\s*(\d+):\s+([0-9a-fA-F]+)\s+(' + WWN_RE.pattern + r')\s+(.*?)\s*$', ln)
        if not m:
            continue
        rest = m.group(4)
        nm = re.search(r'(>)?\s*"([^"]*)"\s*$', rest)
        if nm:
            name, principal, pre = nm.group(2).strip(), bool(nm.group(1)), rest[:nm.start()]
        else:
            toks = rest.split()
            last = toks[-1] if toks else ""
            principal = last.startswith(">") or (len(toks) >= 2 and toks[-2] == ">")
            if _IP_LIKE.match(last.lstrip(">")):
                name, pre = "", " ".join(t for t in toks if t != ">")     # 沒有名稱：最後一欄是 IP，不當名稱
            else:
                name = last.lstrip(">")
                pre = " ".join(t for t in toks[:-1] if t != ">")
        ips = pre.split()
        members.append({
            "domain": m.group(1), "switch_id": m.group(2).lower(),
            "wwn": norm_wwpn(m.group(3)), "wwn_raw": m.group(3).lower(),
            "enet_ip": ips[0] if ips else None, "fc_ip": ips[1] if len(ips) > 1 else None,
            "name": name or None, "principal": principal,
        })
    fn = re.search(r'^\s*Fabric\s+Name\s*:\s*(\S.*?)\s*$', text or "", re.M | re.I)
    cnt = re.search(r'The Fabric has\s+(\d+)\s+switch', text or "", re.I)
    return {"members": members, "fabric_name": fn.group(1) if fn else None,
            "reported_count": int(cnt.group(1)) if cnt else None}


def parse_islshow(text: str) -> list[dict]:
    """islshow → ISL 清單。埠號可能黏在一起（`6:162->160`）、也可能是 slot/port；
    `41-> (incompatible)` 這種留一列、state 標不相容；「No ISL found」回空。"""
    out: list[dict] = []
    for ln in (text or "").splitlines():
        m = re.match(r'^\s*(\d+):\s*([\d/]+)\s*->\s*([\d/]+)\s+(' + WWN_RE.pattern + r')\s+(\d+)\s+(\S+)(.*)$', ln)
        if m:
            tail = m.group(7) or ""
            sp = re.search(r'sp:\s*([^\s]+)', tail)
            bw = re.search(r'bw:\s*([^\s]+)', tail)
            flags = [w for w in re.findall(r'\b[A-Z][A-Z_]{1,}\b', re.sub(r'(sp|bw):\s*\S+', ' ', tail))]
            spd = sp.group(1) if sp else None
            out.append({
                "local_port": m.group(2), "remote_port": m.group(3),
                "remote_wwn": norm_wwpn(m.group(4)), "remote_domain": m.group(5), "remote_name": m.group(6),
                "speed": None if (spd is None or set(spd) <= {"-"}) else spd,
                "bandwidth": bw.group(1) if bw else None, "flags": flags, "state": "正常",
            })
            continue
        m2 = re.match(r'^\s*(\d+):\s*([\d/]+)\s*->\s*\((\w[\w ]*)\)', ln)
        if m2:
            out.append({"local_port": m2.group(2), "remote_port": None, "remote_wwn": "", "remote_domain": None,
                        "remote_name": None, "speed": None, "bandwidth": None, "flags": [],
                        "state": "不相容" if "incompat" in m2.group(3).lower() else m2.group(3)})
    return out


def parse_effective(text: str) -> dict:
    """cfgactvshow → {"state": 有生效設定/沒有生效設定/空白, "cfg": 名稱, "zones": {zone: [成員…]}}。"""
    import san_parse

    t = text or ""
    if re.search(r'no\s+(?:effective\s+)?(?:zon(?:e|ing)\s+)?configuration(?:\s+is)?\s+in\s+effect'
                 r'|there\s+is\s+no\s+effective\s+(?:zon(?:e|ing)\s+)?configuration'
                 r'|no\s+effective\s+(?:zon(?:e|ing)\s+)?configuration', t, re.I):
        return {"state": "沒有生效設定", "cfg": None, "zones": {}}
    eff = re.split(r'^\s*Effective configuration:\s*$', t, maxsplit=1, flags=re.M | re.I)
    body = eff[1] if len(eff) > 1 else t
    cfg, zones = san_parse.parse_cfgactvshow(body)
    if not cfg and not zones:
        return {"state": "空白", "cfg": None, "zones": {}}
    return {"state": "有生效設定", "cfg": cfg, "zones": zones}


def member_kind(mem: str) -> str:
    s = (mem or "").strip()
    if WWN_RE.fullmatch(s):
        return "wwpn"
    if re.fullmatch(r'\d+\s*,\s*\d+', s):
        return "domain,port"
    return "alias"


# ---------------------------------------------------------------- 資料表
SCHEMA = """
CREATE TABLE IF NOT EXISTS san_fabric (
    fabric_key      TEXT PRIMARY KEY,   -- name:<fabric 名稱> / wwn:<主交換器 WWN> / sw:<交換器 WWN 或 IP>
    key_basis       TEXT,               -- fabric_name / principal_wwn / member_wwn / switch_only
    fabric_name     TEXT,
    principal_wwn   TEXT,               -- 正規化（小寫、去冒號）
    principal_name  TEXT,
    switch_count    INTEGER,            -- fabricshow 列出的成員數（沒有 fabricshow 就是收過的台數）
    collected_count INTEGER,            -- 其中我們收過幾台
    isl_count       INTEGER,            -- NULL＝islshow 沒收到（查不到，不是 0 條）
    isl_state       TEXT,               -- 收到／部分收到／未收到
    effective_cfg   TEXT,
    effective_state TEXT,               -- 有生效設定／沒有生效設定／空白／未收到
    zone_count      INTEGER,            -- 生效 zone 個數；NULL＝cfgactvshow 沒收到或認不出
    zone_member_count INTEGER,          -- 生效 zone 成員列數（＝下鑽「生效 Zone」的筆數）；NULL 同上
    zone_source     TEXT,               -- 生效 zone 取自哪一台（IP）
    source_ips      TEXT,               -- JSON：這個 fabric 的資料來自哪幾台
    status          TEXT,               -- 正常／只收到一半
    missing         TEXT,               -- JSON：缺哪一部分（哪台、哪段）
    collected_at    TEXT,               -- 來源交換器裡最新的一次收集時間
    rebuilt_at      TEXT
);
CREATE TABLE IF NOT EXISTS san_fabric_switch (
    ip              TEXT PRIMARY KEY,   -- 我們收過的交換器（san_switch.ip）
    fabric_key      TEXT,
    switch_name     TEXT,
    switch_wwn      TEXT,
    domain          TEXT,
    switch_role     TEXT,               -- Principal／Subordinate／查不到
    role_source     TEXT,               -- switchshow／fabricshow／（空＝查不到）
    chassis_state   TEXT,               -- 收到／未收到
    chassis_reason  TEXT,
    cmd_status      TEXT,               -- JSON：每個指令 收到/未收到＋原因
    status          TEXT,               -- 正常／只收到一半
    missing         TEXT,               -- JSON：缺哪一部分
    collected_at    TEXT
);
CREATE TABLE IF NOT EXISTS san_fabric_member (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    fabric_key   TEXT NOT NULL,
    wwn          TEXT NOT NULL,         -- 正規化；收過但查不到 WWN 的交換器是空字串
    domain       TEXT,
    enet_ip      TEXT,
    fc_ip        TEXT,
    name         TEXT,
    is_principal INTEGER,
    collected_ip TEXT,                  -- 我們收過的話，是哪一台（san_switch.ip）；NULL＝沒收到
    reported_by  TEXT,                  -- 哪一台的 fabricshow 列出它
    collected_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_san_fabric_member_key ON san_fabric_member(fabric_key);
CREATE TABLE IF NOT EXISTS san_fabric_isl (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    fabric_key    TEXT NOT NULL,
    local_wwn     TEXT,
    local_name    TEXT,
    local_port    TEXT,
    remote_wwn    TEXT,
    remote_name   TEXT,
    remote_domain TEXT,
    remote_port   TEXT,
    speed         TEXT,
    bandwidth     TEXT,
    flags         TEXT,                 -- TRUNK QOS …
    state         TEXT,                 -- 正常／不相容
    reported_by   TEXT,                 -- 哪幾台回報（兩端都收到時兩台）
    collected_at  TEXT
);
CREATE TABLE IF NOT EXISTS san_fabric_zone (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    fabric_key   TEXT NOT NULL,
    cfg_name     TEXT,
    zone_name    TEXT NOT NULL,
    member       TEXT,                  -- 原文成員（WWPN、別名或 domain,port）
    member_kind  TEXT,                  -- wwpn／alias／domain,port
    member_wwpn  TEXT,                  -- 正規化 WWPN（別名會用 alishow 展開；展不開留空）
    member_alias TEXT,
    reported_by  TEXT,
    collected_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_san_fabric_zone_key ON san_fabric_zone(fabric_key);
CREATE INDEX IF NOT EXISTS idx_san_fabric_zone_wwpn ON san_fabric_zone(member_wwpn);
CREATE INDEX IF NOT EXISTS idx_san_fabric_isl_key ON san_fabric_isl(fabric_key);
"""

_TABLES = ("san_fabric", "san_fabric_switch", "san_fabric_member", "san_fabric_isl", "san_fabric_zone")


def ensure(conn) -> None:
    """建表（可重跑）。只在啟動時呼叫（db.init_db）；重建與讀取 API 都不跑 DDL（executescript 會隱式 COMMIT）。"""
    conn.executescript(SCHEMA)


def rebuild_if_empty(conn) -> dict | None:
    """啟動時用：有收過的交換器、Fabric 表卻是空的（剛升版）→ 從既有原文整理一次。不連任何設備。
    失敗由呼叫端（db.init_db）接住、寫 log，不擋開機。"""
    has_sw = conn.execute("SELECT COUNT(*) FROM san_switch").fetchone()[0]
    if not has_sw or conn.execute("SELECT COUNT(*) FROM san_fabric_switch").fetchone()[0]:
        return None
    return rebuild(conn)


# ---------------------------------------------------------------- 重建
_EMPTY_FAB = {"members": [], "fabric_name": None, "reported_count": None}
_NO_EFF = {"state": "未收到", "cfg": None, "zones": {}}


def _load_obj(s) -> dict:
    """JSON 欄位 → dict；壞掉或不是物件一律當空的（型別不對不可以讓整批重建失敗）。"""
    try:
        v = json.loads(s) if s else {}
    except (ValueError, TypeError):  # 刻意靜默：壞掉的 JSON 當「沒有這段」，下游會標未收到／只收到一半，不會顯示成正常
        return {}
    return v if isinstance(v, dict) else {}


def _switch_facts(row) -> dict:
    """一台 san_switch → 整理需要的事實。沒有原文時退回 data_json（能整理的就少）。"""
    import san_parse

    raw = {str(k): v for k, v in _load_obj(row["raw_json"]).items() if isinstance(v, str)}
    data = _load_obj(row["data_json"])
    status = data.get("cmd_status")
    status = {str(k): v for k, v in status.items() if isinstance(v, dict)} if isinstance(status, dict) else {}
    if not status:
        if raw:
            status = command_status(raw)
        else:
            status = {"原文": {"state": "未收到", "reason": "這台沒有留下原文（早期收集或舊版匯入），重收一次才有 Fabric 細節", "rc": None}}

    def ok(cmd):
        return (status.get(cmd) or {}).get("state") == "收到" and cmd in raw

    info = san_parse.parse_switchshow(raw["switchshow"])[0] if ok("switchshow") else {}
    fab = parse_fabricshow(raw["fabricshow"]) if ok("fabricshow") else dict(_EMPTY_FAB)
    old_fab = data.get("fabric")
    if not fab["members"] and not raw and isinstance(old_fab, list):
        fab["members"] = [{"domain": f.get("domain"), "switch_id": None, "wwn": norm_wwpn(f.get("wwn")),
                           "wwn_raw": f.get("wwn"), "enet_ip": f.get("enet_ip"), "fc_ip": None,
                           "name": f.get("name"), "principal": False}
                          for f in old_fab if isinstance(f, dict) and norm_wwpn(f.get("wwn"))]
    d_wwn = data.get("switch_wwn") if isinstance(data.get("switch_wwn"), str) else None
    d_name = data.get("switch") if isinstance(data.get("switch"), str) else None
    sw_wwn = norm_wwpn(info.get("switchWwn") or d_wwn or row["switch_wwn"])
    sw_name = info.get("switchName") or (d_name if d_name != "?" else None) or row["switch_name"]
    if not sw_wwn and fab["members"]:
        # switchshow 沒收到：用「我們連的管理 IP」在 fabricshow 裡找自己這台（對不到就留空，不猜）
        mine = [m for m in fab["members"] if m.get("enet_ip") == row["ip"]]
        if len(mine) == 1:
            sw_wwn = mine[0]["wwn"]
            sw_name = sw_name or mine[0]["name"]
    isl_ok = ok("islshow")
    isls = parse_islshow(raw["islshow"]) if isl_ok else []
    eff = parse_effective(raw["cfgactvshow"]) if ok("cfgactvshow") else dict(_NO_EFF)
    aliases = san_parse.parse_alishow(raw["alishow"]) if ok("alishow") else {}
    fab_name = fab.get("fabric_name") or info.get("Fabric Name") or info.get("fabricName")

    # 角色：switchshow 的 switchRole 為準；沒有就看 fabricshow 的 > 標記；都沒有＝查不到（不是「沒有」）
    role, role_src = ROLE_UNKNOWN, ""
    r = str(info.get("switchRole") or "").strip()
    mine = next((m for m in fab["members"] if sw_wwn and m["wwn"] == sw_wwn), None)
    if r:
        role, role_src = r, "switchshow"
    elif mine is not None and any(m["principal"] for m in fab["members"]):
        role, role_src = ("Principal" if mine["principal"] else "Subordinate"), "fabricshow"
    domain = info.get("switchDomain") or (mine["domain"] if mine else None)

    missing = missing_parts(status)
    if eff["state"] == "空白":
        missing.append("生效 Zone（cfgactvshow 有輸出但認不出內容）")
    rc = fab.get("reported_count")
    if rc is not None and rc != len(fab["members"]):
        missing.append(f"Fabric 成員（fabricshow 寫 {rc} 台，只認出 {len(fab['members'])} 台）")
    ch = status.get("chassisshow") or {}
    return {
        "ip": row["ip"], "name": sw_name, "wwn": sw_wwn, "domain": domain, "role": role, "role_src": role_src,
        "chassis_state": "收到" if ch.get("state") == "收到" else "未收到", "chassis_reason": ch.get("reason"),
        "status": status, "missing": missing, "fab": fab, "fab_name": fab_name,
        "isls": isls, "isl_ok": isl_ok, "eff": eff, "aliases": aliases, "collected_at": row["collected_at"] or "",
    }


def _failed_facts(row, exc: BaseException) -> dict:
    """單台整理失敗：這台照樣列出來、標只收到一半並寫原因，不打斷整批。"""
    reason = f"整理失敗：{type(exc).__name__}: {exc}"[:200]
    return {
        "ip": row["ip"], "name": row["switch_name"], "wwn": norm_wwpn(row["switch_wwn"]), "domain": None,
        "role": ROLE_UNKNOWN, "role_src": "", "chassis_state": "未收到", "chassis_reason": None,
        "status": {"整理": {"state": "未收到", "reason": reason, "rc": None}}, "missing": [reason],
        "fab": dict(_EMPTY_FAB), "fab_name": None, "isls": [], "isl_ok": False, "eff": dict(_NO_EFF),
        "aliases": {}, "collected_at": row["collected_at"] or "",
    }


def rebuild(conn) -> dict:
    """從 san_switch 整份重建 Fabric 五張表（衍生資料，可重跑）。回傳摘要。

    讀 san_switch、刪、建整段包在 BEGIN IMMEDIATE 裡：兩個收集同時入庫時，後到的等前一個做完才讀，
    不會拿舊快照把別台剛入庫的 Fabric 資料刪掉。失敗整段回滾（舊的 Fabric 表原封不動）。
    """
    if conn.in_transaction:
        conn.commit()          # 呼叫端（store／reparse）都已經 commit；這裡只是收尾，免得 BEGIN 撞上未結束的交易
    conn.execute("BEGIN IMMEDIATE")
    try:
        summary = _rebuild_locked(conn)
        conn.commit()
        return summary
    except BaseException:
        conn.rollback()
        raise


def _rebuild_locked(conn) -> dict:
    rows = conn.execute("SELECT ip, switch_name, switch_wwn, raw_json, data_json, collected_at FROM san_switch").fetchall()
    facts = []
    bad = 0
    for r in rows:
        try:
            facts.append(_switch_facts(r))
        except Exception as exc:  # noqa: BLE001 - 單台資料壞掉不可打斷整批；這台標只收到一半並寫原因（見 _failed_facts）
            facts.append(_failed_facts(r, exc))
            bad += 1

    # 分群：fabricshow 成員 WWN 有交集（ISL 串接）的交換器＝同一個 fabric
    parent = list(range(len(facts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[str, int] = {}
    for i, f in enumerate(facts):
        keys = {m["wwn"] for m in f["fab"]["members"] if m["wwn"]}
        if f["wwn"]:
            keys.add(f["wwn"])
        for k in keys:
            if k in owner:
                parent[find(i)] = find(owner[k])
            else:
                owner[k] = i
    groups: dict[int, list[dict]] = {}
    for i, f in enumerate(facts):
        groups.setdefault(find(i), []).append(f)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for t in _TABLES:
        conn.execute(f"DELETE FROM {t}")       # 衍生資料整份重建（原文在 san_switch，不動）

    summary = {"fabrics": 0, "switches": len(facts), "partial": 0, "isls": 0, "zones": 0, "parse_failed": bad}
    used_keys: set[str] = set()
    for grp in groups.values():
        grp.sort(key=lambda f: f["collected_at"], reverse=True)       # 最新的在前
        latest = grp[0]
        group_miss: list[str] = []          # fabric 層級的缺漏（不屬於某一台）

        # 成員：以最新一份認得出成員的 fabricshow 為準（舊快照不可讓已拆離的交換器復活）
        base = next((f for f in grp if f["fab"]["members"]), None)
        members: dict[str, dict] = {}       # 成員鍵（WWN；沒有 WWN 用 ip:<IP>）→ 成員
        if base:
            for m in base["fab"]["members"]:
                if m["wwn"] and m["wwn"] not in members:
                    members[m["wwn"]] = {**m, "reported_by": base["ip"], "collected_at": base["collected_at"]}
            diff = [f["ip"] for f in grp if f is not base and f["fab"]["members"]
                    and {m["wwn"] for m in f["fab"]["members"] if m["wwn"]} != set(members)]
            if diff:
                group_miss.append(f"成員清單不一致：{'、'.join(diff)} 的 fabricshow 跟最新一份（{base['ip']}）不同，以最新為準")

        # 收過的交換器對到成員：先比 WWN，再比管理 IP；都對不上就自己加一列。同一個成員有多個 IP 時取最新那台
        coll: dict[str, dict] = {}
        for f in grp:
            mk = f["wwn"] if f["wwn"] in members else None
            if mk is None:
                hit = [k for k, m in members.items() if m.get("enet_ip") == f["ip"]]
                mk = hit[0] if len(hit) == 1 else None
            if mk is None:
                mk = f["wwn"] or f"ip:{f['ip']}"
                members.setdefault(mk, {"domain": f["domain"], "wwn": f["wwn"], "enet_ip": f["ip"], "fc_ip": None,
                                        "name": f["name"], "principal": f["role"] == "Principal" and base is None,
                                        "reported_by": f["ip"], "collected_at": f["collected_at"]})
            f["member_key"] = mk
            coll.setdefault(mk, f)

        fab_names = [f["fab_name"] for f in grp if f["fab_name"]]
        principal = next((m for m in members.values() if m["principal"] and m["wwn"]), None)
        if fab_names:
            base_key, basis = f"name:{fab_names[0]}", "fabric_name"
        elif principal:
            base_key, basis = f"wwn:{principal['wwn']}", "principal_wwn"
        elif any(m["wwn"] for m in members.values()):
            base_key, basis = f"wwn:{min(m['wwn'] for m in members.values() if m['wwn'])}", "member_wwn"
        else:
            base_key, basis = f"sw:{latest['ip']}", "switch_only"
        key = base_key
        if key in used_keys:               # 兩個不相連的 fabric 撞名：先加主交換器 WWN（沒有就 IP），還撞就加序號
            key = f"{base_key}#{principal['wwn'] if principal else latest['ip']}"
        n = 1
        while key in used_keys:
            n += 1
            key = f"{base_key}#{n}"
        used_keys.add(key)

        # ISL：兩端都收到會各報一次，同一條線只留一列；本端 WWN 缺時用成員表補
        isl_from = [f for f in grp if f["isl_ok"]]
        isls: dict[tuple, dict] = {}
        for f in isl_from:
            lw = f["wwn"] or members[f["member_key"]].get("wwn") or ""
            for l in f["isls"]:
                a = (lw or f"ip:{f['ip']}", l["local_port"])
                k2 = tuple(sorted([a, (l["remote_wwn"], l["remote_port"] or "?")])) if l["remote_wwn"] else (a, ("?", "?"))
                if k2 in isls:
                    isls[k2]["reported_by"].add(f["ip"])
                    continue
                isls[k2] = {**l, "local_wwn": lw, "local_name": f["name"] or members[f["member_key"]].get("name"),
                            "reported_by": {f["ip"]}, "collected_at": f["collected_at"]}
        isl_state = "未收到" if not isl_from else ("收到" if len(isl_from) == len(grp) else "部分收到")

        # 生效 zone：fabric 層級的設定，照收集時間取最新一台「有收到而且認得出」的（停用了也算數）
        zsrc = next((f for f in grp if f["eff"]["state"] in ("有生效設定", "沒有生效設定")), None)
        if zsrc:
            eff = zsrc["eff"]
            cfgs = {f["eff"]["cfg"] for f in grp if f["eff"]["state"] in ("有生效設定", "沒有生效設定")}
            if len(cfgs) > 1:
                group_miss.append(f"生效設定不一致：各台回報 {'、'.join(str(c or '無') for c in cfgs)}，以最新一份（{zsrc['ip']}）為準")
        else:
            blank = any(f["eff"]["state"] == "空白" for f in grp)
            eff = {"state": "空白" if blank else "未收到", "cfg": None, "zones": {}}
        zone_known = eff["state"] in ("有生效設定", "沒有生效設定")
        alias_map: dict[str, list[str]] = {}
        wwpn2alias: dict[str, str] = {}
        for f in grp:
            for a, ws in f["aliases"].items():
                alias_map.setdefault(a, ws)
                for w in ws:
                    wwpn2alias.setdefault(norm_wwpn(w), a)
        zone_member_rows = 0
        for z, mems in (eff["zones"] or {}).items():
            zone_rows = []
            for mem in mems:
                kind = member_kind(mem)
                if kind == "wwpn":
                    w = norm_wwpn(mem)
                    zone_rows.append((mem, kind, w, wwpn2alias.get(w)))
                elif kind == "alias" and alias_map.get(mem):
                    for w in alias_map[mem]:         # 別名展開成 WWPN（一個別名可對多個）
                        zone_rows.append((mem, kind, norm_wwpn(w), mem))
                else:                                # 展不開的別名、domain,port：WWPN 留空，不猜
                    zone_rows.append((mem, kind, "", mem if kind == "alias" else None))
            for (m0, k0, w0, a0) in zone_rows:
                conn.execute(
                    "INSERT INTO san_fabric_zone (fabric_key, cfg_name, zone_name, member, member_kind, member_wwpn, "
                    "member_alias, reported_by, collected_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (key, eff["cfg"], z, m0, k0, w0 or None, a0, zsrc["ip"], zsrc["collected_at"]))
            zone_member_rows += len(zone_rows)
            summary["zones"] += 1

        miss = [{"ip": f["ip"], "switch": f["name"], "parts": f["missing"]} for f in grp if f["missing"]]
        not_collected = [m for k, m in members.items() if k not in coll]
        status = "只收到一半" if (miss or group_miss or not_collected) else "正常"

        for k, m in members.items():
            conn.execute(
                "INSERT INTO san_fabric_member (fabric_key, wwn, domain, enet_ip, fc_ip, name, is_principal, "
                "collected_ip, reported_by, collected_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (key, m.get("wwn") or "", m.get("domain"), m.get("enet_ip"), m.get("fc_ip"), m.get("name"),
                 1 if m.get("principal") else 0, coll[k]["ip"] if k in coll else None,
                 m.get("reported_by"), m.get("collected_at")))
        for l in isls.values():
            conn.execute(
                "INSERT INTO san_fabric_isl (fabric_key, local_wwn, local_name, local_port, remote_wwn, remote_name, "
                "remote_domain, remote_port, speed, bandwidth, flags, state, reported_by, collected_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, l["local_wwn"] or None, l["local_name"], l["local_port"], l["remote_wwn"] or None,
                 l["remote_name"], l["remote_domain"], l["remote_port"], l["speed"], l["bandwidth"],
                 " ".join(l["flags"]) or None, l["state"], ",".join(sorted(l["reported_by"])), l["collected_at"]))
        for f in grp:
            conn.execute(
                "INSERT INTO san_fabric_switch (ip, fabric_key, switch_name, switch_wwn, domain, switch_role, role_source, "
                "chassis_state, chassis_reason, cmd_status, status, missing, collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (f["ip"], key, f["name"], f["wwn"] or None, f["domain"], f["role"], f["role_src"] or None,
                 f["chassis_state"], f["chassis_reason"], json.dumps(f["status"], ensure_ascii=False),
                 "只收到一半" if f["missing"] else "正常", json.dumps(f["missing"], ensure_ascii=False), f["collected_at"]))
            if f["missing"]:
                summary["partial"] += 1
        conn.execute(
            "INSERT INTO san_fabric (fabric_key, key_basis, fabric_name, principal_wwn, principal_name, switch_count, "
            "collected_count, isl_count, isl_state, effective_cfg, effective_state, zone_count, zone_member_count, "
            "zone_source, source_ips, status, missing, collected_at, rebuilt_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, basis, fab_names[0] if fab_names else None, principal["wwn"] if principal else None,
             principal.get("name") if principal else None,
             # 加總＝下鑽：成員／已收＝成員表的列數／有 collected_ip 的列數；沒收到的計數存 NULL（查不到≠0）
             len(members), len(coll), len(isls) if isl_from else None, isl_state,
             eff["cfg"], eff["state"], len(eff["zones"] or {}) if zone_known else None,
             zone_member_rows if zone_known else None, zsrc["ip"] if zsrc else None,
             json.dumps([f["ip"] for f in grp], ensure_ascii=False), status,
             json.dumps({"switches": miss, "fabric": group_miss,
                         "not_collected": [m.get("name") or m.get("wwn") or "?" for m in not_collected]},
                        ensure_ascii=False),
             latest["collected_at"], now))
        summary["fabrics"] += 1
        summary["isls"] += len(isls)
    return summary


# ---------------------------------------------------------------- 查詢（API 用；只讀，不跑 DDL）
def _rows(conn, sql, params=()):
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _json_cols(rows: list[dict], cols: tuple) -> None:
    for r in rows:
        for k in cols:
            try:
                r[k] = json.loads(r[k] or "null")
            except ValueError:
                r[k] = None


def overview(conn) -> dict:
    fabrics = _rows(conn, "SELECT * FROM san_fabric ORDER BY COALESCE(fabric_name, principal_name, fabric_key)")
    _json_cols(fabrics, ("source_ips", "missing"))
    switches = _rows(conn, "SELECT * FROM san_fabric_switch ORDER BY switch_name")
    _json_cols(switches, ("cmd_status", "missing"))
    return {"fabrics": fabrics, "switches": switches,
            "partial": sum(1 for s in switches if s["status"] != "正常"),
            "rebuilt_at": max((f["rebuilt_at"] or "" for f in fabrics), default=None) or None}


def detail(conn, fabric_key: str | None = None) -> dict:
    """成員（含我們有沒有收過那台）、ISL、生效 zone。fabric_key 空＝全部。"""
    where, p = ("WHERE fabric_key = ?", (fabric_key,)) if fabric_key else ("", ())
    members = _rows(conn, f"SELECT * FROM san_fabric_member {where} ORDER BY fabric_key, CAST(domain AS INTEGER), name", p)
    by_ip = {r["ip"]: r for r in _rows(conn, "SELECT ip, switch_role, role_source, status, missing, "
                                             "chassis_state, chassis_reason FROM san_fabric_switch")}
    has_principal = {m["fabric_key"] for m in members if m["is_principal"]}
    for m in members:
        # 對應關係在重建時就定好（collected_ip），這裡照用——總覽的「已收」跟這裡的筆數才會一致
        s = by_ip.get(m["collected_ip"]) if m["collected_ip"] else None
        # 沒收過的成員：fabricshow 有標主交換器時，其他台就是 Subordinate；整個 fabric 都沒標＝查不到
        guess = "Principal" if m["is_principal"] else ("Subordinate" if m["fabric_key"] in has_principal else ROLE_UNKNOWN)
        m["switch_role"] = (s["switch_role"] if s and s["switch_role"] != ROLE_UNKNOWN else None) or guess
        m["collect_status"] = s["status"] if s else "沒收到"
        try:
            m["missing"] = json.loads(s["missing"]) if s and s["missing"] else []
        except ValueError:
            m["missing"] = []
        m["chassis_state"] = s["chassis_state"] if s else None
        m["chassis_reason"] = s["chassis_reason"] if s else None
    isls = _rows(conn, f"SELECT * FROM san_fabric_isl {where} ORDER BY fabric_key, local_name, local_port", p)
    zones = _rows(conn, f"SELECT * FROM san_fabric_zone {where} ORDER BY fabric_key, zone_name, member", p)
    return {"members": members, "isls": isls, "zones": zones}
