"""W-B122-BE-R10：Antigravity 複核第八、九輪後指出的三項＋旗標一致。

- T1：週基準「全部判不出來」不可以當成功——共用資料讀不到就整輪失敗、不逐台重試；逐台後沒有任何一台可收而且有判不出來的台＝失敗；
  部分判不出來照跑（維持 R9）。失敗都不記「本週跑過」。
- T2：目錄清理夜間每分鐘挑下一台時不做名稱查詢；真的掃描時仍含反解。
- T3：盤後補跑遇到 failed 不標完成；同一天同一個原因的 warning 只記一次。
- T4：批次密碼試探、預檢在資產層被拒的結果有 vmware_unknown 旗標（跟同檔 VMware 分支、precheck_service 一致）。

名稱解析、反查一律假的；連線一律假的並斷言零次。例子位址一律 10.99.x。
"""
import datetime as dt
import json
import logging
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import db  # noqa: E402
import fleet_cache  # noqa: E402
import manage_state  # noqa: E402
import onboard_eligibility as oe  # noqa: E402

RHEL = "Red Hat Enterprise Linux 9.4"
T = "10.99.9.50"            # 反解名在 vCenter 名單上
N = "10.99.9.51"            # 一般主機
VC_NAME = "esx-r.example"


@pytest.fixture
def dns(monkeypatch):
    calls = {"fwd": [], "rev": []}

    def fwd(part):
        c = oe.canon_ip(part.strip().rstrip("."))
        if c is None:
            calls["fwd"].append(part)
        return {c} if c else set()

    def rev(ip):
        calls["rev"].append(ip)
        return {VC_NAME} if ip == T else {"lx-normal.example"}

    monkeypatch.setattr(oe, "_resolve_ips", fwd)
    monkeypatch.setattr(oe, "_reverse_names", rev)
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    return calls


@pytest.fixture(autouse=True)
def _fresh_warn(monkeypatch):
    import health_baseline as hb
    monkeypatch.setattr(hb, "_WARNED", {}, raising=False)


def world(tmp_path):
    fleet_cache.clear()
    p = tmp_path / f"w{len(list(tmp_path.iterdir()))}.db"
    db.init_db(p)
    c = db.get_connection(p)
    for serial, ip, host in (("T", T, "lx-r"), ("N", N, "lx-n")):
        db.insert_hardware(c, asset_serial=serial, ip=ip, hostname=host, environment="測試",
                           asset_status="使用中", collect_ok=1, os=RHEL)
    c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)", (json.dumps({"esxi_host": VC_NAME}),))
    c.commit()
    fleet_cache.clear()
    return c


def _boom(*a, **k):
    raise RuntimeError("database is locked")


# ================================================================ T1 週基準
def test_T1_整批與共用資料都讀不到_失敗_不逐台重試(tmp_path, monkeypatch, connect_calls):
    import health_baseline as hb
    c = world(tmp_path)
    monkeypatch.setattr(hb, "_target_ips", lambda conn: [T, N])
    n = {"vt": 0}

    def vt(*a, **k):
        n["vt"] += 1
        raise RuntimeError("database is locked")

    monkeypatch.setattr(oe, "vmware_targets", vt)
    monkeypatch.setattr(oe, "esxi_host_names", _boom)
    probed = []
    out = hb.run_weekly_baseline(c, _check_batch=lambda ips, **k: probed.extend(ips) or [])
    assert out["failed"] is True and out["error"] == hb.SHARED_READ_FAIL_WHY
    assert n["vt"] == 1                                       # 只有整批那一次，沒有逐台重判
    assert probed == [] and connect_calls == []
    assert not (db.get_setting(c, hb._LAST_RUN_KEY, "") or "")


def test_T1_共用資料讀得到_每台都判不出來_失敗(tmp_path, monkeypatch, connect_calls):
    import health_baseline as hb
    c = world(tmp_path)
    monkeypatch.setattr(hb, "_target_ips", lambda conn: [T, N])
    monkeypatch.setattr(oe, "vmware_targets", _boom)
    probed = []
    out = hb.run_weekly_baseline(c, _check_batch=lambda ips, **k: probed.extend(ips) or [])
    assert out["failed"] is True and out["error"] == hb.ALL_UNJUDGED_WHY
    assert {x["ip"] for x in out["skipped_unjudged"]} == {T, N}
    assert probed == [] and connect_calls == []
    assert not (db.get_setting(c, hb._LAST_RUN_KEY, "") or "")


def test_T1_段數超過上限的台是唯一一台_也算失敗(tmp_path, monkeypatch, connect_calls):
    import health_baseline as hb
    c = world(tmp_path)
    monkeypatch.setattr(hb, "_target_ips", lambda conn: [T])
    monkeypatch.setattr(oe, "vmware_targets", lambda conn, hosts, *a, **k: {h: oe.CELL_TOO_MANY_WHY for h in hosts})
    probed = []
    out = hb.run_weekly_baseline(c, _check_batch=lambda ips, **k: probed.extend(ips) or [])
    assert out["failed"] is True and out["skipped_unjudged"] == [{"ip": T, "reason": oe.CELL_TOO_MANY_WHY}]
    assert probed == [] and connect_calls == []
    assert not (db.get_setting(c, hb._LAST_RUN_KEY, "") or "")


def test_T1_部分判不出來_照跑_記本週跑過(tmp_path, monkeypatch, connect_calls):
    import health_baseline as hb
    c = world(tmp_path)
    monkeypatch.setattr(hb, "_target_ips", lambda conn: [T, N])
    real = oe.vmware_targets

    def vt(conn, hosts, *a, **k):
        if T in hosts:
            raise RuntimeError("假的判斷故障")
        return real(conn, hosts, *a, **k)

    monkeypatch.setattr(oe, "vmware_targets", vt)
    monkeypatch.setattr(manage_state, "collect_platform_of", lambda conn, ip, *a, **k: "linux")
    probed = []
    out = hb.run_weekly_baseline(c, _check_batch=lambda ips, **k: probed.extend(ips) or [])
    assert probed == [N] and not out.get("failed")
    assert out["skipped_unjudged"] == [{"ip": T, "reason": oe.JUDGE_ERROR_WHY}]
    assert db.get_setting(c, hb._LAST_RUN_KEY, "")
    assert connect_calls == []


def test_T1_其餘都是沒勾選的Windows_有判不出來_也算失敗(tmp_path, monkeypatch, connect_calls):
    import health_baseline as hb
    import win_onboard
    c = world(tmp_path)
    monkeypatch.setattr(hb, "_target_ips", lambda conn: [T, N])
    real = oe.vmware_targets

    def vt(conn, hosts, *a, **k):
        if T in hosts:
            raise RuntimeError("假的判斷故障")
        return real(conn, hosts, *a, **k)

    monkeypatch.setattr(oe, "vmware_targets", vt)
    monkeypatch.setattr(manage_state, "collect_platform_of", lambda conn, ip, *a, **k: "windows")
    monkeypatch.setattr(win_onboard, "is_opted_in", lambda conn, ip: False)
    probed = []
    out = hb.run_weekly_baseline(c, _check_batch=lambda ips, **k: probed.extend(ips) or [])
    assert out["failed"] is True and out["error"] == hb.ALL_UNJUDGED_WHY and probed == []
    assert not (db.get_setting(c, hb._LAST_RUN_KEY, "") or "")
    assert connect_calls == []


# ================================================================ T2 目錄清理夜間
def test_T2_夜間挑下一台不做名稱查詢_真的掃描仍反解(tmp_path, dns, monkeypatch, connect_calls):
    import dir_housekeeping as hk
    import quiet_window as qw
    c = world(tmp_path)
    monkeypatch.setattr(hk, "night_enabled", lambda conn: True)
    monkeypatch.setattr(qw, "defer_if_quiet", lambda *a, **k: False)
    monkeypatch.setattr(hk, "night_targets", lambda conn: [("N", 95.0), ("T", 90.0)])
    monkeypatch.setattr(hk, "is_running", lambda: False)
    queued = []
    monkeypatch.setattr(hk, "queue_scan", lambda conn, serials, *a, **k: queued.extend(serials) or {"queued": 1})
    now = dt.datetime(2026, 12, 5, 21, 0, 0)
    dns["rev"].clear()
    dns["fwd"].clear()
    out = hk.night_tick(c, now=now)
    assert dns["rev"] == [] and dns["fwd"] == []             # 每分鐘一次的挑選：名稱查詢 0 次
    assert queued == ["N"] and out.get("queued") == "N"

    class Boom:
        def __getattr__(self, name):
            pytest.fail(f"不可以連線（runner.{name}）")

    res = hk.scan_host(c, "T", runner=Boom(), win_runner=Boom(), now=dt.datetime(2026, 12, 5, 19, 0, 0))
    assert res["status"] == "failed" and "VMware" in res["note"]       # 真的掃描：反解名在名單 → 不連
    assert dns["rev"]                                                  # 這一次有反解
    assert connect_calls == []


# ================================================================ T3 補跑與日誌
def test_T3_盤後補跑遇failed不標完成(tmp_path, monkeypatch):
    import health_baseline as hb
    import scan_service
    monkeypatch.setattr(hb, "run_weekly_baseline", lambda conn: {"targets": 0, "saved": 0, "failed": True,
                                                                  "error": "讀不到要收的主機名單"})
    ok, detail = scan_service._catchup_result(scan_service._catchup_health(None))
    assert ok is False and "讀不到" in detail


def test_T3_補跑結果只有failed沒有error_也算失敗():
    import scan_service
    ok, _ = scan_service._catchup_result({"targets": 0, "saved": 0, "failed": True})
    assert ok is False


def test_T3_盤後補跑_正常跑完照樣算成功(tmp_path, monkeypatch):
    import health_baseline as hb
    import scan_service
    monkeypatch.setattr(hb, "run_weekly_baseline", lambda conn: {"targets": 2, "saved": 2, "skipped_unjudged": []})
    assert scan_service._catchup_result(scan_service._catchup_health(None)) == (True, "")


def test_T3_同一天同原因warning只一筆(tmp_path, monkeypatch, caplog):
    import account_inventory
    import health_baseline as hb
    c = world(tmp_path)
    monkeypatch.setattr(account_inventory, "list_collectable_hosts", _boom)
    with caplog.at_level(logging.WARNING, logger="health_baseline"):
        for _ in range(3):
            assert hb.run_weekly_baseline(c, _check_batch=lambda ips, **k: [])["failed"] is True
    assert len([r for r in caplog.records if "讀不到要收的主機名單" in r.getMessage()]) == 1


def test_T3_全部判不出來warning也只一筆(tmp_path, monkeypatch, caplog):
    import health_baseline as hb
    c = world(tmp_path)
    monkeypatch.setattr(hb, "_target_ips", lambda conn: [T])
    monkeypatch.setattr(oe, "vmware_targets", lambda conn, hosts, *a, **k: {h: oe.CELL_TOO_MANY_WHY for h in hosts})
    with caplog.at_level(logging.WARNING, logger="health_baseline"):
        for _ in range(3):
            hb.run_weekly_baseline(c, _check_batch=lambda ips, **k: [])
    assert len([r for r in caplog.records if "判不出來" in r.getMessage()]) == 1


# ================================================================ T4 資產層被拒的旗標
from test_v2_port_b23_review4 import env  # noqa: E402,F401


@pytest.mark.parametrize("why,vm,unknown", [
    (oe.JUDGE_ERROR_WHY, False, True),
    (oe.ELIGIBILITY_FAIL_ERROR, False, True),
    ("VMware 平台（ESXi／vCenter）——不登入、不納管", True, False),
    ("已標記為非納管設備（豁免）——要納管請先在納管頁取消豁免", False, False),
])
def test_T4_試密碼與預檢_資產層被拒_有判不出來旗標(env, monkeypatch, why, vm, unknown):
    client, tried, tmp = env
    monkeypatch.setattr(oe, "_resolve_ips", lambda p: {oe.canon_ip(p.strip())} if oe.canon_ip(p.strip()) else set())
    monkeypatch.setattr(oe, "_reverse_names", lambda ip: set())
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    monkeypatch.setattr(oe, "platform_refusal", lambda *a, **k: why)
    bp = client.post("/api/onboard/batch-probe", json={"ips": ["10.99.9.70"], "username": "root", "passwords": ["x1x"]})
    assert bp.status_code == 200, bp.text
    row = bp.json()["results"][0]
    assert row["vmware"] is vm and row["vmware_unknown"] is unknown, row
    pc = client.post("/api/onboard/precheck", json={"ips": ["10.99.9.70"], "username": "root", "password": "x1x"})
    assert pc.status_code == 200, pc.text
    prow = pc.json()["results"][0]
    assert prow["vmware"] is vm and prow["vmware_unknown"] is unknown, prow
    assert tried == []
