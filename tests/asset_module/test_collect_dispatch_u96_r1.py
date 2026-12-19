"""W-U96a-R1：試登入判斷（P3、A3、A4、L1）與逐台查登記的對照表（P2）。

寧可少連：證據要對得上現在掛這個位址的現役登記、而且在最後一次取消納管之後；
對不上、或紀錄裡沒有可比對的資料，一律不試登入。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402

REAL_SSH_GATE = True  # 驗的是閘門本身，不吃 conftest 的預設


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _hw(conn, serial, ip, status="使用中", collect_ok=None, os="Red Hat Enterprise Linux 8", created_at=None,
        **kw):
    db.insert_hardware(conn, asset_serial=serial, ip=ip, hostname=f"h-{serial}", environment="測試",
                       asset_status=status, collect_ok=collect_ok, os=os, **kw)
    if created_at:
        conn.execute("UPDATE hardware SET created_at = ? WHERE asset_serial = ?", (created_at, serial))
        conn.commit()


def _audit(conn, ip, ok, trigger="manual", at=None):
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, created_at) "
                 "VALUES (?, 'linux', ?, ?, COALESCE(?, datetime('now','localtime')))", (ip, trigger, ok, at))
    conn.commit()


def _post_log(conn, serial, at):
    import collect_log

    collect_log._ensure(conn)
    conn.execute("INSERT INTO collect_attempt_log (at, kind, target, ok, message) "
                 "VALUES (?, 'post_onboard', ?, 1, 'ok')", (at, serial))
    conn.commit()


def _onb(conn, ip):
    return cd._ssh_onboarded(conn, ip, cd._known_asset(conn, ip))


def _run(conn, ip):
    tried = []
    out = cd.run_dispatch(conn, ip, prober=lambda _ip: [22], ttl_prober=lambda _ip: None,
                          ssh_prober=lambda h: tried.append(h) or (True, None), gap_seconds=0)
    return out["results"][0], tried


# ---------------------------------------------------------------- P3 位址回收
def test_P3a_舊機納管成功_退役_同位址登記新機_不可試(conn):
    _hw(conn, "OLD", "10.99.9.50", collect_ok=1, created_at="2026-01-01 00:00:00",
        collect_checked_at="2026-02-01 00:00:00")
    _audit(conn, "10.99.9.50", 1, at="2026-01-05 00:00:00")
    _post_log(conn, "OLD", "2026-01-05 00:10:00")
    conn.execute("UPDATE hardware SET asset_status='報廢' WHERE asset_serial='OLD'")
    conn.commit()
    _hw(conn, "NEW", "10.99.9.50", created_at="2026-06-01 00:00:00")      # 現役、未納管
    assert _onb(conn, "10.99.9.50") is False
    r, tried = _run(conn, "10.99.9.50")
    assert tried == [] and r["status"] == cd.STATUS_NEEDS_CREDENTIAL


def test_P3b_納管成功_取消_再納管失敗_不可試(conn):
    _hw(conn, "A", "10.99.9.51", collect_ok=1, created_at="2026-01-01 00:00:00",
        collect_checked_at="2026-01-02 00:00:00")
    _post_log(conn, "A", "2026-01-02 00:00:00")
    _audit(conn, "10.99.9.51", 1, at="2026-01-02 00:00:00")
    _audit(conn, "10.99.9.51", 1, trigger="revoke", at="2026-03-01 00:00:00")
    _audit(conn, "10.99.9.51", 0, at="2026-03-02 00:00:00")
    assert _onb(conn, "10.99.9.51") is False
    r, tried = _run(conn, "10.99.9.51")
    assert tried == []


def test_P3_取消後重新納管成功_照試(conn):
    _hw(conn, "A", "10.99.9.52", created_at="2026-01-01 00:00:00")
    _audit(conn, "10.99.9.52", 1, at="2026-01-02 00:00:00")
    _audit(conn, "10.99.9.52", 1, trigger="revoke", at="2026-03-01 00:00:00")
    assert _onb(conn, "10.99.9.52") is False
    _audit(conn, "10.99.9.52", 1, at="2026-03-02 00:00:00")
    assert _onb(conn, "10.99.9.52") is True


def test_P3_取消後收集成功才算_取消前的收集不算(conn):
    _hw(conn, "A", "10.99.9.53", collect_ok=1, created_at="2026-01-01 00:00:00",
        collect_checked_at="2026-02-01 00:00:00")
    _audit(conn, "10.99.9.53", 1, trigger="revoke", at="2026-03-01 00:00:00")
    _audit(conn, "10.99.9.53", 0, at="2026-03-02 00:00:00")
    assert _onb(conn, "10.99.9.53") is False
    conn.execute("UPDATE hardware SET collect_checked_at='2026-04-01 00:00:00' WHERE asset_serial='A'")
    conn.commit()
    assert _onb(conn, "10.99.9.53") is True


def test_P3_納管紀錄早於現役登記建立_不算(conn):
    _hw(conn, "A", "10.99.9.54", created_at="2026-06-01 00:00:00")
    _audit(conn, "10.99.9.54", 1, at="2026-01-01 00:00:00")
    assert _onb(conn, "10.99.9.54") is False
    _audit(conn, "10.99.9.54", 1, at="2026-06-02 00:00:00")
    assert _onb(conn, "10.99.9.54") is True


def test_P3_現役登記沒有建立時間_納管紀錄對不上_不試(conn):
    _hw(conn, "A", "10.99.9.55")
    conn.execute("UPDATE hardware SET created_at = NULL WHERE asset_serial='A'")
    conn.commit()
    _audit(conn, "10.99.9.55", 1)
    assert _onb(conn, "10.99.9.55") is False


def test_P3_沒登記_有納管紀錄也不試(conn):
    _audit(conn, "10.99.9.56", 1)
    r, tried = _run(conn, "10.99.9.56")
    assert tried == []


# ---------------------------------------------------------------- A3 VMware 優先
def test_A3_退役ESXi加現役Linux同位址_擋下不試(conn):
    _hw(conn, "ESX", "10.99.9.60", status="報廢", os="VMware ESXi 7.0")
    _hw(conn, "LNX", "10.99.9.60", collect_ok=1)
    assert cd._known_asset(conn, "10.99.9.60")["asset_serial"] == "LNX"
    assert cd._vmware_history(conn, "10.99.9.60") is True
    assert _onb(conn, "10.99.9.60") is False
    r, tried = _run(conn, "10.99.9.60")
    assert tried == [] and r["status"] == cd.STATUS_NOT_ONBOARDABLE
    assert "曾登記為 VMware 設備" in r["message"]


def test_A3_退役Linux加現役Linux_用現役照試(conn):
    _hw(conn, "OLD", "10.99.9.61", status="報廢")
    _hw(conn, "LNX", "10.99.9.61", collect_ok=1)
    assert cd._vmware_history(conn, "10.99.9.61") is False
    assert cd._known_asset(conn, "10.99.9.61")["asset_serial"] == "LNX"
    r, tried = _run(conn, "10.99.9.61")
    assert tried == ["10.99.9.61"]


def test_A3_判不出是不是VMware_當成是(conn, monkeypatch):
    import onboard_eligibility as oe

    _hw(conn, "LNX", "10.99.9.62", collect_ok=1)
    monkeypatch.setattr(oe, "is_vmware_platform", lambda a: (_ for _ in ()).throw(RuntimeError("規則壞了")))
    assert cd._vmware_history(conn, "10.99.9.62") is True
    assert _onb(conn, "10.99.9.62") is False


# ---------------------------------------------------------------- A4 次要位址不試登入
def test_A4_一格多個位址_次要位址認得登記但不試登入(conn):
    _hw(conn, "M", "10.99.9.70, 10.99.9.71", collect_ok=1)
    assert cd._known_asset(conn, "10.99.9.71")["asset_serial"] == "M"
    assert _onb(conn, "10.99.9.70") is True
    assert _onb(conn, "10.99.9.71") is False
    r, tried = _run(conn, "10.99.9.71")
    assert tried == [] and r["registered"]


# ---------------------------------------------------------------- L1 只有「表不存在」可放行
def test_L1_查取消納管出其他錯誤_一律不試(conn):
    _hw(conn, "A", "10.99.9.80", collect_ok=1)
    assert _onb(conn, "10.99.9.80") is True
    conn.execute("ALTER TABLE onboard_audit RENAME TO onboard_audit_x")
    conn.execute("CREATE TABLE onboard_audit (id INTEGER PRIMARY KEY, target_ip TEXT)")   # 少 trigger 欄
    conn.commit()
    assert _onb(conn, "10.99.9.80") is False


def test_L1_納管紀錄表不存在_照舊看其他證據(conn):
    _hw(conn, "A", "10.99.9.81", collect_ok=1)
    conn.execute("DROP TABLE onboard_audit")
    conn.commit()
    assert _onb(conn, "10.99.9.81") is True


# ---------------------------------------------------------------- P2 對照表
def test_P2_對照表查到的跟直接查資料庫一樣(conn):
    _hw(conn, "A", "10.99.9.90")
    _hw(conn, "OLD", "10.99.9.91", status="報廢")
    _hw(conn, "NEW", "10.99.9.91")
    _hw(conn, "M", "10.99.9.92 / 10.99.9.93")
    ips = ["10.99.9.90", "10.99.9.91", "10.99.9.92", "10.99.9.93", "10.99.9.94", "10.99.9.9"]
    direct = {ip: cd._known_asset(conn, ip) for ip in ips}
    with cd._use_asset_index(conn):
        via = {ip: cd._known_asset(conn, ip) for ip in ips}
        assert cd._ASSET_INDEX.get() is not None
    assert cd._ASSET_INDEX.get() is None
    assert via == direct and direct["10.99.9.91"]["asset_serial"] == "NEW" and direct["10.99.9.94"] is None
