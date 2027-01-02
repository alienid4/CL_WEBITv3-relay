"""6.1 的三份清單（都可匯出、限管理員、匯出留操作紀錄）：
  special＝不適用納管（特殊系統）、network＝依網段彙整的防火牆待開清單、owner＝密碼已改要找負責人的清單。
畫面上的台數與匯出檔讀同一支函式。唯讀（解除鎖定在 onboard_pwguard.release）。"""
from __future__ import annotations

import sqlite3

import onboard_pwguard

HEADERS = {
    "special": [("group", "分類"), ("ip", "IP"), ("hostname", "主機名稱"), ("asset_serial", "資產序號"),
                ("os_text", "作業系統"), ("room", "機房"), ("environment", "環境"), ("why", "為什麼不納管")],
    "network": [("subnet", "網段"), ("count", "台數"), ("ports", "要開的埠"), ("source", "來源（收集端）"), ("ips", "目的位址")],
    "owner": [("ip", "IP"), ("username", "登入帳號"), ("hostname", "主機名稱"), ("unit", "保管單位"), ("who", "窗口"),
              ("state", "狀態"), ("tried", "被拒過幾組密碼"), ("first_at", "第一次"), ("last_at", "最後一次")],
}
TITLES = {"special": "不適用納管清單", "network": "防火牆待開清單", "owner": "找負責人清單"}


def special_rows(conn: sqlite3.Connection) -> list[dict]:
    import fleet_cache
    import v2_onboard

    with fleet_cache.request_scope(conn):
        return v2_onboard.pending(conn).get("special") or []


def _port_of(item: dict) -> str:
    msg = (item.get("message") or "").lower()
    return "5985" if "winrm" in msg or "5985" in msg else "22"


def network_rows(conn: sqlite3.Connection) -> list[dict]:
    """納管失敗裡「防火牆或網路不通」的，依 /24 網段彙整。加總＝納管失敗分頁該類別的台數。"""
    import onboard_failures

    items = [i for i in onboard_failures.report(conn)["items"] if i["category"] == onboard_failures.CAT_NETWORK]
    try:
        import onboard_engine

        source = onboard_engine.resolve_collector_ip(conn) or ""
    except Exception:  # noqa: BLE001 - 查不到收集端位址就留空，不猜
        source = ""
    groups: dict[str, list[dict]] = {}
    for i in items:
        ip = str(i.get("ip") or "")
        net = ip.rsplit(".", 1)[0] + ".0/24" if ip.count(".") == 3 else "（不是 IPv4）"
        groups.setdefault(net, []).append(i)
    return [{"subnet": net, "count": len(g), "ports": "、".join(sorted({_port_of(i) for i in g})), "source": source,
             "ips": "、".join(sorted(str(i["ip"]) for i in g))}
            for net, g in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))]


def owner_rows(conn: sqlite3.Connection) -> list[dict]:
    rows = onboard_pwguard.locked_rows(conn)
    for r in rows:
        got = conn.execute(
            "SELECT hostname, usage_unit, user_name, custodian FROM hardware WHERE ip = ? "
            "ORDER BY (COALESCE(collect_ok, 0) <> 1), (asset_serial LIKE 'DYN-%'), rowid LIMIT 1", (r["ip"],)).fetchone()
        r["hostname"] = (got["hostname"] if got else "") or ""
        r["unit"] = (got["usage_unit"] if got else "") or ""
        r["who"] = ((got["user_name"] or got["custodian"]) if got else "") or ""
    return rows


def rows_of(conn: sqlite3.Connection, kind: str) -> list[dict]:
    return {"special": special_rows, "network": network_rows, "owner": owner_rows}[kind](conn)
