"""戰情室第 3 線（2026-12-04）：經常出事主機（降噪、門檻、下鑽＝次數）＋追蹤到結案（系統再檢查、觀察中、逾期工作日、時效、復發、通知預設關）。"""
from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import alert_frequent  # noqa: E402
import track_ack  # noqa: E402
import track_follow  # noqa: E402
import wug_alert  # noqa: E402

FMT = "%Y-%m-%d %H:%M:%S"


def _conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT)")
    return c


# ── 經常出事主機 ────────────────────────────────────────────────────────
def _ev(c, dev, mon, st: datetime, en: datetime | None, mk=None, ip="10.99.0.1", tier="red", verdict=None, host="h1"):
    c.execute("INSERT INTO alert_event (wug_device_id, monitor, device_name, ip, machine_key, hostname, tier, started_at, ended_at, last_seen, "
              "duration_min, verdict, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
              (dev, mon, host, ip, mk, host, tier, st.strftime(FMT), en.strftime(FMT) if en else None, (en or st).strftime(FMT),
               int(((en or st) - st).total_seconds() // 60), verdict, st.strftime(FMT)))


NOW = datetime(2026, 12, 4, 12, 0)


def _wug():
    c = _conn()
    wug_alert.ensure(c)
    return c


def test_同一分鐘多個監控與短時間重複_降噪成一件():
    c = _wug()
    t = NOW - timedelta(days=1)
    for m in ("A.exe", "B.exe", "C.exe"):                    # 同一分鐘一起亮＝一件
        _ev(c, "1", m, t, t + timedelta(minutes=5), mk="mk1")
    _ev(c, "1", "Ping", t + timedelta(minutes=12), t + timedelta(minutes=15), mk="mk1")   # 恢復後 7 分又斷＝同一件
    _ev(c, "1", "Ping", t + timedelta(hours=3), t + timedelta(hours=3, minutes=2), mk="mk1")  # 隔很久＝另一件
    out = alert_frequent.frequent(c, 7, 1, now=NOW)
    h = out["hosts"][0]
    assert h["incidents"] == 2 and h["events"] == 5
    d = alert_frequent.events(c, "mk1", 7, now=NOW)
    assert len({r["incident"] for r in d["rows"]}) == h["incidents"] == d["incidents"]     # 加總＝下鑽


def test_門檻_排除維護假告警與期間外_前10名():
    c = _wug()
    for i in range(12):                                     # 12 台，各 i+1 次
        for k in range(i + 1):
            st = NOW - timedelta(hours=2 * k + 1)
            _ev(c, str(i), "Ping", st, st + timedelta(minutes=1), ip=f"10.99.1.{i}", host=f"h{i}")
    _ev(c, "x", "Ping", NOW - timedelta(days=1), None, ip="10.99.2.1", tier="maint")
    _ev(c, "y", "Ping", NOW - timedelta(days=1), None, ip="10.99.2.2", verdict="false")
    _ev(c, "z", "Ping", NOW - timedelta(days=9), None, ip="10.99.2.3")
    out = alert_frequent.frequent(c, 7, 5, now=NOW)
    assert out["over"] == 8                                  # 5..12 次
    assert [h["incidents"] for h in out["hosts"]][:3] == [12, 11, 10]
    assert sum(1 for h in out["hosts"] if h["top"]) == 8
    assert sum(1 for h in alert_frequent.frequent(c, 7, 1, now=NOW)["hosts"] if h["top"]) == 10
    assert all(h["key"].startswith("ip:") for h in out["hosts"])
    assert out["reasons"][0]["label"] == "斷線／無回應"


@pytest.mark.parametrize("mon,want", [("Ping", "down"), ("C: Disk Space", "disk"), ("CPU Utilization", "cpu"), ("Memory", "mem"),
                                      ("SQLAgent.exe", "svc"), ("HTTP Content", "web"), ("Something", "other")])
def test_原因分類(mon, want):
    assert alert_frequent.reason_of(mon) == want


def test_參數檢查():
    with pytest.raises(ValueError):
        alert_frequent.frequent(_wug(), 0, 5, now=NOW)
    with pytest.raises(ValueError):
        alert_frequent.events(_wug(), "", 7, now=NOW)
    assert alert_frequent.frequent(_conn(), 7, 5, now=NOW)["known"] is False


# ── 追蹤：系統再檢查才結案 ───────────────────────────────────────────────
def test_待再檢查_等滿時間_還在就退回_不見了就結案():
    c = _conn()
    t0 = datetime(2026, 12, 4, 10, 0)
    track_ack.mark(c, "hardware:a", "alice", None, None, now=t0, mode="verify")
    track_ack.mark(c, "hardware:b", "alice", None, None, now=t0, mode="verify")
    assert track_ack.active(c, t0)["hardware:a"]["mode"] == "verify"
    r = track_ack.recheck(c, {"hardware:a", "hardware:b"}, t0 + timedelta(minutes=10))     # 還沒等滿
    assert r == {"green": [], "still": []}
    r = track_ack.recheck(c, {"hardware:a"}, t0 + timedelta(minutes=40))
    assert r == {"green": ["hardware:b"], "still": ["hardware:a"]}
    assert track_ack.active(c, t0) == {}
    assert "hardware:a" in track_ack.still_red(c, now=t0 + timedelta(hours=1))
    assert "hardware:b" not in track_ack.still_red(c, now=t0 + timedelta(hours=1))


def test_觀察中_期間內不退回_到期還在才退回():
    c = _conn()
    t0 = datetime(2026, 12, 4, 10, 0)
    track_ack.mark(c, "spof:x", "bob", "等重開機", 3, now=t0, mode="observe")
    assert track_ack.recheck(c, {"spof:x"}, t0 + timedelta(days=2))["still"] == []
    assert track_ack.recheck(c, {"spof:x"}, t0 + timedelta(days=3))["still"] == ["spof:x"]


def test_現在再檢查只動指定那一項():
    c = _conn()
    t0 = datetime(2026, 12, 4, 10, 0)
    track_ack.mark(c, "hardware:a", "alice", None, None, now=t0, mode="verify")
    track_ack.mark(c, "hardware:b", "alice", None, None, now=t0, mode="verify")
    r = track_ack.recheck(c, {"hardware:a", "hardware:b"}, t0, wait=False, only="hardware:a")
    assert r["still"] == ["hardware:a"] and "hardware:b" in track_ack.active(c, t0)


def test_處理方式不合法擋下():
    with pytest.raises(ValueError):
        track_ack.mark(_conn(), "hardware:a", "alice", mode="close")


# ── 逾期工作日、時間軸、時效、復發 ─────────────────────────────────────────
def test_工作日期限跳過週末與休市日():
    fri = datetime(2026, 12, 4, 9, 0)                        # 週五
    assert track_follow.deadline(fri, 2, set()) == datetime(2026, 12, 8, 9, 0)              # 週二
    assert track_follow.deadline(fri, 2, {"2026-12-07"}) == datetime(2026, 12, 9, 9, 0)


def _rows(*ids, level="高"):
    return [{"id": i, "cat": "hardware", "cat_label": "硬體異常", "level": level, "target": i} for i in ids]


def test_時間軸_逾期升級_通知預設關閉_結案與復發():
    c = _conn()
    t0 = datetime(2026, 12, 1, 9, 0)                          # 週二
    track_follow.sync(c, _rows("hardware:a", "hardware:b"), t0)
    acks = {}
    out = _rows("hardware:a", "hardware:b")
    info = track_follow.annotate(c, out, acks, t0 + timedelta(days=1))
    assert info["overdue"] == 0 and info["escalate_enabled"] is False
    later = datetime(2026, 12, 3, 10, 0)                     # 週四，已過 2 個工作日
    track_ack.mark(c, "hardware:b", "alice", None, 7, now=later, mode="observe")       # 觀察中的不算逾期
    r = track_follow.sync(c, _rows("hardware:a", "hardware:b"), later)
    assert r["escalated"] == 1 and r["notice"] == "off"       # 通知預設關閉：只標記不送
    assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='teams_notify_delivery'").fetchone()[0] == 0
    out = _rows("hardware:a", "hardware:b")
    info = track_follow.annotate(c, out, track_ack.active(c, later), later)
    assert [x["overdue"] for x in out] == [True, False] and info["overdue"] == 1
    # 第二次 sync 不重複升級
    assert track_follow.sync(c, _rows("hardware:a", "hardware:b"), later + timedelta(hours=1))["escalated"] == 0
    # a 轉綠 → 結案記時效
    t2 = datetime(2026, 12, 4, 9, 0)
    track_follow.sync(c, _rows("hardware:b"), t2)
    st = track_follow.stats(c, 30, now=t2)
    assert st["total"]["closed"] == 1 and st["total"]["escalated"] == 1 and st["closed"][0]["hours"] == 72.0
    assert st["closed"][0]["in_time"] is False
    # a 又出現 → 復發
    track_follow.sync(c, _rows("hardware:a", "hardware:b"), t2 + timedelta(days=1))
    st = track_follow.stats(c, 30, now=t2 + timedelta(days=1))
    assert st["total"]["reopened"] == 1 and st["total"]["recur_pct"] == 100
    f = c.execute("SELECT * FROM track_follow WHERE item='hardware:a'").fetchone()
    assert f["open"] == 1 and f["reopen_count"] == 1 and f["escalated_at"] is None


def test_處理後再檢查轉綠記在結案方式():
    c = _conn()
    t0 = datetime(2026, 12, 1, 9, 0)
    track_follow.sync(c, _rows("hardware:a"), t0)
    track_ack.mark(c, "hardware:a", "alice", None, None, now=t0 + timedelta(hours=1), mode="verify")
    track_follow.sync(c, [], t0 + timedelta(hours=2))
    st = track_follow.stats(c, 30, now=t0 + timedelta(hours=2))
    assert st["closed"][0]["via"] == "處理後再檢查轉綠" and st["total"]["verified"] == 1


def test_設定驗證與存讀():
    c = _conn()
    assert track_follow.load_settings(c) == track_follow.DEFAULTS
    with pytest.raises(ValueError):
        track_follow.validate({"workdays": 0})
    track_follow.save_settings(c, {"enabled": True, "workdays": 3, "supervisor": "王科長"})
    assert track_follow.load_settings(c) == {"enabled": True, "workdays": 3, "supervisor": "王科長"}


def test_第一次同步用歷史快照補第一次出現():
    c = _conn()
    c.execute("CREATE TABLE track_snapshot (id INTEGER PRIMARY KEY, taken_at TEXT, day TEXT, kind TEXT, items INTEGER)")
    c.execute("CREATE TABLE track_snapshot_item (snapshot_id INTEGER, item TEXT, cat TEXT, cat_label TEXT, level TEXT, target TEXT, ip TEXT, detail TEXT, link TEXT)")
    c.execute("INSERT INTO track_snapshot VALUES (1, '2026-11-20 09:00:00', '2026-11-20', 'hourly', 1)")
    c.execute("INSERT INTO track_snapshot_item (snapshot_id, item) VALUES (1, 'hardware:a')")
    track_follow.sync(c, _rows("hardware:a", "hardware:b"), datetime(2026, 12, 4, 9, 0))
    got = {r["item"]: r["first_seen"] for r in c.execute("SELECT item, first_seen FROM track_follow")}
    assert got == {"hardware:a": "2026-11-20 09:00:00", "hardware:b": "2026-12-04 09:00:00"}


def test_可重用函式_frequent_hosts_同一份計算():
    c = _wug()
    for k in range(6):
        st = NOW - timedelta(hours=3 * k + 1)
        _ev(c, "9", "Ping", st, st + timedelta(minutes=1), mk="mk9")
    hs = alert_frequent.frequent_hosts(c, 7, 5, now=NOW)
    assert [(h["key"], h["incidents"]) for h in hs] == [("mk9", 6)] == [(h["key"], h["incidents"]) for h in alert_frequent.frequent(c, 7, 5, now=NOW)["hosts"]]


# ── 2026-12-04 Antigravity 審查退回 10 點的回歸 ───────────────────────────
def test_未恢復事件不延展合併範圍_長期未恢復的主機不漏列():
    c = _wug()
    _ev(c, "1", "Ping", NOW - timedelta(days=5), None, mk="mkA")            # 5 天前斷、一直沒恢復
    for k in range(5):                                                       # 之後每天一次別的告警
        st = NOW - timedelta(days=4 - k, hours=1)
        _ev(c, "1", "C: Disk Space", st, st + timedelta(minutes=5), mk="mkA")
    assert alert_frequent.frequent(c, 7, 5, now=NOW)["hosts"][0]["incidents"] == 6


def test_連鎖抖動合併有上限_ISO時間與空字串結束():
    c = _wug()
    t = NOW - timedelta(days=3)
    for k in range(60):                                                      # 每 9 分鐘抖一次、連續 9 小時多＝一件
        st = t + timedelta(minutes=9 * k)
        _ev(c, "1", "Ping", st, st + timedelta(minutes=1), mk="mkB")
    assert alert_frequent.frequent(c, 7, 1, now=NOW)["hosts"][0]["incidents"] == 1
    for k in range(200):                                                     # 抖 30 小時＝超過 24 小時上限，拆成 2 件
        st = t + timedelta(minutes=9 * (60 + k))
        _ev(c, "1", "Ping", st, st + timedelta(minutes=1), mk="mkB")
    assert alert_frequent.frequent(c, 7, 1, now=NOW)["hosts"][0]["incidents"] == 2
    c2 = _wug()
    c2.execute("INSERT INTO alert_event (wug_device_id, monitor, ip, machine_key, tier, started_at, ended_at, last_seen, created_at) "
               "VALUES ('9', 'Ping', ' 10.99.3.3 ', NULL, 'red', '2026-12-03T10:00:00', '', '2026-12-03T10:00:00', '2026-12-03T10:00:00')")
    h = alert_frequent.frequent(c2, 7, 1, now=NOW)["hosts"][0]
    assert h["key"] == "ip:10.99.3.3" and h["open"] == 1
    assert alert_frequent.events(c2, " ip:10.99.3.3 ", 7, now=NOW)["incidents"] == 1


def test_同一份讀取_frequent與events用同一批():
    c = _wug()
    for k in range(5):
        st = NOW - timedelta(hours=3 * k + 1)
        _ev(c, "1", "Ping", st, st + timedelta(minutes=1), mk="mkC")
    rows, now, d = alert_frequent.load(c, 7, NOW)
    fq = alert_frequent.frequent(c, d, 5, now=now, rows=rows)
    _ev(c, "1", "Ping", NOW - timedelta(minutes=30), None, mk="mkC")       # 中途寫進新告警
    assert alert_frequent.events(c, "mkC", d, now=now, rows=rows)["incidents"] == fq["hosts"][0]["incidents"] == 5


def test_舊紀錄mode空白不回頭改寫_預設verify():
    c = _conn()
    t0 = datetime(2026, 11, 1, 10, 0)
    track_ack.ensure(c)
    c.execute("INSERT INTO track_ack (item, acked_by, acked_at, until) VALUES ('spof:old', 'bob', '2026-11-01 10:00:00', '2026-11-08')")
    assert track_ack.recheck(c, set(), datetime(2026, 12, 4, 10, 0)) == {"green": [], "still": []}
    r = c.execute("SELECT cleared_at, result FROM track_ack WHERE item='spof:old'").fetchone()
    assert r["cleared_at"] is None and r["result"] is None
    assert track_ack.mark(c, "hardware:z", "alice", now=t0)["mode"] == "verify"
    track_ack.ensure(c)                                                      # 重複執行不炸
    assert track_ack.still_red(c, now=datetime(2026, 12, 4)) == {}


def test_來源算不出來的類別不結案_不判轉綠():
    c = _conn()
    t0 = datetime(2026, 12, 1, 9, 0)
    track_follow.sync(c, _rows("hardware:a"), t0)
    track_ack.mark(c, "hardware:a", "alice", now=t0, mode="verify")
    r = track_follow.sync(c, [], t0 + timedelta(hours=2), hold={"hardware"})
    assert r["closed"] == 0 and r["green"] == 0
    assert c.execute("SELECT open FROM track_follow WHERE item='hardware:a'").fetchone()[0] == 1
    assert "hardware:a" in track_ack.active(c, t0 + timedelta(hours=2))


def test_現在再檢查轉綠後_排程結案記成處理後再檢查():
    c = _conn()
    t0 = datetime(2026, 12, 1, 9, 0)
    track_follow.sync(c, _rows("hardware:a"), t0)
    track_ack.mark(c, "hardware:a", "alice", now=t0 + timedelta(hours=1), mode="verify")
    assert track_ack.recheck(c, set(), t0 + timedelta(hours=1), wait=False, only="hardware:a")["green"] == ["hardware:a"]
    track_follow.sync(c, [], t0 + timedelta(hours=2))
    assert track_follow.stats(c, 30, now=t0 + timedelta(hours=2))["closed"][0]["via"] == "處理後再檢查轉綠"


def test_首跑回補用最後一次沒出現之後_首跑不升級_復發率不超過100():
    c = _conn()
    c.execute("CREATE TABLE track_snapshot (id INTEGER PRIMARY KEY, taken_at TEXT, day TEXT, kind TEXT, items INTEGER)")
    c.execute("CREATE TABLE track_snapshot_item (snapshot_id INTEGER, item TEXT, cat TEXT, cat_label TEXT, level TEXT, target TEXT, ip TEXT, detail TEXT, link TEXT)")
    for sid, at, has in ((1, "2026-09-01 09:00:00", True), (2, "2026-11-30 09:00:00", False), (3, "2026-12-03 09:00:00", True)):
        c.execute("INSERT INTO track_snapshot VALUES (?, ?, ?, 'hourly', 1)", (sid, at, at[:10]))
        if has:
            c.execute("INSERT INTO track_snapshot_item (snapshot_id, item) VALUES (?, 'hardware:a')", (sid,))
    r = track_follow.sync(c, _rows("hardware:a"), datetime(2026, 12, 10, 9, 0))
    assert r["baseline"] == 1 and r["escalated"] == 0                       # 首跑已逾期＝基線，不算升級、不通知
    assert c.execute("SELECT first_seen FROM track_follow").fetchone()[0] == "2026-12-03 09:00:00"
    t = datetime(2026, 12, 10, 10, 0)
    for k in range(3):                                                       # 結案、復發 3 次
        track_follow.sync(c, [], t + timedelta(hours=2 * k))
        track_follow.sync(c, _rows("hardware:a"), t + timedelta(hours=2 * k + 1))
    st = track_follow.stats(c, 30, now=t + timedelta(hours=8))
    assert st["total"]["closed"] == 3 and st["total"]["reopened"] == 3 and st["total"]["recur_pct"] == 100


# ── 複審 5 點 ──────────────────────────────────────────────────────────
def test_首跑已逾期的舊積案標基線_之後不一次全升級():
    c = _conn()
    c.execute("CREATE TABLE track_snapshot (id INTEGER PRIMARY KEY, taken_at TEXT, day TEXT, kind TEXT, items INTEGER)")
    c.execute("CREATE TABLE track_snapshot_item (snapshot_id INTEGER, item TEXT, cat TEXT, cat_label TEXT, level TEXT, target TEXT, ip TEXT, detail TEXT, link TEXT)")
    c.execute("INSERT INTO track_snapshot VALUES (1, '2026-11-20 09:00:00', '2026-11-20', 'hourly', 1)")
    c.execute("INSERT INTO track_snapshot_item (snapshot_id, item) VALUES (1, 'hardware:old')")
    t0 = datetime(2026, 12, 7, 9, 0)                                         # 週一
    r = track_follow.sync(c, _rows("hardware:old", "hardware:new"), t0)
    assert r["escalated"] == 0 and r["baseline"] == 1
    assert c.execute("SELECT esc_notice FROM track_follow WHERE item='hardware:old'").fetchone()[0] == "baseline"
    assert track_follow.sync(c, _rows("hardware:old", "hardware:new"), t0 + timedelta(hours=1))["escalated"] == 0
    r = track_follow.sync(c, _rows("hardware:old", "hardware:new"), datetime(2026, 12, 9, 10, 0))   # new 滿 2 工作日
    assert r["escalated"] == 1 and r["notice"] == "off"


def test_hold類別不升級():
    c = _conn()
    t0 = datetime(2026, 12, 1, 9, 0)
    track_follow.sync(c, _rows("hardware:a"), t0)
    assert track_follow.sync(c, _rows("hardware:a"), datetime(2026, 12, 4, 9, 0), hold={"hardware"})["escalated"] == 0
    assert track_follow.sync(c, _rows("hardware:a"), datetime(2026, 12, 4, 10, 0))["escalated"] == 1


@pytest.mark.parametrize("case,want", [("green_later", "處理後再檢查轉綠"), ("still_then_gone", "再檢查未轉綠，之後自行消失"),
                                       ("pending", "有標處理、沒等再檢查"), ("none", "自行消失（沒有標處理）")])
def test_結案方式四種分開判(case, want):
    c = _conn()
    t0 = datetime(2026, 12, 1, 9, 0)
    track_follow.sync(c, _rows("hardware:a"), t0)
    if case == "green_later":                                               # 出現前就標了，出現後才被判轉綠
        track_ack.mark(c, "hardware:a", "alice", days=7, now=t0 - timedelta(hours=1), mode="observe")
        track_ack.recheck(c, set(), t0 + timedelta(hours=1))
    elif case == "still_then_gone":
        track_ack.mark(c, "hardware:a", "alice", now=t0, mode="verify")
        track_ack.recheck(c, {"hardware:a"}, t0 + timedelta(hours=1))
    elif case == "pending":
        track_ack.mark(c, "hardware:a", "alice", now=t0, mode="verify")
        track_ack.clear(c, "hardware:a", "alice", now=t0 + timedelta(minutes=5))
    track_follow.sync(c, [], t0 + timedelta(hours=2))
    assert track_follow.stats(c, 30, now=t0 + timedelta(hours=2))["closed"][0]["via"] == want


def test_load_開始時間壞掉的列丟掉_不當成現在():
    c = _wug()
    _ev(c, "1", "Ping", NOW - timedelta(days=1), None, mk="mkD")
    c.execute("INSERT INTO alert_event (wug_device_id, monitor, machine_key, tier, started_at, last_seen, created_at) "
              "VALUES ('1', 'Disk', 'mkD', 'red', '2026-12-04 亂碼', 'x', 'x')")
    rows, _n, _d = alert_frequent.load(c, 7, NOW)
    assert len(rows) == 1



# ── 最後一輪複審 4 點 ──────────────────────────────────────────────────
def test_基線不算升級_結案不記曾升級_畫面不標升級():
    c = _conn()
    c.execute("CREATE TABLE track_snapshot (id INTEGER PRIMARY KEY, taken_at TEXT, day TEXT, kind TEXT, items INTEGER)")
    c.execute("CREATE TABLE track_snapshot_item (snapshot_id INTEGER, item TEXT, cat TEXT, cat_label TEXT, level TEXT, target TEXT, ip TEXT, detail TEXT, link TEXT)")
    c.execute("INSERT INTO track_snapshot VALUES (1, '2026-11-20 09:00:00', '2026-11-20', 'hourly', 1)")
    c.execute("INSERT INTO track_snapshot_item (snapshot_id, item) VALUES (1, 'hardware:old')")
    t0 = datetime(2026, 12, 7, 9, 0)
    track_ack.mark(c, "hardware:old", "alice", days=7, now=t0 - timedelta(hours=1), mode="observe")   # 觀察中也要標基線
    track_follow.sync(c, _rows("hardware:old"), t0, hold={"hardware"})                               # hold 也要標基線
    assert c.execute("SELECT esc_notice FROM track_follow").fetchone()[0] == "baseline"
    out = _rows("hardware:old")
    track_follow.annotate(c, out, {}, t0)
    assert out[0]["escalated_at"] is None and out[0]["baseline"] is True
    track_follow.sync(c, [], t0 + timedelta(hours=1))
    st = track_follow.stats(c, 30, now=t0 + timedelta(hours=1))
    assert st["total"]["closed"] == 1 and st["total"]["escalated"] == 0


def test_舊版寫的基線結案紀錄_ensure補正():
    c = _conn()
    track_follow.ensure(c)
    c.execute("INSERT INTO track_follow (item, first_seen, last_seen, open, closed_at, escalated_at, esc_notice) "
              "VALUES ('hardware:x', '2026-11-01 09:00:00', '2026-12-05 09:00:00', 0, '2026-12-05 10:00:00', '2026-12-04 23:00:00', 'baseline')")
    c.execute("INSERT INTO track_follow_log (item, kind, first_seen, at, hours, via, escalated) "
              "VALUES ('hardware:x', 'closed', '2026-11-01 09:00:00', '2026-12-05 10:00:00', 1, '自行消失（沒有標處理）', 1)")
    track_follow.ensure(c)
    assert c.execute("SELECT escalated FROM track_follow_log").fetchone()[0] == 0


def test_通知從關改開_先補標基線_不洗版():
    c = _conn()
    t0 = datetime(2026, 12, 1, 9, 0)
    track_follow.sync(c, _rows("hardware:a"), t0)
    c.execute("UPDATE track_follow SET first_seen='2026-11-01 09:00:00'")                     # 舊版首跑沒補標的積案
    cfg = track_follow.save_settings(c, {"enabled": True}, now=datetime(2026, 12, 4, 9, 0))
    assert cfg["baseline_marked"] == 1 and "baseline_marked" not in track_follow.load_settings(c)
    assert track_follow.sync(c, _rows("hardware:a"), datetime(2026, 12, 4, 10, 0))["escalated"] == 0


def test_closed_via_舊庫缺result_at退回只比acked_at():
    c = _conn()
    c.execute("CREATE TABLE track_ack (id INTEGER PRIMARY KEY, item TEXT, cat TEXT, target TEXT, note TEXT, acked_by TEXT, acked_at TEXT, "
              "until TEXT, cleared_by TEXT, cleared_at TEXT, mode TEXT, result TEXT)")
    c.execute("INSERT INTO track_ack (item, acked_by, acked_at, until) VALUES ('hardware:a', 'bob', '2026-12-01 10:00:00', '2026-12-08')")
    a, via = track_follow._closed_via(c, "hardware:a", "2026-12-01 09:00:00")
    assert via == track_follow.VIA_UNVERIFIED and a["acked_by"] == "bob"


def test_時效統計_結案方式GROUP_BY加總等於結案數():
    c = _conn()
    t0 = datetime(2026, 12, 1, 9, 0)
    track_follow.sync(c, _rows("hardware:a", "hardware:b", "hardware:c"), t0)
    track_ack.mark(c, "hardware:a", "alice", now=t0, mode="verify")
    track_ack.mark(c, "hardware:b", "alice", now=t0, mode="verify")
    track_ack.recheck(c, {"hardware:a", "hardware:b", "hardware:c"}, t0 + timedelta(hours=1))   # 兩件 still
    track_ack.mark(c, "hardware:a", "alice", now=t0 + timedelta(hours=1, minutes=5), mode="verify")
    track_follow.sync(c, [], t0 + timedelta(hours=3))
    t = track_follow.stats(c, 30, now=t0 + timedelta(hours=3))["total"]
    vias = {v["via"]: v["n"] for v in t["via"]}
    assert sum(vias.values()) == t["closed"] == 3
    assert vias == {track_follow.VIA_VERIFIED: 1, track_follow.VIA_STILL_THEN_GONE: 1, track_follow.VIA_SELF: 1}
    assert t["verified"] == 1
