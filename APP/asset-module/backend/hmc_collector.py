"""HMC 收集器（IBM Power／AIX／IBM i 的管理主控台）。

安全模式跟 SAN／主機納管一致：SSH 走 onboard_engine._ssh_exec（密碼只在記憶體、不落地、
不寫 log；known_hosts accept-new），**只跑唯讀白名單指令（READONLY_TEMPLATES）、不下任何 ch*／mk*／rm* 變更指令**＝不踩 SOC。
帳密：當場輸入（不留存）或「收集憑證」裡 kind=storage 的一筆（加密存放）；只落結果。

2026-12-10（AIX 架構圖缺口 G2、G10～G13）加收：虛擬 FC（client→VIOS、WWPN）、NPIV 登入、vSCSI、
CPU 實際用量（lslparutil）、共用處理器池、虛擬網卡／SEA、韌體（lslic）、實體卡歸屬＋位置碼、分區設定檔。
全部是 hmcviewer（唯讀角色）可跑的 ls* 指令。**不用 viosvrcmd**（hmcviewer 會回 HSCL350B，而且那是在 VIOS 上執行指令）。
每一項失敗只標該項「沒收到＋原因」，其他照收（只收到一半要寫缺哪一部分）。
"""
from __future__ import annotations

import json
import re
import time

# 唯讀指令（{sys} 會換成從 HMC 自己查到的系統名，並先過濾成安全字元）。
# 只有 lssyscfg / lshwres / lshmc / lslparutil / lslic / lsnportlogin 這幾個「查詢」動詞；ch*（變更）一律不在名單。
CMD_SYS = "lssyscfg -r sys -F name:type_model:serial_num:state:curr_sys_firmware"
CMD_SYS_FULL = "lssyscfg -r sys"
CMD_HMC_VER = "lshmc -V"
_CMD_LPAR = "lssyscfg -r lpar -m {sys}"
_CMD_PROC = "lshwres -r proc -m {sys} --level lpar"
_CMD_MEM = "lshwres -r mem -m {sys} --level lpar"

#: 每個 managed system 加收的唯讀指令（鍵＝hmc_parse.PARTS）。出處見交回證據；欄位名【推論】，parser 容錯。
EXTRA_CMDS: dict[str, str] = {
    "fc": "lshwres -r virtualio --rsubtype fc --level lpar -m {sys}",          # G2（先不帶 -F 收原始輸出）
    "nport": "lsnportlogin -m {sys}",                                          # G2（收原生 key=value，跟 fc／scsi／eth 一致）
    "scsi": "lshwres -r virtualio --rsubtype scsi --level lpar -m {sys}",      # G2 vSCSI
    "util": "lslparutil -r lpar -m {sys} -s h -h 2",                          # G10：最近 2 小時的每小時樣本（算最近兩筆差值）
    "procpool": "lshwres -r procpool -m {sys}",                                # G10
    "eth": "lshwres -r virtualio --rsubtype eth --level lpar -m {sys}",        # G11（含 VIOS trunk＝SEA 橋接端）
    "lic": "lslic -t sys -m {sys}",                                            # G11 韌體
    "slot": "lshwres -r io --rsubtype slot -m {sys}",                          # G13 實體卡歸屬＋位置碼
    "prof": "lssyscfg -r prof -m {sys}",                                       # G12／G13 分區設定檔（收原文）
}

#: 全部白名單（{sys} 以外不接受任何變化）
READONLY_TEMPLATES: tuple[str, ...] = (CMD_HMC_VER, CMD_SYS_FULL, _CMD_LPAR, _CMD_PROC, _CMD_MEM, *EXTRA_CMDS.values())

# 系統名：純 ASCII、英數字開頭（不可 - 開頭，免得被當成選項旗標）、只含英數 _ . + -、最長 80；擋掉可能的指令／參數注入
_SYS_RE = r'[A-Za-z0-9][A-Za-z0-9_.+-]{0,79}'
_SAFE = re.compile(r'\A' + _SYS_RE + r'\Z')
_ALLOWED_RE = [re.compile(r'\A' + re.escape(t).replace(re.escape('{sys}'), _SYS_RE) + r'\Z') for t in READONLY_TEMPLATES]
#: 盤中截止前至少要剩這麼多秒才送新指令；SSH 逾時另外夾在剩餘時間內（_ssh_exec 總時限＝timeout＋寬限 30 秒）
STOP_SAFETY_S = 45
MIN_CMD_TIMEOUT_S = 5
_BANNED = re.compile(r'viosvrcmd|[;|&`$<>\\\n"\']', re.I)   # 動詞已由白名單全字比對限定；這裡再擋 viosvrcmd 與 shell 特殊字元


class CommandRefused(RuntimeError):
    """不在唯讀白名單的指令：一律不送出。"""


def is_allowed(cmd: str) -> bool:
    if not isinstance(cmd, str) or _BANNED.search(cmd):
        return False
    return any(r.fullmatch(cmd) for r in _ALLOWED_RE)


#: 每個系統要跑的全部部分（被 _SAFE 擋掉時一律列入 missing，不可被當成「收到了、是空的」）
ALL_PARTS = ("lpar", "proc", "mem", *EXTRA_CMDS)


def collect(ip: str, username: str, password: str, timeout: int = 40, gate=None, stop_at: float | None = None) -> dict:
    """連上 HMC，跑唯讀白名單指令，回 hmc_parse.build_inventory() 的結構。密碼只在記憶體。

    gate：每次新連線前呼叫（排程用 quiet_window.network_gate：進盤中就丟例外中止）。
    stop_at：epoch 秒；排程用（盤中開始前），每個指令前檢查，到了就中止（丟 quiet_window.QuietWindowBlocked）。"""
    import device_reach
    import hmc_parse
    import onboard_engine

    def run(cmd: str, required: bool = False) -> tuple[bool, str]:
        """回 (成功?, 輸出或失敗原因)。連不上丟 RuntimeError（整台失敗）；單一指令失敗只回 False。"""
        if not is_allowed(cmd):
            raise CommandRefused(f"不在唯讀白名單，拒絕執行：{cmd[:80]}")
        t_out = timeout
        if stop_at is not None:
            rem = stop_at - time.time()
            # 整條指令（含 _ssh_exec 的 30 秒寬限）都要在盤中截止前結束；剩的不夠就不送
            t_out = min(timeout, int(rem - STOP_SAFETY_S))
            if t_out < MIN_CMD_TIMEOUT_S:
                import quiet_window
                raise quiet_window.QuietWindowBlocked("即將進入盤中靜默時段，HMC 收集中止")
        if gate is not None:
            gate()
        rc, out = onboard_engine._ssh_exec(ip, username, password, cmd, timeout=t_out,
                                           connect_timeout=device_reach.DEVICE_CONNECT_TIMEOUT_S)   # U121：TCP 連上 10 秒上限
        if rc == onboard_engine.SSH_CONNECT_FAILED:
            raise RuntimeError(out.strip() or f"無法連線到 {ip}")
        if "No results were found" in (out or ""):
            return True, ""        # HMC 自己說查無資料＝真的空清單（不論退出碼），算成功（審查 P3-3）
        if required and rc != 0:
            # Codex 1027：必要查詢失敗（權限拒絕等）不可當成「0 個系統」寫回去蓋掉上次成功的結果
            raise RuntimeError(f"系統清單查詢失敗（退出碼 {rc}），保留上次結果：{(out or '').strip()[:200]}")
        if rc != 0:
            return False, _why(out, rc)
        return True, out

    ok, ver_out = run(CMD_HMC_VER)
    ver_out = ver_out if ok else ""
    ver = None
    m = re.search(r'"?version=\s*([^\n",]+)', ver_out) or re.search(r'Version:\s*(\S+)', ver_out)
    if m:
        ver = m.group(1).strip()

    _, sys_text = run(CMD_SYS_FULL, required=True)
    lpar_by_sys, proc_by_sys, mem_by_sys = {}, {}, {}
    extra_by_sys: dict[str, dict[str, str]] = {}
    missing_by_sys: dict[str, dict[str, str]] = {}
    raw: dict[str, str] = {"sys": sys_text}
    for line in hmc_parse.parse_kv_lines(sys_text):
        name = line.get('name')
        if not name:
            continue
        miss = missing_by_sys.setdefault(name, {})
        if not _SAFE.match(name):
            for part in ALL_PARTS:     # 全部列入沒收到：store 才會保留上次資料、不誤刪 hmc_vfc
                miss[part] = "系統名含空白、非 ASCII 或特殊字元，為防指令注入不往下查"
            continue
        for store_in, tpl, part in ((lpar_by_sys, _CMD_LPAR, "lpar"), (proc_by_sys, _CMD_PROC, "proc"), (mem_by_sys, _CMD_MEM, "mem")):
            ok, out = run(tpl.format(sys=name))
            store_in[name] = out if ok else ""
            if not ok:
                miss[part] = out
        ex = extra_by_sys.setdefault(name, {})
        for part, tpl in EXTRA_CMDS.items():
            ok, out = run(tpl.format(sys=name))
            if ok:
                ex[part] = out
            else:
                miss[part] = out
        if not miss:
            missing_by_sys.pop(name)

    inv = hmc_parse.build_inventory(sys_text, lpar_by_sys, proc_by_sys, mem_by_sys, hmc_version=ver,
                                    extra_by_sys=extra_by_sys, missing_by_sys=missing_by_sys)
    inv["_raw"] = raw   # 只回這次、不落庫
    return inv


def _why(out: str | None, rc: int) -> str:
    """指令失敗的原因（給畫面「沒收到＋原因」）：HSCL 錯誤碼優先，否則第一行。"""
    text = (out or "").strip()
    m = re.search(r'HSCL\w+[^\n]*', text)
    first = m.group(0) if m else (text.splitlines()[0] if text else "")
    low = text.lower()
    if "not authorized" in low or "permission" in low or "HSCL350B" in text:
        kind = "權限不足"
    elif "not a valid" in low or "invalid" in low or "unknown" in low or "not supported" in low or "does not support" in low or "usage" in low:
        kind = "此 HMC／機型不支援"
    else:
        kind = f"退出碼 {rc}"
    return f"{kind}：{first[:160]}" if first else kind


VFC_SQL = ("CREATE TABLE IF NOT EXISTS hmc_vfc (hmc_ip TEXT NOT NULL, system TEXT NOT NULL, lpar_name TEXT, lpar_id TEXT, slot TEXT, "
           "vios TEXT, vios_slot TEXT, wwpn TEXT NOT NULL, wwpn_pos INTEGER, login_status TEXT, collected_at TEXT, "
           "PRIMARY KEY (hmc_ip, system, wwpn))")


def ensure_tables(conn) -> None:
    """hmc_vfc：每個 client 虛擬 FC 的 WWPN 一列（WWPN 已正規化：16 位小寫、無冒號），給 SAN／VIOS／AIX 線對接。可重跑。"""
    conn.execute(VFC_SQL)
    conn.execute("CREATE INDEX IF NOT EXISTS ix_hmc_vfc_wwpn ON hmc_vfc(wwpn)")


def vfc_by_wwpn(conn, wwpns: list[str] | None = None) -> dict[str, dict]:
    """虛擬 FC 依 WWPN 去重（U52②，2026-12-11）：一個 WWPN 只回一列。

    一對 HMC（主備）管同一批系統時，同一個 client WWPN 會在 hmc_vfc 出現兩列（hmc_ip 不同）；
    G5 路徑卡、影響分析直接 JOIN 會把同一條路徑算兩次。這裡取**最近收到**的那列為準，
    另外帶 `hmc_ips`（哪幾台 HMC 都看得到這個 WWPN）、`conflict`／`conflict_fields`／`views`（兩台 HMC 說法不同時：哪幾欄、各台怎麼說，畫面要標）。
    WWPN 本身全球唯一，所以只用 WWPN 當鍵（系統名稱兩台 HMC 可能顯示不同，不拿來當鍵）。
    wwpns：只查這幾個（會先過 wwpn.norm_wwpn）；None＝全部。表還沒建回空 dict。
    """
    import wwpn as _wwpn

    try:
        if wwpns is None:
            rows = conn.execute("SELECT * FROM hmc_vfc").fetchall()
        else:
            keys = sorted({k for k in (_wwpn.norm_wwpn(w) for w in wwpns) if k})
            if not keys:
                return {}
            rows = []
            for i in range(0, len(keys), 500):
                part = keys[i:i + 500]
                rows += conn.execute(f"SELECT * FROM hmc_vfc WHERE wwpn IN ({','.join('?' * len(part))})", part).fetchall()
    except Exception as exc:  # noqa: BLE001 - 只有「表還沒建」可以當沒資料，其他錯照丟
        if "no such table" in str(exc):
            return {}
        raise
    cols = ("hmc_ip", "system", "lpar_name", "lpar_id", "slot", "vios", "vios_slot", "wwpn", "wwpn_pos",
            "login_status", "collected_at")
    #: 兩台 HMC 說法要一致的欄位（檢核 2026-12-11：槽號、分區 ID、登入狀態不同也算衝突）
    same = ("lpar_name", "lpar_id", "slot", "vios", "vios_slot", "login_status")
    groups: dict[str, list[dict]] = {}
    for r in rows:
        d = {c: r[c] for c in cols}
        groups.setdefault(d["wwpn"], []).append(d)
    out: dict[str, dict] = {}
    for w, ds in groups.items():
        ds.sort(key=lambda d: d["collected_at"] or "", reverse=True)
        diff = [c for c in same if len({str(d[c] or "") for d in ds}) > 1]
        out[w] = {**ds[0], "hmc_ips": sorted({d["hmc_ip"] for d in ds}), "conflict": bool(diff),
                  "conflict_fields": diff,
                  "views": [{k: d[k] for k in ("hmc_ip", "collected_at", *same)} for d in ds] if diff else []}
    return out


def _carry_forward(conn, ip: str, inv: dict) -> None:
    """這次某系統的分區清單（lpar）或虛擬 FC（fc）沒收到：沿用上次成功的那份並標 carried＝上次時間；
    沒有上次可沿用就維持空、靠 missing 標「不知道」。不讓單一指令失敗把分區清單洗成 0。"""
    row = conn.execute("SELECT data_json, collected_at FROM hmc_console WHERE ip = ?", (ip,)).fetchone()
    try:
        prev = json.loads(row[0] or "{}") if row else {}
    except (TypeError, ValueError):
        prev = {}
    prev_sys = {s.get("name"): s for s in (prev.get("systems") or []) if isinstance(s, dict)}
    prev_at = row[1] if row else None
    for s in inv.get("systems") or []:
        miss = s.get("missing") or {}
        old = prev_sys.get(s["name"])
        if not old:
            continue
        carried = {}
        if "lpar" in miss and old.get("lpars"):
            s["lpars"] = old["lpars"]
            carried["lpar"] = (old.get("carried") or {}).get("lpar") or prev_at
        elif "fc" in miss:
            olds = {lp.get("name"): lp for lp in old.get("lpars") or [] if isinstance(lp, dict)}
            for lp in s.get("lpars") or []:
                if lp.get("name") in olds:
                    lp["vfc"] = olds[lp["name"]].get("vfc") or []
            carried["fc"] = (old.get("carried") or {}).get("fc") or prev_at
        if carried:
            s["carried"] = carried
    inv["lpar_count"] = sum(len(s.get("lpars") or []) for s in inv.get("systems") or [])


def store(conn, ip: str, inv: dict, by: str | None) -> dict:
    ensure_tables(conn)          # DDL 放最前面：下面的主表與 hmc_vfc 同一個交易，失敗可整段回滾
    _carry_forward(conn, ip, inv)
    payload = {k: v for k, v in inv.items() if k not in ("_raw", "vfc_rows")}
    summary = {"ip": ip, "hmc_version": inv.get("hmc_version"),
               "system_count": inv.get("system_count", 0), "lpar_count": inv.get("lpar_count", 0),
               "partial": inv.get("partial") or []}
    conn.execute(
        "INSERT INTO hmc_console (ip, hmc_version, system_count, lpar_count, data_json, "
        "collected_at, collected_by) VALUES (?,?,?,?,?, datetime('now','localtime'), ?) "
        "ON CONFLICT(ip) DO UPDATE SET hmc_version=excluded.hmc_version, "
        "system_count=excluded.system_count, lpar_count=excluded.lpar_count, "
        "data_json=excluded.data_json, collected_at=datetime('now','localtime'), "
        "collected_by=excluded.collected_by",
        (ip, summary["hmc_version"], summary["system_count"], summary["lpar_count"],
         json.dumps(payload, ensure_ascii=False), by),
    )
    # 虛擬 FC：只換掉「這次有收到虛擬 FC」的系統（某系統 fc 指令失敗就保留上次的 WWPN，不清空）；
    # 已不在這台 HMC 系統清單裡的系統（除役／移走）整批清掉，不留幽靈 WWPN（系統清單是必要查詢，走到這裡一定是成功的）
    names = [s["name"] for s in inv.get("systems") or []]
    if names:
        conn.execute(f"DELETE FROM hmc_vfc WHERE hmc_ip = ? AND system NOT IN ({','.join('?' * len(names))})", (ip, *names))
    else:
        conn.execute("DELETE FROM hmc_vfc WHERE hmc_ip = ?", (ip,))
    fresh = {s["name"] for s in inv.get("systems") or [] if "fc" not in (s.get("missing") or {})}
    for name in fresh:
        conn.execute("DELETE FROM hmc_vfc WHERE hmc_ip = ? AND system = ?", (ip, name))
    for r in inv.get("vfc_rows") or []:
        if r["system"] in fresh:
            conn.execute("INSERT OR REPLACE INTO hmc_vfc (hmc_ip, system, lpar_name, lpar_id, slot, vios, vios_slot, wwpn, wwpn_pos, "
                         "login_status, collected_at) VALUES (?,?,?,?,?,?,?,?,?,?, datetime('now','localtime'))",
                         (ip, r["system"], r.get("lpar_name"), r.get("lpar_id"), r.get("slot"), r.get("vios"), r.get("vios_slot"),
                          r["wwpn"], r.get("wwpn_pos"), r.get("login_status")))
    # 回報的筆數＝落庫後 hmc_vfc 實際筆數（下鑽同一份）
    summary["vfc_count"] = conn.execute("SELECT COUNT(*) FROM hmc_vfc WHERE hmc_ip = ?", (ip,)).fetchone()[0]
    conn.commit()
    return summary


def vfc_rows(conn, ip: str) -> list[dict]:
    ensure_tables(conn)
    return [dict(r) for r in conn.execute("SELECT * FROM hmc_vfc WHERE hmc_ip = ? ORDER BY system, lpar_name, vios, wwpn_pos", (ip,))]


_HMC_HINTS = ("hmc", "hardware management console")


def list_consoles(conn) -> list[dict]:
    """列資產庫裡看起來是 HMC 的機器，附上次收集狀態。HMC 常沒登記，頁面也可手動輸入 IP 收。

    一台登記多個 IP（「a,b」「a／b」）時用 manage_state.ips_of 拆開當別名：任一個 IP 收過都算同一台、
    不拆成兩列（2026-12-11 審查第 7 點，比照 vios_collector.list_hosts；原本用 h.ip 原字串 JOIN，多 IP 永遠對不上）。"""
    import manage_state

    known: list[dict] = []
    alias: dict[str, dict] = {}
    for r in conn.execute("SELECT hostname, ip, device_model, asset_name, physical_location, environment FROM hardware "
                          "WHERE ip IS NOT NULL AND ip != ''"):
        blob = " ".join(str(r[k] or "") for k in ("device_model", "asset_name", "hostname")).lower()
        if not any(h in blob for h in _HMC_HINTS):
            continue
        ips = manage_state.ips_of(r["ip"])
        if not ips or any(i in alias for i in ips):
            continue
        d = {**dict(r), "ip": ips[0], "aliases": ips, "collected_at": None, "system_count": None, "lpar_count": None,
             "hmc_version": None}
        known.append(d)
        for i in ips:
            alias[i] = d
    # 加上「有收過、但資產庫沒登記」的 HMC（手動輸入 IP 收過的）；登記過的用別名併回同一列
    for r in conn.execute("SELECT * FROM hmc_console ORDER BY collected_at"):
        c = dict(r)
        c.pop("data_json", None)
        tgt = alias.get(c["ip"])
        if tgt is None:
            tgt = {"ip": c["ip"], "aliases": [c["ip"]], "hostname": ""}
            known.append(tgt)
            alias[c["ip"]] = tgt
        tgt.update({k: v for k, v in c.items() if k not in ("hostname",) or v})
    for d in known:
        d["collected"] = bool(d.get("collected_at"))
        d.setdefault("hostname", "")
    return known
