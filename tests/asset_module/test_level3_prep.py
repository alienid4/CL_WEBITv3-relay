"""Level 3 首批納管準備（level3_prep.py）＋掃不到網段的 Level 3 篩選，2.078.0。

釘住：Level 3 判定（H3／第三類、退役不算、同一台任一筆現役是 H3 就算）、VMware 不列進要申請與驗收、
防火牆清單的「要申請」判定與埠、驗收四關（網路／帳號／金鑰／資料）的通過／不通／未驗／不適用、
負責人待補（通知得到人的不列、要納管的列、理由）、scan_gaps 每段 Level 3 台數＝子集與 level3 篩選、
告警次數走 alert_frequent.frequent_hosts（1.4 同一支）。範例 IP 只用 10.99.x。
"""
import gzip
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import level3_prep as L  # noqa: E402
import relay_import  # noqa: E402
import ad_import  # noqa: E402

TPE = timezone(timedelta(hours=8))
D0 = "2026-11-21"
NOW = datetime(2026, 11, 21, 8, 0)


@pytest.fixture()
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    relay_import.ensure(c)
    c.execute(ad_import.TABLE_SQL)
    yield c
    c.close()


def hw(c, serial, host, ip, group="H3-第三類系統設備", status="使用中", os=None, **kw):
    db.insert_hardware(c, asset_serial=serial, hostname=host, ip=ip)
    c.execute("UPDATE hardware SET group_name = ?, asset_status = ?, os = ? WHERE asset_serial = ?", (group, status, os, serial))
    for k, v in kw.items():
        c.execute(f"UPDATE hardware SET {k} = ? WHERE asset_serial = ?", (v, serial))
    c.commit()


# ── Level 3 判定 ──
def test_is_level3():
    assert L.is_level3("H3-第三類系統設備")
    assert L.is_level3("第三類系統設備")
    assert L.is_level3("h3-x")
    assert not L.is_level3("H1-第一類系統設備")
    assert not L.is_level3("")
    assert not L.is_level3(None)


def test_退役不算_同台任一筆現役H3就算(conn):
    hw(conn, "S1", "l3a", "10.99.1.1")
    hw(conn, "S2", "old", "10.99.1.2", status="報廢")                           # 退役的 H3：不算
    hw(conn, "S3", "mix", "10.99.1.3", group="H1-第一類系統設備")
    hw(conn, "S4", "mix", "10.99.1.3")                                          # 同一台另一筆是 H3：算，只算一台
    hw(conn, "S5", "h1", "10.99.1.5", group="H1-第一類系統設備")
    ms = L.machines(conn)
    assert sorted(m["hostname"] for m in ms) == ["l3a", "mix"]


def test_VMware不列進要申請與驗收(conn):
    hw(conn, "S1", "esx01", "10.99.1.1", os="VMware ESXi 7.0")
    hw(conn, "S2", "app01", "10.99.1.2", os="Red Hat Enterprise Linux 8")
    h = L.hosts(conn)
    assert h["summary"]["vmware"] == 1
    esx = next(r for r in h["rows"] if r["hostname"] == "esx01")
    assert esx["need"] is False and "VMware" in esx["state"]
    assert {r["hostname"] for r in L.acceptance(conn, NOW)["rows"]} == {"app01"}


# ── 防火牆申請清單 ──
def test_防火牆清單_埠與要申請(conn):
    hw(conn, "S1", "lin01", "10.99.1.1", os="Red Hat Enterprise Linux 8")
    hw(conn, "S2", "win01", "10.99.1.2", os="Microsoft Windows Server 2019")
    hw(conn, "S3", "ok01", "10.99.1.3", os="Red Hat Enterprise Linux 8", collect_ok=1, collect_checked_at="2026-11-20 10:00:00")
    h = L.hosts(conn, NOW)                                 # 注入「現在」＝固定時間（寫死的收集日期才不會過了 30 天就紅）
    by = {r["hostname"]: r for r in h["rows"]}
    assert by["lin01"]["port"].startswith("22/") and by["win01"]["port"].startswith("5985/")
    assert by["lin01"]["need"] and by["win01"]["need"]
    assert by["ok01"]["need"] is False                     # 收集成功過＝連得到，不用申請
    assert h["summary"]["need_machines"] == 2
    assert [r["__no"] for r in h["rows"]] == list(range(1, len(h["rows"]) + 1))


# ── 開通後驗收 ──
def test_驗收四關(conn):
    hw(conn, "S1", "good", "10.99.1.1", os="Red Hat Enterprise Linux 8", collect_ok=1, collect_checked_at="2026-11-20 10:00:00")
    hw(conn, "S2", "stale", "10.99.1.2", os="Red Hat Enterprise Linux 8", collect_ok=1, collect_checked_at="2026-10-01 10:00:00")
    hw(conn, "S3", "denied", "10.99.1.3", os="Red Hat Enterprise Linux 8", collect_ok=0, collect_checked_at="2026-11-20 10:00:00",
       collect_error="webit3sc@10.99.1.3: Permission denied (publickey,password)")
    hw(conn, "S4", "timeout", "10.99.1.4", os="Red Hat Enterprise Linux 8", collect_ok=0, collect_checked_at="2026-11-20 10:00:00",
       collect_error="ssh: connect to host 10.99.1.4 port 22: Connection timed out")
    hw(conn, "S5", "win", "10.99.1.5", os="Microsoft Windows Server 2019")
    hw(conn, "S6", "new", "10.99.1.6", os="Red Hat Enterprise Linux 8")
    a = L.acceptance(conn, NOW)
    by = {r["hostname"]: r for r in a["rows"]}
    assert (by["good"]["net"], by["good"]["account"], by["good"]["key"], by["good"]["data"], by["good"]["overall"]) == ("pass",) * 4 + ("pass",)
    assert by["stale"]["data"] == "fail" and by["stale"]["overall"] == "fail"
    assert by["denied"]["key"] == "fail"
    assert by["timeout"]["net"] == "fail"
    assert by["win"]["key"] == "na"
    assert by["new"]["overall"] == "unknown" and by["new"]["net"] == "unknown"
    s = a["summary"]
    assert s["machines"] == 6 and sum(s["overall"].values()) == 6
    assert s["key"]["na"] == 1
    assert all(r.get("net_why") for r in a["rows"])            # 每一關都有依據


def test_驗收_納管腳本成功算帳號通過(conn):
    hw(conn, "S1", "boot", "10.99.1.1", os="Red Hat Enterprise Linux 8")
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message) VALUES (?,?,?,?,?,?)",
                 ("10.99.1.1", "linux", "manual", 1, "verify", "驗證成功"))
    conn.commit()
    r = L.acceptance(conn, NOW)["rows"][0]
    assert r["account"] == "pass" and r["net"] == "pass"


# ── 負責人待補 ──
def test_負責人待補(conn):
    conn.execute("INSERT INTO ad_person (employee_id, display_name, mail, enabled, dept_name) VALUES ('1','王小明','a@x.test',1,'架構部')")
    hw(conn, "S1", "has", "10.99.1.1", owner="王小明")                          # 通知得到人：不列
    hw(conn, "S2", "none", "10.99.1.2", usage_unit="應用部")                   # 沒登記：列，理由＝要納管
    hw(conn, "S3", "nomail", "10.99.1.3", custodian="查無此人")                # 有人名但查不到信箱：列
    hw(conn, "S4", "done", "10.99.1.4", collect_ok=1, collect_checked_at="2026-11-20 10:00:00")
    o = L.owner_gaps(conn, NOW)
    names = {r["hostname"] for r in o["rows"]}
    assert "has" not in names and {"none", "nomail"} <= names
    none = next(r for r in o["rows"] if r["hostname"] == "none")
    assert "這次要納管" in none["why"] and none["suggest"] == "應用部"
    assert o["summary"]["total"] == len(o["rows"])


# ── scan_gaps 的 Level 3 ──
def test_scan_gaps_level3子集與篩選(conn):
    import scan_gaps
    import scan_scope
    conn.execute("INSERT INTO network_segment (cidr, raw_cidr, environment) VALUES ('10.99.1.0/24','10.99.1.0/24','正式')")
    conn.execute("INSERT INTO network_segment (cidr, raw_cidr, environment) VALUES ('10.99.2.0/24','10.99.2.0/24','正式')")
    conn.commit()
    for c in ("10.99.1.0/24", "10.99.2.0/24"):
        try:
            scan_scope.set_in_scope(conn, c, True)
        except Exception:  # noqa: BLE001 - 不同版本的 scan_scope API；改用規則全收
            pass
    hw(conn, "S1", "a", "10.99.1.1")
    hw(conn, "S2", "b", "10.99.1.2", group="H1-第一類系統設備")
    hw(conn, "S3", "c", "10.99.2.3", group="H1-第一類系統設備")
    rep = scan_gaps.report(conn, only_in_scope=False)
    by = {r["cidr"]: r for r in rep["rows"]}
    assert by["10.99.1.0/24"]["level3_machines"] == 1 and by["10.99.1.0/24"]["registered_machines"] == 2
    assert by["10.99.2.0/24"]["level3_machines"] == 0
    only = scan_gaps.filter_rows(rep["rows"], level3=True)
    assert [r["cidr"] for r in only] == ["10.99.1.0/24"]
    assert "其中 Level 3 台數" in scan_gaps.to_csv({"rows": only})


def test_常告警走經常出事主機同一支(conn):
    import wug_alert
    wug_alert.ensure(conn)
    hw(conn, "S1", "noisy", "10.99.5.1", collect_ok=1, collect_checked_at="2026-11-20 10:00:00")
    import system_stats
    mk = system_stats.machine_key("noisy", "10.99.5.1", "S1")
    for i in range(5):
        conn.execute("INSERT INTO alert_event (wug_device_id, monitor, ip, machine_key, tier, started_at, ended_at, last_seen, created_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?)", ("d1", f"m{i}", "10.99.5.1", mk, "yellow", f"2026-11-1{i+5} 10:00:00",
                                                    f"2026-11-1{i+5} 10:05:00", f"2026-11-1{i+5} 10:05:00", "x"))
    conn.commit()
    o = L.owner_gaps(conn, NOW)
    r = next(r for r in o["rows"] if r["hostname"] == "noisy")
    assert r["alerts"] == 5 and "近 7 天告警 5 次" in r["why"] and o["summary"]["alert"] == 1


# ── Antigravity 檢核後補的行為 ──
def test_較新失敗蓋過較舊成功_超過30天算未驗(conn):
    hw(conn, "S1", "flip", "10.99.6.1", os="Red Hat Enterprise Linux 8", collect_ok=0, collect_checked_at="2026-11-20 10:00:00",
       collect_error="ssh: connect to host 10.99.6.1 port 22: Connection timed out")
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message, created_at) VALUES (?,?,?,?,?,?,?)",
                 ("10.99.6.1", "linux", "manual", 1, "verify", "驗證成功", "2026-11-01 10:00:00"))     # 較舊的成功
    hw(conn, "S2", "old", "10.99.6.2", os="Red Hat Enterprise Linux 8", collect_ok=1, collect_checked_at="2026-09-01 10:00:00")
    conn.commit()
    by = {r["hostname"]: r for r in L.acceptance(conn, NOW)["rows"]}
    assert by["flip"]["net"] == "fail"                  # 最新是逾時
    assert by["old"]["net"] == "unknown" and "超過 30 天" in by["old"]["net_why"]


def test_登入被拒算網路通(conn):
    hw(conn, "S1", "deny", "10.99.6.3", os="Red Hat Enterprise Linux 8", collect_ok=0, collect_checked_at="2026-11-20 10:00:00",
       collect_error="Permission denied (publickey,password)")
    r = L.acceptance(conn, NOW)["rows"][0]
    assert r["net"] == "pass" and r["account"] == "fail" and r["key"] == "fail"
    h = L.hosts(conn, NOW)
    assert h["rows"][0]["need"] is False                # 埠是通的，不用申請


def test_逐IP判申請_沒有IP另列(conn):
    hw(conn, "S1", "two", "10.99.7.1", os="Red Hat Enterprise Linux 8", collect_ok=1, collect_checked_at="2026-11-20 10:00:00")
    hw(conn, "S2", "two", "10.99.7.2", os="Red Hat Enterprise Linux 8")       # 同一台（主機名口徑時）另一張網卡沒有紀錄
    hw(conn, "S3", "noip", "", os="Red Hat Enterprise Linux 8")
    h = L.hosts(conn, NOW)
    by = {r["ip"]: r for r in h["rows"]}
    assert by["10.99.7.1"]["need"] is False and by["10.99.7.2"]["need"] is True
    s = h["summary"]
    assert s["no_ip"] == 1 and s["need_ips"] + s["ok_ips"] == s["ips"]
    assert not any(r["need"] for r in h["rows"] if not r["has_ip"])


def test_平台未判定金鑰未驗(conn):
    hw(conn, "S1", "unk", "10.99.7.9")
    r = L.acceptance(conn, NOW)["rows"][0]
    assert r["key"] == "unknown" and "平台未判定" in r["key_why"]
