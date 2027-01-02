"""SAN switch（Brocade）收集器。

安全模式（跟主機納管同一套，見 onboard_engine）：
- SSH 走程式內 paramiko（`onboard_engine._ssh_exec`）：密碼只在記憶體、不進 argv、不落磁碟、
  不寫 log；主機金鑰 accept-new 寫 known_hosts。
- **只跑唯讀白名單指令**（下面 READONLY_COMMANDS），其他一律不執行——不接受呼叫端傳任意指令。
- 全程不下任何寫入/設定指令 → 不動 switch 設定 → 不踩 SOC。
- **A 版模式**：帳密由呼叫端當場帶進來、收完即丟；本模組**不儲存任何憑證**。
  只把「解析後的結果」交給 store() 落庫（san_switch 表），供搬遷盤點與統計用。
2026-09-13 建立；parser（san_parse）已用實機 Brocade FOS v9 輸出驗過格式。
"""
from __future__ import annotations

import json
from pathlib import Path
import wwpn as _wwpn

# 唯讀白名單：只有這些「顯示」指令會被送到 switch，呼叫端不能塞別的。
# 2026-09-13 使用者：一次收齊、多收一點，避免以後資訊不足又要回去重收（尤其防火牆/現場
# 一次性存取）。除了盤點主力，多帶硬體/序號/PSU/光模組/韌體/完整zoning/健康等唯讀資訊。
# ⚠️ 全部是查詢指令，沒有任何 ch*/寫入。原始輸出會一併存起來（raw_json），日後想要當初
# 沒解析的欄位，直接重新判讀舊原始檔即可，不必再連 switch。
#: 2026-09-15 使用者定的標準清單與順序：「你要放在離線版，讓他去 COPY 出來的格式才會統一」。
#: 離線匯入畫面照這份列出＋一鍵複製，線上收集也跑同一份——只有一份，兩邊不會各說各話。
READONLY_COMMANDS = [
    "switchname", "version", "switchshow", "fabricshow", "nscamshow", "nsshow", "cfgactvshow",
    "zoneshow", "alishow", "chassisshow", "firmwareshow", "islshow", "porterrshow", "sfpshow -all",
]
#: 判讀 WWPN／zone 至少要有這幾個（缺了匯入照做，但畫面要講缺哪個）
MIN_REQUIRED = ("switchshow", "fabricshow", "nscamshow", "cfgactvshow", "alishow")


def offline_guide() -> dict:
    """離線匯入畫面用：步驟＋標準指令清單。步驟裡的 <IP> 由人自己換。"""
    return {
        "commands": list(READONLY_COMMANDS),
        "min_required": list(MIN_REQUIRED),
        "steps": [
            "在收集主機開始錄畫面：script -q /tmp/san_<IP>.log",
            "登入 switch：telnet <IP>（或 ssh）",
            "一次貼一行指令，等出現提示字元（例：B24_left:admin>）再貼下一行；"
            "看到「Type <CR> to continue」就一直按 Enter 到輸出結束",
            "跑完輸入 exit 離開 switch，再 exit 結束錄畫面",
            "cat /tmp/san_<IP>.log，把整段（要含「提示字元＋指令」那一行）貼到下面",
            "匯入完刪掉紀錄檔：rm -f /tmp/san_<IP>.log",
        ],
    }
#: 指令的第一個字（給離線 transcript 切段、及輸出 key 用）
_BASES = [c.split()[0] for c in READONLY_COMMANDS]


def _parse_outputs(outputs: dict[str, str], failed: dict[str, int] | None = None):
    import san_fabric
    import san_parse
    inv = san_parse.build_inventory(
        switchshow=outputs.get("switchshow", ""),
        fabricshow=outputs.get("fabricshow", ""),
        cfgactvshow=outputs.get("cfgactvshow", ""),
        alishow=outputs.get("alishow", ""),
        nscamshow=outputs.get("nscamshow", ""),
    )
    # 其餘指令（韌體／序號／電源／port 狀態／錯誤／光模組／ISL）——身家調查表用（2026-09-15）
    try:
        inv["details"] = san_parse.build_details(outputs)
    except Exception as exc:  # noqa: BLE001 - 細節解析失敗不能讓 WWPN 那部分也跟著失敗
        inv["details"] = {"parse_error": f"{type(exc).__name__}: {exc}"}
    # G6（2026-12-10）：每個指令收到沒有＋沒收到的原因（EMC／Connectrix 權限不足等），其他段照收
    inv["cmd_status"] = san_fabric.command_status(outputs, failed)
    inv["_raw"] = outputs   # 原始輸出（會落庫 raw_json）
    return inv


def reparse_stored(conn, only_ip: str | None = None) -> dict:
    """把**已經在 DB 裡的** `san_switch.raw_json` 重新判讀一次（2026-10-07，搬遷重建第一批）。

    ## 為什麼有這支

    收集時 14 條唯讀指令的原文全部存進了 `raw_json`（當初就是為了「日後想要當初
    沒解析的欄位，直接重新判讀舊原始檔即可，不必再連 switch」）。
    現在正是那個日後：`zoneshow`（定義過的**全部** zone）與 `nsshow`（帶**埠號**的
    本機裝置）這兩份一直都收著，但解析器從來沒看過它們。

    **完全不碰任何 switch**：不連線、不需要帳密、不需要現場開防火牆。
    對正式區的 SAN 設備來說這點特別重要——重連一次要申請、要排時間。

    ## 只改 `data_json`

    `raw_json` 不動（那是證據）。也**不重跑**「把機箱序號寫回資產」那段——
    那會往 `hardware` 寫，而重判讀不該產生新的資產衝突紀錄。
    `collected_at` 同樣不更新：重判讀沒有讓資料變新。
    """
    import json

    sql = "SELECT ip, raw_json, data_json FROM san_switch"
    params: list = []
    if only_ip:
        sql += " WHERE ip = ?"
        params.append(only_ip)
    rows = conn.execute(sql, params).fetchall()

    updated, no_raw, failed = [], [], []
    for r in rows:
        ip = r["ip"]
        try:
            raw = json.loads(r["raw_json"]) if r["raw_json"] else None
        except (ValueError, TypeError):
            raw = None
        if not isinstance(raw, dict) or not raw:
            # ⚠️ 「沒有原文可以重判」≠「這台沒有 zoning」。混在一起就會有人以為查過了。
            no_raw.append({"ip": ip,
                           "reason": "這台沒有留下 raw_json（收集時間早於原文保存，或走離線匯入），"
                                     "要重收或重新匯入一次才有東西可以判讀"})
            continue
        try:
            old = json.loads(r["data_json"]) if r["data_json"] else {}
        except (ValueError, TypeError):
            old = {}
        # 收集當時的結束碼只記在 data_json（原文裡沒有），重判讀時沿用，才不會把「被拒絕」判成「收到」
        old = old if isinstance(old, dict) else {}
        old_st = old.get("cmd_status") if isinstance(old.get("cmd_status"), dict) else {}
        prev_rc = {c: v.get("rc") for c, v in old_st.items()
                   if isinstance(v, dict) and isinstance(v.get("rc"), int) and v.get("rc") != 0}
        try:
            inv = _parse_outputs(raw, prev_rc)
        except Exception as exc:  # noqa: BLE001 - 單台解析失敗不中斷整批
            failed.append({"ip": ip, "error": f"{type(exc).__name__}: {exc}"[:200]})
            continue
        payload = {k: v for k, v in inv.items() if k != "_raw"}
        payload["reparsed_at"] = conn.execute("SELECT datetime('now','localtime')").fetchone()[0]
        srows = inv.get("rows", []) or []
        zones = {z for x in srows for z in (x.get("zones") or [])}
        conn.execute(
            "UPDATE san_switch SET data_json = ?, port_count = ?, zone_count = ?, wwpn_count = ? "
            "WHERE ip = ?",
            (json.dumps(payload, ensure_ascii=False),
             sum(1 for x in srows if x.get("port")), len(zones), len(srows), ip))
        d = (inv.get("details") or {})
        za = d.get("zoning_all") or {}
        updated.append({
            "ip": ip,
            # 這兩個數字就是「這次多挖到什麼」——沒有它們，使用者看不出重判讀有沒有效果
            "defined_zones": len(za.get("zones") or {}),
            "configs": len(za.get("configs") or {}),
            "inactive_zones": len(za.get("inactive_zones") or []),
            "local_devices": len(d.get("local_devices") or {}),
        })
    conn.commit()
    import san_fabric
    # Fabric／ISL／生效 zone 表跟著重整（衍生資料）。比照 store()：重整失敗不可讓上面已存好的重判讀變成 500，
    # 錯誤放進回傳（已成功的筆數照報）
    fabric, fabric_error = None, None
    try:
        fabric = san_fabric.rebuild(conn)
    except Exception as exc:  # noqa: BLE001 - 見上；rebuild 自己已回滾，這裡再保險一次
        conn.rollback()
        fabric_error = f"Fabric 整理失敗：{type(exc).__name__}: {exc}"[:300]
    return {"total": len(rows), "updated": len(updated), "no_raw": len(no_raw), "fabric": fabric,
            "fabric_error": fabric_error,
            "failed": len(failed), "updated_detail": updated[:50],
            "no_raw_detail": no_raw[:20], "fail_detail": failed[:20]}


#: 允許舊版 SSH 的設備（管理員在 ⚙ 系統設定 › 收集身分 › SAN 排程收集 逐台勾、留稽核）
LEGACY_ALLOW_SETTING = "san_legacy_ssh_allow"
LEGACY_SETTINGS_HINT = "⚙ 系統設定 › 收集 › 收集身分 › SAN 排程收集 的「允許舊版 SSH」"


def legacy_allowed_ips(conn) -> list[str]:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (LEGACY_ALLOW_SETTING,)).fetchone()
    try:
        v = json.loads(row[0]) if row and row[0] else []
    except ValueError:
        return []                  # 壞掉＝都不允許（寧可報錯，不自動降級）
    return [str(x) for x in v] if isinstance(v, list) else []


def collect(ip: str, username: str, password: str, timeout: int = 40, gate=None,
            allow_legacy: bool = False, stop_at: float | None = None) -> dict:
    """連上 switch、跑唯讀白名單、解析成盤點結構。密碼只在記憶體、不落任何地方。
    輸出以「指令第一個字」為 key（switchshow/chassisshow…），原始輸出隨結果一起存。
    連線階段失敗直接丟 RuntimeError（訊息是 OpenSSH 風格、不含密碼）。

    2026-12-10（NB 留言 D1；Antigravity 檢核第 2、5 點）：第一個指令就因「主機金鑰類型／金鑰交換談不攏」連不上
    （FOS 6.4 只給 ssh-dss），**而且這台被管理員允許舊版 SSH（allow_legacy）**，才改走舊版 SSH（collect_legacy），
    跑同一份白名單；沒被允許就報錯並講去哪裡勾——**不自動降級**（否則中間人只要讓談判失敗就能逼到弱加密）。
    gate：每次新連線前呼叫（排程用 quiet_window.network_gate：進盤中就丟例外中止）；改走舊版前再呼叫一次。
    stop_at：epoch 秒；排程用（盤中開始前），舊版子行程每個指令前檢查，到了就停。
    """
    import device_reach
    import onboard_engine

    outputs: dict[str, str] = {}
    failed: dict[str, int] = {}
    for i, cmd in enumerate(READONLY_COMMANDS):
        if gate is not None:
            gate()
        rc, out = onboard_engine._ssh_exec(ip, username, password, cmd, timeout=timeout,
                                           connect_timeout=device_reach.DEVICE_CONNECT_TIMEOUT_S)   # U121：TCP 連上 10 秒上限
        if rc == onboard_engine.SSH_CONNECT_FAILED:
            if i == 0 and onboard_engine.needs_legacy_ssh(out):
                if not allow_legacy:
                    raise RuntimeError(out.strip() + f"｜這台沒有被允許改用舊版 SSH：確認是舊韌體設備後，"
                                                     f"由管理員到 {LEGACY_SETTINGS_HINT} 勾選這台；或改用「離線匯入」")
                if gate is not None:
                    gate()                     # 改走舊版也是一條新連線：再查一次盤中
                return collect_legacy(ip, username, password, timeout=timeout, modern_error=out.strip(), stop_at=stop_at)
            raise RuntimeError(out.strip() or f"無法連線到 {ip}")
        if rc != 0:
            failed[cmd.split()[0]] = rc
        outputs[cmd.split()[0]] = out
    return _finish(outputs, failed)


def _finish(outputs: dict[str, str], failed: dict[str, int], ssh_lib: str | None = None) -> dict:
    # Codex 1029：判讀必需的指令全部失敗（權限拒絕等）＝這次沒收到東西，不可當成「0 個 WWPN」蓋掉上次成功的盤點。
    # 只有部分失敗照舊入庫（缺哪個由 _parse_outputs 的 missing 標出）。
    if all(c in failed for c in MIN_REQUIRED):
        raise RuntimeError("必要查詢指令全部失敗（" + "、".join(f"{c}={failed[c]}" for c in MIN_REQUIRED) + "），保留上次結果")
    inv = _parse_outputs(outputs, failed)
    if ssh_lib:
        inv["ssh_lib"] = ssh_lib          # 這次走的是舊版 SSH（畫面／收集紀錄講得出來）
    return inv


#: 舊版 SSH 子行程：父行程硬時限（秒）；子行程自己的總截止時間比它短 LEGACY_CHILD_MARGIN 秒，先收尾關連線（不留半開工作階段）
LEGACY_TOTAL_TIMEOUT = 300
LEGACY_CHILD_MARGIN = 30
LEGACY_TOOL = Path(__file__).with_name("tools") / "ssh_legacy_exec.py"


def _rebuild_exc(res: dict) -> BaseException:
    """子行程回的例外（類別名＋訊息＋allowed_types／errno）重建成同名例外，保留 _ssh_error_text 會看的屬性。"""
    name = str(res.get("error_type") or "SSHException")
    msg = str(res.get("error") or "")
    builtin = {"ConnectionRefusedError": ConnectionRefusedError, "ConnectionResetError": ConnectionResetError,
               "TimeoutError": TimeoutError, "OSError": OSError, "ImportError": ImportError, "ModuleNotFoundError": ModuleNotFoundError}
    if name in builtin:
        exc = builtin[name](res["errno"], msg) if isinstance(res.get("errno"), int) and issubclass(builtin[name], OSError) \
            else builtin[name](msg)
    elif isinstance(res.get("errno"), int):
        cls = type(name, (OSError,), {})
        exc = cls(res["errno"], msg)
    else:
        exc = type(name, (Exception,), {})(msg)
    if res.get("allowed_types"):
        exc.allowed_types = list(res["allowed_types"])
    return exc


def collect_legacy(ip: str, username: str, password: str, timeout: int = 40,
                   modern_error: str = "", stop_at: float | None = None) -> dict:
    """用隔離安裝的 paramiko 3.5.1（ssh_probe.LEGACY_LIB）在**子行程**收集，只跑 READONLY_COMMANDS。

    - 子行程用參數清單呼叫、不經 shell；命令列只有工具路徑，**帳密走 stdin（JSON）**，不進 argv／環境變數
    - 指令清單由工具自己讀 san_collector.py；known_hosts 路徑由子行程自己讀 WEBIT3_KNOWN_HOSTS，都不從這裡傳
    - 子行程有自己的總截止時間（比這裡的硬時限短）與盤中截止時間 stop_at
    - 舊版函式庫沒裝：丟 RuntimeError，講清楚是收集端環境問題與怎麼補
    - 失敗時收集紀錄要用的追蹤換成子行程自己的（不殘留新版握手失敗的堆疊）
    """
    import ipaddress
    import os
    import subprocess
    import sys

    import onboard_engine
    import quiet_window as qw
    import ssh_probe

    ip = str(ipaddress.ip_address(str(ip).strip()))
    if not ssh_probe.legacy_available():
        raise RuntimeError(
            f"SSH 連線失敗：{onboard_engine.HOSTKEY_TYPE_MISMATCH}（或加密演算法太舊），要改用舊版 SSH 函式庫，"
            f"但這台收集端還沒安裝（{ssh_probe.LEGACY_LIB}）——重新部署或套最新 patch 會自動安裝；"
            f"或先用「離線匯入」貼指令畫面" + (f"｜新版錯誤：{modern_error}" if modern_error else ""))
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ssh_probe.LEGACY_LIB)      # 只有這個子行程看得到 paramiko 3.5.1
    env["PYTHONIOENCODING"] = "utf-8"
    env["WEBIT3_KNOWN_HOSTS"] = onboard_engine.SSH_KNOWN_HOSTS
    payload = json.dumps({"host": ip, "port": onboard_engine.SSH_PORT, "username": username, "password": password,
                          "timeout": timeout, "total_s": LEGACY_TOTAL_TIMEOUT - LEGACY_CHILD_MARGIN, "stop_at": stop_at})
    onboard_engine._LAST_CONNECT_TRACE.pop(ip, None)      # 新版握手失敗的堆疊不留給這次的失敗紀錄
    try:
        r = subprocess.run([sys.executable, str(LEGACY_TOOL)], input=payload, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=LEGACY_TOTAL_TIMEOUT, env=env)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"舊版 SSH 收集逾時：超過 {LEGACY_TOTAL_TIMEOUT} 秒沒有結果，已中止"
                           f"（連線曾建立與否不明；不是網路防火牆的連線逾時）") from None
    finally:
        payload = ""
    lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip().startswith("{")]
    try:
        res = json.loads(lines[-1]) if lines else None
    except ValueError:
        res = None
    if not isinstance(res, dict):
        tail = " ".join((r.stderr or "").strip().splitlines()[-3:])[:300]
        raise RuntimeError(f"SSH 連線失敗：舊版 SSH 收集程式沒有回結果（結束碼 {r.returncode}）{('｜' + tail) if tail else ''}")
    if res.get("trace"):
        onboard_engine._LAST_CONNECT_TRACE[ip] = "（舊版 SSH 子行程）\n" + str(res["trace"])[-4000:]
    if not res.get("ok"):
        stage = res.get("stage")
        if stage in ("hostkey", "collector"):
            msg = str(res.get("error") or "")
            raise RuntimeError(msg if stage == "hostkey" else f"SSH 連線失敗：{msg}")
        if stage == "import" or res.get("error_type") in ("ImportError", "ModuleNotFoundError"):
            raise RuntimeError(f"SSH 連線失敗：舊版 SSH 函式庫載入失敗（{ssh_probe.LEGACY_LIB}：{res.get('error')}）"
                               "——這是收集端的舊版函式庫壞了，不是主環境的 paramiko；重新部署會重裝")
        raise RuntimeError("（舊版 SSH）" + onboard_engine._ssh_error_text(ip, _rebuild_exc(res)))
    if res.get("stopped") == "quiet":
        raise qw.QuietWindowBlocked("盤中靜默：舊版 SSH 收集到了盤中截止時間，已停止，剩下的指令沒跑")
    if res.get("stopped") == "deadline":
        raise RuntimeError(f"舊版 SSH 收集逾時：超過 {LEGACY_TOTAL_TIMEOUT - LEGACY_CHILD_MARGIN} 秒，剩下的指令沒跑，保留上次結果")
    if res.get("stopped") == "disconnected":
        raise RuntimeError("舊版 SSH 收集中途連線中斷，剩下的指令沒跑，保留上次結果")
    outputs = {str(k): str(v) for k, v in (res.get("outputs") or {}).items()}
    failed = {str(k): int(v) for k, v in (res.get("rcs") or {}).items() if v != 0}
    return _finish(outputs, failed, ssh_lib=f"舊版 SSH（{res.get('lib') or 'paramiko 3.5.1'}，主機金鑰 {res.get('host_key') or '?'}）")


def split_transcript(text: str) -> dict[str, str]:
    """把一整段 SSH 畫面（PuTTY 存的 log）依指令回音切成 {指令: 輸出}。

    防火牆還沒開通、收集器連不到 switch 時的離線路徑：使用者自己在 switch 上跑唯讀
    指令、把整段畫面貼進來，這裡靠 `prompt> <cmd>` 這種回音行切段（只認白名單指令）。
    """
    import re

    lines = text.splitlines()
    marks: list[tuple[int, str]] = []
    for i, ln in enumerate(lines):
        # 指令回音行：prompt> cmd [args]；取第一個字，允許後面有參數（如 sfpshow -all）
        m = re.search(r'>\s*([A-Za-z]\w+)(?:\s+\S+)*\s*$', ln)
        if m and m.group(1) in _BASES:
            marks.append((i, m.group(1)))
    out: dict[str, str] = {}
    for k, (i, cmd) in enumerate(marks):
        end = marks[k + 1][0] if k + 1 < len(marks) else len(lines)
        out[cmd] = "\n".join(lines[i + 1:end])
    return out


def _norm_wwpn(w: str | None) -> str:
    """一律走全站一把尺 wwpn.norm_wwpn（U52③）；不是 WWPN 回空字串＝不拿來配對（原本沒檢查格式，亂字串也會進索引）。"""
    return _wwpn.norm_wwpn(w) or ""


def reconcile_hba_san(conn, only_serial: str | None = None) -> dict:
    """用主機收到的 HBA WWPN，去已收的 SAN switch 資料反查 fabric/switch/port/zone/target。

    ＝把「主機端有哪些 HBA」跟「SAN 端這些 WWPN 掛在哪台 switch、哪個 zone」接起來，
    填進 asset_hba 的 SAN 衍生欄（來源標 san）。SAN 或主機任一邊更新後都呼叫一次。
    target_wwpn＝同 zone 內、非本機的其他 WWPN（單一發起端 zoning 下多半就是儲存端）。
    """
    # 索引共用 san_index（2.102.0）：zone 名只在同一個 fabric 內有意義（Codex 1031）；
    # 交換器只在「登入埠」或「Fabric 只有這台」時才填，只出現在多台 fabric zone 設定裡的不猜接在哪台。
    import san_index

    si = san_index.build(conn)
    idx, zone_members = si["by_wwpn"], si["zone_members"]

    q = "SELECT id, asset_serial, wwpn, sources FROM asset_hba WHERE wwpn IS NOT NULL AND wwpn != ''"
    params: list = []
    if only_serial:
        q += " AND asset_serial = ?"
        params.append(only_serial)
    matched = 0
    for h in conn.execute(q, params).fetchall():
        hit = idx.get(_norm_wwpn(h["wwpn"]))
        if not hit:
            continue
        zones = hit["zones"]
        targets: set = set()
        for z in zones:
            targets |= zone_members.get((hit["fabric"], z), set())
        targets.discard(_norm_wwpn(h["wwpn"]))
        try:
            src = json.loads(h["sources"] or "{}")
        except (ValueError, TypeError):
            src = {}
        for k in ("san_switch", "san_port", "zone", "target_wwpn"):
            src[k] = "san"
        conn.execute(
            "UPDATE asset_hba SET san_switch=?, san_port=?, zone=?, target_wwpn=?, sources=? WHERE id=?",
            (hit["switch"], hit["port"], " / ".join(zones) or None,
             ", ".join(sorted(targets)) or None, json.dumps(src, ensure_ascii=False), h["id"]),
        )
        matched += 1
    conn.commit()
    return {"matched": matched}


def store(conn, ip: str, inv: dict, by: str | None) -> dict:
    """把解析結果落庫（一台 switch 一列）。**不存任何帳密。**"""
    rows = inv.get("rows", [])
    zones = {z for r in rows for z in (r.get("zones") or [])}
    port_count = sum(1 for r in rows if r.get("port"))
    summary = {
        "ip": ip,
        "switch_name": inv.get("switch"),
        "switch_wwn": inv.get("switch_wwn"),
        "zoning_cfg": inv.get("zoning_cfg"),
        "port_count": port_count,
        "zone_count": len(zones),
        "wwpn_count": len(rows),
    }
    payload = {k: v for k, v in inv.items() if k != "_raw"}
    raw_json = json.dumps(inv.get("_raw", {}), ensure_ascii=False)   # 原始輸出全存，日後可重判讀不必重連
    conn.execute(
        "INSERT INTO san_switch (ip, switch_name, switch_wwn, zoning_cfg, vendor, "
        "port_count, zone_count, wwpn_count, data_json, raw_json, collected_at, collected_by) "
        "VALUES (?,?,?,?,?,?,?,?,?,?, datetime('now','localtime'), ?) "
        "ON CONFLICT(ip) DO UPDATE SET switch_name=excluded.switch_name, "
        "switch_wwn=excluded.switch_wwn, zoning_cfg=excluded.zoning_cfg, "
        "vendor=excluded.vendor, port_count=excluded.port_count, "
        "zone_count=excluded.zone_count, wwpn_count=excluded.wwpn_count, "
        "data_json=excluded.data_json, raw_json=excluded.raw_json, "
        "collected_at=datetime('now','localtime'), collected_by=excluded.collected_by",
        (ip, summary["switch_name"], summary["switch_wwn"], summary["zoning_cfg"], "brocade",
         summary["port_count"], summary["zone_count"], summary["wwpn_count"],
         json.dumps(payload, ensure_ascii=False), raw_json, by),
    )
    # 身家調查表同步（2026-09-15 使用者）：switch 自己回報的機箱序號寫進資產的「設備序號」。
    # ⚠️ 只補空的——資產上已經有值、而且跟 switch 講的不一樣時**不覆蓋**，列成衝突給人看
    # （可能是登記錯、也可能是換過機箱；誰對要人判斷，機器不猜）。
    serial = ((inv.get("details") or {}).get("chassis") or {}).get("serial")
    summary["asset_serial_filled"] = []
    summary["asset_serial_conflicts"] = []
    if serial:
        for a in conn.execute("SELECT asset_serial, hw_serial FROM hardware WHERE ip = ?", (ip,)).fetchall():
            cur = (a["hw_serial"] or "").strip()
            if not cur:
                conn.execute("UPDATE hardware SET hw_serial = ? WHERE asset_serial = ?", (serial, a["asset_serial"]))
                summary["asset_serial_filled"].append(a["asset_serial"])
            elif cur != serial:
                summary["asset_serial_conflicts"].append(
                    {"asset_serial": a["asset_serial"], "asset_has": cur, "switch_says": serial})
    conn.commit()
    # G6：Fabric／成員／ISL／生效 zone 從全部交換器原文整份重整（衍生資料；原文已在上面入庫）。
    # 重整失敗不影響這台的收集結果，但要講出來（不吞錯）。
    import san_fabric
    try:
        summary["fabric"] = san_fabric.rebuild(conn)
    except Exception as exc:  # noqa: BLE001 - 衍生表重整失敗不可讓已入庫的收集結果變成失敗；錯誤放進回傳讓畫面／收集紀錄看得到
        conn.rollback()
        summary["fabric_error"] = f"Fabric 整理失敗：{type(exc).__name__}: {exc}"[:300]
    return summary


# 哪些資產算「SAN switch」（收集頁面要列的清單）。靠登記的名稱/型號/OS 關鍵字判斷。
_SAN_HINTS = ("san switch", "sansw", "brocade", "fos", "fc switch")


def list_switches(conn) -> list[dict]:
    """列出資產庫裡的 SAN switch，附上「上次收集」狀態（LEFT JOIN san_switch）。"""
    rows = conn.execute(
        "SELECT h.asset_serial, h.hostname, h.ip, h.device_model, h.asset_name, "
        "h.physical_location, h.environment, h.os, h.asset_status, "
        "s.collected_at, s.wwpn_count, s.zone_count, s.port_count, s.switch_name "
        "FROM hardware h LEFT JOIN san_switch s ON s.ip = h.ip "
        "WHERE h.ip IS NOT NULL AND h.ip != ''"
    ).fetchall()
    out = []
    for r in rows:
        blob = " ".join(str(r[k] or "") for k in ("device_model", "asset_name", "hostname", "os")).lower()
        if not any(h in blob for h in _SAN_HINTS):
            continue
        d = dict(r)
        d["collected"] = bool(d.get("collected_at"))
        out.append(d)
    return out


# ===== 原文存檔：每次離線匯入／線上收集的原始內容，只增不改（2026-09-15）=====
# 使用者：「離線匯入時的紀錄，你通通都要記錄，哪一天用得到，不知道。」
#
# san_switch 只留每台最新一次、而且只存「有認到的指令」的輸出。貼上的整段原文若有
# 沒認到的指令（格式差異、夾控制字元），那段就沒存到——之後修好解析也救不回來，
# 只能叫人再去 switch 收一次。所以原文**整段、每次**都另存一份，永遠不覆蓋。
# 不存帳密（離線匯入本來就沒有帳密；線上收集只存指令輸出）。

ARCHIVE_SQL = """
CREATE TABLE IF NOT EXISTS san_import_archive (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ip          TEXT NOT NULL,
    kind        TEXT NOT NULL,         -- offline_import / online_collect
    ok          INTEGER,               -- 這次有沒有成功入庫（失敗的原文一樣留）
    content     TEXT NOT NULL,         -- 貼上的整段原文，或線上收集的全部指令輸出
    recognized  TEXT,                  -- JSON：認到的指令
    missing     TEXT,                  -- JSON：標準清單裡缺的指令
    note        TEXT,
    created_at  TEXT NOT NULL,
    created_by  TEXT
)
"""


def archive(conn, ip: str, kind: str, content: str, ok: bool, recognized=None,
            missing=None, note: str | None = None, by: str | None = None) -> int:
    """存一份原文。回傳存檔編號。"""
    from datetime import datetime

    conn.execute(ARCHIVE_SQL)
    cur = conn.execute(
        "INSERT INTO san_import_archive (ip, kind, ok, content, recognized, missing, note, "
        "created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?)",
        (ip, kind, 1 if ok else 0, content or "",
         json.dumps(sorted(recognized or []), ensure_ascii=False),
         json.dumps(list(missing or []), ensure_ascii=False), note,
         datetime.now().strftime("%Y-%m-%d %H:%M:%S"), by))
    conn.commit()
    return cur.lastrowid


def list_archive(conn, ip: str) -> list[dict]:
    """某台 switch 的所有存檔（新到舊），不含原文本體（原文另外下載）。"""
    conn.execute(ARCHIVE_SQL)
    rows = conn.execute(
        "SELECT id, ip, kind, ok, length(content) AS size, recognized, missing, note, "
        "created_at, created_by FROM san_import_archive WHERE ip = ? ORDER BY id DESC", (ip,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        for k in ("recognized", "missing"):
            try:
                d[k] = json.loads(d[k] or "[]")
            except ValueError:
                d[k] = []
        d["kind_label"] = {"offline_import": "離線匯入", "online_collect": "線上收集"}.get(d["kind"], d["kind"])
        out.append(d)
    return out


def get_archive(conn, archive_id: int) -> dict | None:
    conn.execute(ARCHIVE_SQL)
    r = conn.execute("SELECT * FROM san_import_archive WHERE id = ?", (archive_id,)).fetchone()
    return dict(r) if r else None
