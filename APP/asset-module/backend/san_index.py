"""SAN 交換器資料的 WWPN 索引（2026-12-11，2.102.0）：reconcile_hba_san、SAN 路徑卡、G7 影響分析共用這一份。

從 san_switch.data_json（san_parse.build_inventory 的結果）建：
    WWPN → {switch, switch_ip, port, basis, zones, fabric, in_zone, seen_ns}

- fabric 身分＝fabricshow 的交換器 WWN 集合，有交集（ISL 串接）的併成同一個 fabric（Codex 1031；zone 名只在 fabric 內有意義）。
- **交換器只在查得到時才填**（basis 寫依據）：
    「登入埠」＝這台 switchshow 的某個埠上看得到這個 WWPN；
    「Fabric 只有這台」＝這個 fabric 只有一台交換器（fabricshow 只列它自己），WWPN 出現在 zone 或 name server 就一定在這台；
    其他（只出現在多台 fabric 的 zone 設定裡）＝不知道接在哪台 → switch=None。
  舊版不管有沒有埠都填「最後掃到的那台」，多台的 fabric 會張冠李戴（2.102.0 修）。
- in_zone＝出現在生效 zone（cfgactvshow）；seen_ns＝出現在 name server（nscamshow）或某個埠上＝**看得到登入**。
  nsshow（data_json.details.local_devices，帶埠號）也算「登入埠」：NPIV 埠上 switchshow 只寫「N 個 NPIV」不列 WWPN，
  虛擬卡與 VIOS 實體卡的 WWPN 只在 nsshow 看得到（2.102.0 審查第 3 點）。
- switch_fabric＝交換器 IP → fabric 代號；fabric_switches＝fabric → 交換器 IP 集合（G7 判 ISL 用）。
"""
from __future__ import annotations

import json

import wwpn as _wwpn


def build(conn) -> dict:
    """回 {"by_wwpn": {...}, "zone_members": {(fabric, zone): set(wwpn)}, "fabrics": {fabric: [switch_name…]}, "collected": bool}。"""
    try:
        recs = conn.execute("SELECT ip, switch_name, data_json, collected_at FROM san_switch").fetchall()
    except Exception as exc:  # noqa: BLE001 - 表還沒建＝SAN 從沒收過
        if "no such table" in str(exc):
            return {"by_wwpn": {}, "zone_members": {}, "fabrics": {}, "switch_fabric": {}, "fabric_switches": {},
                    "fabric_size": {}, "switch_collected": {}, "collected": False}
        raise
    datas = []
    for r in recs:
        try:
            data = json.loads(r["data_json"] or "{}")
        except (ValueError, TypeError):
            continue
        listed = {str(f.get("wwn") or "").lower() for f in (data.get("fabric") or []) if f.get("wwn")}
        members = set(listed)
        if data.get("switch_wwn"):
            members.add(str(data["switch_wwn"]).lower())
        if not members:
            members = {f"name:{data.get('switch') or r['switch_name']}"}
        datas.append((r, data, members, listed))
    parent = list(range(len(datas)))

    def _find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[str, int] = {}
    for i, (_r, _d, members, _l) in enumerate(datas):
        for m in members:
            if m in owner:
                parent[_find(i)] = _find(owner[m])
            else:
                owner[m] = i

    fabrics: dict[int, list] = {}
    fabric_size: dict[int, int] = {}
    for i, (r, data, members, listed) in enumerate(datas):
        f = _find(i)
        fabrics.setdefault(f, []).append(data.get("switch") or r["switch_name"])
        # 這個 fabric 有幾台交換器：fabricshow 列的成員數取最大（沒有 fabricshow 時當未知＝0，不算單台）
        fabric_size[f] = max(fabric_size.get(f, 0), len(listed))

    idx: dict[str, dict] = {}
    zone_members: dict[tuple, set] = {}
    for i, (r, data, _members, _listed) in enumerate(datas):
        fab = _find(i)
        swname = data.get("switch") or r["switch_name"]
        single = fabric_size.get(fab) == 1 and len(fabrics.get(fab) or []) == 1
        for row in data.get("rows", []):
            w = _wwpn.norm_wwpn(row.get("wwpn"))
            if not w:
                continue
            zones = list(row.get("zones") or [])
            for z in zones:
                zone_members.setdefault((fab, z), set()).add(w)
            has_port = bool(row.get("port"))
            seen = has_port or bool(row.get("wwnn"))
            cur = idx.get(w)
            if has_port:
                sw, basis = (row.get("switch") or swname), "登入埠"
            elif single:
                sw, basis = swname, "Fabric 只有這台"
            else:
                sw, basis = None, None
            if cur:
                cur["zones"] = sorted(set(cur["zones"]) | set(zones))
                cur["in_zone"] = cur["in_zone"] or bool(zones)
                cur["seen_ns"] = cur["seen_ns"] or seen
                if cur.get("basis") == "登入埠" or not sw:
                    continue                    # 已有登入埠的那台：zone 設定裡的其他台不可蓋掉它
            idx[w] = {**(cur or {}), "switch": sw, "switch_ip": r["ip"] if sw else None,
                      "port": row.get("port") or None, "basis": basis, "fabric": fab,
                      "zones": sorted(set((cur or {}).get("zones") or []) | set(zones)),
                      "in_zone": bool((cur or {}).get("in_zone")) or bool(zones),
                      "seen_ns": bool((cur or {}).get("seen_ns")) or seen}
    # nsshow：本機登入（含 NPIV），帶埠號 → 跟 switchshow 一樣算「登入埠」；switchshow 已有的不蓋
    for i, (r, data, _members, _listed) in enumerate(datas):
        fab = _find(i)
        swname = data.get("switch") or r["switch_name"]
        for raw, dev in (((data.get("details") or {}).get("local_devices")) or {}).items():
            w = _wwpn.norm_wwpn(raw)
            if not w or (idx.get(w) or {}).get("basis") == "登入埠":
                continue
            cur = idx.get(w) or {}
            idx[w] = {**cur, "switch": swname, "switch_ip": r["ip"], "port": (dev or {}).get("port_index"),
                      "basis": "登入埠", "fabric": fab, "zones": cur.get("zones") or [], "in_zone": bool(cur.get("in_zone")),
                      "seen_ns": True}
    switch_fabric = {r["ip"]: _find(i) for i, (r, _d, _m, _l) in enumerate(datas)}
    fabric_switches: dict[int, set] = {}
    for ip, f in switch_fabric.items():
        fabric_switches.setdefault(f, set()).add(ip)
    return {"by_wwpn": idx, "zone_members": zone_members, "fabrics": fabrics, "switch_fabric": switch_fabric,
            "fabric_switches": fabric_switches, "fabric_size": fabric_size,
            "switch_collected": {r["ip"]: r["collected_at"] for r in recs},     # G9 新鮮度（2.107.0）
            "collected": bool(datas)}
