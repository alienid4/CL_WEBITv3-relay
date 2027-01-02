"""U139：設備存在證據的讀取（6.2 設備收集 → 全站存在性 existence）。唯讀、不連任何主機。

三種證據（都限制在 collect_evidence_days＝existence_rules.json 現值內，由呼叫端傳起點 cut）：
  a. 收集成功：san_switch／hmc_console／flash_system／vios_host 的 collected_at（成功入庫的時間；Flash／VIOS 只收到一半也有入庫）。
  b. 測連線有主機回應：device_reach.reach_status 是 ok 或 refused（回拒絕＝對方主機回了封包）。
  c. 收集嘗試進到登入或金鑰層：device_reach.attempt_kind（SAN／HMC）或 flash_system／vios_host 的 last_kind（對應值見
     device_reach.ATTEMPT_ALIVE_KINDS／FLASH_ALIVE_KINDS／VIOS_ALIVE_KINDS）。

b、c 先由 device_reach.alive_at／alive_src 讀：它只在「有主機回應」時往新記、**逾時或路由不通不清它**，
所以時效內的一次逾時不會把先前的證據抹掉。舊庫還沒補 alive 欄（或表）時退回直接讀 reach_at／attempt_at（只有最新一次，較保守）。

回傳每一個（種類, 位址, 時間, 來源）一筆；呼叫端（existence）用跟全站同一條 _hits 比對把它對到資產庫的機器。
"""
from __future__ import annotations

import device_reach

#: 種類 → (收集成功的表, 欄)；表／欄不存在（舊庫、沒收過）＝沒有這種證據，不是錯
_COLLECT_TABLES = (("san", "san_switch"), ("hmc", "hmc_console"), ("flash", "flash_system"), ("vios", "vios_host"))

SRC_LABEL = {"collect": "6.2 收集成功", "reach": "測連線有主機回應", "attempt": "收集嘗試進到登入／金鑰層"}


def _cols(conn, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def evidence(conn, cut: str, kinds: tuple | None = None) -> list[dict]:
    """時間 ≥ cut（'YYYY-MM-DD HH:MM:SS'）的設備證據。每筆 {kind, ip, at, src}。"""
    out: list[dict] = []
    want = set(kinds or device_reach.KINDS)
    for kind, table in _COLLECT_TABLES:
        if kind not in want:
            continue
        cols = _cols(conn, table)
        if "collected_at" not in cols or "ip" not in cols:
            continue
        for ip, at in conn.execute(f"SELECT ip, collected_at FROM {table} WHERE collected_at IS NOT NULL AND collected_at >= ?",
                                   (cut,)):
            if ip and at:
                out.append({"kind": kind, "ip": device_reach.norm_ip(ip), "at": str(at), "src": "collect"})
    rcols = _cols(conn, "device_reach")
    if "kind" not in rcols:
        return out
    if "alive_at" in rcols:
        for kind, ip, at, src in conn.execute(
                "SELECT kind, ip, alive_at, alive_src FROM device_reach WHERE alive_at IS NOT NULL AND alive_at >= ?", (cut,)):
            if kind in want and ip:
                out.append({"kind": kind, "ip": device_reach.norm_ip(ip), "at": str(at), "src": src or "attempt"})
    else:                                         # 舊庫（還沒補 alive 欄）：只看最新一次的測連線／嘗試
        for kind, ip, at in conn.execute(
                "SELECT kind, ip, reach_at FROM device_reach WHERE reach_at >= ? AND reach_status IN ('ok','refused')", (cut,)):
            if kind in want and ip:
                out.append({"kind": kind, "ip": device_reach.norm_ip(ip), "at": str(at), "src": "reach"})
        if "attempt_at" in rcols:
            ph = ",".join("?" for _ in device_reach.ATTEMPT_ALIVE_KINDS)
            for kind, ip, at in conn.execute(
                    f"SELECT kind, ip, attempt_at FROM device_reach WHERE attempt_at >= ? AND attempt_kind IN ({ph})",
                    (cut, *device_reach.ATTEMPT_ALIVE_KINDS)):
                if kind in want and ip:
                    out.append({"kind": kind, "ip": device_reach.norm_ip(ip), "at": str(at), "src": "attempt"})
    return out
