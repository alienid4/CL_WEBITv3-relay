"""經常出事主機（戰情室 60 天項目第 3 線，2026-12-04）：從 WhatsUp 告警事件表（alert_event）統計近 N 天反覆出事的主機。

用途：預防中心的「反覆問題」清單＋第二批防火牆申請名單的依據（可匯出）。只讀 alert_event，不寫任何表、不連任何主機。

## 口徑

* 期間：最近 days 天（預設 7）內「開始」的告警事件（started_at ≥ 現在 − days 天）。
* 同一台：對得到資產用 machine_key；對不到用 IP；連 IP 都沒有用 WhatsUp 設備 ID（跟月報 month_summary 同一把）。
* 告警降噪（同一件事只算一次）：同一台的事件依開始時間排，**跟前一件重疊、或在前一件恢復後 MERGE_MIN 分鐘內又開始**
  ＝同一件事（例：同一分鐘十幾個程序監控一起亮；斷線恢復 3 分鐘又斷）。「次數」＝合併後的件數。
  還沒恢復的事件只用它的開始時間當結束（不把合併範圍拉到現在，長期未恢復的主機才不會把之後的告警全吃掉）；
  一件事從第一筆起超過 MAX_SPAN_H 小時，後面的另算一件（連鎖抖動不會無限合併）。
* 不算：WhatsUp 維護中（tier=maint）、監控明細讀取失敗（收集問題，不是設備故障）、人工回報「假告警」（verdict=false）。
* 經常出事＝合併後 ≥ min_n 次（預設 5）；前 10 名依次數、總分鐘、名稱排。
* 原因分類：依監控項目名稱關鍵字分 7 類（斷線／磁碟／CPU／記憶體／服務程序／網頁連接埠／其他）；一件事含多類就每類各算一次，
  所以「原因分布」加總可能大於件數（畫面註明）。

加總＝下鑽：每台的次數＝events(key) 回傳列裡不同 incident 編號的個數（verify_numbers 核）。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

DEFAULT_DAYS = 7
DEFAULT_MIN = 5
TOP_N = 10
MERGE_MIN = 10
MAX_SPAN_H = 24          # 連鎖抖動合併上限：一件事從第一筆開始超過這麼久，後面的另算一件
MAX_DAYS = 90
FMT = "%Y-%m-%d %H:%M:%S"

REASONS = (
    ("down", "斷線／無回應", ("ping", "(設備)", "(狀態未知)", "icmp", "down", "reachab", "heartbeat")),
    ("disk", "磁碟", ("disk", "磁碟", "space", "volume", "filesystem", "partition")),
    ("cpu", "CPU", ("cpu", "processor", "load")),
    ("mem", "記憶體", ("memory", "mem", "記憶體", "swap", "page")),
    ("svc", "服務／程序", (".exe", "service", "服務", "process", "程序", "daemon")),
    ("web", "網頁／連接埠", ("http", "web", "url", "port", "tcp", "ssl", "cert")),
)
REASON_LABEL = {k: lab for k, lab, _ in REASONS} | {"other": "其他"}


def reason_of(monitor: str | None) -> str:
    m = (monitor or "").lower()
    for k, _lab, words in REASONS:
        if any(w in m for w in words):
            return k
    return "other"


def _p(t) -> datetime | None:
    """台北時間字串；支援 'YYYY-MM-DD HH:MM:SS' 與 ISO 的 'T' 分隔。空字串、None、解析不了＝None。"""
    t = str(t or "").strip()
    if not t:
        return None
    try:
        return datetime.strptime(t[:19].replace("T", " "), FMT)
    except ValueError:
        return None


def _s(v) -> str:
    return str(v or "").strip()


def host_key(r) -> str:
    mk, ip = _s(r["machine_key"]), _s(r["ip"])
    if mk:
        return mk
    if ip:
        return "ip:" + ip
    return "wug:" + _s(r["wug_device_id"])


def _has(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='alert_event'").fetchone() is not None


def _now() -> datetime:
    import wug_alert
    return wug_alert._now()


def _check(days, min_n) -> tuple[int, int]:
    d = DEFAULT_DAYS if days in (None, "") else int(days)
    n = DEFAULT_MIN if min_n in (None, "") else int(min_n)
    if not 1 <= d <= MAX_DAYS:
        raise ValueError(f"天數要在 1～{MAX_DAYS}")
    if not 1 <= n <= 1000:
        raise ValueError("次數門檻要在 1～1000")
    return d, n


def load(conn, days=None, now: datetime | None = None) -> tuple[list, datetime, int]:
    """一次讀完期間內要算的事件（frequent／events 可共用同一份，前後數字不會因中途有新告警而對不上）。"""
    import wug_alert as wa
    d, _n = _check(days, None)
    now = now or _now()
    if not _has(conn):
        return [], now, d
    since = now - timedelta(days=d)
    # SQL 只用日期粗篩（started_at 索引可用；'T' 格式同一天也會進來），精確比對在 Python；開始時間解析不了的列直接丟掉，不當成現在
    sql = ("SELECT * FROM alert_event WHERE started_at >= ? AND COALESCE(tier, '') != 'maint' "
           "AND COALESCE(monitor, '') != ? AND COALESCE(verdict, '') != 'false'")
    rs = [(t, r) for r in conn.execute(sql, (since.strftime("%Y-%m-%d"), wa.MONREAD_MONITOR)) if (t := _p(r["started_at"])) is not None and t >= since]
    rs.sort(key=lambda x: (x[0], x[1]["id"]))
    return [r for _t, r in rs], now, d


def _incidents(rows: list, now: datetime) -> list[list]:
    """同一台的事件（已依開始時間排）→ 合併成「件」：重疊或前一件恢復後 MERGE_MIN 分內又開始＝同一件。
    未恢復的事件結束時間＝開始時間（不延展到現在）；結束早於開始的夾成開始；一件事跨超過 MAX_SPAN_H 小時就另起一件。"""
    out: list[list] = []
    end: datetime | None = None
    first: datetime | None = None
    for r in rows:
        st = _p(r["started_at"]) or now
        en = max(st, _p(r["ended_at"]) or st)
        if out and end is not None and first is not None and st <= end + timedelta(minutes=MERGE_MIN) \
                and st - first <= timedelta(hours=MAX_SPAN_H):
            out[-1].append(r)
            end = max(end, en)
        else:
            out.append([r])
            end, first = en, st
    return out


def frequent(conn, days=None, min_n=None, now: datetime | None = None, rows: list | None = None) -> dict:
    """rows＝load() 讀好的同一份（verify_numbers 用）；沒給就自己讀。"""
    d, n = _check(days, min_n)
    now = now or _now()
    since = (now - timedelta(days=d)).strftime(FMT)
    base = {"days": d, "min": n, "since": since, "generated_at": now.strftime(FMT), "merge_min": MERGE_MIN, "top_n": TOP_N}
    if not _has(conn):
        return {**base, "known": False, "hosts": [], "over": 0, "events": 0, "incidents": 0, "reasons": []}
    if rows is None:
        rows = load(conn, d, now)[0]
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(host_key(r), []).append(r)
    hosts, all_ev, all_inc = [], 0, 0
    for k, rs in by.items():
        incs = _incidents(rs, now)
        all_ev += len(rs)
        all_inc += len(incs)
        if len(incs) < n:
            continue
        reasons: dict[str, int] = {}
        for inc in incs:
            for rk in {reason_of(x["monitor"]) for x in inc}:
                reasons[rk] = reasons.get(rk, 0) + 1
        last = rs[-1]
        who = next((x for x in (last["hostname"], last["device_name"], last["wug_host"], last["ip"]) if x), str(last["wug_device_id"]))
        mons: dict[str, int] = {}
        for x in rs:
            mons[_s(x["monitor"]) or "—"] = mons.get(_s(x["monitor"]) or "—", 0) + 1
        top_mon = max(mons.items(), key=lambda kv: (kv[1], kv[0]))[0]
        rlist = sorted(reasons.items(), key=lambda kv: (-kv[1], kv[0]))
        hosts.append({
            "key": k, "who": who, "hostname": last["hostname"], "ip": last["ip"], "machine_key": last["machine_key"],
            "wug_device_id": str(last["wug_device_id"]), "api_id": last["api_id"], "system_name": last["system_name"],
            "sys_class": last["sys_class"], "environment": last["environment"], "owner": last["owner"], "department": last["department"],
            "incidents": len(incs), "events": len(rs), "open": sum(1 for x in rs if not _s(x["ended_at"])),
            "minutes": sum(int(x["duration_min"] or 0) for x in rs),
            "reasons": [{"k": rk, "label": REASON_LABEL[rk], "n": c} for rk, c in rlist],
            "reason_keys": [rk for rk, _c in rlist],
            "reason_text": "、".join(f"{REASON_LABEL[rk]} {c}" for rk, c in rlist),
            "main_reason": REASON_LABEL[rlist[0][0]] if rlist else "—",
            "top_monitor": top_mon, "first_at": rs[0]["started_at"], "last_at": rs[-1]["started_at"],
            "matched": bool(last["machine_key"]),
        })
    hosts.sort(key=lambda h: (-h["incidents"], -h["minutes"], str(h["who"])))
    dist: dict[str, dict] = {}
    for i, h in enumerate(hosts, 1):
        h["__no"] = i
        h["rank"] = i
        h["top"] = i <= TOP_N
        for r in h["reasons"]:
            g = dist.setdefault(r["k"], {"k": r["k"], "label": r["label"], "n": 0, "hosts": 0})
            g["n"] += r["n"]
            g["hosts"] += 1
    reasons = sorted(dist.values(), key=lambda g: (-g["n"], g["k"]))
    for i, g in enumerate(reasons, 1):
        g["__no"] = i
    return {**base, "known": True, "hosts": hosts, "over": len(hosts), "events": all_ev, "incidents": all_inc, "reasons": reasons}


def events(conn, key: str, days=None, now: datetime | None = None, rows: list | None = None) -> dict:
    """下鑽：這一台在期間內的每一筆原始事件，標上合併後屬於第幾件（incident）。不同 incident 的個數＝清單上的次數。"""
    import wug_alert as wa
    d, _n = _check(days, None)
    now = now or _now()
    key = (key or "").strip()
    if not key:
        raise ValueError("要指定主機")
    if not _has(conn):
        return {"key": key, "days": d, "rows": [], "incidents": 0}
    if rows is None:
        rows = load(conn, d, now)[0]
    out = []
    incs = _incidents([r for r in rows if host_key(r) == key], now)
    for i, inc in enumerate(incs, 1):
        for r in inc:
            x = wa._row(r)
            x["incident"] = i
            x["reason"] = REASON_LABEL[reason_of(r["monitor"])]
            out.append(x)
    out.sort(key=lambda x: (str(x["started_at"]), x["id"]), reverse=True)
    for i, x in enumerate(out, 1):
        x["__no"] = i
    return {"key": key, "days": d, "rows": out, "incidents": len(incs)}


def frequent_hosts(conn, days: int = DEFAULT_DAYS, min_count: int = DEFAULT_MIN, now: datetime | None = None) -> list[dict]:
    """給其他模組重用（例：補負責人清單）：近 days 天、降噪後 ≥ min_count 次的主機，依次數排好。
    每台 dict：key、who、hostname、ip、machine_key、api_id、system_name、owner、incidents、events、main_reason、reason_text、rank、top。
    跟 1.4「經常出事主機」頁同一支計算，不要另寫一套規則。"""
    return frequent(conn, days, min_count, now=now)["hosts"]
