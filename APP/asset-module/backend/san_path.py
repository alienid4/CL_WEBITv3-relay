"""G5 主機頁「SAN 路徑卡」的資料組裝（2026-12-11，2.101.0）。只讀，不連任何設備。

把六條收集線已經存在資料庫裡的東西，依 WWPN／vdisk UID 接成一條條路徑：

    儲存系統（FlashSystem vdisk）← 儲存埠 ← SAN 交換器埠 ← [VIOS 實體卡 ← 虛擬 FC] ← 主機 HBA（fcsN）→ hdisk

每一段回 {status, health, collected_at, ...}：
- status="有"／"缺"／"不適用"：**資料**有沒有收到（缺＝附 why 缺什麼、fix 怎麼補、ref 缺口紀錄表項次 G1～G6）
- health="正常"／"異常"／None：**連線**通不通（例 HBA Linkdown、NPIV 沒登入、儲存埠 inactive）
  畫面三態：有＋正常＝深藍粗線；有＋異常＝紅線＋原因；缺＝灰虛線（Antigravity 檢核 2026-12-11 第 4 點）

原則：
- WWPN 一律 wwpn.norm_wwpn；vdisk UID 用 SQL `lower(vdisk_uid) = uid_key`（同 aix_disk_paths.uid_key_of_flash）。
- 雙 HMC 同一個 WWPN 只算一次（hmc_collector.vfc_by_wwpn），說法不同時帶差異明細。
- 查不到≠沒有：「整條線從沒收過」「這台沒收過」「收過但這個 WWPN 不在裡面」分開講。
- 不算台數、不進任何統計（G7 影響分析另做），所以不在 verify_numbers 的口徑裡。
"""
from __future__ import annotations

import datetime as _dt
import re
import sqlite3

import wwpn as _wwpn

# ---- G9-R12 資料新鮮度（2.107.0）：每段帶收集時間；超過門檻＝過舊（灰、不亮紅，判定改「資料不足」）。
# 線上收集與離線匯入各一個門檻（設計檢核第 6 點：離線照 R12 預設 7 天，線上 14 天），⚙ 系統設定 › 系統 › 設備風險可改。
# 有資料卻沒有收集時間＝當過舊（檢核第 5 點），不當成新的。
STALE_KEYS = {"online": ("san_stale_days_online", 14), "offline": ("san_stale_days_offline", 7)}


def _now() -> _dt.datetime:
    """現在時間（台北牆上時間；測試用 monkeypatch 固定）。"""
    return _dt.datetime.now()


def stale_days(conn) -> dict[str, int]:
    out = {}
    for k, (key, dflt) in STALE_KEYS.items():
        try:
            r = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
            v = int(r[0]) if r and str(r[0] or "").strip() else dflt
        except (sqlite3.Error, ValueError, TypeError):
            v = dflt
        out[k] = max(1, min(v, 3650))
    return out


def _parse_ts(ts) -> _dt.datetime | None:
    try:
        return _dt.datetime.fromisoformat(str(ts).strip().replace("T", " ")[:19])
    except (ValueError, TypeError):
        return None


def stale_text(label: str, ts, src: str, days: dict, now: _dt.datetime) -> str | None:
    """None＝夠新；否則一句「<label> N 天前」或「<label> 沒有收集時間」。"""
    t = _parse_ts(ts) if ts else None
    if t is None:
        return f"{label} 沒有收集時間"
    age = (now - t).total_seconds() / 86400
    return f"{label} {int(age)} 天前" if age > days[src] else None


def _oldest(vals: list) -> str | None:
    """多筆取最舊；任一筆沒有時間＝None（當過舊）。"""
    if not vals or any(not v for v in vals):
        return None
    return min(vals)


def _seg_times(name: str, s: dict, sw_col: dict) -> list[tuple]:
    """一段要檢查的 (說法, 收集時間, online/offline)。只看「有」資料的段；缺的段已經是缺口，不另算過舊。"""
    if s.get("status") != "有":
        return []
    if name == "hba":
        return [("HBA", s.get("collected_at"), "online")]
    if name == "vios":
        off = (s.get("source") or "") == "offline"
        return [("VIOS 對應（離線匯入）" if off else "VIOS 對應", s.get("collected_at"), "offline" if off else "online"),
                ("HMC", s.get("hmc_collected_at"), "online")]
    if name == "san":
        return [("SAN 交換器", sw_col.get(s.get("switch_ip")), "online")] if s.get("switch_ip") else []
    if name == "storage_port":
        return [("儲存埠登入", _oldest([x.get("collected_at") for x in s.get("logins") or []]), "online")]
    return []


#: 每段缺資料時，畫面上怎麼講、去哪裡補（項次對到 AI_note 缺口紀錄表）
GAP = {
    "hba": ("主機 HBA 沒收到", "主機頁「重新收集」（AIX fcsinfo）", "G4"),
    "hba_wwpn": ("這張 HBA 的 WWPN 沒收到", "主機頁「重新收集」（AIX fcsinfo）", "G4"),
    "hmc": ("HMC 沒有這個 WWPN（管這台的 HMC 可能還沒收）", "6.2 設備收集 → HMC 頁籤收集管這台的 HMC", "G2"),
    "vios": ("VIOS 對應沒收到", "6.2 設備收集 → VIOS 頁籤收集，或資料匯入「VIOS 對應（離線）」", "G3"),
    "vios_id": ("認不出 HMC 說的這台 VIOS 是哪一台", "VIOS 收集後在 6.2 VIOS 頁籤補名稱，或資產庫主機名要跟 HMC 分區名一致", "G3"),
    "vios_slot": ("這台 VIOS 的對應裡找不到這個槽號", "重新收集這台 VIOS（lsmap -npiv）", "G3"),
    "vios_wwpn": ("VIOS 實體卡 WWPN 沒收到", "VIOS 重新收集（lsdev -dev fcsN -vpd）", "G3"),
    "san": ("SAN 交換器沒看到這個 WWPN（不在生效 zone、也沒看到登入）", "6.2 設備收集 → SAN 交換器頁籤收集這個 Fabric 的交換器；都收過仍沒有＝zone 沒開或接到別的 Fabric", "G6"),
    "san_never": ("SAN 交換器從沒收過", "6.2 設備收集 → SAN 交換器頁籤收集", "G6"),
    "san_where": ("在 Fabric 裡看得到，但認不出接在哪台交換器", "收集這個 Fabric 的每一台交換器（switchshow 埠上看得到才算）；NPIV 虛擬卡另需 VIOS 實體卡 WWPN", "G6"),
    "fabric_login": ("FlashSystem 登入紀錄沒收過", "6.2 設備收集 → IBM FlashSystem 頁籤收集（lsfabric）", "G1"),
    "fabric_none": ("沒有任何已收的 FlashSystem 看到這個 WWPN 登入", "可能接的是別台／別牌儲存，或 zone 沒開；看 SAN 交換器的 zone", "G1"),
    "storage_host_none": ("FlashSystem 主機 WWPN 沒收過", "FlashSystem 重新收集（lshost <id>）", "G1"),
    "storage_host": ("FlashSystem 主機定義裡沒有這個 WWPN", "確認儲存端主機定義有加這個 WWPN（或接的是別台儲存）", "G1"),
    "uid": ("AIX 沒收到這顆的 UID", "主機頁「重新收集」（lsattr unique_id／lsmpio）", "G4"),
    "vdisk_none": ("FlashSystem vdisk 沒收過", "6.2 設備收集 → IBM FlashSystem 頁籤收集（lsvdisk）", "G1"),
    "vdisk": ("已收的 FlashSystem 都沒有這個 UID", "收集掛給這台的那台儲存；非 IBM 儲存目前不支援", "G1"),
    "aix_never": ("AIX 磁碟路徑沒收過", "主機頁「重新收集」（lspath／lsmpio）", "G4"),
    "aix_fail": ("AIX 磁碟路徑上次沒收到", "主機頁「重新收集」（lspath／lsmpio）", "G4"),
}

#: IBM PowerVM 產生的虛擬 FC WWPN 開頭（c05076）【推論：IBM 虛擬 WWPN 慣例，實體卡是各廠 OUI】
_VIRTUAL_PREFIX = "c05076"


def _gap(key: str, **extra) -> dict:
    why, fix, ref = GAP[key]
    return {"status": "缺", "health": None, "why": why, "fix": fix, "ref": ref, **extra}


def _rows(conn, sql: str, params=()) -> list[dict] | None:
    """查詢；表不存在回 None（＝那條線從沒收過），其他錯照丟。"""
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return None
        raise


def _has_any(conn, table: str) -> bool:
    return bool(_rows(conn, f"SELECT 1 AS x FROM {table} LIMIT 1"))


def _short(name: str | None) -> str:
    return (name or "").strip().lower().split(".")[0]


def _slot_of(physloc: str | None) -> str | None:
    """位置碼的虛擬槽號：U9105.42A.XXX-V1-C11 → '11'。"""
    m = re.search(r"-C(\d+)(?:-|$)", physloc or "")
    return m.group(1) if m else None


def _fcs_of_parent(parent: str | None) -> str | None:
    """AIX lspath 的 parent（fscsiN）→ 對應 HBA（fcsN）；vscsiN（經 VIOS 的 vSCSI）回 None。"""
    m = re.fullmatch(r"fscsi(\d+)", parent or "")
    return f"fcs{m.group(1)}" if m else None


class SqlSource:
    """一台一台查（主機頁用）。全部讀取都經過這一層：MemSource 一次預載全庫、方法同名同回傳，
    build() 的判斷只有一份——主機頁與 G7 影響分析不會出現兩套說法（G7 檢核第 9、10 點）。"""

    def __init__(self, conn):
        self.conn = conn
        self._memo: dict = {}

    def _once(self, key, fn):
        if key not in self._memo:
            self._memo[key] = fn()
        return self._memo[key]

    def has(self, table: str) -> bool:
        return self._once(("has", table), lambda: _has_any(self.conn, table))

    def hbas(self, serial):
        return _rows(self.conn, "SELECT * FROM asset_hba WHERE asset_serial = ? ORDER BY hba_name", (serial,))

    def vfc(self, wwpns):
        import hmc_collector
        return hmc_collector.vfc_by_wwpn(self.conn, wwpns) if wwpns else {}

    def vfc_partner(self, v: dict):
        """同一張虛擬卡的另一個 WWPN（LPM 搬移用那組：wwpn_pos 不同）。"""
        r = _rows(self.conn, "SELECT wwpn, wwpn_pos FROM hmc_vfc WHERE system = ? AND lpar_id = ? AND slot = ? AND wwpn != ?",
                  (v.get("system"), v.get("lpar_id"), v.get("slot"), v.get("wwpn"))) or []
        return sorted({x["wwpn"] for x in r})

    def vios_hosts(self):
        return self._once("vh", lambda: _rows(self.conn, "SELECT ip, vios_name FROM vios_host") or [])

    def hw_names(self):
        return self._once("hw", lambda: _rows(self.conn, "SELECT ip, hostname FROM hardware WHERE ip IS NOT NULL") or [])

    def npiv(self, ips):
        q = ",".join("?" * len(ips))
        return _rows(self.conn, f"SELECT * FROM vios_npiv_map WHERE vios_ip IN ({q})", ips) or []

    def vios_port(self, ip, name):
        return _rows(self.conn, "SELECT * FROM vios_fc_port WHERE vios_ip = ? AND port_name = ?", (ip, name)) or []

    def logins(self, w):
        return _rows(self.conn, "SELECT f.*, s.name AS system_name FROM flash_fabric_login f "
                                "LEFT JOIN flash_system s ON s.ip = f.system_ip WHERE f.remote_wwpn = ? "
                                "ORDER BY f.system_ip, f.node_name, f.local_port", (w,)) or []

    def host_ports(self, w):
        return _rows(self.conn, "SELECT p.system_ip, p.host_id, p.host_name, p.state, p.collected_at, s.name AS system_name "
                                "FROM flash_host_port p LEFT JOIN flash_system s ON s.ip = p.system_ip WHERE p.wwpn = ?", (w,)) or []

    def path_collect(self, serial):
        return _rows(self.conn, "SELECT state, collected_at FROM aix_path_collect WHERE asset_serial = ?", (serial,))

    def hdisks(self, serial):
        return _rows(self.conn, "SELECT * FROM aix_hdisk WHERE asset_serial = ? AND is_san = 1", (serial,)) or []

    def paths(self, serial):
        return _rows(self.conn, "SELECT * FROM aix_hdisk_path WHERE asset_serial = ?", (serial,)) or []

    def vdisks(self, uid):
        return _rows(self.conn, "SELECT v.system_ip, v.vdisk_id, v.name, v.capacity_text, v.pool, v.rc_function, "
                                "s.name AS system_name FROM flash_vdisk v LEFT JOIN flash_system s ON s.ip = v.system_ip "
                                "WHERE lower(v.vdisk_uid) = ?", (uid,)) or []

    def storage_port(self, tw):
        """target WWPN → 儲存節點。先比實體埠（lsportfc），比不到再比 lsfabric 的本地 WWPN（NPIV 目標埠模式；G7 檢核第 14 點）。"""
        sp = _rows(self.conn, "SELECT system_ip, node_name, port_id, fc_io_port_id, collected_at FROM flash_fc_port WHERE wwpn = ?", (tw,)) or []
        if sp:
            return {"node": sp[0]["node_name"], "port": sp[0]["port_id"] or sp[0]["fc_io_port_id"], "system_ip": sp[0]["system_ip"],
                    "collected_at": sp[0]["collected_at"]}
        fl = _rows(self.conn, "SELECT system_ip, node_name, local_port, collected_at FROM flash_fabric_login WHERE local_wwpn = ? LIMIT 1", (tw,)) or []
        if fl:
            return {"node": fl[0]["node_name"], "port": fl[0]["local_port"], "system_ip": fl[0]["system_ip"], "via": "lsfabric",
                    "collected_at": fl[0]["collected_at"]}
        return None

    def san(self):
        import san_index
        return self._once("san", lambda: san_index.build(self.conn))


class MemSource(SqlSource):
    """一次把相關表全部讀進記憶體（G7 全庫計算用；約十幾次 SQL，不隨主機數成長）。方法與 SqlSource 同名同回傳。"""

    def __init__(self, conn):
        super().__init__(conn)
        import hmc_collector

        def grp(rows, *keys):
            out: dict = {}
            for r in rows or []:
                out.setdefault(tuple(r.get(k) for k in keys) if len(keys) > 1 else r.get(keys[0]), []).append(r)
            return out
        self._hba = grp(_rows(conn, "SELECT * FROM asset_hba ORDER BY asset_serial, hba_name"), "asset_serial")
        self._hba_table = _rows(conn, "SELECT 1 FROM asset_hba LIMIT 1") is not None
        self._vfc_all = hmc_collector.vfc_by_wwpn(conn, None)
        self._vfc_rows = grp(_rows(conn, "SELECT system, lpar_id, slot, wwpn, wwpn_pos FROM hmc_vfc"), "system", "lpar_id", "slot")
        self._npiv = grp(_rows(conn, "SELECT * FROM vios_npiv_map"), "vios_ip")
        self._vport = grp(_rows(conn, "SELECT * FROM vios_fc_port"), "vios_ip", "port_name")
        self._logins = grp(_rows(conn, "SELECT f.*, s.name AS system_name FROM flash_fabric_login f "
                                       "LEFT JOIN flash_system s ON s.ip = f.system_ip "
                                       "ORDER BY f.system_ip, f.node_name, f.local_port"), "remote_wwpn")
        self._local = grp(_rows(conn, "SELECT system_ip, node_name, local_port, local_wwpn, collected_at FROM flash_fabric_login"), "local_wwpn")
        self._hports = grp(_rows(conn, "SELECT p.system_ip, p.host_id, p.host_name, p.state, p.collected_at, p.wwpn, "
                                       "s.name AS system_name FROM flash_host_port p LEFT JOIN flash_system s ON s.ip = p.system_ip"), "wwpn")
        pc = _rows(conn, "SELECT asset_serial, state, collected_at FROM aix_path_collect")
        self._pc_table = pc is not None
        self._pc = grp(pc, "asset_serial")
        self._hd = grp(_rows(conn, "SELECT * FROM aix_hdisk WHERE is_san = 1"), "asset_serial")
        self._paths = grp(_rows(conn, "SELECT * FROM aix_hdisk_path"), "asset_serial")
        vd = _rows(conn, "SELECT v.system_ip, v.vdisk_id, v.name, v.capacity_text, v.pool, v.rc_function, v.vdisk_uid, "
                         "s.name AS system_name FROM flash_vdisk v LEFT JOIN flash_system s ON s.ip = v.system_ip") or []
        self._vd: dict = {}
        for r in vd:
            uid = (r.pop("vdisk_uid") or "").lower()
            self._vd.setdefault(uid, []).append(r)
        self._fcp = grp(_rows(conn, "SELECT system_ip, node_name, port_id, fc_io_port_id, wwpn, collected_at FROM flash_fc_port"), "wwpn")

    def hbas(self, serial):
        return [dict(r) for r in self._hba.get(serial, [])] if self._hba_table else None

    def vfc(self, wwpns):
        return {w: self._vfc_all[w] for w in wwpns if w in self._vfc_all}

    def vfc_partner(self, v):
        rows = self._vfc_rows.get((v.get("system"), v.get("lpar_id"), v.get("slot")), [])
        return sorted({r["wwpn"] for r in rows if r["wwpn"] != v.get("wwpn")})

    def npiv(self, ips):
        return [r for ip in ips for r in self._npiv.get(ip, [])]

    def vios_port(self, ip, name):
        return self._vport.get((ip, name), [])

    def logins(self, w):
        return self._logins.get(w, [])

    def host_ports(self, w):
        return [{k: v for k, v in r.items() if k != "wwpn"} for r in self._hports.get(w, [])]   # 欄位跟 SqlSource 一樣

    def path_collect(self, serial):
        return self._pc.get(serial, []) if self._pc_table else None

    def hdisks(self, serial):
        return self._hd.get(serial, [])

    def paths(self, serial):
        return self._paths.get(serial, [])

    def vdisks(self, uid):
        return [dict(r) for r in self._vd.get(uid, [])]

    def storage_port(self, tw):
        sp = self._fcp.get(tw)
        if sp:
            return {"node": sp[0]["node_name"], "port": sp[0]["port_id"] or sp[0]["fc_io_port_id"], "system_ip": sp[0]["system_ip"],
                    "collected_at": sp[0]["collected_at"]}
        fl = self._local.get(tw)
        if fl:
            return {"node": fl[0]["node_name"], "port": fl[0]["local_port"], "system_ip": fl[0]["system_ip"], "via": "lsfabric",
                    "collected_at": fl[0]["collected_at"]}
        return None

    def serials(self) -> set[str]:
        """有 HBA 或 SAN 碟紀錄的主機。"""
        return {k for k, v in self._hba.items() if any(not (h.get("hba_name") or "").startswith("vfchost") for h in v)} | set(self._hd)


def _vios_ips_named(src, name: str | None) -> list[str]:
    """HMC 說的 VIOS 分區名 → 已收的 VIOS IP（vios_host.vios_name 或資產庫主機名，短名不分大小寫比對）。"""
    n = _short(name)
    if not n:
        return []
    hosts = src.vios_hosts()
    ips = [h["ip"] for h in hosts if _short(h.get("vios_name")) == n]
    if ips:
        return ips
    known = {h["ip"] for h in hosts}
    return sorted({r["ip"] for r in src.hw_names() if r["ip"] in known and _short(r.get("hostname")) == n})


def _vios_segment(src, vfc: dict) -> dict:
    """虛擬 FC → VIOS 那一側（vfchost → 實體 fcsN → 實體 WWPN）。
    先鎖定是哪一台 VIOS（不同 Frame 的分區 ID 會重複，不鎖定會張冠李戴），再用 client 分區 ID＋槽號找那一列；
    找不到就講缺什麼，不退回「隨便挑一列」。"""
    seg = {"vios": vfc.get("vios"), "vios_slot": vfc.get("vios_slot"), "hmc_ips": vfc.get("hmc_ips"),
           "conflict": vfc.get("conflict"), "conflict_fields": vfc.get("conflict_fields"), "views": vfc.get("views"),
           "hmc_collected_at": vfc.get("collected_at")}
    if not src.has("vios_npiv_map"):
        return {**seg, **_gap("vios")}
    ips = _vios_ips_named(src, vfc.get("vios"))
    if not ips:
        return {**seg, **_gap("vios_id")}
    rows = src.npiv(ips)
    slot = str(vfc.get("vios_slot") or "")
    lid = str(vfc.get("lpar_id") or "")
    m = [r for r in rows if _slot_of(r.get("vfchost_physloc")) == slot and (not lid or str(r.get("client_id") or "") == lid)]
    if len(m) != 1:
        return {**seg, **_gap("vios_slot", why=GAP["vios_slot"][0] if not m else "同一台 VIOS 有好幾筆符合這個槽號")}
    m = m[0]
    port = src.vios_port(m["vios_ip"], m["fc_name"])
    pw = port[0]["wwpn"] if port else None
    login = (m.get("status") or "").upper()
    bad = [] if login in ("LOGGED_IN", "") else [f"NPIV {m.get('status')}"]
    if m.get("fabric") == 0:
        bad.append("VIOS 實體埠沒接上 Fabric")
    out = {**seg, "status": "有", "health": "異常" if bad else "正常", "bad": bad, "vios_ip": m["vios_ip"],
           "vfchost": m["vfchost"], "phys_fc": m["fc_name"], "phys_loc": m.get("fc_physloc"), "phys_wwpn": pw,
           "login": m.get("status"), "collected_at": m.get("collected_at"), "source": m.get("source")}
    if not pw:
        out["phys_wwpn_gap"] = _gap("vios_wwpn")
    return out


def _san_segment(ix: dict, h: dict, w: str, vios_seg: dict) -> dict:
    """SAN 交換器段（2.102.0 改用 san_index）：
    - 這個 WWPN 自己在某台交換器的埠上（或 Fabric 只有一台）→ 有；
    - NPIV 虛擬卡自己查不到埠：用它所在 VIOS 實體卡的 WWPN 找（U55-1），標「經 VIOS 實體卡推得」；
    - 只在多台 Fabric 的 zone／name server 看得到 → 缺「認不出接在哪台」；完全沒看到 → 缺（不在 zone 也沒登入）。
    zone 有沒有開只當資訊（cfgactvshow 是否每台都收到不一定），不拿來判紅。"""
    if not ix.get("collected"):
        return _gap("san_never")
    e = ix["by_wwpn"].get(w)
    zones = " / ".join((e or {}).get("zones") or []) or None
    if e and e.get("switch"):
        return {"status": "有", "health": "正常", "switch": e["switch"], "switch_ip": e.get("switch_ip"), "port": e.get("port"),
                "basis": e.get("basis"), "zone": zones, "in_zone": e.get("in_zone")}
    pw = vios_seg.get("phys_wwpn")
    pe = ix["by_wwpn"].get(pw) if pw else None
    if pe and pe.get("switch"):
        return {"status": "有", "health": "正常", "switch": pe["switch"], "switch_ip": pe.get("switch_ip"), "port": pe.get("port"),
                "basis": f"經 VIOS 實體卡 {vios_seg.get('phys_fc') or ''} 推得".replace("  ", " "), "zone": zones,
                "in_zone": bool((e or {}).get("in_zone"))}
    if e:
        return {**_gap("san_where"), "zone": zones, "in_zone": e.get("in_zone")}
    return _gap("san")


# 不影響「這條路通不通」的異常：降速、儲存端主機埠 degraded（還在傳）。其餘（Linkdown、NPIV 沒登入、儲存埠非 active…）才算不可靠
_SOFT_BAD = ("降速", "儲存端主機埠 degraded")


def _layers(serial: str, x: dict, item: dict | None, ix: dict | None = None) -> tuple[dict, bool, list[str]]:
    """一條路徑經過的設備（G7 影響分析用）：{hba, vios, switch, node, storage}；None＝這層不知道、"-"＝不適用。
    鍵用 IP（VIOS、交換器、儲存）不用名稱：不同機箱的 VIOS 常同名（G7 檢核第 6 點）。
    reliable＝這條路徑所屬 HBA 各段沒有已知異常（lspath 說活著但 HBA Linkdown／NPIV 沒登入，不算可靠；檢核第 12 點）。"""
    L = {"hba": None, "vios": None, "switch": None, "switch_s": None, "fabric": None, "node": None, "storage": None}
    why: list[str] = []
    sp = x.get("storage_port")
    if sp and sp.get("node"):
        L["node"] = f"node:{sp['system_ip']}/{sp['node']}"
        L["storage"] = f"storage:{sp['system_ip']}"
    # 儲存埠接在哪台交換器（G7 審查第 2 點：HBA 跟儲存埠不在同一台時，兩台都在路上，中間可能還經過別台）
    se = ((ix or {}).get("by_wwpn") or {}).get(x.get("target_wwpn") or "") or {}
    if se.get("switch_ip"):
        L["switch_s"] = f"switch:{se['switch_ip']}"
        L["fabric"] = se.get("fabric")
    if x.get("kind", "").startswith("vSCSI") or not x.get("hba"):
        return L, True, why                # vSCSI：VIOS／HBA／交換器層第一階段不知道（U55-4）
    L["hba"] = f"hba:{serial}/{x['hba']}"
    if item is None:
        return L, True, why
    seg = item["segments"]
    v = seg.get("vios") or {}
    if v.get("status") == "不適用":
        L["vios"] = "-"
    elif v.get("status") == "有" and v.get("vios_ip"):
        L["vios"] = f"vios:{v['vios_ip']}"
    sn = seg.get("san") or {}
    if sn.get("status") == "有":
        L["switch"] = f"switch:{sn['switch_ip']}" if sn.get("switch_ip") else f"switch:name:{_short(sn.get('switch'))}"
    for name, sg in seg.items():
        if sg.get("health") == "異常":
            why += [b for b in (sg.get("bad") or [name]) if not str(b).startswith(_SOFT_BAD)]
    return L, not why, why


def _path_stale(x: dict, item: dict | None, sw_col: dict, days: dict, now) -> list[str]:
    """一條路徑經過的段裡哪些過舊：這張 HBA 的 HBA／VIOS／交換器／儲存埠登入段＋這條路自己的儲存埠＋儲存端交換器。"""
    out = []
    if item is not None:
        for k in ("hba", "vios", "san", "storage_port"):
            out += (item["segments"].get(k) or {}).get("stale") or []
    sp = x.get("storage_port")
    if sp:
        t = stale_text("儲存埠", sp.get("collected_at"), "online", days, now)
        if t:
            out.append(t)
    ss = (x.get("layers") or {}).get("switch_s") or ""
    if ss.startswith("switch:") and not ss.startswith("switch:name:") and ss != (x.get("layers") or {}).get("switch"):
        t = stale_text("儲存端 SAN 交換器", sw_col.get(ss.split(":", 1)[1]), "online", days, now)
        if t:
            out.append(t)
    return list(dict.fromkeys(out))


def _hba_health(h: dict) -> list[str]:
    bad = []
    st = (h.get("port_state") or "").lower()
    if st and st not in ("online",):
        bad.append(f"HBA {h.get('port_state')}")
    if h.get("downgraded"):
        bad.append(f"降速 {h.get('speed_cur')}／{h.get('speed_max')} Gb")
    return bad


def build(conn, asset_serial: str, src=None) -> dict:
    """一台主機的 SAN 路徑卡資料：{hbas:[…], hdisks:[…], gaps:[…], todo:[…], summary}。
    src：讀取層（預設 SqlSource(conn)；G7 全庫計算傳 MemSource，判斷同一份）。"""
    src = src or SqlSource(conn)
    hbas_raw = src.hbas(asset_serial)
    login_known = src.has("flash_fabric_login")
    hostport_known = src.has("flash_host_port")
    san_ix = src.san()
    days = src._once("stale_days", lambda: stale_days(conn))
    now = src._once("now", _now)
    sw_col = san_ix.get("switch_collected") or {}

    cards = [h for h in hbas_raw or [] if not (h.get("hba_name") or "").startswith("vfchost")]   # vfchost 是 VIOS 端，不是這台的 HBA
    wwpns = [w for w in (_wwpn.norm_wwpn(h.get("wwpn")) for h in cards) if w]
    vfc = src.vfc(wwpns)
    hbas: list[dict] = []
    for h in cards:
        w = _wwpn.norm_wwpn(h.get("wwpn"))
        hb = _hba_health(h)
        hba_seg = {"status": "有", "health": "異常" if hb else "正常", "bad": hb, "name": h.get("hba_name"), "wwpn": w,
                   "state": h.get("port_state"), "speed_cur": h.get("speed_cur"), "speed_max": h.get("speed_max"),
                   "collected_at": h.get("collected_at")}
        item = {"hba": h.get("hba_name"), "wwpn": w, "segments": {"hba": hba_seg}}
        seg = item["segments"]
        if not w:          # WWPN 沒收到：保留這張卡（不悄悄少算一張），其他段無從接起
            item["kind"] = "查不到"
            seg["hba"] = {**hba_seg, **_gap("hba_wwpn"), "status": "缺"}
            hbas.append(item)
            continue
        # 虛擬層：HMC 有這個 WWPN＝虛擬卡；沒有時看 WWPN 開頭（c05076＝PowerVM 虛擬）判斷，判不出就講缺
        v = vfc.get(w)
        if v:
            item["kind"] = "虛擬（NPIV）"
            seg["vios"] = _vios_segment(src, v)
            partner = src.vfc_partner(v)
            if partner:     # LPM 搬移用的第二組 WWPN：zone、儲存主機定義有沒有備妥（U55-3；不算現況單點）
                p2 = partner[0]
                e2 = san_ix["by_wwpn"].get(p2) or {}
                # 主要那組在交換器／儲存都查不到＝這個 Fabric／這台儲存沒收過，第二組也不能說「沒有」（審查第 6 點）
                zone_known = bool((san_ix["by_wwpn"].get(w) or {}).get("in_zone"))
                host_known = hostport_known and bool(src.host_ports(w))
                seg["vios"]["lpm"] = {"wwpn": p2, "in_zone": bool(e2.get("in_zone")) if zone_known else None,
                                      "storage_host": bool(src.host_ports(p2)) if host_known else None}
        elif w.startswith(_VIRTUAL_PREFIX):
            item["kind"] = "虛擬（NPIV）"
            seg["vios"] = _gap("hmc")
        else:
            item["kind"] = "實體"
            seg["vios"] = {"status": "不適用", "health": None, "why": "實體卡直接配給分區，沒有 VIOS 層"}
        seg["san"] = _san_segment(san_ix, h, w, seg.get("vios") or {})
        # 儲存埠（lsfabric）：一張 HBA 通常同時登入好幾個儲存埠，全列；只登入單一節點要標
        logins = src.logins(w)
        if logins:
            ls = [{"system_ip": r["system_ip"], "system": r.get("system_name"), "node": r.get("node_name"),
                   "port": r.get("local_port"), "port_wwpn": r.get("local_wwpn"), "state": r.get("state"),
                   "collected_at": r.get("collected_at")} for r in logins]
            active = [x for x in ls if (x["state"] or "").lower() == "active"]
            bad = [] if active else ["全部儲存埠都不是 active"]
            nodes = {(x["system_ip"], x["node"]) for x in ls}
            seg["storage_port"] = {"status": "有", "health": "異常" if bad else "正常", "bad": bad, "logins": ls,
                                   "single_node": len(nodes) == 1}
        else:
            seg["storage_port"] = _gap("fabric_none" if login_known else "fabric_login")
        # 儲存端主機定義
        hp = src.host_ports(w)
        if hp:
            off = [x for x in hp if (x.get("state") or "").lower() in ("offline", "degraded")]
            seg["storage_host"] = {"status": "有", "health": "異常" if off else "正常",
                                   "bad": [f"儲存端主機埠 {x['state']}" for x in off], "hosts": hp}
        else:
            seg["storage_host"] = _gap("storage_host" if hostport_known else "storage_host_none")
        hbas.append(item)

    # G9 新鮮度：每段標 stale（一句話清單）；畫面灰掉＋天數，路徑與磁碟判定改「資料不足」
    for it in hbas:
        for name, s in it["segments"].items():
            s["stale"] = [t for lab, ts, kind in _seg_times(name, s, sw_col) if (t := stale_text(lab, ts, kind, days, now))]

    # hdisk → vdisk ＋ 路徑
    col = (src.path_collect(asset_serial) or [None])[0]
    hd = src.hdisks(asset_serial)
    paths = src.paths(asset_serial)
    vdisk_known = src.has("flash_vdisk")
    by_hba = {it["hba"]: it for it in hbas}
    hdisks: list[dict] = []
    for d in hd:
        uid = d.get("uid_key")
        if not uid:
            vd_seg = _gap("uid")
        elif not vdisk_known:
            vd_seg = _gap("vdisk_none")
        else:
            vd = src.vdisks(uid)
            # HyperSwap／Remote Copy 會讓同一個 UID 出現在兩台：全列，不當成資料錯
            vd_seg = {"status": "有", "health": None, "vdisks": vd, **vd[0]} if vd else _gap("vdisk")
        my = []
        for p in paths:
            if p.get("hdisk") != d.get("hdisk"):
                continue
            tw = _wwpn.norm_wwpn(p.get("target_wwpn"))
            spt = src.storage_port(tw) if tw else None
            parent = p.get("parent") or ""
            hba = _fcs_of_parent(parent)
            x = {"parent": parent, "hba": hba,
                 "kind": "vSCSI（經 VIOS）" if parent.startswith("vscsi") else "FC",
                 "connection": p.get("connection"), "target_wwpn": tw, "lun_id": p.get("lun_id"),
                 "path_status": p.get("path_status"), "status": p.get("status"), "alive": p.get("alive"),
                 "storage_port": spt}
            x["layers"], x["reliable"], x["unreliable_why"] = _layers(asset_serial, x, by_hba.get(hba), san_ix)
            x["stale"] = _path_stale(x, by_hba.get(hba), sw_col, days, now)
            my.append(x)
        my.sort(key=lambda x: (x["parent"], x["target_wwpn"] or ""))
        # 單點：活路徑全在同一個儲存節點（鍵帶儲存 IP，不同儲存的 node1 不併）／全走同一張 HBA。
        # 有任何一條活路徑查不到儲存節點或 HBA（vSCSI、儲存沒收）→ 不下結論，標「無法判斷」（不知道≠沒有備援；
        # 2.101.0 獨立審查第 4 點）。整台主機跨四層的單點判定在 G7 san_impact 做。
        live = [x for x in my if x["alive"]]
        spof, spof_unknown = [], []
        if (d.get("path_alive") or 0) >= 2 and live:
            if all(x["storage_port"] for x in live):
                if len({(x["storage_port"]["system_ip"], x["storage_port"]["node"]) for x in live}) == 1:
                    spof.append("活路徑全在同一個儲存節點")
            else:
                spof_unknown.append("儲存節點")
            if all(x["hba"] for x in live):
                if len({x["hba"] for x in live}) == 1:
                    spof.append("活路徑全走同一張 HBA")
            else:
                spof_unknown.append("HBA")
        d_stale = sorted({t for x in live for t in x["stale"]})
        hdisks.append({"hdisk": d.get("hdisk"), "state": d.get("state"), "uid_key": uid, "path_total": d.get("path_total"), "stale": d_stale,
                       "path_alive": d.get("path_alive"), "verdict": d.get("verdict"), "spof": spof,
                       "spof_unknown": spof_unknown,
                       "collected_at": d.get("collected_at"), "vdisk": vd_seg, "paths": my})

    # 缺口（帶受影響的裝置）＋要你處理（缺口＋路徑異常）
    gaps: dict[tuple, dict] = {}

    def add(g: dict | None, dev: str | None) -> None:
        if g and g.get("status") == "缺":
            x = gaps.setdefault((g["ref"], g["why"]), {"why": g["why"], "fix": g["fix"], "ref": g["ref"], "devices": []})
            if dev and dev not in x["devices"]:
                x["devices"].append(dev)

    if hbas_raw is None or not cards:
        add(_gap("hba"), None)
    aix_state = None
    if col is None:
        aix_state = "沒收過"
        add(_gap("aix_never"), None)
    elif col.get("state") == "沒收到":
        aix_state = "上次沒收到"
        add(_gap("aix_fail"), None)
    for it in hbas:
        for s in it["segments"].values():
            add(s, it["hba"])
            add(s.get("phys_wwpn_gap"), it["hba"])
    for d in hdisks:
        add(d["vdisk"], d["hdisk"])
    todo = [{"kind": "缺資料", "text": f"{'、'.join(g['devices']) + '：' if g['devices'] else ''}{g['why']}",
             "fix": g["fix"], "ref": g["ref"]} for g in sorted(gaps.values(), key=lambda g: (g["ref"], g["why"]))]
    for it in hbas:
        for name, s in it["segments"].items():
            for b in s.get("bad") or []:
                if s.get("stale"):     # G9：資料過舊的段不亮紅，改灰並提醒重新收集確認（審查 8）
                    todo.append({"kind": "資料過舊", "text": f"{it['hba']}：{b}（資料過舊，需重新收集確認）", "device": it["hba"]})
                else:
                    todo.insert(0, {"kind": "連線異常", "text": f"{it['hba']}：{b}", "device": it["hba"]})
    for d in hdisks:
        if d["path_total"] is not None and (d["path_alive"] or 0) < (d["path_total"] or 0):
            failed = [p["parent"] for p in d["paths"] if not p["alive"]]
            todo.insert(0, {"kind": "路徑異常", "text": f"{d['hdisk']}：路徑 {d['path_alive']}/{d['path_total']}"
                                                         + (f"，{'、'.join(failed)} 斷" if failed else ""), "device": d["hdisk"]})
        for x in d["spof"]:
            todo.append({"kind": "沒有跨組備援", "text": f"{d['hdisk']}：{x}", "device": d["hdisk"]})

    # AIX 段（審查 3）：aix_path_collect.collected_at 在失敗／只收到一半時也會被改成「現在」，明細卻是舊的 →
    # 改看 SAN 碟與其活路徑明細自己的收集時間（取最舊）；最近一次收集失敗＝過舊。沒有 SAN 碟才退回收集紀錄時間。
    aix_stale = None
    if col and aix_state is None:
        if col.get("state") == "失敗":
            aix_stale = f"AIX 磁碟路徑 最近一次收集失敗（{col.get('collected_at') or '時間不明'}）"
        else:
            san_names = {d.get("hdisk") for d in hd}
            ts = [d.get("collected_at") for d in hd] + [p.get("collected_at") for p in paths
                                                        if p.get("hdisk") in san_names and p.get("alive")]
            aix_stale = stale_text("AIX 磁碟路徑", _oldest(ts) if ts else col.get("collected_at"), "online", days, now)
    if aix_stale:
        todo.append({"kind": "資料過舊", "text": f"{aix_stale}（門檻 {days['online']} 天）", "device": None})
    for it in hbas:
        st = [t for s in it["segments"].values() for t in s.get("stale") or []]
        if st:
            todo.append({"kind": "資料過舊", "text": f"{it['hba']}：{'、'.join(dict.fromkeys(st))}", "device": it["hba"]})

    def complete(it):
        return all(s.get("status") in ("有", "不適用") for s in it["segments"].values())

    def healthy(it):
        return complete(it) and all(s.get("health") in ("正常", None) for s in it["segments"].values())

    vios_set = {(it["segments"]["vios"].get("vios_ip") or it["segments"]["vios"].get("vios")) for it in hbas
                if it["segments"].get("vios", {}).get("status") == "有"}
    nodes = {(x["system_ip"], x["node"]) for it in hbas for x in (it["segments"].get("storage_port") or {}).get("logins") or []}
    switches = {it["segments"]["san"]["switch"] for it in hbas if it["segments"].get("san", {}).get("status") == "有"}
    # 獨立 Fabric 數（U55-5）：HBA 接到的交換器各屬哪個 Fabric（san_index 用 ISL／zone 成員串成的群組）。
    # 有一張接到交換器的 HBA 查不到 Fabric（只知交換器名稱、沒 IP）→ 不下結論，不說「只有一個 Fabric」。
    sw_fab = san_ix.get("switch_fabric") or {}
    on_sw = [it["segments"]["san"] for it in hbas if it["segments"].get("san", {}).get("status") == "有"]
    fab_ids = [sw_fab.get(s.get("switch_ip")) for s in on_sw]
    fabrics = {f for f in fab_ids if f is not None}
    fabric_unknown = sum(1 for f in fab_ids if f is None)
    if len(on_sw) >= 2 and not fabric_unknown and len(fabrics) == 1:
        todo.append({"kind": "沒有跨組備援", "text": f"{len(on_sw)} 張 HBA 全接在同一個 SAN Fabric（一個 Fabric 出事就全斷）",
                     "device": None})
    return {"asset_serial": asset_serial, "hbas": hbas, "hdisks": hdisks,
            "aix_state": aix_state, "aix_collected_at": (col or {}).get("collected_at"), "aix_stale": aix_stale,
            "stale_days": days,
            "gaps": [gaps[k] for k in sorted(gaps)], "todo": todo,
            "summary": {"hba_total": len(hbas), "hba_complete": sum(1 for it in hbas if complete(it)),
                        "hba_healthy": sum(1 for it in hbas if healthy(it)),
                        "switches": len(switches), "storage_nodes": len(nodes), "vios": len(vios_set),
                        "fabrics": len(fabrics), "fabric_unknown": fabric_unknown,
                        "hdisk_total": len(hdisks),
                        "hdisk_matched": sum(1 for d in hdisks if d["vdisk"]["status"] == "有"),
                        "hdisk_path_bad": sum(1 for d in hdisks if (d["path_alive"] or 0) < (d["path_total"] or 0)),
                        "hdisk_stale": sum(1 for d in hdisks if d["stale"])}}
