"""G7「壞一台會倒什麼」＋SAN 單點風險清單（2026-12-11，2.102.0）。只讀，不連任何設備。

設計與檢核：AI/G7_壞一台會倒什麼_設計_2026-12-11.md（Antigravity 15 點全部接受或部分接受）。
判定規則：定案網頁 R01–R14（12-11 使用者未勾＝照建議，可推翻）。

資料：每台主機的路徑一律來自 san_path.build（主機頁 SAN 路徑卡同一段判斷），全庫時用 MemSource 一次預載。
每條**活**路徑帶 layers＝{hba, vios, switch, node, storage}（None＝這層不知道、"-"＝不適用）與 reliable。

判定（一顆碟，只看可靠的活路徑）：
- 沒有任何一條經過壞設備、也沒有「在壞設備那一層不知道」的路徑 → 不受影響（現況異常另欄）。
- 剩下（已知不經過）的路徑 0 條：有不知道的 → 資料不足；沒有 → 中斷。
- 有剩：任一層（HBA／VIOS／交換器／儲存節點）原本 ≥2 台、剩 ≤1 台，或只剩 1 條路 → 降級（失去該層備援）；否則不受影響。
- 「不知道」依層判斷：模擬交換器只看交換器那層知不知道（檢核第 3 點）。
主機＝最差那顆碟（R01）；業務系統＝底下主機最差；HA 對（G8）還沒有 → 中斷標「HA 對未填」。
台數一律用 system_stats.machine_key 折疊（同一台多筆登記只算一台）；退役不算；分母＝全部現役 AIX（檢核第 7、8 點）。
只評估已盤點的 AIX 主機——掛在同一台交換器／儲存的 ESXi、Linux、Windows 不在內（檢核第 11 點，畫面與匯出固定寫）。
"""
from __future__ import annotations

import sqlite3
import time

import san_path

LAYERS = ("hba", "vios", "switch", "node")
RANK = {"中斷": 3, "資料不足": 2, "降級": 1, "不受影響": 0}
STALE_WHY = "資料過舊（無法確認）："     # G9-R12：過舊一律灰（資料不足），不亮紅、也不說不受影響
KIND = {"switch": "SAN 交換器", "vios": "VIOS", "node": "儲存節點", "storage": "儲存系統（整台）"}
SCOPE_NOTE = "只評估已盤點的 AIX 主機；同一台交換器／儲存上的 ESXi、Linux、Windows 不在內"
LAYER_LABEL = {"hba": "HBA", "vios": "VIOS", "switch": "交換器", "node": "儲存節點", "路徑": "路徑"}


def layer_of(key: str) -> str:
    k = key.split(":", 1)[0]
    return "node" if k == "storage" else k


# ---------------------------------------------------------------- 判定（純函式）
# layers 鍵：hba／vios／switch（HBA 登入的交換器）／switch_s（儲存埠接的交換器）／fabric／node／storage
DEV_KEYS = ("hba", "vios", "switch", "switch_s", "node", "storage")


def _state(L: dict, down: set[str], sw_fab: dict) -> str:
    """一條路徑對 down：'hit'＝經過壞的、'unk'＝不知道經不經過、'clear'＝確定不經過。"""
    if any(L.get(k) in down for k in DEV_KEYS):
        return "hit"
    for d in down:
        lay = layer_of(d)
        if lay == "switch":
            if L.get("switch") is None or L.get("switch_s") is None:
                return "unk"
            # HBA 跟儲存埠接在不同台：中間走哪幾條 ISL 不知道，同一個 Fabric 的其他台都可能在路上（審查第 2 點）
            if L["switch"] != L["switch_s"] and sw_fab.get(d) is not None and sw_fab.get(d) == L.get("fabric"):
                return "unk"
        elif L.get(lay) is None:
            return "unk"
    return "clear"


def _distinct(paths: list[dict], k: str) -> set:
    return {p["layers"].get(k) for p in paths if p["layers"].get(k) not in (None, "-")}


def disk_verdict(paths: list[dict], down: set[str], sw_fab: dict | None = None) -> tuple[str, str]:
    """一顆碟（paths＝活路徑，各帶 layers／reliable）在 down 這幾台同時壞掉時：(判定, 依據)。"""
    sw_fab = sw_fab or {}
    if not paths:
        return "不受影響", "現在就沒有活路徑（現況異常，不是因它）"
    live = [p for p in paths if p.get("reliable", True)]
    if not live:
        return "資料不足", f"{len(paths)} 條活路徑各段都有異常（看主機 SAN 路徑卡）"
    st = [(p, _state(p["layers"], down, sw_fab)) for p in live]
    hit = [p for p, x in st if x == "hit"]
    unk = [p for p, x in st if x == "unk"]
    if not hit and not unk:
        return "不受影響", "沒有路徑經過它"
    surv = [p for p, x in st if x == "clear"]
    if not surv:
        if unk:
            return "資料不足", f"剩 {len(unk)} 條無法確認經不經過它"
        return "中斷", f"{len(live)} 條活路徑全經過它"
    lost = [k for k in LAYERS if len(_distinct(live, k)) >= 2 and len(_distinct(surv, k)) <= 1]
    if len(surv) == 1 and len(live) >= 2 and not lost:
        lost = ["路徑"]
    if lost:
        return "降級", f"剩 {len(surv)} 條，{'、'.join(LAYER_LABEL[k] for k in lost)}只剩一個" + (f"（另 {len(unk)} 條無法確認）" if unk else "")
    if unk:
        return "不受影響", f"剩 {len(surv)} 條，各層仍有備援（另 {len(unk)} 條無法確認）"
    return "不受影響", f"剩 {len(surv)} 條，各層仍有備援"


def disk_spof(paths: list[dict]) -> tuple[list[str], list[str]]:
    """現況單點：(單點設備鍵或「只剩一條活路徑」, 判不出的層)。整台儲存不算（R05：跨節點＝有備援；整台壞靠 HA 對）。
    沒有活路徑、或活路徑全不可靠 → 判不出（不算單點、也不算沒有）。"""
    if not paths:
        return [], ["現在就沒有活路徑"]
    live = [p for p in paths if p.get("reliable", True)]
    if not live:
        return [], ["活路徑都有異常"]
    if len(live) == 1:
        return ["只剩一條活路徑"], []
    single, unknown = [], []
    for k in ("hba", "vios", "switch", "switch_s", "node"):
        vals = [p["layers"].get(k) for p in live]
        if any(v is None for v in vals):
            unknown.append("switch" if k == "switch_s" else k)
            continue
        if "-" in vals:            # 有一條不經 VIOS（實體卡）：VIOS 這層本來就有別條路（審查第 4 點）
            continue
        vs = set(vals)
        if len(vs) == 1 and (v := next(iter(vs))) not in single:
            single.append(v)
    return single, sorted(set(unknown))


def disk_known(paths: list[dict]) -> bool:
    """這顆碟的路徑資料齊不齊：有可靠活路徑、且每條的各層都知道。"""
    live = [p for p in paths if p.get("reliable", True)]
    return bool(live) and all(p["layers"].get(k) is not None for p in live for k in ("hba", "vios", "switch", "switch_s", "node"))


# ---------------------------------------------------------------- 全庫資料
def _hosts(conn) -> dict[str, dict]:
    """現役 AIX（依 machine_key 折疊）：{machine_key: {hostname, ip, serials, api_ids, severity}}。"""
    import os_class
    import system_stats
    from lifecycle import RETIRED_STATUS

    out: dict[str, dict] = {}
    for r in conn.execute("SELECT * FROM hardware"):
        if (r["asset_status"] or "").strip() in RETIRED_STATUS or os_class.classify_row(r) != "AIX":
            continue
        k = system_stats.machine_key(r["hostname"], r["ip"], r["asset_serial"])
        h = out.setdefault(k, {"machine_key": k, "hostname": r["hostname"] or r["asset_serial"], "ip": r["ip"],
                               "serials": set(), "api_ids": set(), "availability": 0})
        if r["asset_serial"]:
            h["serials"].add(r["asset_serial"])
        if (r["api_id"] or "").strip():
            h["api_ids"].add(r["api_id"].strip())
        h["availability"] = max(h["availability"], r["availability"] or 0)
    return out


def inventory(conn) -> dict:
    """{hosts:[…], aix_total, src_count, oldest:{…}, ms}：每台現役 AIX 的碟與活路徑（只算 Available／狀態空白的碟）。"""
    t0 = time.monotonic()
    src = san_path.MemSource(conn)
    hosts = _hosts(conn)
    rows = []
    oldest: dict[str, str] = {}
    for h in hosts.values():
        disks, other, gaps = [], [], []
        aix_state, at, aix_stale = "沒收過", None, None
        for serial in sorted(h["serials"]):
            b = san_path.build(conn, serial, src)
            if b["aix_state"] is None:
                aix_state, at, aix_stale = "有", b["aix_collected_at"], b.get("aix_stale")
            gaps += [g for g in b["gaps"] if g not in gaps]
            for d in b["hdisks"]:
                if (d.get("state") or "Available") != "Available":
                    other.append(d["hdisk"])            # Defined／Stopped 殘留碟另列，不進判定（檢核第 7 點）
                    continue
                disks.append({"hdisk": d["hdisk"], "path_total": d["path_total"], "path_alive": d["path_alive"],
                              "vdisk": (d["vdisk"] or {}).get("name"), "stale": d.get("stale") or [],
                              "paths": [{"parent": p["parent"], "layers": p["layers"], "reliable": p["reliable"],
                                         "unreliable_why": p["unreliable_why"], "stale": p.get("stale") or []}
                                        for p in d["paths"] if p.get("alive")]})
            for it in b["hbas"]:
                for name, sg in it["segments"].items():
                    ts = sg.get("collected_at") or sg.get("hmc_collected_at")
                    if ts and (name not in oldest or ts < oldest[name]):
                        oldest[name] = ts
        if at and ("aix" not in oldest or at < oldest["aix"]):
            oldest["aix"] = at
        for d in disks:
            d["known"] = disk_known(d["paths"])
        # 收齊＝AIX 收過，且每顆 SAN 碟都判得出（沒有 SAN 碟的也算收齊：確定跟 SAN 無關，審查第 5 點）
        complete = aix_state == "有" and all(d["known"] for d in disks)
        # 過舊（G9）：AIX 磁碟路徑本身過舊，或任一顆碟的活路徑經過過舊的段。跟「收齊」分開算（檢核第 4、10 點）
        stale = list(dict.fromkeys(([aix_stale] if aix_stale else []) + [t for d in disks for t in d["stale"]]))
        rows.append({**{k: h[k] for k in ("machine_key", "hostname", "ip")}, "serials": sorted(h["serials"]),
                     "api_ids": sorted(h["api_ids"]), "severity": "重大" if h["availability"] >= 3 else "一般",
                     "aix_state": aix_state, "collected_at": at, "disks": disks, "other_disks": other,
                     "complete": complete, "gaps": gaps, "aix_stale": aix_stale, "stale": stale})
    rows.sort(key=lambda r: r["hostname"] or "")
    ix = src.san()
    sw_fab = {f"switch:{ip}": f for ip, f in (ix.get("switch_fabric") or {}).items()}
    import ha_pair
    import san_exception
    pairs = ha_pair.resolve(conn, ha_pair.list_pairs(conn), hosts)      # G8：業務系統層用（主機判定不動）
    return {"hosts": rows, "aix_total": len(rows), "oldest": oldest, "names": _names(conn), "sw_fab": sw_fab,
            "ha_pairs": pairs, "san_exceptions": san_exception.list_open(conn), "ms": int((time.monotonic() - t0) * 1000)}


def _names(conn) -> dict[str, str]:
    """設備鍵 → 給人看的名字（鍵用 IP，畫面寫名字＋IP）。表沒建就略過。"""
    out: dict[str, str] = {}

    def q(sql):
        try:
            return conn.execute(sql).fetchall()
        except sqlite3.OperationalError:      # 表還沒建（從沒收過）：名字退回 IP，不影響判定
            return []
    for ip, n in q("SELECT ip, switch_name FROM san_switch"):
        if n:
            out[f"switch:{ip}"] = f"{n}（{ip}）"
    for ip, n in q("SELECT ip, vios_name FROM vios_host"):
        if n:
            out[f"vios:{ip}"] = f"{n}（{ip}）"
    for ip, n in q("SELECT ip, name FROM flash_system"):
        if n:
            out[f"storage:{ip}"] = f"{n}（{ip}）"
            out[f"node-sys:{ip}"] = n
    return out


def label(inv: dict, key: str) -> str:
    names = inv.get("names") or {}
    if key in names:
        return names[key]
    k, _, v = key.partition(":")
    if k == "node" and "/" in v:
        ip, node = v.split("/", 1)
        return f"{names.get('node-sys:' + ip, ip)} {node}"
    return v


def devices(inv: dict) -> list[dict]:
    """出現在任何活路徑上的設備（交換器、VIOS、儲存節點、整台儲存），附掛幾台主機。HBA 是主機自己的卡，不列。"""
    seen: dict[str, set] = {}
    for h in inv["hosts"]:
        for d in h["disks"]:
            for p in d["paths"]:
                for k in ("vios", "switch", "node", "storage"):
                    v = p["layers"].get(k)
                    if v and v != "-":
                        seen.setdefault(v, set()).add(h["machine_key"])
    return sorted(({"key": k, "kind": KIND[k.split(":", 1)[0]], "name": label(inv, k), "hosts": len(v)}
                   for k, v in seen.items()), key=lambda x: (x["kind"], x["name"]))


def _host_unknown(h: dict) -> str | None:
    """這台為什麼還沒收齊（None＝收齊）。spof 的「判不出」清單與覆蓋率分母減分子是同一份（審查第 7 點）。"""
    if h["aix_state"] != "有":
        return "AIX 磁碟路徑沒收到"
    bad = [d for d in h["disks"] if not d["known"]]
    if not bad:
        return None
    reasons = sorted({"現在就沒有活路徑" if not d["paths"] else
                      "活路徑都有異常" if not any(p.get("reliable", True) for p in d["paths"]) else
                      "有一層無法確認接哪台" for d in bad})
    return f"{len(bad)} 顆碟：{'、'.join(reasons)}"


def simulate(inv: dict, down_keys: list[str]) -> dict:
    """模擬 down_keys 同時壞掉。count 四類加總＝aix_total（verify_numbers 守）。"""
    down = {k for k in down_keys if k}
    sw_fab = inv.get("sw_fab") or {}
    rows = []
    for h in inv["hosts"]:
        v, why, worst_disk, hit_n = "不受影響", "", None, 0
        if h["aix_state"] != "有":
            v, why = "資料不足", "AIX 磁碟路徑沒收到"
        elif h.get("aix_stale"):
            v, why = "資料不足", STALE_WHY + h["aix_stale"]
        elif not h["disks"]:
            v, why = "不受影響", "沒有 SAN 碟"
        else:
            for d in h["disks"]:
                if d.get("stale"):
                    dv, dwhy = "資料不足", STALE_WHY + "、".join(d["stale"][:3])
                else:
                    dv, dwhy = disk_verdict(d["paths"], down, sw_fab)
                hit_n += dv != "不受影響"
                if worst_disk is None or RANK[dv] > RANK[v]:
                    v, why, worst_disk = dv, dwhy, d
        now_down = [d["hdisk"] for d in h["disks"] if not d["paths"]]
        rows.append({"machine_key": h["machine_key"], "serial": (h["serials"] or [None])[0], "hostname": h["hostname"], "ip": h["ip"],
                     "api_ids": h["api_ids"], "severity": h["severity"], "verdict": v, "why": why,
                     "now_down": now_down,
                     "worst_disk": worst_disk["hdisk"] if worst_disk else None,
                     "disks_hit": hit_n, "disks_total": len(h["disks"]), "collected_at": h["collected_at"],
                     "stale": h.get("stale") or [], "complete": h["complete"]})
    count = {k: sum(1 for r in rows if r["verdict"] == k) for k in RANK}
    biz: dict[str, dict] = {}
    for r in rows:
        for a in r["api_ids"]:
            b = biz.setdefault(a, {"api_id": a, "severity": "一般", "verdict": "不受影響", "hosts": []})
            b["hosts"].append(r["hostname"])
            if RANK[r["verdict"]] > RANK[b["verdict"]]:
                b["verdict"] = r["verdict"]
            if r["severity"] == "重大":
                b["severity"] = "重大"
    # G8：業務系統層套 HA 對（中斷的主機有 HA 對方接手＝「HA 接手」）；主機列與 count 四類不動
    import ha_pair
    ha_pair.apply_to_systems(list(biz.values()), rows, inv.get("ha_pairs") or [])
    return {"down": sorted(down), "down_names": {k: label(inv, k) for k in down}, "hosts": rows, "count": count,
            "total": len(rows), "scope_note": SCOPE_NOTE, "oldest": inv["oldest"],
            "ha_problems": [p for p in inv.get("ha_pairs") or [] if p.get("problems")],
            "systems": sorted(biz.values(), key=lambda b: (-ha_pair.SYS_RANK[b["verdict"]], b["api_id"]))}


def spof(inv: dict) -> dict:
    """現況單點清單＋R14 三個數字（每個數字都有同筆數的下鑽清單）。判不出的另列，不算單點、也不算沒有單點。"""
    rows, unknown, stale = [], [], []
    for h in inv["hosts"]:
        hit: dict[str, list[str]] = {}
        dstale = {d["hdisk"]: d.get("stale") or [] for d in h["disks"]}
        for d in h["disks"]:
            single, _u = disk_spof(d["paths"])
            for k in single:
                hit.setdefault(k, []).append(d["hdisk"])
        for k, disks in hit.items():
            kind = "路徑" if k == "只剩一條活路徑" else {"hba": "HBA", **KIND}.get(k.split(":", 1)[0], k)
            # 單點照用全部路徑判定（過舊不洗白、不刪掉單點），只標「資料過舊」（檢核第 4 點）
            st = list(dict.fromkeys(([h["aix_stale"]] if h.get("aix_stale") else []) + [t for x in disks for t in dstale[x]]))
            rows.append({"machine_key": h["machine_key"], "serial": (h["serials"] or [None])[0], "hostname": h["hostname"],
                         "severity": h["severity"], "api_ids": h["api_ids"], "device": k, "kind": kind,
                         "name": k if k == "只剩一條活路徑" else label(inv, k), "disks": disks,
                         "collected_at": h["collected_at"], "stale": st})
        why = _host_unknown(h)
        if why:
            unknown.append({"machine_key": h["machine_key"], "serial": (h["serials"] or [None])[0], "hostname": h["hostname"],
                            "ip": h["ip"], "why": why, "gaps": [g["why"] for g in h.get("gaps") or []],
                            "disks": [d["hdisk"] for d in h["disks"] if not d["known"]]})
        elif h.get("stale"):
            # 互斥三桶：未收齊 > 過舊 > 收齊有效（檢核第 10 點）
            stale.append({"machine_key": h["machine_key"], "serial": (h["serials"] or [None])[0], "hostname": h["hostname"],
                          "ip": h["ip"], "why": "、".join(h["stale"][:4]) + (f" 等 {len(h['stale'])} 項" if len(h["stale"]) > 4 else ""),
                          "disks": [d["hdisk"] for d in h["disks"] if d.get("stale")]})
    flagged = {r["machine_key"] for r in rows}
    core: dict[str, dict] = {}
    for h in inv["hosts"]:
        if h["severity"] != "重大":
            continue
        for a in h["api_ids"]:
            c = core.setdefault(a, {"api_id": a, "ok": True, "hosts": [], "why": [], "keys": [], "only_spof": True})
            c["hosts"].append(h["hostname"])
            c["keys"].append(h["machine_key"])
            if not h["complete"]:
                c["ok"] = c["only_spof"] = False
                c["why"].append(f"{h['hostname']} 路徑沒收齊")
            elif h.get("stale"):
                c["ok"] = c["only_spof"] = False
                c["why"].append(f"{h['hostname']} 資料過舊")
            if h["machine_key"] in flagged:
                c["ok"] = False
                c["why"].append(f"{h['hostname']} 有 SAN 單點")
    core_rows = sorted(core.values(), key=lambda c: (c["ok"], c["api_id"]))
    high = [r for r in rows if r["severity"] == "重大"]
    no_api = sum(1 for h in inv["hosts"] if not h["api_ids"])
    result = {"rows": rows, "unknown": unknown, "stale": stale, "core": core_rows, "scope_note": SCOPE_NOTE,
            "kpi": {"core_zero_spof": [sum(1 for c in core_rows if c["ok"]), len(core_rows)],
                    "high_risk": len(high),
                    # coverage＝收齊且沒過舊／全部；分母減分子＝未收齊＋過舊（兩份清單互斥，各自可下鑽）
                    "coverage": [inv["aix_total"] - len(unknown) - len(stale), inv["aix_total"]],
                    "incomplete": len(unknown), "stale_hosts": len(stale),
                    "no_api_hosts": no_api}}
    # G9-R13：例外只改呈現分組（單點移到「已列例外」、高風險單點數不算），判定與核心零單點照實
    import san_exception
    san_exception.apply(result, inv, inv.get("san_exceptions") or [])
    return result
