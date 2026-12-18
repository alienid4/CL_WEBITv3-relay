"""W-B122-BE (1)(2)：VMware（ESXi／vCenter）名單讀取 fail-closed、收集端一格多位址。

(1) onboard_eligibility._esxi_host_names 只容忍「沒有 source_record 這張表」（舊庫），
    其他資料庫錯誤（鎖庫、I/O 錯…）往上拋——不可吞成空名單，讓只靠 vCenter 名單才認得出的 ESXi 被當一般主機。
    esxi_names_or_empty 同一條規則（名字留著是相容，語意改成「只有舊庫才是空」）。
(2) 收集端：資產登記一格寫兩個位址、只有其中一個在 vCenter 名單上，另一個位址也要擋、不試登入。
"""
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import onboard_eligibility as oe  # noqa: E402

REAL_SSH_GATE = True  # 驗的是閘門本身，不吃 conftest 的預設


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _vc(conn, esxi_host):
    conn.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)",
                 (json.dumps({"esxi_host": esxi_host}),))
    conn.commit()


class _LockedConn:
    """包一層：讀 source_record 時丟「database is locked」，其他照常。"""

    def __init__(self, real, exc):
        self._real = real
        self._exc = exc

    def execute(self, sql, *a, **kw):
        if "source_record" in sql:
            raise self._exc
        return self._real.execute(sql, *a, **kw)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _lock_inner(monkeypatch):
    """R1（審查）：替換**內層** _esxi_host_names——照樣跑真的那支，只是它讀 source_record 時遇到鎖庫。
    外層 esxi_host_names、fleet_cache.scope_memo 都是真的；把這次的修正（只放過 no such table）拿掉就會綠掉。"""
    real = oe._esxi_host_names
    monkeypatch.setattr(oe, "_esxi_host_names",
                        lambda c: real(_LockedConn(c, sqlite3.OperationalError("database is locked"))))


# ---------------------------------------------------------------- (1) 名單讀取
def test_1_沒有source_record表_當沒有名單(conn):
    conn.execute("DROP TABLE source_record")
    conn.commit()
    assert oe._esxi_host_names(conn) == set()
    assert oe.esxi_host_names(conn) == set()
    assert oe.esxi_names_or_empty(conn) == frozenset()


@pytest.mark.parametrize("exc", [
    sqlite3.OperationalError("database is locked"),
    sqlite3.OperationalError("disk I/O error"),
    sqlite3.DatabaseError("database disk image is malformed"),
])
def test_1_鎖庫或IO錯_往上拋_不當空名單(conn, exc):
    _vc(conn, "10.99.9.10")
    bad = _LockedConn(conn, exc)
    with pytest.raises(type(exc)):
        oe._esxi_host_names(bad)
    with pytest.raises(type(exc)):
        oe.esxi_host_names(bad)
    with pytest.raises(type(exc)):
        oe.esxi_names_or_empty(bad)


def test_1_例外不被請求範圍快取_下一次恢復就讀得到(conn):
    import fleet_cache

    _vc(conn, "10.99.9.11")
    with fleet_cache.request_scope(conn):
        with pytest.raises(sqlite3.OperationalError):
            fleet_cache.scope_memo(conn, "onboard_eligibility.esxi_host_names",
                                   lambda: oe._esxi_host_names(_LockedConn(conn, sqlite3.OperationalError("database is locked"))))
        assert "10.99.9.11" in oe.esxi_host_names(conn)


def test_1_批次納管_名單讀不到_整批不分堆_往上拋(conn, monkeypatch):
    import batch_onboard_service as bos

    _lock_inner(monkeypatch)
    monkeypatch.setattr(bos, "expand_targets", lambda _c, ips: [{"ip": i, "open_ports": "22"} for i in ips])
    with pytest.raises(sqlite3.OperationalError):
        bos.classify_targets(conn, ["10.99.9.12"])


def test_1_自動納管_內層名單讀取鎖庫_不出候選_往上拋(conn, monkeypatch):
    import auto_onboard

    _lock_inner(monkeypatch)
    monkeypatch.setattr(auto_onboard, "authorized_prefixes", lambda _c: ["10.99.9.0/24"])
    with pytest.raises(sqlite3.OperationalError):
        auto_onboard.find_candidates(conn)


def test_1_收集分派_內層名單讀取鎖庫_整輪失敗_一台都不試(conn, monkeypatch):
    db.insert_hardware(conn, asset_serial="S1", ip="10.99.9.13", hostname="h-s1", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")

    _lock_inner(monkeypatch)
    tried = []
    with pytest.raises(sqlite3.OperationalError):
        cd.run_dispatch(conn, "10.99.9.13", prober=lambda _ip: [22], ttl_prober=lambda _ip: None,
                        ssh_prober=lambda h: tried.append(h) or (True, None), gap_seconds=0)
    assert tried == []
    st = conn.execute("SELECT status FROM collect_dispatch_run ORDER BY id DESC LIMIT 1").fetchone()
    assert st["status"] == "failed"


def test_1_OcpIndex預設名單_讀不到也往上拋(conn, monkeypatch):
    _lock_inner(monkeypatch)
    with pytest.raises(sqlite3.OperationalError):
        oe.OcpIndex.from_conn(conn)


def test_1_漏斗_名單讀不到_整頁報錯_不默默當沒有名單(conn, monkeypatch):
    import inspect

    import pipeline

    real = oe.esxi_host_names

    def _boom_from_pipeline(c):
        # 只在漏斗自己那一行呼叫時拋——別的呼叫點照常，才釘得住「漏斗不可吞成空名單」
        if inspect.currentframe().f_back.f_globals.get("__name__") == "pipeline":
            raise sqlite3.OperationalError("database is locked")
        return real(c)

    monkeypatch.setattr(oe, "esxi_host_names", _boom_from_pipeline)
    with pytest.raises(sqlite3.OperationalError):
        pipeline.summarize(conn)


def test_1_納管失敗清單_名單讀不到_整頁報錯_不默默多列(conn, monkeypatch):
    import onboard_failures

    _lock_inner(monkeypatch)
    with pytest.raises(sqlite3.OperationalError):
        onboard_failures.elsewhere_ips(conn)


def test_1_納管失敗清單_沒有source_record表_照舊(conn):
    import onboard_failures

    conn.execute("DROP TABLE source_record")
    conn.commit()
    assert isinstance(onboard_failures.elsewhere_ips(conn), dict)


# ---------------------------------------------------------------- (2) 收集端一格多位址
def _run(conn, ip):
    tried = []
    out = cd.run_dispatch(conn, ip, prober=lambda _ip: [22], ttl_prober=lambda _ip: None,
                          ssh_prober=lambda h: tried.append(h) or (True, None), gap_seconds=0)
    return out["results"][0], tried


def test_2_一格兩位址_第二個在vCenter名單_第一個也擋_不試登入(conn):
    # 第一個位址是主要位址、而且看起來已納管（collect_ok=1）——沒擋的話會拿收集帳號去試
    db.insert_hardware(conn, asset_serial="V1", ip="10.99.9.21, 10.99.9.20", hostname="h-v1", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, "10.99.9.20")
    r, tried = _run(conn, "10.99.9.21")
    assert tried == []
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE
    assert r.get("not_onboardable_kind") == "esxi"


def test_2_一格兩位址_都不在名單_照常試(conn):
    db.insert_hardware(conn, asset_serial="V2", ip="10.99.9.31, 10.99.9.30", hostname="h-v2", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, "10.99.9.99")
    r, tried = _run(conn, "10.99.9.31")
    assert r.get("not_onboardable_kind") != "esxi"
    assert tried, "一般主機（名單上沒有）要照常試登入，不可誤擋"


def test_2_讀取時重判_舊批次的列_同格其他位址在名單_改判VMware(conn):
    db.insert_hardware(conn, asset_serial="V4", ip="10.99.9.51, 10.99.9.50", hostname="h-v4", environment="測試",
                       asset_status="使用中", os="Red Hat Enterprise Linux 8")
    _vc(conn, "10.99.9.50")
    row = {"ip": "10.99.9.51", "status": cd.STATUS_NEEDS_CREDENTIAL, "alive": 1, "route": "ssh"}
    cd._rejudge_block(conn, row, oe.esxi_host_names(conn))
    assert row["status"] == cd.STATUS_NOT_ONBOARDABLE
    assert row["not_onboardable_kind"] == "esxi"


def test_2_人工指定成可收集_同格其他位址在名單_仍擋(conn):
    import os_override

    db.insert_hardware(conn, asset_serial="V5", ip="10.99.9.61, 10.99.9.60", hostname="h-v5", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, "10.99.9.60")
    import pipeline

    os_override.set_override(conn, "h-v5", "10.99.9.61", "V5", pipeline.OS_LINUX, None, None, "t")
    assert cd.override_of(os_override.active_map(conn), {"hostname": "h-v5", "ip": "10.99.9.61", "asset_serial": "V5"})
    r, tried = _run(conn, "10.99.9.61")
    assert tried == []
    assert r.get("not_onboardable_kind") == "esxi"


def test_2_一格兩位址_第一個在名單_第二個也擋(conn):
    db.insert_hardware(conn, asset_serial="V3", ip="10.99.9.40, 10.99.9.41", hostname="h-v3", environment="測試",
                       asset_status="使用中", collect_ok=1, os="Red Hat Enterprise Linux 8")
    _vc(conn, "10.99.9.40")
    r, tried = _run(conn, "10.99.9.41")
    assert tried == []
    assert r.get("not_onboardable_kind") == "esxi"
