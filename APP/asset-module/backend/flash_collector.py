"""IBM FlashSystem（例：FS5300）唯讀收集器（G1，2026-12-10）。

用途：控制器（節點）、儲存埠 WWPN、主機（含主機 WWPN）、主機→LUN（vdisk_UID、容量、SCSI id）入庫，
給 G4（AIX hdisk 的 Volume Serial＝vdisk_UID）與 G5（主機頁 SAN 路徑卡）接。

安全模式（跟 SAN／HMC 收集同一套，⚠ 危險區 D2）：
- SSH 走 `onboard_engine.open_ssh_session`（整次收集登入一次、同一條連線跑全部指令；程式內 paramiko，密碼只在記憶體、不進 argv、不落地、不寫 log；
  主機金鑰 accept-new 寫 known_hosts）。**不用外部 ssh 指令帶密碼、不把編碼過的腳本餵給 shell**（SOC 規則）。
- **只跑唯讀白名單**（READONLY_COMMANDS＋`lshost -delim : <純數字 id>`）。每一條送出前都過 `assert_readonly()`，
  不在名單上的一律丟 ValueError、不連線——呼叫端不能塞任何指令。全部是 ls* 查詢，沒有 mk*／rm*／ch*。
- 帳號：設備上建的唯讀帳號（`webit3sc`，使用者群組 Monitor）；憑證由呼叫端給（當場輸入或收集憑證庫 kind=storage），
  本模組**不儲存任何帳密**，只存解析後的結果與原始輸出（raw_json，日後可重判讀不必重連）。
- ⚠ `lshostvolumemap` 不存在（官方查證 2026-12-10），不可用；主機→LUN 用 `lshostvdiskmap`（不帶主機＝全部主機）。

失敗分四種（畫面與收集紀錄都講得出是哪一種）：連不上／認證失敗／指令被拒／解析失敗；部分指令失敗＝只收到一半（照樣入庫，
沒收到的那幾張表保留上次結果、畫面標缺哪個）。必要指令全部失敗＝這次沒收到東西，不覆蓋上次結果。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

#: 唯讀白名單（固定字串，一字不差才放行）。key＝指令名（也是 raw_json 的 key）。
READONLY_COMMANDS: dict[str, str] = {
    "lssystem": "lssystem -delim :",
    "lsnodecanister": "lsnodecanister -delim :",
    "lsportfc": "lsportfc -delim :",
    "lshost": "lshost -delim :",
    "lshostvdiskmap": "lshostvdiskmap -delim :",
    "lsvdisk": "lsvdisk -delim :",
    "lseventlog": "lseventlog -delim :",
    # G5（2026-12-11）：誰（主機 WWPN）實際登入了哪個儲存埠。IBM 官方 lsfabric 頁：不帶參數＝列出全部、
    # 輸出欄 remote_wwpn:remote_nportid:id:node_name:local_wwpn:local_port:local_nportid:state:name:cluster_name:type、
    # 上限 16,384 筆（https://www.ibm.com/docs/en/flashsystem-5x00/8.6.x?topic=commands-lsfabric，2026-12-11 查閱）。
    # Monitor 角色能不能跑官方頁沒寫【未查證】→ 放在可選：被拒只記這條，不影響其他資料。
    "lsfabric": "lsfabric -delim :",
}
#: 每台主機的 WWPN 只在單筆檢視（lshost <id>）才有；id 只收純數字（擋指令注入）
HOST_DETAIL_CMD = "lshost -delim : {id}"
_HOST_DETAIL_RE = re.compile(r"^lshost -delim : \d{1,6}$")
#: 少了任何一個，畫面就標「只收到一半」（lseventlog 是可選，缺了只記一筆問題）
IMPORTANT = ("lssystem", "lsnodecanister", "lsportfc", "lshost", "lshostvdiskmap", "lsvdisk")
#: 這幾個全部失敗＝這次沒收到東西（不覆蓋上次結果）
MIN_REQUIRED = ("lsportfc", "lshost", "lshostvdiskmap", "lsvdisk")
MAX_HOST_DETAIL = 300
#: 上次成功收集超過幾天算「過期」（G9 R12：逾 7 天轉灰、不亮紅）
STALE_DAYS = 7

KIND_LABEL = {"connect": "連不上", "auth": "認證失敗", "rejected": "指令被拒", "parse": "解析失敗",
              "partial": "只收到一半", "ok": "正常", "paused": "進盤中停止", "error": "未預期錯誤"}
#: 缺了哪些，畫面上怎麼講（lshost_detail＝部分主機的 WWPN 沒收到）
MISSING_LABEL = {"lshost_detail": "部分主機的 WWPN（lshost <id>）"}
#: lshost <id> 連續幾台連不上就停（設備限流／瞬斷時不要一直開新連線；已收的主表照樣入庫、標只收到一半）
DETAIL_BREAKER = 3


class FlashCollectError(RuntimeError):
    """收集失敗；kind ∈ connect／auth／rejected／parse／paused。訊息不含密碼（呼叫端仍會再 scrub 一次）。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


def assert_readonly(cmd: str) -> str:
    """白名單守門：不是白名單上的指令一律丟 ValueError（在連線之前）。"""
    if cmd in READONLY_COMMANDS.values() or _HOST_DETAIL_RE.fullmatch(cmd or ""):
        return cmd
    raise ValueError(f"不在唯讀白名單的指令，拒絕執行：{cmd!r}")


def is_auth_failure(msg: str) -> bool:
    low = (msg or "").lower()
    return any(k in low for k in ("permission denied", "no supported authentication", "authentication failed",
                                  "authenticationexception", "不是密碼的提示", "帳號或密碼"))


def collect(ip: str, username: str, password: str, timeout: int = 40, gate=None) -> dict:
    """連上 FlashSystem 跑唯讀白名單，回 build_inventory() 的結構（＋_raw 原始輸出、failed 逐指令原因）。

    gate：**每一條新連線之前**呼叫（路由傳「開始時不在盤中、途中進了盤中就丟例外」；排程傳 quiet_window.network_gate）。
    丟例外＝停止開新連線：主表階段 → FlashCollectError(paused)（不入庫）；主機 WWPN 階段 → 停收其餘主機，已收的照樣入庫、標只收到一半。
    連線失敗：第一條（lssystem）連不上／認證失敗＝整次失敗；之後某一條連不上只記那一條（只收到一半）。
    lshost <id>：單台失敗只記那一台；連續 DETAIL_BREAKER 台連不上、或認證失敗＝停收其餘主機（熔斷）。"""
    import flash_parse
    import onboard_engine

    def run(cmd: str) -> tuple[int, str]:
        assert_readonly(cmd)
        if gate is not None:
            try:
                gate()
            except Exception as exc:  # noqa: BLE001 - 守門丟什麼都一樣：停止開新連線
                raise FlashCollectError("paused", f"進入盤中靜默時段，停止開新連線（{exc}）") from None
        rc, out = session.exec(cmd, timeout=timeout)
        if rc == onboard_engine.SSH_CONNECT_FAILED:
            msg = (out or "").strip() or f"無法連線到 {ip}"
            raise FlashCollectError("auth" if is_auth_failure(msg) else "connect", msg)
        return rc, out or ""

    def failed_text(rc: int, out: str) -> str | None:
        err = flash_parse.cli_error(out)
        if rc != 0 or err:
            return (err or f"退出碼 {rc}：{out.strip()[:160]}")[:240]
        return None

    # U52①：整次收集只登入一次（同一條連線跑全部指令，含每台主機的 lshost <id>）；中途斷線才重新登入，有上限
    import device_reach

    session = onboard_engine.open_ssh_session(ip, username, password, timeout=timeout,
                                              connect_timeout=device_reach.DEVICE_CONNECT_TIMEOUT_S)   # U121：TCP 連上 10 秒上限
    try:
        return _collect_on(session, run, failed_text, flash_parse)
    finally:
        session.close()


def _collect_on(session, run, failed_text, flash_parse) -> dict:
    """collect() 的主體（拆出來只為了確保連線一定關掉）。"""
    outputs: dict[str, str] = {}
    failed: dict[str, str] = {}
    for i, (key, cmd) in enumerate(READONLY_COMMANDS.items()):
        try:
            rc, out = run(cmd)
        except FlashCollectError as exc:
            if i == 0 or exc.kind in ("auth", "paused"):
                raise
            failed[key] = f"連不上：{str(exc)[:200]}"
            continue
        why = failed_text(rc, out)
        if why:
            failed[key] = why
            continue
        outputs[key] = out

    host_details: dict[str, str] = {}
    if "lshost" in outputs:
        t = flash_parse.parse_table(outputs["lshost"])
        ids = [r.get("id", "") for r in t["rows"] if re.fullmatch(r"\d{1,6}", r.get("id", ""))]
        bad: list[str] = []
        streak = 0
        stop = None
        for hid in ids[:MAX_HOST_DETAIL]:
            try:
                rc, out = run(HOST_DETAIL_CMD.format(id=hid))
            except FlashCollectError as exc:
                bad.append(hid)
                if exc.kind in ("auth", "paused"):
                    stop = f"{KIND_LABEL[exc.kind]}：{str(exc)[:160]}"
                    break
                streak += 1
                if streak >= DETAIL_BREAKER:
                    stop = (f"連續 {streak} 台主機的查詢都因連線問題失敗（最後一次：{str(exc)[:120]}），"
                            f"停止收其餘主機的 WWPN（熔斷）")
                    break
                continue
            streak = 0
            if failed_text(rc, out):
                bad.append(hid)
            else:
                host_details[hid] = out
        if bad:
            failed["lshost_detail"] = ("WWPN 沒收到的主機 id：" + " ".join(bad))[:240]
        if stop:
            not_tried = len(ids[:MAX_HOST_DETAIL]) - len(host_details) - len(bad)
            failed["lshost_detail_stop"] = f"{stop}；另有 {not_tried} 台沒試"
        if len(ids) > MAX_HOST_DETAIL:
            failed["lshost_detail_cap"] = f"主機超過 {MAX_HOST_DETAIL} 台，只收前 {MAX_HOST_DETAIL} 台的 WWPN"

    if all(c in failed for c in MIN_REQUIRED):
        raise FlashCollectError("rejected", "必要查詢指令全部失敗（" + "；".join(f"{c}：{failed[c]}" for c in MIN_REQUIRED)
                                + "）——確認帳號在 Monitor 群組；保留上次結果")
    inv = flash_parse.build_inventory(outputs, host_details)
    if not any(c in inv["parsed"] for c in MIN_REQUIRED):
        raise FlashCollectError("parse", "必要查詢的輸出都不能用（" + "；".join(
            f"{c}：{failed.get(c) or '、'.join(inv['problems'].get(c, ['—']))}" for c in MIN_REQUIRED) + "），保留上次結果")
    inv["failed"] = failed
    inv["_raw"] = {**outputs, **{f"lshost {k}": v for k, v in host_details.items()}}
    return inv


# ---------------------------------------------------------------- 資料表（G4／G5 接這幾張）
TABLE_SQL = """
CREATE TABLE IF NOT EXISTS flash_system (
    ip              TEXT PRIMARY KEY,   -- 管理 IP（收集對象）
    system_id       TEXT,               -- lssystem id
    name            TEXT,               -- lssystem name
    product_name    TEXT,
    code_level      TEXT,
    serial          TEXT,               -- 第一個控制器機箱序號（lsnodecanister enclosure_serial_number）
    node_count      INTEGER,
    port_count      INTEGER,
    host_count      INTEGER,
    map_count       INTEGER,
    vdisk_count     INTEGER,
    event_count     INTEGER,
    data_json       TEXT,               -- system 明細、未修復事件（前 50）、各指令問題、這次缺哪些
    raw_json        TEXT,               -- 各唯讀指令原始輸出（日後重判讀不必重連）
    collected_at    TEXT,               -- 上次「成功」收集時間（失敗不改）
    collected_by    TEXT,
    last_attempt_at TEXT,               -- 上次嘗試（成功或失敗）
    last_kind       TEXT,               -- ok／partial／connect／auth／rejected／parse
    last_message    TEXT
);
CREATE TABLE IF NOT EXISTS flash_node (
    system_ip TEXT NOT NULL, node_id TEXT NOT NULL, name TEXT, status TEXT, wwnn TEXT, io_group TEXT,
    config_node TEXT, enclosure_id TEXT, canister_id TEXT, enclosure_serial TEXT, panel_name TEXT,
    collected_at TEXT, PRIMARY KEY (system_ip, node_id)
);
CREATE TABLE IF NOT EXISTS flash_fc_port (
    system_ip TEXT NOT NULL, port_row_id TEXT NOT NULL, fc_io_port_id TEXT, port_id TEXT, node_id TEXT, node_name TEXT,
    wwpn TEXT, port_speed TEXT, status TEXT, attachment TEXT, type TEXT, nportid TEXT, cluster_use TEXT,
    adapter_location TEXT, adapter_port_id TEXT, collected_at TEXT, PRIMARY KEY (system_ip, port_row_id)
);
CREATE INDEX IF NOT EXISTS idx_flash_fc_port_wwpn ON flash_fc_port(wwpn);
CREATE TABLE IF NOT EXISTS flash_host (
    system_ip TEXT NOT NULL, host_id TEXT NOT NULL, name TEXT, status TEXT, port_count INTEGER, iogrp_count INTEGER,
    protocol TEXT, host_type TEXT, host_cluster TEXT, wwpns_json TEXT, collected_at TEXT,
    PRIMARY KEY (system_ip, host_id)
);
CREATE TABLE IF NOT EXISTS flash_host_port (
    system_ip TEXT NOT NULL, host_id TEXT NOT NULL, host_name TEXT, wwpn TEXT NOT NULL,
    node_logged_in_count INTEGER, state TEXT, collected_at TEXT, PRIMARY KEY (system_ip, host_id, wwpn)
);
CREATE INDEX IF NOT EXISTS idx_flash_host_port_wwpn ON flash_host_port(wwpn);
CREATE TABLE IF NOT EXISTS flash_vdisk (
    system_ip TEXT NOT NULL, vdisk_id TEXT NOT NULL, name TEXT, vdisk_uid TEXT, capacity_bytes INTEGER,
    capacity_text TEXT, status TEXT, io_group TEXT, pool TEXT, vtype TEXT, rc_name TEXT, rc_function TEXT,
    mapped_hosts INTEGER, collected_at TEXT, PRIMARY KEY (system_ip, vdisk_id)
);
CREATE INDEX IF NOT EXISTS idx_flash_vdisk_uid ON flash_vdisk(vdisk_uid);
CREATE TABLE IF NOT EXISTS flash_host_vdisk_map (
    system_ip TEXT NOT NULL, host_id TEXT NOT NULL, host_name TEXT, vdisk_id TEXT NOT NULL, vdisk_name TEXT,
    vdisk_uid TEXT, scsi_id TEXT, capacity_bytes INTEGER, io_group TEXT, mapping_type TEXT, host_cluster TEXT,
    collected_at TEXT, PRIMARY KEY (system_ip, host_id, vdisk_id)
);
CREATE INDEX IF NOT EXISTS idx_flash_map_uid ON flash_host_vdisk_map(vdisk_uid);
CREATE TABLE IF NOT EXISTS flash_fabric_login (
    system_ip TEXT NOT NULL, remote_wwpn TEXT NOT NULL, node_id TEXT, node_name TEXT NOT NULL DEFAULT '',
    local_wwpn TEXT NOT NULL DEFAULT '', local_port TEXT, state TEXT, remote_name TEXT, remote_type TEXT,
    collected_at TEXT, PRIMARY KEY (system_ip, remote_wwpn, node_name, local_wwpn)
);
CREATE INDEX IF NOT EXISTS idx_flash_fabric_remote ON flash_fabric_login(remote_wwpn);
"""


def ensure(conn) -> None:
    """建表（CREATE … IF NOT EXISTS，可重跑）。db.init_db 啟動時呼叫；寫入路徑也會先叫一次。"""
    conn.executescript(TABLE_SQL)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def record_failure(conn, ip: str, kind: str, message: str, by: str | None) -> None:
    """失敗只改「上次嘗試」三欄；上次成功收到的資料原封不動。"""
    ensure(conn)
    now = _now()
    try:
        conn.execute(
            "INSERT INTO flash_system (ip, last_attempt_at, last_kind, last_message) VALUES (?,?,?,?) "
            "ON CONFLICT(ip) DO UPDATE SET last_attempt_at=excluded.last_attempt_at, last_kind=excluded.last_kind, "
            "last_message=excluded.last_message", (ip, now, kind, (message or "")[:500]))
        _note_alive(conn, ip, kind, now)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _note_alive(conn, ip: str, kind: str, at: str) -> None:
    """U139：這次嘗試已進到登入層（或收到資料）才失敗＝設備有回應，記在 device_reach.alive_at，之後的逾時不會抹掉它。
    只寫資料庫、不連任何主機；記不下來不可以讓失敗紀錄本身失敗（印出來、不吞）。"""
    import device_reach

    if kind not in device_reach.FLASH_ALIVE_KINDS:
        return
    try:
        device_reach.note_alive(conn, "flash", ip, at, "attempt")
    except Exception as exc:  # noqa: BLE001 - 記不下「有回應」只是少一筆證據，不可讓失敗紀錄跟著失敗
        print(f"[flash_collector] 記錄設備有回應失敗（不影響失敗紀錄）：{type(exc).__name__}: {exc}")


def _loads(s, default):
    try:
        v = json.loads(s) if s else default
    except (TypeError, ValueError):
        return default
    return v if isinstance(v, type(default)) else default


#: 每個計數欄對應哪張表、哪支指令
_COUNTS = (("node_count", "flash_node", "lsnodecanister"), ("port_count", "flash_fc_port", "lsportfc"),
           ("host_count", "flash_host", "lshost"), ("map_count", "flash_host_vdisk_map", "lshostvdiskmap"),
           ("vdisk_count", "flash_vdisk", "lsvdisk"))


def store(conn, ip: str, inv: dict, by: str | None) -> dict:
    """落庫（**一個交易**：中途任何錯誤整筆 rollback 再往上丟，不留半套）。不存任何帳密。

    - 只有「這次可以用」（inv.parsed）的指令，對應的表才整批換新；沒收到的保留上次結果、標只收到一半（缺哪個）。
    - 計數：這次有收到＝重數；沒收到但以前收過＝數保留下來的舊列；**從沒收到過＝NULL（不知道），不是 0**（檢核 #3）。
    - data_json／raw_json **合併**：沒收到的部分保留上次的（系統明細、未修復事件、原始輸出），不整包覆寫（檢核 #4）。
    - 主機 WWPN 沒收到的主機（lshost <id> 失敗／熔斷／超過上限）：沿用那台上次的 WWPN 與類型；從沒收過＝NULL（不知道）（檢核 #2）。
    """
    ensure(conn)
    now = _now()
    parsed = set(inv.get("parsed") or [])
    failed = inv.get("failed") or {}
    hosts = [h for h in inv.get("hosts", []) if h.get("host_id")]
    missing = [c for c in IMPORTANT if c not in parsed]
    if "lshost" in parsed and (any(not h.get("detail_ok") for h in hosts) or any(k.startswith("lshost_detail") for k in failed)):
        missing.append("lshost_detail")
    kind = "partial" if missing else "ok"
    msg = "收集成功" if not missing else "只收到一半：缺 " + "、".join(MISSING_LABEL.get(m, m) for m in missing)
    sysd = inv.get("system") or {}
    try:
        old = conn.execute("SELECT * FROM flash_system WHERE ip = ?", (ip,)).fetchone()
        old = dict(old) if old else {}
        old_data = _loads(old.get("data_json"), {})
        old_raw = _loads(old.get("raw_json"), {})

        def replace(table: str, cmd: str, cols: list[str], rows: list[tuple]) -> None:
            if cmd not in parsed:
                return
            conn.execute(f"DELETE FROM {table} WHERE system_ip = ?", (ip,))
            if rows:
                ph = ",".join("?" * (len(cols) + 2))
                conn.executemany(f"INSERT OR REPLACE INTO {table} (system_ip, {', '.join(cols)}, collected_at) VALUES ({ph})",
                                 [(ip, *r, now) for r in rows])

        replace("flash_node", "lsnodecanister",
                ["node_id", "name", "status", "wwnn", "io_group", "config_node", "enclosure_id", "canister_id", "enclosure_serial",
                 "panel_name"],
                [(n["node_id"], n["name"], n["status"], n["wwnn"], n["io_group"], n["config_node"], n["enclosure_id"],
                  n["canister_id"], n["enclosure_serial"], n["panel_name"]) for n in inv.get("nodes", []) if n.get("node_id")])
        replace("flash_fc_port", "lsportfc",
                ["port_row_id", "fc_io_port_id", "port_id", "node_id", "node_name", "wwpn", "port_speed", "status", "attachment",
                 "type", "nportid", "cluster_use", "adapter_location", "adapter_port_id"],
                [(p["port_row_id"], p["fc_io_port_id"], p["port_id"], p["node_id"], p["node_name"], p["wwpn"], p["port_speed"],
                  p["status"], p["attachment"], p["type"], p["nportid"], p["cluster_use"], p["adapter_location"],
                  p["adapter_port_id"]) for p in inv.get("ports", []) if p.get("port_row_id")])
        if "lshost" in parsed:
            prev = {r["host_id"]: (r["wwpns_json"], r["host_type"]) for r in
                    conn.execute("SELECT host_id, wwpns_json, host_type FROM flash_host WHERE system_ip = ?", (ip,))}
            rows = []
            for h in hosts:
                if h.get("detail_ok"):
                    wj, ht = json.dumps([p["wwpn"] for p in h.get("ports", [])]), h.get("host_type")
                else:
                    wj, ht = prev.get(h["host_id"], (None, None))      # 這次沒收到：沿用上次；從沒收過＝NULL
                rows.append((h["host_id"], h["name"], h["status"], h["port_count"], h["iogrp_count"], h["protocol"], ht,
                             h["host_cluster"], wj))
            replace("flash_host", "lshost",
                    ["host_id", "name", "status", "port_count", "iogrp_count", "protocol", "host_type", "host_cluster", "wwpns_json"], rows)
            keep = [h["host_id"] for h in hosts]
            if keep:
                conn.execute("DELETE FROM flash_host_port WHERE system_ip = ? AND host_id NOT IN (%s)" % ",".join("?" * len(keep)),
                             (ip, *keep))
            else:
                conn.execute("DELETE FROM flash_host_port WHERE system_ip = ?", (ip,))
            for h in hosts:
                if h.get("detail_ok"):
                    conn.execute("DELETE FROM flash_host_port WHERE system_ip = ? AND host_id = ?", (ip, h["host_id"]))
            conn.executemany(
                "INSERT OR REPLACE INTO flash_host_port (system_ip, host_id, host_name, wwpn, node_logged_in_count, state, collected_at) "
                "VALUES (?,?,?,?,?,?,?)",
                [(ip, h["host_id"], h["name"], p["wwpn"], _int(p.get("node_logged_in_count")), p.get("state"), now)
                 for h in hosts if h.get("detail_ok") for p in h.get("ports", []) if p.get("wwpn")])
        maps = [m for m in inv.get("maps", []) if m.get("host_id") and m.get("vdisk_id")]
        replace("flash_vdisk", "lsvdisk",
                ["vdisk_id", "name", "vdisk_uid", "capacity_bytes", "capacity_text", "status", "io_group", "pool", "vtype", "rc_name",
                 "rc_function"],
                [(v["vdisk_id"], v["name"], v["vdisk_uid"], v["capacity_bytes"], v["capacity_text"], v["status"], v["io_group"],
                  v["pool"], v["vtype"], v["rc_name"], v["rc_function"]) for v in inv.get("vdisks", []) if v.get("vdisk_id")])
        if "lshostvdiskmap" in parsed and "lsvdisk" not in parsed:
            cap = {r[0]: r[1] for r in conn.execute("SELECT vdisk_id, capacity_bytes FROM flash_vdisk WHERE system_ip = ?", (ip,))}
            for m in maps:
                if m.get("capacity_bytes") is None:
                    m["capacity_bytes"] = cap.get(m["vdisk_id"])     # 容量從上次的 lsvdisk 補
        replace("flash_host_vdisk_map", "lshostvdiskmap",
                ["host_id", "host_name", "vdisk_id", "vdisk_name", "vdisk_uid", "scsi_id", "capacity_bytes", "io_group",
                 "mapping_type", "host_cluster"],
                [(m["host_id"], m["host_name"], m["vdisk_id"], m["vdisk_name"], m["vdisk_uid"], m["scsi_id"], m["capacity_bytes"],
                  m["io_group"], m["mapping_type"], m["host_cluster"]) for m in maps])

        replace("flash_fabric_login", "lsfabric",
                ["remote_wwpn", "node_id", "node_name", "local_wwpn", "local_port", "state", "remote_name", "remote_type"],
                [(f["remote_wwpn"], f["node_id"], f["node_name"] or "", f["local_wwpn"] or "", f["local_port"], f["state"],
                  f["remote_name"], f["remote_type"]) for f in inv.get("fabric", []) if f.get("remote_wwpn")])

        counts: dict[str, int | None] = {}
        for key, table, cmd in _COUNTS:
            if cmd in parsed or old.get(key) is not None:
                counts[key] = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE system_ip = ?", (ip,)).fetchone()[0]
            else:
                counts[key] = None                                     # 從沒收到過＝不知道
        # LUN 對應主機數：對照表收過（這次或以前）才算，一律從對照表重數（加總＝下鑽）；沒收過＝NULL
        if counts["map_count"] is not None:
            conn.execute("UPDATE flash_vdisk SET mapped_hosts = (SELECT COUNT(DISTINCT m.host_id) FROM flash_host_vdisk_map m "
                         "WHERE m.system_ip = flash_vdisk.system_ip AND m.vdisk_id = flash_vdisk.vdisk_id) WHERE system_ip = ?", (ip,))
        else:
            conn.execute("UPDATE flash_vdisk SET mapped_hosts = NULL WHERE system_ip = ?", (ip,))

        if "lseventlog" in parsed:
            events, event_count = (inv.get("events") or [])[:50], len(inv.get("events") or [])
        else:
            events, event_count = old_data.get("events") or [], old.get("event_count")
        system_d = sysd if "lssystem" in parsed else (old_data.get("system") or {})
        data = {"system": system_d, "events": events, "problems": inv.get("problems") or {}, "failed": failed, "missing": missing}
        new_raw = {k: v for k, v in (inv.get("_raw") or {}).items() if k in parsed or k.startswith("lshost ")}
        raw = {**old_raw, **new_raw}
        serial = (sysd.get("serial") if "lsnodecanister" in parsed else None) or old.get("serial")

        def pick(field: str):
            return system_d.get(field) if "lssystem" in parsed else old.get(field)

        conn.execute(
            "INSERT INTO flash_system (ip, system_id, name, product_name, code_level, serial, node_count, port_count, host_count, "
            "map_count, vdisk_count, event_count, data_json, raw_json, collected_at, collected_by, last_attempt_at, last_kind, "
            "last_message) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(ip) DO UPDATE SET "
            "system_id=excluded.system_id, name=excluded.name, product_name=excluded.product_name, code_level=excluded.code_level, "
            "serial=excluded.serial, node_count=excluded.node_count, port_count=excluded.port_count, host_count=excluded.host_count, "
            "map_count=excluded.map_count, vdisk_count=excluded.vdisk_count, event_count=excluded.event_count, "
            "data_json=excluded.data_json, raw_json=excluded.raw_json, collected_at=excluded.collected_at, "
            "collected_by=excluded.collected_by, last_attempt_at=excluded.last_attempt_at, last_kind=excluded.last_kind, "
            "last_message=excluded.last_message",
            (ip, pick("system_id"), pick("name"), pick("product_name"), pick("code_level"), serial,
             counts["node_count"], counts["port_count"], counts["host_count"], counts["map_count"], counts["vdisk_count"],
             event_count, json.dumps(data, ensure_ascii=False), json.dumps(raw, ensure_ascii=False), now, by, now, kind, msg))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"ip": ip, "name": pick("name"), **counts, "kind": kind, "message": msg, "missing": missing}


def _int(v) -> int | None:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 查詢（畫面）
_FLASH_HINT = re.compile(r"flashsystem|storwize|\bfs[ -]?[579]\d{3}\b|\bv[579]\d{3}\b|ibm storage", re.I)


def _tables_ready(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='flash_system'").fetchone() is not None


def status_of(r: dict, now: datetime | None = None) -> str:
    """六種狀態用語：正常／過期／失敗／只收到一半／沒收到（待設定不適用：收集不需要先設定）。"""
    now = now or datetime.now()
    kind = r.get("last_kind")
    if kind in ("connect", "auth", "rejected", "parse", "error"):
        return "失敗"
    if not r.get("collected_at"):
        return "沒收到"
    try:
        at = datetime.strptime(r["collected_at"], "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        at = None
    if at is not None and now - at > timedelta(days=STALE_DAYS):
        return "過期"
    return "只收到一半" if kind == "partial" else "正常"


def list_systems(conn) -> list[dict]:
    """資產庫裡看起來是 IBM FlashSystem／Storwize 的設備＋收集過的（手動輸入 IP 收的也算），附上次收集狀態與缺哪些。

    資產庫一台登記多個 IP（「a,b」「a／b」）時用 manage_state.ips_of 拆開當別名：任一個 IP 收過都算同一台，
    不會一台算兩台（2026-12-11 審查第 7 點，比照 vios_collector.list_hosts）。"""
    import manage_state

    known: list[dict] = []
    alias: dict[str, dict] = {}
    for r in conn.execute("SELECT asset_serial, hostname, ip, device_model, asset_name FROM hardware WHERE ip IS NOT NULL AND ip != ''"):
        blob = " ".join(str(r[k] or "") for k in ("device_model", "asset_name", "hostname"))
        if not _FLASH_HINT.search(blob):
            continue
        ips = manage_state.ips_of(r["ip"])
        if not ips or any(i in alias for i in ips):
            continue
        d = {"ip": ips[0], "aliases": ips, "asset_serial": r["asset_serial"], "hostname": r["hostname"],
             "device_model": r["device_model"]}
        known.append(d)
        for i in ips:
            alias[i] = d
    if _tables_ready(conn):
        for r in conn.execute("SELECT ip, system_id, name, product_name, code_level, serial, node_count, port_count, host_count, "
                              "map_count, vdisk_count, event_count, collected_at, collected_by, last_attempt_at, last_kind, "
                              "last_message, data_json FROM flash_system ORDER BY COALESCE(last_attempt_at, collected_at, '')"):
            d = dict(r)
            d["missing"] = _loads(d.pop("data_json"), {}).get("missing") or []
            tgt = alias.get(d["ip"])
            if tgt is None:
                tgt = {"ip": d["ip"], "aliases": [d["ip"]], "asset_serial": None, "hostname": None, "device_model": None}
                known.append(tgt)
                alias[d["ip"]] = tgt
            tgt.update(d)                    # 同一台多個 IP 都收過：以最後嘗試的那次為準（ORDER BY）
    out = []
    for d in known:
        d.setdefault("collected_at", None)
        d.setdefault("missing", [])
        for key, _t, _c in _COUNTS:
            d.setdefault(key, None)
        d["collected"] = bool(d.get("collected_at"))
        d["status"] = status_of(d)
        d["kind_label"] = KIND_LABEL.get(d.get("last_kind") or "", "")
        d["missing_text"] = "、".join(MISSING_LABEL.get(m, m) for m in d["missing"])
        out.append(d)
    out.sort(key=lambda x: (x.get("hostname") or x.get("name") or "", x["ip"]))
    return out


def detail(conn, ip: str) -> dict | None:
    if not _tables_ready(conn):
        return None
    s = conn.execute("SELECT * FROM flash_system WHERE ip = ?", (ip,)).fetchone()
    if not s:
        return None
    d = dict(s)
    d.pop("raw_json", None)                       # 原始輸出不回畫面
    d["data"] = _loads(d.pop("data_json"), {})
    d["status"] = status_of(d)
    d["kind_label"] = KIND_LABEL.get(d.get("last_kind") or "", "")
    d["missing"] = d["data"].get("missing") or []
    d["missing_text"] = "、".join(MISSING_LABEL.get(m, m) for m in d["missing"])

    def rows(sql: str) -> list[dict]:
        return [dict(r) for r in conn.execute(sql, (ip,))]

    d["nodes"] = rows("SELECT * FROM flash_node WHERE system_ip = ? ORDER BY CAST(node_id AS INTEGER)")
    d["ports"] = rows("SELECT * FROM flash_fc_port WHERE system_ip = ? ORDER BY CAST(port_row_id AS INTEGER)")
    hosts = rows("SELECT * FROM flash_host WHERE system_ip = ? ORDER BY CAST(host_id AS INTEGER)")
    hp: dict[str, list] = {}
    for p in rows("SELECT * FROM flash_host_port WHERE system_ip = ? ORDER BY wwpn"):
        hp.setdefault(p["host_id"], []).append(p)
    nmap: dict[str, int] = {}
    for m in conn.execute("SELECT host_id, COUNT(*) FROM flash_host_vdisk_map WHERE system_ip = ? GROUP BY host_id", (ip,)):
        nmap[m[0]] = m[1]
    map_known = d.get("map_count") is not None
    for h in hosts:
        known = h.get("wwpns_json") is not None
        h["wwpns"] = [p["wwpn"] for p in hp.get(h["host_id"], [])] if known else None     # None＝沒收到（不知道），[]＝確定 0 個
        h["host_ports"] = hp.get(h["host_id"], [])
        h["map_n"] = nmap.get(h["host_id"], 0) if map_known else None
    d["hosts"] = hosts
    d["maps"] = rows("SELECT * FROM flash_host_vdisk_map WHERE system_ip = ? ORDER BY host_name, CAST(scsi_id AS INTEGER)")
    d["vdisks"] = rows("SELECT * FROM flash_vdisk WHERE system_ip = ? ORDER BY CAST(vdisk_id AS INTEGER)")
    return d


# ---------------------------------------------------------------- 1.5 每日檢查
def daily_check_rows(conn, it: dict, now: datetime) -> list[dict]:
    """「IBM FlashSystem 收集」一列（一台都沒收過／試過＝不出這一列）。每台看最近一次：
    失敗→異常（原因照實：連不上／認證失敗／指令被拒／解析失敗）；只收到一半→異常（缺哪個）；成功超過 7 天→無資料（過期，不亮紅）；其餘正常。"""
    if not _tables_ready(conn):
        return []
    sysrows = [dict(r) for r in conn.execute("SELECT * FROM flash_system WHERE last_attempt_at IS NOT NULL ORDER BY ip")]
    if not sysrows:
        return []
    import daily_check as dc

    detail_rows, n_ok, n_bad, n_old = [], 0, 0, 0
    newest = None
    for r in sysrows:
        st = status_of(r, now)
        w = dc._who(conn, r["ip"])
        if st == "失敗":
            n_bad += 1
            what = f"失敗（{KIND_LABEL.get(r['last_kind'], r['last_kind'])}）：{r.get('last_message') or '原因不明'}"
        elif st == "只收到一半":
            n_bad += 1
            what = r.get("last_message") or "只收到一半"
        elif st in ("過期", "沒收到"):
            n_old += 1
            what = f"上次成功收集 {r.get('collected_at') or '—'}，超過 {STALE_DAYS} 天"
        else:
            n_ok += 1
            nv = lambda v: "無資料" if v is None else v  # noqa: E731 - 沒收到過＝無資料，不寫 0
            what = f"主機 {nv(r.get('host_count'))} 台、對照 {nv(r.get('map_count'))} 筆"
        at = dc._parse(r.get("collected_at")) if r.get("collected_at") else None
        if at is not None and (newest is None or at > newest):
            newest = at
        detail_rows.append({**w, "what": what, "since": r.get("last_attempt_at")})
    value = f"{len(sysrows)} 台：正常 {n_ok}" + (f"、異常 {n_bad}" if n_bad else "") + (f"、過期 {n_old}" if n_old else "")
    if n_bad:
        verdict, reason = "bad", f"{n_bad} 台最近一次收集失敗或只收到一半（原因見明細，收集紀錄另有完整紀錄）"
    elif n_old:
        verdict, reason = "nodata", f"{n_old} 台超過 {STALE_DAYS} 天沒有成功收集"
    else:
        verdict, reason = "ok", None
    base = {"code": it["code"], "section": it["section"], "name": it["name"], "kind": "auto", "rule": "flash_collect",
            "extra": it.get("extra")}
    return [{**base, **dc._row(verdict, value, reason, detail=detail_rows, data_at=newest.strftime(dc.FMT) if newest else None,
                               source="FlashSystem 收集", fresh=n_old == 0)}]
