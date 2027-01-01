"""W-B122-BE-R5（2.122.0 出版前檢核，天條）。

(1) 真實呼叫路徑：登記格 `esx-n1, 10.99.9.50`、主機名欄是別的名字、名單只有 esx-n1——排程收集、密碼試探、預檢、
    單台納管用**單一位址 10.99.9.50** 進來。cell_vmware_reason 以前只用 ips_of＋整串拆登記格，主機名片段比不到 → 放行。
(2) 名稱解析不可拖垮排程：一次呼叫內同名只解析一次；已靠名單／登記判成 VMware 的不再解析；沒命中本地的照樣解析；
    含全形分隔字元的整串也不解析。
(3) vCenter 名單讀不到：寫後端日誌（warning 以上、含例外型別）；每週派工／drop_vmware_targets 遇到鎖庫要留下看得見的紀錄。
(4) 單一值也脫殼：`esx-n1:443`、`(esx-n1)`、`"esx-n1"`、全形——去包裝、去埠號、全形轉半形後比名單。
例子位址一律 10.99.x；名稱解析一律用假的，不連任何主機。
"""
import json
import logging
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import dispatch_weekly as dw  # noqa: E402
import manage_state  # noqa: E402
import onboard_eligibility as oe  # noqa: E402


class Resolver:
    """假的名稱解析：記下每次被問的名字；table 給定的名字回對應位址，位址本身回自己。"""

    def __init__(self, table=None):
        self.calls: list[str] = []
        self.table = {k.lower(): v for k, v in (table or {}).items()}

    def __call__(self, part):
        h = part.strip().rstrip(".")
        if oe.onboard_ipv4(h) == h:
            return {h}
        self.calls.append(h)
        return set(self.table.get(h.lower(), ()))

    def names(self):
        return [c for c in self.calls if not oe.onboard_ipv4(c)]


@pytest.fixture
def res(monkeypatch):
    r = Resolver()
    monkeypatch.setattr(oe, "_resolve_ips", r)
    monkeypatch.setattr(oe, "_reverse_names", lambda ip: set())
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    return r


@pytest.fixture
def conn(tmp_path, res):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _vc(conn, *hosts):
    for h in hosts:
        conn.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)",
                     (json.dumps({"esxi_host": h}),))
    conn.commit()


def _hw(conn, serial, ip, hostname, os_="Red Hat Enterprise Linux 8"):
    db.insert_hardware(conn, asset_serial=serial, ip=ip, hostname=hostname,
                       environment="測試", asset_status="使用中", collect_ok=1, os=os_)


# ---------------------------------------------------------------- (1) 真實呼叫路徑：單一位址進來
#: (登記格位址欄, 主機名欄, 名單)；目標一律是單一位址 10.99.9.50
REAL = [
    ("esx-n1, 10.99.9.50", "h-m1", "esx-n1"),
    ("10.99.9.50;esx-n1", "h-m1", "esx-n1"),
    ("(esx-n1), 10.99.9.50", "h-m1", "esx-n1"),
    ("root@esx-n1, 10.99.9.50", "h-m1", "esx-n1"),
    ("10.99.9.51，10.99.9.50", "h-m1", "10.99.9.51"),
    ("10.99.9.50", "esx-n1 (舊)", "esx-n1"),
    ("10.99.9.50", "ｅｓｘ－ｎ１", "esx-n1"),
]
IDS = [f"{c}|{h}" for c, h, _ in REAL]


@pytest.mark.parametrize("cell,host,listed", REAL, ids=IDS)
def test_1_單一位址_vmware_targets擋(conn, cell, host, listed):
    _hw(conn, "M1", cell, host)
    _vc(conn, listed)
    assert "10.99.9.50" in oe.vmware_targets(conn, ["10.99.9.50"])


@pytest.mark.parametrize("cell,host,listed", REAL, ids=IDS)
def test_1_單一位址_drop_vmware_targets擋(conn, cell, host, listed):
    _hw(conn, "M1", cell, host)
    _vc(conn, listed)
    kept, skipped = manage_state.drop_vmware_targets(conn, [{"asset_serial": "M1", "ip": "10.99.9.50"}])
    assert kept == [] and len(skipped) == 1


@pytest.mark.parametrize("cell,host,listed", REAL, ids=IDS)
def test_1_單一位址_platform_refusal擋(conn, cell, host, listed):
    _hw(conn, "M1", cell, host)
    _vc(conn, listed)
    why = oe.platform_refusal(conn, "10.99.9.50", "10.99.9.50")
    assert why and "VMware" in why, why


@pytest.mark.parametrize("cell,host,listed", REAL, ids=IDS)
def test_1_單一位址_收集分派擋(conn, cell, host, listed):
    _hw(conn, "M1", cell, host)
    _vc(conn, listed)
    assert cd._vmware_cell(conn, "10.99.9.50", oe.esxi_host_names(conn)) is True


def test_1_不誤擋_登記格有主機名但不在名單(conn):
    _hw(conn, "M1", "srv-app01, 10.99.9.50", "h-m1")
    _vc(conn, "esx-n1")
    assert oe.vmware_targets(conn, ["10.99.9.50"]) == {}
    assert cd._vmware_cell(conn, "10.99.9.50", oe.esxi_host_names(conn)) is False
    assert oe.cell_vmware_reason([{"hostname": "h-m1", "ip": "srv-app01, 10.99.9.50"}], oe.esxi_host_names(conn)) is None


# ---------------------------------------------------------------- (2) 解析快取與先比本地
def test_2_一千個目標_同一片段三百次_只解析一次(conn, res):
    _vc(conn, "esx-n1")
    hosts = [f"esx-n9, 10.99.{i // 250}.{i % 250 + 1}" if i % 10 < 3 else f"10.99.{i // 250}.{i % 250 + 1}"
             for i in range(1000)]
    assert sum("esx-n9" in h for h in hosts) == 300
    assert oe.vmware_targets(conn, hosts) == {}
    assert res.names() == ["esx-n9"], res.names()[:5]


def test_2_快取鍵不分大小寫(conn, res):
    oe.vmware_targets(conn, ["ESX-N9, 10.99.9.1", "esx-n9, 10.99.9.2", "Esx-N9"])
    assert len(res.names()) == 1, res.names()


def test_2_已靠名單判成VMware_不再解析(conn, res):
    _vc(conn, "esx-n1")
    assert "esx-n1, 10.99.9.50" in oe.vmware_targets(conn, ["esx-n1, 10.99.9.50"])
    assert "esx-n1" in oe.vmware_targets(conn, ["esx-n1"])
    assert res.names() == [], res.names()


def test_2_已靠登記判成VMware_不再解析(conn, res):
    _hw(conn, "E1", "10.99.9.60", "esx-h1", os_="VMware ESXi 7.0.3")
    assert "esx-h1" in oe.vmware_targets(conn, ["esx-h1"])
    assert res.names() == [], res.names()


def test_2_沒命中本地_照樣解析_解析出的位址在名單上就擋(conn, res, monkeypatch):
    _vc(conn, "10.99.9.20")
    res.table["alias-x"] = {"10.99.9.20"}
    assert "alias-x" in oe.vmware_targets(conn, ["alias-x"])
    assert res.names() == ["alias-x"]


def test_2_全形逗號整串_不拿去解析(conn, res):
    oe.vmware_targets(conn, ["esx-n9，10.99.9.50"])
    assert res.names() == ["esx-n9"], res.names()


# ---------------------------------------------------------------- (3) 名單讀不到、鎖庫
class LockedConn:
    def execute(self, *a, **k):
        raise sqlite3.OperationalError("database is locked")


def test_3_名單讀不到_寫warning日誌_含例外型別_往上拋(caplog):
    caplog.set_level(logging.WARNING)
    with pytest.raises(sqlite3.OperationalError):
        oe._esxi_host_names(LockedConn())
    recs = [r for r in caplog.records if r.levelno >= logging.WARNING and "OperationalError" in r.getMessage()]
    assert recs, [r.getMessage() for r in caplog.records]


def test_3_舊庫沒有名單表_不寫warning(caplog):
    class NoTable:
        def execute(self, *a, **k):
            raise sqlite3.OperationalError("no such table: source_record")

    caplog.set_level(logging.WARNING)
    assert oe._esxi_host_names(NoTable()) == set()
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_3_drop_vmware_targets_鎖庫_往上拋_不當成0台(conn, monkeypatch):
    _hw(conn, "M1", "10.99.9.50", "h-m1")

    def locked(c):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(oe, "_esxi_host_names", locked)
    with pytest.raises(sqlite3.OperationalError):
        manage_state.drop_vmware_targets(conn, [{"asset_serial": "M1", "ip": "10.99.9.50"}])


SAT = datetime(2026, 10, 24, 22, 0)


def _weekly_auto(conn, monkeypatch):
    monkeypatch.setattr(dw, "_run_in_progress", lambda cn: False)
    for i in range(5):
        _hw(conn, f"N{i}", f"10.99.6.{i + 1}", f"h-n{i}")
    envs = dw.settings(conn)["auto_envs"]
    dw.save(conn, source="auto", expected_count=dw.auto_range(conn, envs, None)["count"])


def test_3_每週派工_自動範圍算的時候鎖庫_留拒跑與失敗紀錄(conn, monkeypatch):
    _weekly_auto(conn, monkeypatch)

    def locked(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(dw, "auto_range", locked)
    calls = []
    assert dw.tick(conn, SAT, starter=lambda *a, **k: calls.append(1)) is False
    assert calls == []
    r = dw._refusal(conn)
    assert r and "database is locked" in r["reason"], r
    row = conn.execute("SELECT status, error FROM collect_dispatch_run ORDER BY id DESC LIMIT 1").fetchone()
    assert row and row["status"] == "failed" and "database is locked" in row["error"], row


def test_3_每週派工_開跑時vCenter名單鎖庫_留拒跑與失敗紀錄(conn, monkeypatch):
    _weekly_auto(conn, monkeypatch)

    def locked(c):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(oe, "_esxi_host_names", locked)

    def starter(*a, **k):
        oe.esxi_host_names(conn)        # 開跑那一刻讀名單（run_dispatch 逐台排除前的同一支）
        return {"started": True}

    assert dw.tick(conn, SAT, starter=starter) is False
    r = dw._refusal(conn)
    assert r and "database is locked" in r["reason"], r
    row = conn.execute("SELECT status FROM collect_dispatch_run ORDER BY id DESC LIMIT 1").fetchone()
    assert row and row["status"] == "failed"


# ---------------------------------------------------------------- (4) 單一值也脫殼
@pytest.mark.parametrize("target", ["esx-n1:443", "(esx-n1)", '"esx-n1"', "ｅｓｘ－ｎ１", "[esx-n1]:22", "root@esx-n1"])
def test_4_單一值脫殼_名單上有_擋(conn, target):
    _vc(conn, "esx-n1")
    assert target in oe.vmware_targets(conn, [target]), (target, oe._split_cell_target(target))


def test_4_單一值脫殼_原字串保留在第一個():
    assert oe._split_cell_target("esx-n1:443") == ["esx-n1:443", "esx-n1"]
    assert oe._split_cell_target("(esx-n1)") == ["(esx-n1)", "esx-n1"]
    assert oe._split_cell_target("esx-n1") == ["esx-n1"]
    assert oe._split_cell_target("10.99.9.50") == ["10.99.9.50"]
    assert oe._split_cell_target(" 10.99.9.50 ") == [" 10.99.9.50 "]
    assert oe._split_cell_target("10.99.9.50:22") == ["10.99.9.50:22", "10.99.9.50"]


@pytest.mark.parametrize("target", ["srv-app01:443", "(srv-app01)", "ｓｒｖ－ａｐｐ０１", "10.99.9.70:22"])
def test_4_單一值脫殼_不誤擋(conn, target):
    _vc(conn, "esx-n1", "10.99.9.50")
    assert oe.vmware_targets(conn, [target]) == {}, target
