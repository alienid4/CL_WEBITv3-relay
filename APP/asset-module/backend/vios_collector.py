"""VIOS 收集器（G3 線 B，2026-12-10）：VIOS 上的 NPIV（虛擬 FC → 實體 FC 埠 → client 分區）與 vSCSI 對應。

兩條路進同一份資料（驗證＋解析共用 vios_parse.validate／build）：
- **線上收集**：VIOS 唯讀帳號（padmin 用 `mkuser -attr pgrp=view webit3sc` 建的 view 群組帳號）SSH 進去，
  只跑下面 READONLY_COMMANDS 白名單。SSH 走 onboard_engine._ssh_exec（paramiko、密碼只在記憶體、
  known_hosts accept-new；不用命令列帶密碼的工具、不 base64 餵 shell、指令就是白名單字串本身）。
  每條指令送出前呼叫 gate()（路由傳入盤中靜默檢查），跨進盤中就停、不再送新指令。
- **離線匯入**：帳號進不去或不讓建時，VIOS 管理者照 offline_guide() 的指令跑、存成文字檔，管理員到「資料匯入」頁上傳。

ioscli 前綴怎麼選（【待實測】）：SSH 非互動執行時 VIOS 的受限 shell（rksh）不會載入 padmin 的 profile，
常見結果是裸的 `lsmap` 找不到、`ioscli lsmap` 才跑得動（IBM 遠端執行範例也是 `ssh padmin@vios ioscli …`）。
所以**先試 `ioscli ioslevel`**；只要它沒有成功回出版本（不論退出碼與訊息）就補試裸的 `ioslevel`，哪一種成功整台都用那一種；
兩種都失敗才依合併的錯誤訊息判「權限不足」或「找不到 VIOS 指令」。

【待實測】view 群組帳號能不能跑 lsmap：官方沒寫。對應類指令全部失敗且輸出像權限拒絕 → 錯誤訊息直接講
「這個帳號權限不足，改用離線匯入」；全部失敗但看不出原因 → 講「必要查詢全部失敗，保留上次結果，可改用離線匯入」。

落庫（store）：**只換這次真的收到的段落**；沒收到（失敗／被拒／空白／認不得）的段落保留舊的明細列並列入 missing，
畫面講「只收到一半」。計數口徑跟 FlashSystem 一樣（2026-12-11 審查第 2 點）：以前收過＝計數是保留下來的舊列數、
畫面標「沿用上次（section_at 時間）」；從沒收過＝NULL（不知道），不把「沒收到」寫成 0。加總＝下鑽。

線上收集失敗（連不上、認證失敗、權限不足、找不到 VIOS 指令）：record_failure 只改「上次嘗試」三欄（last_attempt_at／
last_kind／last_message），上次收到的資料原封不動；進盤中停止不算設備失敗、不改上次狀態（審查第 10 點，比照 flash）。
"""
from __future__ import annotations

import json
import sqlite3

import vios_parse

#: 唯讀白名單（有 ioscli 前綴與沒有兩種寫法）。只有這些字串會被送到 VIOS；呼叫端不能塞別的。
#: 全部是查詢指令：沒有 mk*/rm*/ch*/cfgdev/oem_setup_env。
READONLY_COMMANDS: tuple[str, ...] = tuple(f"ioscli {c}" for _, c in vios_parse.COMMANDS) + \
    tuple(c for _, c in vios_parse.COMMANDS)

PERM_HINT = "這個帳號權限不足，改用離線匯入"
#: 段落代號 → (子表, 計數欄)
SECTION_TABLE = {"lsmap_npiv": ("vios_npiv_map", "npiv_count"), "lsmap_vscsi": ("vios_vscsi_map", "vscsi_count"),
                 "lsnports": ("vios_fc_port", "port_count")}


class NotWhitelisted(ValueError):
    """不在唯讀白名單的指令（程式錯誤或被注入）：一律不送出。"""


class ViosCollectError(RuntimeError):
    """收集失敗；kind ∈ connect／auth／rejected／notvios／failed／paused。訊息不含密碼（路由仍會再 scrub 一次）。
    繼承 RuntimeError：舊呼叫端 except RuntimeError 照樣接得到。"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


KIND_LABEL = {"connect": "連不上", "auth": "認證失敗", "rejected": "權限不足", "notvios": "找不到 VIOS 指令",
              "failed": "必要查詢失敗", "parse": "解析失敗", "paused": "進盤中停止", "error": "未預期錯誤",
              "ok": "正常", "partial": "只收到一半"}
#: 這幾種＝最近一次嘗試失敗（畫面標「失敗」，上次收到的資料照留）
FAIL_KINDS = ("connect", "auth", "rejected", "notvios", "failed", "parse", "error")
#: vios_host 後加的欄位（舊庫 ALTER 補上；ensure_columns 可重跑）
_EXTRA_COLS = (("last_attempt_at", "TEXT"), ("last_kind", "TEXT"), ("last_message", "TEXT"))


def ensure_columns(conn) -> None:
    """舊庫補「上次嘗試」三欄。先查欄位在不在才 ALTER（可重跑）；表不在（還沒跑 schema）就不動。
    只在 db.init_db 與寫入入口呼叫，讀取路徑不跑 DDL。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(vios_host)")}
    if not cols:
        return
    for col, decl in _EXTRA_COLS:
        if col not in cols:
            conn.execute(f"ALTER TABLE vios_host ADD COLUMN {col} {decl}")


def _run(ip: str, username: str, password: str, cmd: str, timeout: int, session=None) -> tuple[int, str]:
    """白名單檢查後送出。session（onboard_engine.SshSession）有給就在同一條連線跑，沒給就單次登入。"""
    bare = cmd[7:] if cmd.startswith("ioscli ") else cmd
    if cmd not in READONLY_COMMANDS and not vios_parse.FCS_VPD.fullmatch(bare):
        raise NotWhitelisted(f"不在 VIOS 唯讀白名單，拒絕執行：{cmd[:80]}")
    if session is not None:
        return session.exec(cmd, timeout=timeout)
    import onboard_engine
    import device_reach

    return onboard_engine._ssh_exec(ip, username, password, cmd, timeout=timeout,
                                    connect_timeout=device_reach.DEVICE_CONNECT_TIMEOUT_S)


#: 實體卡 VPD 連續幾張因連線失敗就停收其餘卡（其餘記「沒試」）
VPD_BREAKER = 2


def collect(ip: str, username: str, password: str, timeout: int = 40, gate=None) -> dict:
    """連上 VIOS、跑唯讀白名單、回 vios_parse.build() 的結構（另附 cmd_style、failed、_raw）。密碼只在記憶體。
    gate：每條指令送出前呼叫（路由傳盤中靜默檢查）；丟例外＝停止，不再送新指令。
    整次收集只登入一次（onboard_engine.SshSession；2.101.0 獨立審查第 3 點：每張卡 VPD 各登入一次會變成大量登入）。"""
    import onboard_engine

    import device_reach

    session = onboard_engine.open_ssh_session(ip, username, password, timeout,
                                              connect_timeout=device_reach.DEVICE_CONNECT_TIMEOUT_S)   # U121：TCP 連上 10 秒上限
    try:
        return _collect_on(session, ip, username, password, timeout, gate)
    finally:
        session.close()


def _collect_on(session, ip: str, username: str, password: str, timeout: int, gate) -> dict:
    import onboard_engine

    def run(cmd: str) -> tuple[int, str]:
        if gate is not None:
            try:
                gate()
            except ViosCollectError:
                raise
            except Exception as exc:  # noqa: BLE001 - 守門丟什麼都一樣：停止送新指令
                raise ViosCollectError("paused", f"{exc}") from None
        rc, out = _run(ip, username, password, cmd, timeout, session=session)
        if rc == onboard_engine.SSH_CONNECT_FAILED:
            import flash_collector

            msg = (out or "").strip() or f"無法連線到 {ip}"
            raise ViosCollectError("auth" if flash_collector.is_auth_failure(msg) else "connect", msg)
        return rc, out or ""

    def version_ok(rc_: int, out_: str) -> bool:
        return rc_ == 0 and vios_parse.parse_ioslevel(out_) is not None

    # 1) 判斷要不要 ioscli 前綴（見模組說明）：ioscli 沒回出版本就補試裸指令
    prefix = "ioscli "
    rc, out = run("ioscli ioslevel")
    if not version_ok(rc, out):
        rc2, out2 = run("ioslevel")
        if version_ok(rc2, out2):
            prefix, rc, out = "", rc2, out2
        else:
            both = f"ioscli ioslevel：{out.strip()[:150] or f'退出碼 {rc}'}；ioslevel：{out2.strip()[:150] or f'退出碼 {rc2}'}"
            if vios_parse.DENIED.search(out + "\n" + out2):
                raise ViosCollectError("rejected", f"{PERM_HINT}（保留上次結果）｜{both}")
            if vios_parse.NOT_FOUND.search(out) and vios_parse.NOT_FOUND.search(out2):
                raise ViosCollectError("notvios", f"登入後找不到 VIOS 指令：確認這台是 VIOS，或改用離線匯入｜{both}")
            raise ViosCollectError("failed", f"ioslevel 跑不出版本，保留上次結果；可改用離線匯入｜{both}")

    raw_out: dict[str, str] = {"ioslevel": out}
    failed: dict[str, str] = {}
    for key, base in vios_parse.COMMANDS:
        if key == "ioslevel":
            continue
        r, o = run(prefix + base)
        if r != 0:
            failed[key] = (PERM_HINT + "：" if vios_parse.DENIED.search(o) else "") + (o.strip()[:200] or f"退出碼 {r}")
        else:
            raw_out[key] = o
    # G5：每張實體 FC 卡的 WWPN（lsnports 列出、卡名合白名單樣式的才收；最多 MAX_FCS_VPD 張）
    # 單張失敗（結束碼≠0 或連線斷）只記那張；連續 VPD_BREAKER 張連線失敗就停收其餘卡；認證／盤中照舊整次停
    cards = [p["port_name"] for p in vios_parse.parse_lsnports(raw_out.get("lsnports", ""))
             if vios_parse.FCS_VPD.fullmatch(f"lsdev -dev {p.get('port_name') or ''} -vpd")]
    cards = list(dict.fromkeys(cards))
    if len(cards) > vios_parse.MAX_FCS_VPD:
        failed["fcs_vpd_cap"] = f"實體卡超過 {vios_parse.MAX_FCS_VPD} 張，只收前 {vios_parse.MAX_FCS_VPD} 張的 WWPN"
    streak = 0
    todo = cards[:vios_parse.MAX_FCS_VPD]
    for i, name in enumerate(todo):
        k = vios_parse.FCS_VPD_PREFIX + name
        try:
            r, o = run(prefix + vios_parse.fcs_vpd_cmd(name))
        except ViosCollectError as exc:
            if exc.kind in ("auth", "paused"):
                raise
            failed[k] = f"連不上：{str(exc)[:200]}"
            streak += 1
            if streak >= VPD_BREAKER:
                rest = todo[i + 1:]
                if rest:
                    failed["fcs_vpd_stop"] = f"連續 {streak} 張卡連線失敗，其餘沒試：{'、'.join(rest)}"
                break
            continue
        streak = 0
        if r != 0:
            failed[k] = (PERM_HINT + "：" if vios_parse.DENIED.search(o) else "") + (o.strip()[:200] or f"退出碼 {r}")
        else:
            raw_out[k] = o
    good, bad = vios_parse.validate(raw_out, offline=False)
    for k, why in bad.items():
        failed[k] = (PERM_HINT + "：" + why) if why.startswith("權限不足") else why

    if all(k in failed for k in vios_parse.MAPPING_KEYS):
        why = "；".join(f"{k}：{failed[k]}" for k in vios_parse.MAPPING_KEYS)
        if any(PERM_HINT in failed[k] for k in vios_parse.MAPPING_KEYS):
            raise ViosCollectError("rejected", f"{PERM_HINT}（保留上次結果）｜{why}"[:600])
        raise ViosCollectError("failed", f"必要查詢全部失敗，保留上次結果；可改用離線匯入｜{why}"[:600])

    inv = vios_parse.build(good)
    inv["cmd_style"] = "ioscli" if prefix else "bare"
    inv["failed"] = failed
    inv["_raw"] = good
    return inv


def offline_guide() -> dict:
    """離線匯入說明（資料匯入頁顯示＋一鍵複製）：跟線上收集同一份指令清單。"""
    return {
        "commands": [f"ioscli {c}" for _, c in vios_parse.COMMANDS] + ["ioscli lsdev -dev fcsN -vpd"],
        "format": vios_parse.offline_script(),
        "steps": [
            "用 padmin（或唯讀帳號）以 PuTTY 登入 VIOS，PuTTY 開「Session logging：All session output」",
            "依序貼上下面每一行指令（受限 shell 不加 ioscli 也可以），每行跑完再貼下一行",
            "lsnports 列出幾張 fcs 卡，就每張各跑一次 ioscli lsdev -dev fcsN -vpd（N 換成卡號；收實體卡 WWPN）",
            "結束後 exit，把 PuTTY 紀錄檔（.log／.txt）交給管理員",
            "或自己整理成純文字：每段輸出前一行寫「### <指令>」（見格式範例）",
            "管理員到「資料匯入」頁 VIOS 那一列：填 VIOS 的 IP，選檔匯入",
        ],
    }


def _now(conn) -> str:
    return conn.execute("SELECT datetime('now','localtime')").fetchone()[0]


def _ins(conn, key: str, ip: str, rows: list[dict], source: str, at: str) -> None:
    if key == "lsmap_npiv":
        conn.executemany(
            "INSERT INTO vios_npiv_map (vios_ip, vfchost, vfchost_physloc, client_id, client_name, client_os, status, "
            "fc_name, fc_physloc, fabric, ports_logged_in, flags, vfc_client_name, vfc_client_drc, client_wwpns, "
            "source, collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(ip, r["vfchost"], r["vfchost_physloc"], r["client_id"], r["client_name"], r["client_os"], r["status"],
              r["fc_name"], r["fc_physloc"], r.get("fabric"), r["ports_logged_in"], r["flags"], r["vfc_client_name"],
              r["vfc_client_drc"], r.get("client_wwpns"), source, at) for r in rows])
    elif key == "lsmap_vscsi":
        conn.executemany(
            "INSERT INTO vios_vscsi_map (vios_ip, vhost, vhost_physloc, client_id, vtd, status, lun, backing_device, "
            "backing_physloc, mirrored, target_wwpn, lun_id, source, collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(ip, r["vhost"], r["vhost_physloc"], r["client_id"], r["vtd"], r["status"], r["lun"], r["backing_device"],
              r["backing_physloc"], r["mirrored"], r["target_wwpn"], r["lun_id"], source, at) for r in rows])
    else:
        conn.executemany(
            "INSERT INTO vios_fc_port (vios_ip, port_name, physloc, fabric, tports, aports, swwpns, awwpns, wwpn, "
            "source, collected_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(ip, p["port_name"], p["physloc"], p["fabric"], p["tports"], p["aports"], p["swwpns"], p["awwpns"],
              p.get("wwpn"), source, at) for p in rows])


def _count(key: str, rows: list[dict]) -> int:
    # vSCSI 只算有 VTD 的對應（沒對應的 vhost 佔位列另列 unmapped_vhosts）——跟 detail()["vscsi"] 同一個口徑
    return sum(1 for r in rows if r.get("vtd")) if key == "lsmap_vscsi" else len(rows)


def _count_kept(conn, key: str, ip: str) -> int:
    """這段沒收到、沿用上次：數保留下來的舊列（跟 detail() 同一個口徑，加總＝下鑽）。"""
    table = SECTION_TABLE[key][0]
    extra = " AND vtd IS NOT NULL AND vtd <> ''" if key == "lsmap_vscsi" else ""
    return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE vios_ip = ?{extra}", (ip,)).fetchone()[0]


def _has_rows(conn, key: str, ip: str) -> bool:
    return conn.execute(f"SELECT 1 FROM {SECTION_TABLE[key][0]} WHERE vios_ip = ? LIMIT 1", (ip,)).fetchone() is not None


def record_failure(conn, ip: str, kind: str, message: str, by: str | None = None) -> None:
    """線上收集失敗：只改「上次嘗試」三欄；上次收到的資料（計數、明細、collected_at）原封不動。
    從沒收過的 IP 也留一列（collected_at 是 NULL＝沒收到），清單看得到「失敗＋原因」。"""
    ensure_columns(conn)
    now = _now(conn)
    try:
        conn.execute(
            "INSERT INTO vios_host (ip, last_attempt_at, last_kind, last_message) VALUES (?,?,?,?) "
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

    if kind not in device_reach.VIOS_ALIVE_KINDS:
        return
    try:
        device_reach.note_alive(conn, "vios", ip, at, "attempt")
    except Exception as exc:  # noqa: BLE001 - 記不下「有回應」只是少一筆證據，不可讓失敗紀錄跟著失敗
        print(f"[vios_collector] 記錄設備有回應失敗（不影響失敗紀錄）：{type(exc).__name__}: {exc}")


def store(conn, ip: str, inv: dict, by: str | None, source: str, vios_name: str | None = None) -> dict:
    """落庫。source＝online／offline。
    - **只換這次收到的段落**：段落在 missing（沒收到／失敗／被拒／空白／認不得）→ 舊明細列保留；
      計數＝保留下來的舊列數、data_json.carried 記「沿用上次」的那次時間（section_at）；這段從沒收過＝NULL（不知道）。
    - 三段對應全部沒收到 → ValueError，什麼都不動（保留上次結果）。
    - ioslevel、虛擬裝置、原始輸出：這次有收到才換，沒收到沿用舊的；section_at 記每段最後一次真的收到的時間。"""
    if source not in ("online", "offline"):
        raise ValueError("source 只能是 online／offline")
    ensure_columns(conn)
    missing = set(inv.get("missing") or [])
    if all(k in missing for k in vios_parse.MAPPING_KEYS):
        raise ValueError("沒有任何對應資料（lsmap -npiv／lsmap／lsnports 三段都沒收到），保留上次結果")
    at = _now(conn)
    old = conn.execute("SELECT data_json, raw_json FROM vios_host WHERE ip = ?", (ip,)).fetchone()
    try:
        old_data = json.loads(old["data_json"] or "{}") if old else {}
        old_raw = json.loads(old["raw_json"] or "{}") if old else {}
    except ValueError:
        old_data, old_raw = {}, {}
    got = [k for k, _ in vios_parse.COMMANDS if k not in missing]
    old_at = old_data.get("section_at") or {}
    section_at = {**old_at, **{k: at for k in got}}
    # 沒收到、但以前收過（有收到時間或還留著舊列）＝沿用上次；從沒收過＝不知道
    carried = {k: old_at.get(k) for k in SECTION_TABLE if k in missing and (k in old_at or _has_rows(conn, k, ip))}
    raw = {**old_raw, **{k: v for k, v in (inv.get("_raw") or {}).items()
                         if k in got or k.startswith(vios_parse.FCS_VPD_PREFIX)}}   # 實體卡 VPD 原始輸出也留（日後可重判讀）
    # 實體卡 WWPN：這次 VPD 沒收到的卡沿用上次的值（不因一次逾時把已知 WWPN 洗掉）；從沒收過＝缺
    wwpn_carried: dict[str, str] = {}
    wwpn_missing: list[str] = []
    if "lsnports" not in missing:
        old_wwpn = {}
        try:
            old_wwpn = {r[0]: r[1] for r in conn.execute(
                "SELECT port_name, wwpn FROM vios_fc_port WHERE vios_ip = ? AND wwpn IS NOT NULL", (ip,))}
        except sqlite3.OperationalError:
            pass
        for prt in inv.get("ports") or []:
            if prt.get("wwpn"):
                continue
            if old_wwpn.get(prt.get("port_name")):
                prt["wwpn"] = old_wwpn[prt["port_name"]]
                wwpn_carried[prt["port_name"]] = prt["wwpn"]
            else:
                wwpn_missing.append(prt.get("port_name") or "?")
    payload = {
        "virtual_devices": inv.get("virtual_devices") if "lsdev_virtual" in got else old_data.get("virtual_devices", []),
        "missing": sorted(missing, key=[k for k, _ in vios_parse.COMMANDS].index),
        "failed": inv.get("failed") or {},
        "unknown_sections": inv.get("unknown_sections") or [],
        "cmd_style": inv.get("cmd_style"),
        "section_at": section_at,
        "carried": carried,
        "wwpn_carried": sorted(wwpn_carried),
        "wwpn_missing": wwpn_missing,
    }
    rows_of = {"lsmap_npiv": inv.get("npiv") or [], "lsmap_vscsi": inv.get("vscsi") or [], "lsnports": inv.get("ports") or []}
    counts = {col: (_count(key, rows_of[key]) if key not in missing else
                    _count_kept(conn, key, ip) if key in carried else None)
              for key, (_, col) in SECTION_TABLE.items()}
    kind = "partial" if any(k in missing for k in SECTION_TABLE) or wwpn_carried or wwpn_missing else "ok"
    parts = [f"{vios_parse.LABELS.get(k, k)}" + (f"沿用上次（{carried[k] or '時間不明'}）" if k in carried else "沒有資料")
             for k in SECTION_TABLE if k in missing]
    if wwpn_carried:
        parts.append(f"{'、'.join(sorted(wwpn_carried))} 實體 WWPN 沿用上次")
    if wwpn_missing:
        parts.append(f"缺 {'、'.join(wwpn_missing)} 實體 WWPN")
    msg = "收集成功" if kind == "ok" else "只收到一半：" + "、".join(parts)
    name = (vios_name or "").strip() or None
    ios = inv.get("ioslevel") if "ioslevel" in got else None
    with conn:
        conn.execute(
            "INSERT INTO vios_host (ip, vios_name, ioslevel, npiv_count, vscsi_count, port_count, source, "
            "data_json, raw_json, collected_at, collected_by, last_attempt_at, last_kind, last_message) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(ip) DO UPDATE SET vios_name=COALESCE(excluded.vios_name, vios_host.vios_name), "
            "ioslevel=COALESCE(excluded.ioslevel, vios_host.ioslevel), npiv_count=excluded.npiv_count, "
            "vscsi_count=excluded.vscsi_count, port_count=excluded.port_count, source=excluded.source, "
            "data_json=excluded.data_json, raw_json=excluded.raw_json, collected_at=excluded.collected_at, "
            "collected_by=excluded.collected_by, last_attempt_at=excluded.last_attempt_at, "
            "last_kind=excluded.last_kind, last_message=excluded.last_message",
            (ip, name, ios, counts["npiv_count"], counts["vscsi_count"], counts["port_count"], source,
             json.dumps(payload, ensure_ascii=False), json.dumps(raw, ensure_ascii=False), at, by, at, kind, msg[:500]))
        for key, (table, _) in SECTION_TABLE.items():
            if key in missing:
                continue                       # 沒收到：舊列保留，不清
            conn.execute(f"DELETE FROM {table} WHERE vios_ip = ?", (ip,))   # 只換這一台、這一段（新表、非正式資產資料）
            _ins(conn, key, ip, rows_of[key], source, at)
    return {"ip": ip, "ioslevel": ios, **counts, "source": source, "collected_at": at,
            "missing": payload["missing"], "failed": payload["failed"], "carried": carried, "kind": kind, "message": msg}


_VIOS_HINTS = ("vios", "virtual i/o server")


def list_hosts(conn) -> list[dict]:
    """VIOS 清單：資產庫裡看起來是 VIOS 的機器（名稱／型號含 vios）＋收過的（含離線匯入、資產庫沒登記的）。
    資產庫一台登記多個 IP（「a,b」「a／b」）時，任一個 IP 收過都算同一台（別名合併，不拆兩列）。"""
    import manage_state

    assets: list[dict] = []
    alias: dict[str, dict] = {}
    for r in conn.execute("SELECT hostname, ip, device_model, asset_name FROM hardware WHERE ip IS NOT NULL AND ip != ''"):
        blob = " ".join(str(r[k] or "") for k in ("hostname", "asset_name", "device_model")).lower()
        if not any(h in blob for h in _VIOS_HINTS):
            continue
        ips = manage_state.ips_of(r["ip"])
        if not ips or any(i in alias for i in ips):
            continue
        d = {"ip": ips[0], "aliases": ips, "hostname": r["hostname"] or r["asset_name"] or "", "registered": True}
        assets.append(d)
        for i in ips:
            alias[i] = d
    out = list(assets)
    # SELECT *：舊庫還沒補「上次嘗試」三欄也讀得動（讀取路徑不跑 DDL；缺欄就當沒有）
    rows = conn.execute("SELECT * FROM vios_host ORDER BY collected_at")
    for g in (dict(x) for x in rows):
        g.pop("raw_json", None)
        try:
            extra = json.loads(g.pop("data_json") or "{}")
        except ValueError:
            extra = {}
        if not isinstance(extra, dict):
            extra = {}
        g["failed"] = extra.get("failed") or {}
        g["missing"] = extra.get("missing") or []
        g["section_at"] = extra.get("section_at") or {}
        g["carried"] = extra.get("carried") or {}
        for col, _ in _EXTRA_COLS:
            g.setdefault(col, None)
        d = alias.get(g["ip"])
        if d is None:
            d = {"ip": g["ip"], "aliases": [g["ip"]], "hostname": "", "registered": False}
            out.append(d)
            alias[g["ip"]] = d
        d.update(g)                            # 同一台多個 IP 都收過：以最後收的那次為準（ORDER BY collected_at）
    for d in out:
        d["collected"] = bool(d.get("collected_at"))
        d["name"] = d.get("vios_name") or d.get("hostname") or ""
        d["kind_label"] = KIND_LABEL.get(d.get("last_kind") or "", "")
        # 最近一次嘗試失敗（比上次成功還新、或從沒成功過）：畫面標「失敗（原因）」，數字仍是上次收到的
        d["last_failed"] = bool(d.get("last_kind") in FAIL_KINDS and d.get("last_attempt_at")
                                and (not d.get("collected_at") or d["last_attempt_at"] >= d["collected_at"]))
    return sorted(out, key=lambda x: (not x["collected"], x["name"] or x["ip"]))


def detail(conn, ip: str) -> dict | None:
    """單台明細。vscsi＝有 VTD 的對應（筆數＝vscsi_count，加總＝下鑽）；沒對應的 vhost 另列 unmapped_vhosts。"""
    h = conn.execute("SELECT * FROM vios_host WHERE ip = ?", (ip,)).fetchone()
    if not h or not h["collected_at"]:
        return None                            # 只有失敗紀錄、從沒收到過＝沒有明細
    d = dict(h)
    d.pop("raw_json", None)
    try:
        d["data"] = json.loads(d.pop("data_json") or "{}")
    except ValueError:
        d["data"] = {}
    q = lambda t, o: [dict(r) for r in conn.execute(f"SELECT * FROM {t} WHERE vios_ip = ? ORDER BY {o}", (ip,))]  # noqa: E731
    d["npiv"] = q("vios_npiv_map", "vfchost")
    vs = q("vios_vscsi_map", "vhost, vtd")
    d["vscsi"] = [r for r in vs if r.get("vtd")]
    d["unmapped_vhosts"] = [r["vhost"] for r in vs if not r.get("vtd")]
    d["ports"] = q("vios_fc_port", "port_name")
    return d


def raw_text(conn, ip: str) -> str | None:
    """存下來的原始輸出（只有通過驗證的行），下鑽「原始輸出」用；日後換 parser 也能重判讀。"""
    row = conn.execute("SELECT raw_json FROM vios_host WHERE ip = ?", (ip,)).fetchone()
    if not row:
        return None
    try:
        raw = json.loads(row[0] or "{}")
    except ValueError:
        return None
    return "\n".join(f"### ioscli {c}\n{raw[k]}" for k, c in vios_parse.COMMANDS if k in raw)
