"""Level 3 首批納管準備（2.078.0，2026-12-04 長官同意先申請 Level 3 非核心主機的防火牆）。

三份清單，全部**唯讀**（只讀本機資料庫，不連任何主機、不寫任何表）：

  1. hosts()       防火牆申請清單：Level 3 主機逐 IP，附來源（收集端位址）、目的埠、網段狀態、是否需要申請（逐 IP 看最新紀錄）。
  2. acceptance()  開通後驗收：每台四關——網路連得到／收集帳號建好／金鑰登入成功／收得到資料，一律看最新一筆納管與收集紀錄，
                   超過 EVID_DAYS 天的紀錄不算數（要重新收集）。
  3. owner_gaps()  負責人待補：Level 3 裡「磁碟偏高／近 7 天常告警／這次要納管」且通知不到負責人的主機，做成可派工清單。

Level 3 的定義：CIA 資產群組（hardware.group_name）是「H3-第三類系統設備」——以 H3 開頭或含「第三類」。
同一台以 system_stats.machine_key 判定；同一台任一筆**現役**登記是 H3 就算。退役登記不算（manage_state.RETIRED_STATUS）。
VMware 平台本身（ESXi／vCenter）依天條不納管，列出但標「不納管（VMware）」、不算進要申請與要驗收的數字。

判定都附依據（evidence）：畫面點一列看得到「哪一筆紀錄、什麼時間、原文」，不只給燈號。
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timedelta

LEVEL3_PREFIX = "H3"
LEVEL3_WORD = "第三類"

PASS, FAIL, UNKNOWN, NA = "pass", "fail", "unknown", "na"
CHECK_LABEL = {PASS: "通過", FAIL: "不通", UNKNOWN: "未驗", NA: "不適用"}
CHECKS = (("net", "網路連得到"), ("account", "收集帳號"), ("key", "金鑰登入"), ("data", "收得到資料"))
DATA_FRESH_DAYS = 3                 # 最近一次收集成功距今幾天內才算「收得到資料」
ALERT_DAYS = 7                      # 近幾天
ALERT_MIN = 5                       # 定位討論第 3 題：同一台一週 5 次以上＝重複告警（降噪後次數）
PORT = {"linux": "22/TCP（SSH）", "aix": "22/TCP（SSH）", "windows": "5985/TCP（WinRM）"}

_NET_FAIL = re.compile(r"timed out|timeout|逾時|no route|unreachable|connection refused|拒絕連線|無法連線|"
                       r"could not resolve|name or service not known|network is unreachable", re.I)
_AUTH_FAIL = re.compile(r"permission denied|publickey|authentication failed|auth.*fail|登入失敗|密碼錯誤|access denied", re.I)


def is_level3(group_name: str | None) -> bool:
    g = (group_name or "").strip()
    return bool(g) and (g.upper().startswith(LEVEL3_PREFIX) or LEVEL3_WORD in g)


def _now() -> datetime:
    return datetime.now()


def _p(t) -> datetime | None:
    s = str(t or "").strip().replace("T", " ")
    for n, fmt in ((19, "%Y-%m-%d %H:%M:%S"), (16, "%Y-%m-%d %H:%M"), (10, "%Y-%m-%d")):
        try:
            return datetime.strptime(s[:n], fmt)
        except ValueError:
            continue
    return None


def _has(conn, t: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone() is not None


# ── 主機（逐台） ───────────────────────────────────────────────────────
_COLS = ("asset_serial, hostname, ip, os, collect_ok, collect_checked_at, collect_error, asset_status, "
         "group_name, environment, asset_name, api_id, device_model, asset_purpose, owner, custodian, user_name, usage_unit")


def machines(conn) -> list[dict]:
    """Level 3 主機逐台（machine_key 去重、不含退役登記）。每台帶全部現役登記列 regs、IP 清單、代表筆欄位。"""
    import manage_state
    import onboard_eligibility
    import system_stats

    groups: dict[str, list] = {}
    for r in conn.execute(f"SELECT {_COLS} FROM hardware ORDER BY asset_serial"):
        if (r["asset_status"] or "").strip() in manage_state.RETIRED_STATUS:
            continue
        mk = system_stats.machine_key(r["hostname"], r["ip"], r["asset_serial"])
        groups.setdefault(mk, []).append(r)
    out = []
    for mk, regs in groups.items():
        if not any(is_level3(r["group_name"]) for r in regs):
            continue
        rep = next(r for r in regs if is_level3(r["group_name"]))
        ips: list[str] = []
        for r in regs:
            for ip in manage_state.ips_of(r["ip"]):
                if ip not in ips:
                    ips.append(ip)
        plat = None
        for r in regs:
            plat = plat or manage_state.platform_from_os(r["os"])
        try:
            vmw = any(onboard_eligibility.is_vmware_platform(dict(r), conn) for r in regs)
        except Exception:  # noqa: BLE001 - 規則檔讀不到：寧可當 VMware（不列進要納管），跟納管端 fail-closed 一致
            vmw = True
        out.append({"machine_key": mk, "serial": rep["asset_serial"], "hostname": rep["hostname"] or "",
                    "ips": ips, "platform": plat, "vmware": vmw, "environment": rep["environment"] or "",
                    "asset_name": rep["asset_name"] or "", "api_id": rep["api_id"] or "", "os": rep["os"] or "",
                    "group_name": rep["group_name"] or "", "owner": rep["owner"] or "", "custodian": rep["custodian"] or "",
                    "user_name": rep["user_name"] or "", "usage_unit": rep["usage_unit"] or "", "regs": regs})
    out.sort(key=lambda m: (m["hostname"].lower(), m["serial"] or ""))
    return out


def _states(conn, ms: list[dict]) -> dict[str, str]:
    """每台的納管狀態（manage_state 同一份判定；同一台取最好的那筆：已納管優先）。"""
    import manage_state
    rows = [r for m in ms for r in m["regs"]]
    if not rows:
        return {}
    st = manage_state.item_states_for_rows(conn, rows)
    out = {}
    for m in ms:
        got = [st.get(r["asset_serial"]) for r in m["regs"] if st.get(r["asset_serial"])]
        out[m["machine_key"]] = (manage_state.ONBOARDED if manage_state.ONBOARDED in got
                                 else (got[0] if got else manage_state.NOT_ONBOARDED))
    return out


def _segments(conn) -> tuple[scan_gaps._NetIndex, dict]:
    """規則內網段（含沒要掃的）與 scan_gaps 的每段狀態。"""
    import scan_gaps
    rep = scan_gaps.report(conn, only_in_scope=False)
    by = {r["cidr"]: r for r in rep["rows"]}
    nets = scan_gaps._NetIndex([(c, scan_gaps._net(c)) for c in by if scan_gaps._net(c)])
    return nets, by


def _collector_ips(conn) -> list[str]:
    import onboard_engine
    out: list[str] = []
    try:
        out.append(onboard_engine.resolve_collector_ip(conn))
    except Exception:  # noqa: BLE001 - 偵測不到：來源欄寫「待確認」，不擋清單
        pass
    try:
        out += [x for x in onboard_engine.resolve_extra_collector_ips(conn) if x not in out]
    except Exception:  # noqa: BLE001 - 備援位址讀不到＝只列主位址
        pass
    return [x for x in out if x]


def hosts(conn, now: datetime | None = None) -> dict:
    """防火牆申請清單：Level 3 主機逐 IP 一列。

    need（要申請）＝逐 IP 判：這個 IP 近 EVID_DAYS 天內**最新一筆**收集／納管紀錄不是「連得到」（成功，或登入被拒＝埠是通的）。
    Antigravity 檢核 1：不拿掃描（ICMP／別的埠）或同台其他 IP 通來免除申請——那不代表收集端到這個 IP 的 22／5985 已開。
    VMware 不列進需要（天條不納管）；沒有 IP 的主機另列「沒有 IP」，不算進 IP 與要申請。"""
    import scan_gaps
    now = now or _now()
    ms = machines(conn)
    states = _states(conn, ms)
    nets, segs = _segments(conn)
    src = _collector_ips(conn)
    ev = _evidence(conn, ms)
    # U140 W-B（X12）：疑似下線／叢集 VIP／全退役的主機不需要申請防火牆（共用 actionable_filter；開關預設關＝原樣、不查 existence）
    import actionable_filter
    _na = actionable_filter.build(conn) if actionable_filter.enabled(conn) else None
    rows = []
    for m in ms:
        st = states.get(m["machine_key"], "")
        _why = (_na.reason_for_ips(m["ips"], serial=m["serial"]) if _na is not None else None)
        for ip in (m["ips"] or [""]):
            seg = scan_gaps._seg_of(ip, nets) if ip else None
            sr = segs.get(seg) or {}
            reach, why = _ip_reach(m, ip, ev, now) if ip else (UNKNOWN, "沒有 IP")
            need = (not m["vmware"]) and bool(ip) and reach != PASS and not _why
            rows.append({
                "machine_key": m["machine_key"], "serial": m["serial"], "hostname": m["hostname"], "ip": ip or "（沒有 IP）",
                "has_ip": bool(ip),
                "source": "、".join(src) or "待確認", "port": PORT.get(m["platform"] or "", "22/TCP 或 5985/TCP（平台未判定）"),
                "platform": m["platform"] or "未判定", "environment": m["environment"], "asset_name": m["asset_name"],
                "api_id": m["api_id"], "segment": seg or "", "segment_kind": sr.get("kind") or "—",
                "segment_location": sr.get("location") or "",
                "state": "不納管（VMware）" if m["vmware"] else ("沒有 IP" if not ip else st),
                "reach": reach, "reach_why": why, "need": need,
                **({"not_actionable": _why, "not_actionable_label": actionable_filter.REASON_LABEL[_why]} if _why else {}),
            })
    for i, r in enumerate(rows, 1):
        r["__no"] = i
    ipr = [r for r in rows if r["has_ip"]]

    def _moved(r) -> bool:    # 因為不可處理而不需要申請、且連線狀態不是「通」＝移到「不需處理」那一格（VMware 列照舊算 ok）
        return bool(r.get("not_actionable")) and r["reach"] != PASS and not r["state"].startswith("不納管（VMware")

    return {"source_ips": src, "rows": rows, "evid_days": EVID_DAYS, "summary": {
        "machines": len(ms), "ips": len(ipr), "vmware": sum(1 for m in ms if m["vmware"]),
        "no_ip": sum(1 for r in rows if not r["has_ip"]),
        "need_ips": sum(1 for r in rows if r["need"]), "ok_ips": sum(1 for r in ipr if not r["need"] and not _moved(r)),
        "need_machines": len({r["machine_key"] for r in rows if r["need"]}),
        "need_segments": len({r["segment"] for r in rows if r["need"] and r["segment"]}),
        # 審查 M1：被排除的列連線狀態是「未知」，不是「連得到」——不併進 ok_ips，另給一格 not_actionable_ips（need＋ok＋這格＝ips）
        **({"not_actionable_machines": len({r["machine_key"] for r in rows if r.get("not_actionable")}),
            "not_actionable_ips": sum(1 for r in ipr if _moved(r))} if _na is not None else {})}}


# ── 驗收證據 ───────────────────────────────────────────────────────────
# Antigravity 檢核 2：一律看「最新一筆」——較新的失敗蓋過較舊的成功；前三關也看時效（超過 EVID_DAYS 天＝未驗，要重新收集）。
EVID_DAYS = 30


def _evidence(conn, ms: list[dict]) -> dict:
    """一次查完：每個 IP 最新一筆納管紀錄、每台 Windows 納管狀態。"""
    ips = {ip for m in ms for ip in m["ips"]}
    ev: dict = {"onboard": {}, "win": {}}
    if not ips:
        return ev
    if _has(conn, "onboard_audit"):
        for r in conn.execute("SELECT target_ip, ok, stage, message, created_at FROM onboard_audit ORDER BY id"):
            if r["target_ip"] in ips:
                ev["onboard"][r["target_ip"]] = dict(r)       # 依 id 遞增，最後留下的就是最新一筆
    if _has(conn, "win_onboard_state"):
        for r in conn.execute("SELECT machine_key, ip, opted_in, last_ok, last_message, last_at FROM win_onboard_state"):
            ev["win"][r["machine_key"]] = dict(r)
    return ev


def _events(m: dict, ev: dict, ip: str | None = None) -> list[dict]:
    """這台（或指定 IP）的所有最新紀錄：每筆登記的收集結果、每個 IP 最新納管紀錄、Windows 納管狀態。新的在前。"""
    import manage_state
    out = []
    for r in m["regs"]:
        if r["collect_ok"] is None or (ip and ip not in manage_state.ips_of(r["ip"])):
            continue
        out.append({"src": "collect", "at": str(r["collect_checked_at"] or ""), "ok": r["collect_ok"] == 1,
                    "msg": r["collect_error"] or "", "stage": ""})
    for i in ([ip] if ip else m["ips"]):
        o = ev["onboard"].get(i)
        if o:
            out.append({"src": "onboard", "at": str(o["created_at"] or ""), "ok": bool(o["ok"]), "msg": o["message"] or "",
                        "stage": o["stage"] or ""})
    w = ev["win"].get(m["machine_key"])
    if w and w.get("last_ok") is not None and (not ip or not w.get("ip") or w.get("ip") == ip):
        out.append({"src": "win", "at": str(w.get("last_at") or ""), "ok": w.get("last_ok") == 1 and bool(w.get("opted_in")),
                    "msg": w.get("last_message") or "", "stage": ""})
    out.sort(key=lambda e: e["at"], reverse=True)
    return out


_SRC = {"collect": "收集", "onboard": "納管", "win": "Windows 納管"}


def _fresh(e: dict, now: datetime) -> bool:
    at = _p(e["at"])
    return bool(at) and at >= now - timedelta(days=EVID_DAYS)


def _desc(e: dict) -> str:
    return f"{_SRC[e['src']]}{'成功' if e['ok'] else '失敗'}（{e['at'] or '時間不明'}）" + ("" if e["ok"] else f"：{e['msg'][:120]}")


def _ip_reach(m, ip, ev, now) -> tuple[str, str]:
    """這個 IP 收集端連不連得到（看這個 IP 最新一筆紀錄）。登入被拒＝埠是通的。"""
    es = _events(m, ev, ip)
    if not es:
        return UNKNOWN, "沒有任何連線紀錄"
    e = es[0]
    if not _fresh(e, now):
        return UNKNOWN, f"最新紀錄超過 {EVID_DAYS} 天：{_desc(e)}"
    if e["ok"] or _AUTH_FAIL.search(e["msg"]):
        return PASS, _desc(e)
    return (FAIL if _NET_FAIL.search(e["msg"]) else UNKNOWN), _desc(e)


def _check_net(m, ev, segs, nets, now) -> tuple[str, str]:
    import scan_gaps
    es = _events(m, ev)
    if es:
        e = es[0]
        if not _fresh(e, now):
            return UNKNOWN, f"最新紀錄超過 {EVID_DAYS} 天，要重新收集：{_desc(e)}"
        if e["ok"]:
            return PASS, _desc(e)
        if _AUTH_FAIL.search(e["msg"]):
            return PASS, "連得到、但登入被拒：" + _desc(e)
        if _NET_FAIL.search(e["msg"]):
            return FAIL, _desc(e)
        return UNKNOWN, "最新紀錄看不出網路通不通：" + _desc(e)
    for ip in m["ips"]:
        seg = scan_gaps._seg_of(ip, nets)
        k = (segs.get(seg) or {}).get("kind")
        if k in (scan_gaps.NO_REPLY, scan_gaps.FAILED):
            return FAIL, f"還沒納管過；{ip} 所在網段 {seg}：{k}"
    return UNKNOWN, "還沒有任何連線紀錄"


def _check_account(m, ev, now) -> tuple[str, str]:
    es = _events(m, ev)
    if not es:
        return UNKNOWN, "還沒納管"
    e = es[0]
    if not _fresh(e, now):
        return UNKNOWN, f"最新紀錄超過 {EVID_DAYS} 天，要重新收集：{_desc(e)}"
    if e["ok"]:
        return PASS, _desc(e)
    if _NET_FAIL.search(e["msg"]):
        return UNKNOWN, "網路不通，驗不到帳號：" + _desc(e)
    if _AUTH_FAIL.search(e["msg"]) or e["src"] == "win" or e["stage"] in ("execute", "verify"):
        return FAIL, _desc(e)
    return UNKNOWN, "最新紀錄看不出帳號狀態：" + _desc(e)


def _check_key(m, now) -> tuple[str, str]:
    if m["platform"] == "windows":
        return NA, "Windows 走 WinRM 帳密，不用金鑰"
    if not m["platform"]:
        return UNKNOWN, "平台未判定，先收一次 OS"
    es = [e for e in _events(m, {"onboard": {}, "win": {}}) if e["src"] == "collect"]
    if not es:
        return UNKNOWN, "還沒用金鑰登入過"
    e = es[0]
    if not _fresh(e, now):
        return UNKNOWN, f"最新紀錄超過 {EVID_DAYS} 天，要重新收集：{_desc(e)}"
    if e["ok"]:
        return PASS, "金鑰登入收集" + _desc(e)
    if _AUTH_FAIL.search(e["msg"]):
        return FAIL, "金鑰登入被拒：" + _desc(e)
    return UNKNOWN, "最新紀錄看不出金鑰狀態：" + _desc(e)


def _check_data(m, now: datetime) -> tuple[str, str]:
    es = [e for e in _events(m, {"onboard": {}, "win": {}}) if e["src"] == "collect"]
    if not es:
        return UNKNOWN, "還沒收過資料"
    e = es[0]
    if e["ok"]:
        at = _p(e["at"])
        if at and at >= now - timedelta(days=DATA_FRESH_DAYS):
            return PASS, f"最近一次收到資料 {e['at']}"
        return FAIL, f"最近一次收到資料 {e['at'] or '時間不明'}，超過 {DATA_FRESH_DAYS} 天"
    return FAIL, _desc(e)


def acceptance(conn, now: datetime | None = None) -> dict:
    """開通後驗收：Level 3 每台四關＋整體（四關都通過或不適用＝通過）。VMware 不驗（天條不納管）。"""
    now = now or _now()
    ms = [m for m in machines(conn) if not m["vmware"]]
    nets, segs = _segments(conn)
    ev = _evidence(conn, ms)
    rows = []
    for m in ms:
        res = {"net": _check_net(m, ev, segs, nets, now), "account": _check_account(m, ev, now),
               "key": _check_key(m, now), "data": _check_data(m, now)}
        vals = [v[0] for v in res.values()]
        overall = PASS if all(v in (PASS, NA) for v in vals) else (FAIL if FAIL in vals else UNKNOWN)
        row = {"machine_key": m["machine_key"], "serial": m["serial"], "hostname": m["hostname"],
               "ip": "、".join(m["ips"]), "platform": m["platform"] or "未判定", "environment": m["environment"],
               "asset_name": m["asset_name"], "overall": overall, "overall_label": {PASS: "驗收通過", FAIL: "有關卡不通", UNKNOWN: "還沒驗"}[overall]}
        for k, (v, why) in res.items():
            row[k] = v
            row[f"{k}_label"] = CHECK_LABEL[v]
            row[f"{k}_why"] = why
        rows.append(row)
    for i, r in enumerate(rows, 1):
        r["__no"] = i
    summary = {"machines": len(rows), "overall": {k: sum(1 for r in rows if r["overall"] == k) for k in (PASS, FAIL, UNKNOWN)}}
    for k, _lb in CHECKS:
        summary[k] = {v: sum(1 for r in rows if r[k] == v) for v in (PASS, FAIL, UNKNOWN, NA)}
    return {"rows": rows, "summary": summary, "checks": [{"k": k, "label": lb} for k, lb in CHECKS],
            "evid_days": EVID_DAYS, "fresh_days": DATA_FRESH_DAYS, "at": now.strftime("%Y-%m-%d %H:%M:%S")}


# ── 負責人待補 ─────────────────────────────────────────────────────────
def _disk_high(conn) -> tuple[dict[str, float], str | None]:
    """WhatsUp 中繼最近一個資料日，每個 IP 的最高磁碟使用率（排除假磁碟與 SWAP）。沒有資料回空。"""
    if not _has(conn, "relay_disk_util"):
        return {}, None
    import daily_check
    import disk_alert
    day = conn.execute("SELECT MAX(day) FROM relay_disk_util").fetchone()[0]
    if not day:
        return {}, None
    pats = disk_alert.exclude_list(conn)
    out: dict[str, float] = {}
    for host, disk, data in conn.execute("SELECT host, disk, data FROM relay_disk_util WHERE day = ?", (day,)):
        if disk_alert.excluded(disk, pats) or daily_check._is_swap(disk):
            continue
        p = disk_alert.day_peak(data)
        if p is not None and p > out.get(host, -1):
            out[host] = p
    return out, day


def _alert_counts(conn, now: datetime) -> dict[str, int]:
    """近 ALERT_DAYS 天、降噪後告警 ≥ ALERT_MIN 次的主機（'mk:<machine_key>' 或 'ip:<IP>' → 次數）。
    直接用第 3 線 alert_frequent.frequent_hosts（1.4「經常出事主機」同一支計算），不另寫計數規則。沒有告警表回空。"""
    import alert_frequent
    out: dict[str, int] = {}
    for g in alert_frequent.frequent_hosts(conn, days=ALERT_DAYS, min_count=ALERT_MIN, now=now):
        n = int(g.get("incidents") or 0)
        if g.get("machine_key"):
            out[f"mk:{g['machine_key']}"] = max(out.get(f"mk:{g['machine_key']}", 0), n)
        elif g.get("ip"):
            out[f"ip:{g['ip']}"] = max(out.get(f"ip:{g['ip']}", 0), n)
    return out


def owner_gaps(conn, now: datetime | None = None) -> dict:
    """負責人待補：Level 3、符合「磁碟偏高（disk_level.listed）／近 7 天降噪後告警 ≥5（alert_frequent）／這次要納管」任一，而且通知不到人（跟硬碟通知同一套對應，落到 SP）。"""
    import disk_level
    import disk_notice_shadow as dns
    import manage_state
    now = now or _now()
    ms = [m for m in machines(conn) if not m["vmware"]]
    states = _states(conn, ms)
    disk, disk_day = _disk_high(conn)
    alerts = _alert_counts(conn, now)
    memo: dict = {}
    rows = []
    for m in ms:
        why = []
        dpk = max((disk[ip] for ip in m["ips"] if ip in disk), default=None)
        if dpk is not None and disk_level.listed(dpk):
            why.append(f"磁碟偏高 {dpk:g}%")
        n_alert = alerts.get(f"mk:{m['machine_key']}", 0) or sum(alerts.get(f"ip:{ip}", 0) for ip in m["ips"])
        if n_alert >= ALERT_MIN:
            why.append(f"近 {ALERT_DAYS} 天告警 {n_alert} 次")
        if states.get(m["machine_key"]) != manage_state.ONBOARDED:
            why.append("這次要納管")
        if not why:
            continue
        target, src, note = dns.SP_NAME, dns.SRC_SP, "沒有 IP"
        for ip in m["ips"]:
            target, src, note = dns.resolve_target(conn, ip, memo)
            if src != dns.SRC_SP:
                break
        if src != dns.SRC_SP:
            continue
        rows.append({"machine_key": m["machine_key"], "serial": m["serial"], "hostname": m["hostname"],
                     "ip": "、".join(m["ips"]), "environment": m["environment"], "asset_name": m["asset_name"],
                     "api_id": m["api_id"], "why": "、".join(why), "disk_pct": dpk, "alerts": n_alert,
                     "to_onboard": "這次要納管" in why, "owner": m["owner"], "custodian": m["custodian"],
                     "user_name": m["user_name"], "usage_unit": m["usage_unit"], "gap": note or "沒有登記負責人",
                     "suggest": m["usage_unit"] or m["owner"] or "待確認"})
    # 預設排序：磁碟偏高、常告警的先派，其次要納管的
    rows.sort(key=lambda r: (-(r["disk_pct"] or 0) if r["disk_pct"] and disk_level.listed(r["disk_pct"]) else 0, -r["alerts"], r["hostname"].lower()))
    for i, r in enumerate(rows, 1):
        r["__no"] = i
    return {"rows": rows, "disk_day": disk_day, "alert_days": ALERT_DAYS, "alert_min": ALERT_MIN, "summary": {
        "total": len(rows), "disk": sum(1 for r in rows if r["disk_pct"] is not None and disk_level.listed(r["disk_pct"])),
        "alert": sum(1 for r in rows if r["alerts"] >= ALERT_MIN), "to_onboard": sum(1 for r in rows if r["to_onboard"]),
        "level3_machines": len(ms)}}
