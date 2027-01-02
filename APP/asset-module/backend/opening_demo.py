"""開盤尖峰示範（S06／WBS F4，2026-12-15）：真資料還沒來之前，讓 1.1 今日概況的「開盤尖峰 Top10」先用假主機看得到長相。

規格來源：NB 留言 WK7P3 第 4 點——開盤尖峰改由系統用 Aria 直連收盤後抓 ESXi 09:00～09:30 CPU，寫 opening_peak；收盤後出現 Top10。
真資料要等「每日 VMware 快照」（WBS F3）使用者同意才開，所以先用假資料把畫面與計算走通。

## 不混進真資料（CLAUDE.md「假資料不可混進真實盤點」）
  · 假資料**只活在記憶體**：每次呼叫開一個 sqlite :memory:，用**真的** opening_peak.parse_host → apply_batch → _day_summary／rows
    跑一遍（計算口徑跟真資料完全同一份），算完就丟。正式資料庫只多一個開關設定（app_settings），不寫任何 opening_* 表。
  · 主機一律叫 demo-esxi-NN、VM 叫 demo-vm-NNN、IP 用 10.99.x，範圍 demo-esxi-*；畫面標「示範」。
  · 只有「今天沒有真資料、也沒有上一筆真資料」時才附上（v2_today 只在那時呼叫）；真資料一到就自動不顯示。
  · Teams 開盤通知、verify_numbers 都讀 opening_peak.summary（真資料），不經過這裡，示範不會被送出去、不會被核對成真數字。
  · 關掉開關＝清除（沒有任何殘留資料要刪）。
"""
from __future__ import annotations

import copy
import functools
import json
import random
import sqlite3
from datetime import datetime, timedelta

import opening_peak as op

KEY = "opening_peak_demo"            # app_settings：{"on": bool, "by": 帳號, "at": 時間}
SCOPE = "demo-esxi-*"
SCOPE_LABEL = "示範（demo-esxi-*，假主機）"
HOSTS = 14
VMS_PER_HOST = 4
CAP_MHZ = 124800.0                   # 2 顆 × 24 核 × 2.6 GHz
# 每台開盤 CPU 的基準水位（%），由高到低；None＝Aria 沒回值（畫面要顯示「無資料」）
LEVELS = (91, 86, 82, 78, 74, 70, 66, 61, 55, 49, 42, 35, 28, None)
SHORT_HOST = 3                       # 第幾台只回 4 個點（畫面要標「點數不足」）
SYSTEMS = (("DEMO01", "【示範】下單系統", "【示範】交易資訊部"), ("DEMO02", "【示範】行情系統", "【示範】交易資訊部"),
           ("DEMO03", "【示範】帳務系統", "【示範】後台資訊部"))
BASE_DAYS = 5                        # 前幾個工作日也造一批，讓「近 N 日中位數」有東西看


def _read(conn) -> dict:
    try:
        r = conn.execute("SELECT value FROM app_settings WHERE key = ?", (KEY,)).fetchone()
        v = json.loads(r[0]) if r and r[0] else {}
    except (sqlite3.Error, ValueError, TypeError):
        return {"on": False, "by": None, "at": None}     # 設定讀不到＝當作沒開（不顯示假資料是安全的那一邊）
    return {"on": bool(v.get("on")), "by": v.get("by"), "at": v.get("at")} if isinstance(v, dict) else {"on": False, "by": None, "at": None}


def enabled(conn) -> bool:
    return _read(conn)["on"]


def has_real(conn) -> bool:
    """正式庫有沒有任何一批真的開盤尖峰（檢核 #1/#2：真資料一出現，示範就不再顯示，不靠管理員記得關）。
    讀不到（表不存在以外的錯誤）當作「有」：不顯示假資料是安全的那一邊。"""
    try:
        return conn.execute("SELECT 1 FROM opening_peak_batch LIMIT 1").fetchone() is not None
    except sqlite3.OperationalError as exc:
        return "no such table" not in str(exc)
    except sqlite3.Error:
        return True


def can_show(conn) -> bool:
    """開關開著、而且正式庫從來沒有真資料。"""
    return enabled(conn) and not has_real(conn)


def state(conn) -> dict:
    return _read(conn)


def save(conn, on: bool, by: str, now: datetime | None = None) -> dict:
    """開／關示範（呼叫端負責權限、稽核紀錄與 commit）。回改前與改後。"""
    before = _read(conn)
    if before["on"] == bool(on):
        return {"before": before, "after": before, "changed": False}      # 檢核 #4：狀態沒變不改寫、不記「開 → 開」
    after = {"on": bool(on), "by": by, "at": (now or op._now()).strftime("%Y-%m-%d %H:%M:%S")}
    conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (KEY, json.dumps(after, ensure_ascii=False)))
    return {"before": before, "after": after, "changed": True}


# ===================================================================== 造假資料（一台一檔，跟跳板機 aria_probe 的主機檔同形狀）
def _host_name(i: int) -> str:
    return f"demo-esxi-{i:02d}"


def _series(day: str, level: float | None, rnd: random.Random, step: float = 0.0, points: int | None = None, top: float = 100.0) -> dict:
    """08:30～10:00 每 5 分鐘一點（時段外的點 aggregate 會自己濾掉）；09:00～09:30 拉到 level 附近。"""
    a, _b = op.window_ms(day)
    t, v = [], []
    for k in range(-6, 12):                          # 08:30 起 18 點
        ts = a + k * 300_000
        if level is None:
            val = None
        else:
            in_win = 0 <= k < 6
            if points is not None and in_win and k >= points:
                continue                              # 只留前 N 點（點數不足）
            base = level if in_win else level * 0.55
            jit = rnd.uniform(-3.5, 3.5) if top == 100.0 else base * rnd.uniform(-0.05, 0.05)   # %：±3.5；MHz：±5%
            val = round(max(0.0, min(top, base + step + jit)), 2)
        t.append(ts)
        v.append(val)
    return {"t": t, "v": v}


def build_hosts(day: str, base_shift: float = 0.0) -> list[dict]:
    """那一天的假主機檔（parse_host 吃得下的形狀）。同一天結果固定（亂數種子＝日期）。"""
    rnd = random.Random(int(day.replace("-", "")))
    out = []
    for i, lv in enumerate(LEVELS, 1):
        level = None if lv is None else max(5.0, lv + base_shift)
        pts = 4 if i == SHORT_HOST else None
        cpu = _series(day, level, rnd, points=pts)
        peak = {"t": cpu["t"], "v": [None if x is None else round(min(100.0, x + rnd.uniform(1.5, 5.0)), 2) for x in cpu["v"]]}
        mem = _series(day, None if level is None else 55 + (i % 5) * 4, rnd)
        cap = {"t": cpu["t"], "v": [CAP_MHZ] * len(cpu["t"])}
        vms = []
        for k in range(1, VMS_PER_HOST + 1):
            share = (0.16 if k == 1 and (level or 0) >= 80 else 0.06) / k          # 前幾台熱主機的第一台 VM 超過 10%
            mhz = None if level is None else CAP_MHZ * share * (level / 100) * 1.6
            s = _series(day, mhz, rnd, top=CAP_MHZ)
            s["v"] = [None if x is None else round(x, 1) for x in s["v"]]
            vms.append({"name": f"demo-vm-{i:02d}{k}", "resource_id": f"demo-vm-{i:02d}{k}", **s})
        out.append({"name": _host_name(i), "resource_id": f"demo-host-{i:02d}",
                    "metrics": {"cpu|usage_average": cpu, "cpu|usage_average:max": peak, "mem|usage_average": mem,
                                "cpu|totalCapacity_average": cap},
                    "vms": vms})
    return out


def _prev_workdays(day: str, n: int) -> list[str]:
    d = datetime.strptime(day, "%Y-%m-%d")
    out = []
    while len(out) < n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            out.append(d.strftime("%Y-%m-%d"))
    return out


def simulate(day: str) -> sqlite3.Connection:
    """記憶體資料庫：當天＋前 5 個工作日各一批，全部走真的 parse_host → apply_batch。呼叫端用完要 close。"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("CREATE TABLE hardware (id INTEGER PRIMARY KEY, asset_serial TEXT, hostname TEXT, ip TEXT, api_id TEXT, asset_status TEXT, "
                 "asset_purpose TEXT, asset_name TEXT, usage_unit TEXT, custodian TEXT, user_name TEXT)")   # 空的：假主機一律「資產庫沒有這台」
    conn.execute("CREATE TABLE business_system (api_id TEXT, name TEXT, ap_department TEXT, sys_class TEXT, sys_class_override TEXT)")
    for a, n, u in SYSTEMS:
        conn.execute("INSERT INTO business_system (api_id, name, ap_department) VALUES (?, ?, ?)", (a, n, u))
    conn.execute("CREATE TABLE source_record (source TEXT, payload TEXT, resolved_hardware_id INTEGER, collected_at TEXT)")
    conn.execute("CREATE TABLE relay_import_unmatched (source TEXT NOT NULL, ident TEXT NOT NULL, name TEXT, reason TEXT, candidates INTEGER, "
                 "last_batch TEXT, first_seen TEXT, last_seen TEXT, PRIMARY KEY (source, ident))")
    conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?)", (op.SCOPE_LABELS_KEY, json.dumps({SCOPE: SCOPE_LABEL}, ensure_ascii=False)))
    op.ensure(conn)
    # 「VM 台數」與「應有台數」的獨立基準：假的 vCenter 匯入（每台 ESXi 上面跑哪些 VM），VM 掛假的業務系統（看得到 AP 聯絡長相）
    hid = 900_000                                   # 檢核 #6：假 VM 的 id 遠離正式資產的編號區間
    for i in range(1, HOSTS + 1):
        for k in range(1, VMS_PER_HOST + 1):
            hid += 1
            vm, ip = f"demo-vm-{i:02d}{k}", f"10.99.200.{i * 10 + k}"
            conn.execute("INSERT INTO hardware (id, asset_serial, hostname, ip, api_id, asset_status) VALUES (?, ?, ?, ?, ?, '使用中')",
                         (hid, f"DEMO-SN-{i:02d}{k}", vm, ip, SYSTEMS[i % len(SYSTEMS)][0]))
            conn.execute("INSERT INTO source_record (source, payload, resolved_hardware_id, collected_at) VALUES ('vcenter', ?, ?, ?)",
                         (json.dumps({"esxi_host": _host_name(i), "vm_name": vm, "hostname": vm, "ip": ip, "vi_sdk_server": "demo-vc"}),
                          hid, f"{day} 06:00:00"))
    days = list(reversed(_prev_workdays(day, BASE_DAYS))) + [day]
    for n, d in enumerate(days):
        shift = 0.0 if d == day else -6.0 + n                      # 之前幾天略低，讓「比中位數」有正有負
        hosts = [op.parse_host(h, d) for h in build_hosts(d, shift)]
        at = f"{d} 15:10:00"
        op.apply_batch(conn, f"demo_{d.replace('-', '')}", at, d, SCOPE, at, hosts, at, listed_total=len(hosts))
    return conn


def _no_links(rs: list[dict]) -> list[dict]:
    """假主機在資產庫不存在：連結全部拿掉（點了會進到不存在的主機履歷）。"""
    for r in rs:
        r["link"] = None
        for v in r.get("vms") or []:
            v["link"] = None
    return rs


def summary(now: datetime | None = None) -> dict:
    """跟 opening_peak.summary 狀態 ok 時同一個形狀，多 demo=True。同一天結果固定，算一次快取起來（檢核 #8）。"""
    return copy.deepcopy(_summary_day((now or op._now()).strftime("%Y-%m-%d")))


@functools.lru_cache(maxsize=4)
def _summary_day(day: str) -> dict:
    conn = simulate(day)
    try:
        b = conn.execute("SELECT * FROM opening_peak_batch WHERE day = ?", (day,)).fetchone()
        out = op._day_summary(conn, day, op.last_before(conn, day), b)
    finally:
        conn.close()
    _no_links(out["top"]["rows"])
    _no_links(out["vm"]["rows"])
    out["demo"] = True
    out["scope_label"] = SCOPE_LABEL
    return out


def rows(day: str) -> list[dict]:
    """「看全部」：跟真資料 /api/v2/opening 同一份計算（rows＋AP 聯絡）。"""
    return copy.deepcopy(_rows_day(day))


@functools.lru_cache(maxsize=4)
def _rows_day(day: str) -> list[dict]:
    conn = simulate(day)
    try:
        return _no_links(op.attach_contacts(conn, op.rows(conn, day)))
    finally:
        conn.close()
