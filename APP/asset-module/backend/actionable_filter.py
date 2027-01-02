"""U140 W-B：「不可處理」共用過濾函式——疑似下線、叢集 VIP、全退役，全站只有這一份判斷。

為什麼要有（U140 報告 X12／U127）：6.1 待納管三條路 852 列裡仍有疑似下線 20、叢集 VIP 11、登記全部退役 4（嚴格序號對應），
下一步卻寫「執行納管」；level3_prep（6.3 防火牆申請）、collect_dispatch、auto_onboard、batch_onboard_service 各自挑目標，
沒有任何一支看 existence。這裡把「這台不該被當成要處理的對象」收成一份：

  retired          全退役：這個序號／位址的登記全部是停用／報廢／閒置（existence 的退役組）。
  cluster_vip      叢集虛擬 IP：CIA 沒登記、沒納管、沒收集，而且每個 IP 都是已登記主機的 BIG-IP／VIP（existence U26）。
  suspect_offline  疑似下線：非退役、非 VIP，存在可信度低於計入門檻（existence.suspect_offline；30 天內沒有任何證據）。

判斷來源只有 existence.compute（machine_key 去重、同一把尺），這裡不自己另判、不自寫 (host, ip) 去重。
不確定就不排除：查不到對應機器（沒登記的位址）、同一位址對到多台而其中一台是可處理的（序號對得到也一樣），都回 None（不排除）——
「不知道」不等於「不用處理」。

開關 app_settings.onboard_exclude_not_actionable（預設關）：關著時各處只**標註**（不改任何清單與數字）；
開著時才真的排除／跳過。改變使用者看到的 6.1／6.3 數字，要使用者拍板後才開。
"""
from __future__ import annotations

import sqlite3

RETIRED = "retired"
CLUSTER_VIP = "cluster_vip"
SUSPECT_OFFLINE = "suspect_offline"
REASONS = (RETIRED, CLUSTER_VIP, SUSPECT_OFFLINE)
REASON_LABEL = {
    RETIRED: "登記全部退役（停用／報廢／閒置）",
    CLUSTER_VIP: "叢集虛擬 IP（不是另一台機器）",
    SUSPECT_OFFLINE: "疑似下線（30 天內沒有任何存在證據）",
}
SETTING = "onboard_exclude_not_actionable"


def enabled(conn) -> bool:
    """要不要真的排除（app_settings.onboard_exclude_not_actionable；沒設＝關，關時只標註不改清單）。"""
    try:
        r = conn.execute("SELECT value FROM app_settings WHERE key = ?", (SETTING,)).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return False
        raise
    return bool(r) and str(r[0]).strip().lower() in ("1", "true", "on", "yes")


def reason_of_machine(m: dict) -> str | None:
    """existence.compute 的一台機器 → 不可處理原因（可處理回 None）。優先序：退役 > 叢集 VIP > 疑似下線。"""
    if m.get("retired"):
        return RETIRED
    if m.get("cluster_vip"):
        return CLUSTER_VIP
    if m.get("suspect_offline"):
        return SUSPECT_OFFLINE
    return None


class Index:
    """序號／位址 → 不可處理原因。一次建好、整批查（不逐列查資料庫）。

    唯一的排除規則（H1，獨立審查 2026-12-21）：**這個位址上只要有任何一台機器可處理，就不排除**——
    序號對得到也一樣（收集分派常掛 DYN- 空殼序號，同位址另有使用中的現役登記）。序號只用來決定「原因」，不能單獨決定排除。"""

    def __init__(self) -> None:
        self.by_serial: dict[str, str | None] = {}
        self.serial_ips: dict[str, set[str]] = {}
        self.by_ip: dict[str, list[str | None]] = {}
        self.machines = 0

    def _ip_has_actionable(self, ips) -> bool:
        return any(None in self.by_ip.get(i, ()) for i in ips if i)

    def reason_for(self, ip: str | None = None, serial: str | None = None) -> str | None:
        """回不可處理原因，可處理（或不知道）回 None。
        · 序號對得到且那台不可處理：看位址（沒給位址就看那台自己的全部位址），位址上有任何一台可處理→None，否則回那台的原因；
        · 序號對不到：位址對到的每一台都不可處理才排除（原因照固定優先序）；對不到＝None（不猜）。"""
        if serial and serial in self.by_serial:
            r = self.by_serial[serial]
            if r is None:
                return None
            addrs = [ip] if ip else sorted(self.serial_ips.get(serial, ()))
            return None if self._ip_has_actionable(addrs) else r
        if ip:
            rs = self.by_ip.get(ip)
            if rs and all(r is not None for r in rs):
                for want in REASONS:          # 多種原因並存時照固定優先序講
                    if want in rs:
                        return want
        return None

    def reason_for_ips(self, ips: list[str | None], serial: str | None = None) -> str | None:
        """同一筆登記有多個位址：任一位址上有可處理的機器就整筆可處理；序號對得到時原因以那台為準。"""
        ips = [i for i in ips if i]
        if serial and serial in self.by_serial:
            r = self.by_serial[serial]
            if r is None:
                return None
            return None if self._ip_has_actionable(ips or sorted(self.serial_ips.get(serial, ()))) else r
        rs = [self.reason_for(ip=i) for i in ips]
        return rs[0] if rs and all(r is not None for r in rs) else None


def build(conn, now=None) -> Index:
    """用 existence.compute（machine_key 去重）建索引。舊庫缺表＝空索引（什麼都不排除）；其他錯誤照拋，不吞。"""
    import existence
    import manage_state

    idx = Index()
    try:
        ex = existence.compute(conn, now=now) if now is not None else existence.compute(conn)
        hw_ip = {r[0]: r[1] for r in conn.execute("SELECT asset_serial, ip FROM hardware")}
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return idx
        raise
    for m in ex["machines"]:
        idx.machines += 1
        reason = reason_of_machine(m)
        ips: set[str] = set(manage_state.ips_of(m.get("ip")))
        for s in m.get("serials") or []:
            if s:
                idx.by_serial[s] = reason
                own = set(manage_state.ips_of(hw_ip.get(s)))
                idx.serial_ips[s] = own | set(manage_state.ips_of(m.get("ip")))
                ips.update(own)
        for ip in ips:
            idx.by_ip.setdefault(ip, []).append(reason)
    return idx


def split(conn, rows: list[dict], ip_key: str = "ip", serial_key: str = "asset_serial",
          index: Index | None = None, force: bool | None = None) -> tuple[list[dict], list[dict]]:
    """把一批列分成（可處理, 不可處理）；不可處理的每列補 not_actionable／not_actionable_label。
    force＝None 看開關（關著＝全部留下、不標）；True＝一律分（給數字核對與標註用）。"""
    on = enabled(conn) if force is None else force
    if not on:
        return list(rows), []
    idx = index or build(conn)
    keep: list[dict] = []
    drop: list[dict] = []
    for r in rows:
        why = idx.reason_for(ip=r.get(ip_key), serial=r.get(serial_key))
        if why:
            drop.append({**r, "not_actionable": why, "not_actionable_label": REASON_LABEL[why]})
        else:
            keep.append(r)
    return keep, drop
