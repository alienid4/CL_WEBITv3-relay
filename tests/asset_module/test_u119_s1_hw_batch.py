"""W-U119-S1（2.122.1 退步急修）：6.1 待納管讀取時逐列判 VMware，每列各查兩次資料庫（_oe_rows → _hw_rows_by_ips）。
改成「一次請求整表讀一次＋查表」（onboard_eligibility.use_hw_by_ip_batch，collect_dispatch.latest_run 範圍內）。

這裡驗：
  1. 查表結果＝原本逐次查庫的結果（同一批列、同一順序、同一份內容），各種怪位址格都比；
  2. 範圍外（背景排程、動手前即時重判、其他呼叫端）照舊逐次查庫；
  3. 守門：待重判的列從 40 列變 240 列，latest_run 的 SQL 次數不變（都在同一個分批大小內，固定上限＝40 列時的次數）；
  4. latest_run 開／不開查表，輸出逐位元組相同（含位址在名單上、主機名在名單上、同址另一筆是 VMware、一格多段、全形、
     IPv4-mapped、帶埠號、佔位字、退役、人工搬移）；
  5. 讀登記失敗：照原本往上拋、不留半套；VMware 歷史判斷照舊 fail-closed（當成 VMware）。
全部 10.99.x 與虛構名稱；不連任何主機。
"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import collected_os  # noqa: E402
import db  # noqa: E402
import fleet_cache  # noqa: E402
import onboard_eligibility as oe  # noqa: E402
import os_override  # noqa: E402

REAL_SSH_GATE = True
RUN_AT = "2026-12-16 01:00:00"
FW = str.maketrans("0123456789.,", "０１２３４５６７８９．，")

#: 怪位址格（位址欄原字, 作業系統）
ODD_CELLS = [
    ("10.99.9.50", "Red Hat Enterprise Linux 8"),
    ("10.99.9.51,10.99.9.52", "VMware ESXi 7.0"),
    ("10.99.9.53; 10.99.9.54", "Red Hat Enterprise Linux 8"),
    ("１０.９９.９.５５", "VMware ESXi 7.0"),
    ("10.99.9.56，10.99.9.57", "VMware ESXi 6.7"),
    ("::ffff:10.99.9.58", "VMware ESXi 7.0"),
    ("::FFFF:10.99.9.59", "Red Hat Enterprise Linux 8"),
    ("10.99.9.60:22", "VMware ESXi 7.0"),
    ("0.0.0.0", "VMware ESXi 7.0"),
    ("N/A", "VMware ESXi 7.0"),
    ("", "VMware ESXi 7.0"),
    (None, "VMware ESXi 7.0"),
    ("  10.99.9.61  ", "VMware ESXi 7.0"),
    ("10.99.9.62\n10.99.9.63", "Red Hat Enterprise Linux 8"),
    ("esx-n1, 10.99.9.64", "Red Hat Enterprise Linux 8"),
    ("10.99.9.650", "Red Hat Enterprise Linux 8"),        # 子字串：10.99.9.65 的 LIKE 會中、精確確認不中
    ("10.99.9.65", "VMware ESXi 7.0"),
    ("10.99.9.50", "VMware ESXi 7.0"),                    # 同址第二筆
    ("0:0:0:0:0:ffff:a63:93c", "VMware ESXi 7.0"),        # ＝10.99.9.60；原本 SQL 預篩（LIKE／非 ASCII／'::'）擋掉，查表也要擋
]
PROBES = ["10.99.9.50", "10.99.9.51", "10.99.9.52", "10.99.9.53", "10.99.9.54", "10.99.9.55", "10.99.9.56", "10.99.9.57",
          "10.99.9.58", "::ffff:10.99.9.58", "10.99.9.59", "10.99.9.60", "10.99.9.61", "10.99.9.62", "10.99.9.63",
          "10.99.9.64", "10.99.9.65", "10.99.9.650", "0.0.0.0", "N/A", "10.99.9.99", "１０.９９.９.５５", "10.99.9_5",
          "10.99.9.%", "", "::ffff:10.99.9.50", "::FFFF:10.99.9.65"]


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("WEBIT3_FLEET_CACHE", "1")
    monkeypatch.setattr(oe, "_resolve_ips", lambda part: set())
    monkeypatch.setattr(oe, "_reverse_names", lambda ip: set())
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    fleet_cache.clear()
    collected_os._CACHE.clear()
    p = tmp_path / "s1.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()
    fleet_cache.clear()
    collected_os._CACHE.clear()


def _raw_hw(c, serial, ip, os_, host=None, status="使用中"):
    c.execute("INSERT INTO hardware (asset_serial, hostname, ip, os, asset_status, environment, created_at) "
              "VALUES (?,?,?,?,?,?,?)", (serial, host or f"demo-{serial.lower()}", ip, os_, status, "正式", RUN_AT))


def _plain(rows):
    return json.dumps(rows, ensure_ascii=False, sort_keys=False, default=str)


# ---------------------------------------------------------------- 1. 查表＝逐次查庫
def test_batch_lookup_equals_per_ip_query(conn):
    for i, (cell, os_) in enumerate(ODD_CELLS):
        _raw_hw(conn, f"ODD{i:02d}", cell, os_)
    conn.commit()
    with oe.use_hw_by_ip_batch(conn):
        got = {ip: oe._hw_rows_by_ips(conn, [ip]) for ip in PROBES}
    want = {ip: oe._hw_rows_by_ips(conn, [ip]) for ip in PROBES}
    for ip in PROBES:
        assert _plain(got[ip]) == _plain(want[ip]), ip
    # 有命中的不是空集合（不是兩邊都回空而「相等」）
    assert sum(1 for ip in PROBES if want[ip]) >= 15
    assert [r["asset_serial"] for r in want["10.99.9.50"]] == ["ODD00", "ODD17"]
    assert "ODD18" not in [r["asset_serial"] for r in want["10.99.9.60"]]       # 預篩擋掉的那筆（原本行為）
    assert [r["asset_serial"] for r in want["::ffff:10.99.9.50"]] == ["ODD00", "ODD17"]   # 查的位址要正規化後再比


def test_batch_returns_fresh_dicts(conn):
    _raw_hw(conn, "A1", "10.99.9.50", "VMware ESXi 7.0")
    conn.commit()
    with oe.use_hw_by_ip_batch(conn):
        a = oe._hw_rows_by_ips(conn, ["10.99.9.50"])
        a[0]["os"] = "被改了"
        b = oe._hw_rows_by_ips(conn, ["10.99.9.50"])
    assert b[0]["os"] == "VMware ESXi 7.0"


# ---------------------------------------------------------------- 2. 範圍外照舊查庫；範圍內每次不再查庫
def _count(c):
    n = {"n": 0}
    c.set_trace_callback(lambda s: n.__setitem__("n", n["n"] + 1))
    return n


def test_outside_scope_still_queries_each_time(conn):
    for i in range(30):
        _raw_hw(conn, f"S{i:02d}", f"10.99.8.{i + 1}", "Red Hat Enterprise Linux 8")
    conn.commit()
    n = _count(conn)
    for i in range(30):
        assert oe._hw_rows_by_ips(conn, [f"10.99.8.{i + 1}"])
    assert n["n"] >= 30                     # 沒有範圍：跟原本一樣每次查
    n["n"] = 0
    with oe.use_hw_by_ip_batch(conn):
        for i in range(30):
            assert oe._hw_rows_by_ips(conn, [f"10.99.8.{i + 1}"])
    assert n["n"] == 1                      # 範圍內：整表讀一次
    conn.set_trace_callback(None)


def test_other_connection_not_served_from_batch(conn, tmp_path):
    _raw_hw(conn, "A1", "10.99.9.50", "Red Hat Enterprise Linux 8")
    conn.commit()
    other = db.get_connection(tmp_path / "s1.db")
    try:
        n = _count(other)
        with oe.use_hw_by_ip_batch(conn):
            oe._hw_rows_by_ips(other, ["10.99.9.50"])
        assert n["n"] >= 1
    finally:
        other.close()


def test_multi_ip_call_keeps_original_path(conn):
    _raw_hw(conn, "A1", "10.99.9.50", "Red Hat Enterprise Linux 8")
    _raw_hw(conn, "A2", "10.99.9.51", "Red Hat Enterprise Linux 8")
    conn.commit()
    want = oe._hw_rows_by_ips(conn, ["10.99.9.50", "10.99.9.51"])
    n = _count(conn)
    with oe.use_hw_by_ip_batch(conn):
        got = oe._hw_rows_by_ips(conn, ["10.99.9.50", "10.99.9.51"])
    assert _plain(got) == _plain(want) and n["n"] >= 1
    conn.set_trace_callback(None)


# ---------------------------------------------------------------- 3. 守門：列數變多，SQL 次數不跟著長
def _seed_run(c, n_rows, start=0):
    c.execute("INSERT INTO collect_dispatch_run (trigger, triggered_by, target_count, status, started_at, finished_at, "
              "heartbeat_at) VALUES ('manual','tester',?,'ok',?,?,?)", (n_rows, RUN_AT, RUN_AT, RUN_AT))
    run = c.execute("SELECT MAX(id) FROM collect_dispatch_run").fetchone()[0]
    for i in range(start, start + n_rows):
        ip = f"10.99.{20 + i // 200}.{i % 200 + 1}"
        _raw_hw(c, f"G{i:04d}", ip, "Red Hat Enterprise Linux 8")
        c.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, open_ports, route, status, asset_serial, hostname, "
                  "registered, message, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (run, ip, 1, "22", cd.ROUTE_SSH, cd.STATUS_NEEDS_CREDENTIAL, f"G{i:04d}", f"demo-g{i:04d}", 1, "x", RUN_AT))
    c.commit()


#: 固定上限＝40 列時量到的次數（40 與 240 列都落在同一個分批大小 400 之內，所以任何逐列查詢都會讓 240 列多出 ≥200 次）
def _latest_run_queries(c):
    fleet_cache.clear()
    collected_os._CACHE.clear()
    n = _count(c)
    out = cd.latest_run(c)
    c.set_trace_callback(None)
    return n["n"], out


def test_query_count_does_not_grow_with_rows(conn, tmp_path):
    _seed_run(conn, 40)
    small, out_s = _latest_run_queries(conn)
    assert sum(1 for r in out_s["results"] if cd._rejudge_block_candidate(r)) == 40
    p2 = tmp_path / "big.db"
    db.init_db(p2)
    big_c = db.get_connection(p2)
    try:
        _seed_run(big_c, 240)
        big, out_b = _latest_run_queries(big_c)
    finally:
        big_c.close()
    assert sum(1 for r in out_b["results"] if cd._rejudge_block_candidate(r)) == 240
    assert big <= small, f"待重判 40 列 {small} 次 SQL、240 列 {big} 次——有逐列查詢"


# ---------------------------------------------------------------- 4. latest_run 開／不開查表，輸出相同（VMware 各情境）
def _seed_mix(c):
    c.execute("INSERT INTO collect_dispatch_run (trigger, triggered_by, target_count, status, started_at, finished_at, "
              "heartbeat_at) VALUES ('manual','tester',0,'ok',?,?,?)", (RUN_AT, RUN_AT, RUN_AT))
    run = c.execute("SELECT MAX(id) FROM collect_dispatch_run").fetchone()[0]
    os_override._ensure(c)
    for i in range(40):
        ip, host, sn = f"10.99.30.{i + 1}", f"demo-m{i:02d}", f"M{i:02d}"
        _raw_hw(c, sn, ip, "Red Hat Enterprise Linux 8", host)
        k = i % 10
        if k == 0:
            c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)", (json.dumps({"esxi_host": ip}),))
        elif k == 1:
            c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)",
                      (json.dumps({"esxi_host": host.upper() + ".corp.example"}),))
        elif k == 2:
            _raw_hw(c, f"MV{i}", ip, "VMware ESXi 6.7", host + "-esx", status="報廢")
        elif k == 3:
            c.execute("UPDATE hardware SET ip = ? WHERE asset_serial = ?", (f"{ip},10.99.31.{i + 1}", sn))
            c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)",
                      (json.dumps({"esxi_host": f"10.99.31.{i + 1}"}),))
        elif k == 4:
            _raw_hw(c, f"MF{i}", ip.translate(FW), "VMware ESXi 7.0", host + "-fw")
        elif k == 5:
            _raw_hw(c, f"MP{i}", "0.0.0.0", "VMware ESXi 7.0", host)
        elif k == 6:
            _raw_hw(c, f"MM{i}", "::ffff:" + ip, "VMware ESXi 7.0", host + "-map")
        elif k == 7:
            _raw_hw(c, f"MK{i}", ip + ":22", "VMware ESXi 7.0", host + "-port")
        elif k == 8:
            c.execute("INSERT INTO os_type_override (hostname, ip, asset_serial, os_type, reason, created_by, created_at) "
                      "VALUES (?,?,?,?,?,?,?)", (host, ip, sn, "network", "測試", "tester", RUN_AT))
        else:
            _raw_hw(c, f"MR{i}", ip, "Red Hat Enterprise Linux 6", host, status="停用")
        c.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, open_ports, route, status, asset_serial, hostname, "
                  "registered, message, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (run, ip, 1, "22", cd.ROUTE_SSH, cd.STATUS_NEEDS_CREDENTIAL, sn, host, 1, "x", RUN_AT))
    c.commit()


class _NoBatch:
    def __init__(self, conn):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_latest_run_same_with_and_without_batch(conn, monkeypatch):
    _seed_mix(conn)
    fleet_cache.clear()
    collected_os._CACHE.clear()
    with_batch = json.dumps(cd.latest_run(conn), ensure_ascii=False, default=str)
    monkeypatch.setattr(oe, "use_hw_by_ip_batch", _NoBatch)
    fleet_cache.clear()
    collected_os._CACHE.clear()
    without = json.dumps(cd.latest_run(conn), ensure_ascii=False, default=str)
    assert with_batch == without
    rows = {r["ip"]: r for r in json.loads(with_batch)["results"]}
    esx = {ip for ip, r in rows.items() if r.get("not_onboardable_kind") == "esxi"}
    # 位址在名單、主機名在名單、同址退役 VMware、一格另一段在名單、全形、IPv4-mapped、帶埠號——全部擋成 VMware
    for i in range(40):
        if i % 10 in (0, 1, 2, 3, 4, 6, 7):
            assert f"10.99.30.{i + 1}" in esx, i
    # 佔位字位址那筆 VMware 登記不連到別的位址；退役的 RHEL 6 不是 VMware
    for i in range(40):
        if i % 10 in (5, 9):
            assert f"10.99.30.{i + 1}" not in esx, i


# ---------------------------------------------------------------- 5. 讀失敗：照原本往上拋、不留半套；VMware fail-closed
class _Boom:
    """execute 一律丟「資料庫鎖住」的假連線。"""

    def __init__(self):
        self.calls = 0

    def execute(self, *a, **k):
        self.calls += 1
        raise sqlite3.OperationalError("database is locked")


def test_build_failure_raises_and_is_not_cached():
    boom = _Boom()
    b = oe._HwByIpBatch(boom)
    for _ in range(2):
        with pytest.raises(sqlite3.OperationalError):
            b.lookup(boom, "10.99.9.50")
    assert boom.calls == 2


def test_vmware_history_fail_closed_when_batch_read_fails(monkeypatch):
    boom = _Boom()
    tok = cd._ASSET_INDEX.set({})                     # 這一輪的登記對照表（空）＝只剩 _oe_rows 那條會查
    try:
        with oe.use_hw_by_ip_batch(boom):
            assert cd._vmware_history(boom, "10.99.9.50") is True
    finally:
        cd._ASSET_INDEX.reset(tok)
