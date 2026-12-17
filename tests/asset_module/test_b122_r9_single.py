"""W-B122-BE-R9：第七輪複審的中級項。

- S1：單台路徑（使用者指定一台、only_serial）補名稱反解——每條另過 onboard_eligibility.vmware_connect_refusal。
  情境：登記是 RHEL、主機名普通，只有「反解出來的名稱」在 vCenter 名單上（esx-r.example）。標準判斷會擋，
  第七輪複審實測 drop_vmware_targets／_gate／resolve_hosts／_targets 都放行。每條路徑一支：反解名在名單 → 不連（connect_calls == []）；
  一般主機（反解名不在名單）照常往下走。
- S4：週基準遇判斷出錯——出錯的那幾台略過並寫明原因、留 warning，其他台照跑；整份名單讀不到時全部略過、不當成功。

名稱解析、反查一律假的；連線一律假的並斷言零次。例子位址一律 10.99.x。
"""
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
WIN = "Microsoft Windows Server 2019"
T = "10.99.9.50"            # 反解名在名單上的那台
N = "10.99.9.51"            # 一般主機
VC_NAME = "esx-r.example"


class Dns:
    """假的正解／反解。rev[ip] = 反解名稱；boom＝反解丟例外（判斷出錯）。"""

    def __init__(self):
        self.rev = {T: {VC_NAME}, N: {"lx-normal.example"}}
        self.boom: set = set()
        self.rev_calls: list = []

    def resolve(self, part):
        c = oe.canon_ip(part.strip().rstrip("."))
        return {c} if c else set()

    def reverse(self, ip):
        self.rev_calls.append(ip)
        if ip in self.boom:
            raise RuntimeError("假的反解故障")
        return set(self.rev.get(ip, ()))


@pytest.fixture
def dns(monkeypatch):
    d = Dns()
    monkeypatch.setattr(oe, "_resolve_ips", d.resolve)
    monkeypatch.setattr(oe, "_reverse_names", d.reverse)
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    return d


@pytest.fixture(autouse=True)
def _fresh_warn(monkeypatch):
    """R10（T3）：週基準 warning 同一天同原因只記一次（模組旗標）——每支測試從空的開始。"""
    import health_baseline as hb
    monkeypatch.setattr(hb, "_WARNED", {}, raising=False)


@pytest.fixture
def qw_open(monkeypatch):
    import quiet_window
    monkeypatch.setattr(quiet_window, "checkpoint", lambda *a, **k: True)


def world(tmp_path, os_=RHEL):
    fleet_cache.clear()
    p = tmp_path / f"w{len(list(tmp_path.iterdir()))}.db"
    db.init_db(p)
    c = db.get_connection(p)
    for serial, ip, host in (("T", T, "lx-r"), ("N", N, "lx-n")):
        db.insert_hardware(c, asset_serial=serial, ip=ip, hostname=host, environment="測試",
                           asset_status="使用中", collect_ok=1, os=os_)
    c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)", (json.dumps({"esxi_host": VC_NAME}),))
    c.commit()
    fleet_cache.clear()
    return c


def _is_refused_vmware(entries, serial="T"):
    hit = [e for e in entries if e.get("asset_serial") == serial]
    assert hit, entries
    assert hit[0]["vmware"] is True and hit[0]["vmware_unknown"] is False, hit
    assert "VMware" in hit[0]["reason"] or "ESXi" in hit[0]["reason"], hit
    return hit[0]


# ================================================================ 前提：標準判斷擋、批次過濾不擋（不反解）
def test_前提_標準判斷擋_批次過濾維持不反解(tmp_path, dns):
    c = world(tmp_path)
    assert oe.vmware_connect_refusal(c, "T")[0] == "vmware"
    kept, _ = manage_state.drop_vmware_targets(c, [dict(r) for r in c.execute("SELECT asset_serial, ip FROM hardware")])
    assert {r["asset_serial"] for r in kept} == {"T", "N"}          # 批次：維持不反解（入口表寫明）


# ================================================================ S1：帳號收集（only_serial）
def test_S1_帳號收集_單台_反解名在名單_不連(tmp_path, dns, qw_open, monkeypatch, connect_calls):
    import account_inventory as ai
    reached = []
    monkeypatch.setattr(ai, "_platform_for", lambda conn, ip, serial=None: reached.append(ip) or "unknown")
    c = world(tmp_path)
    out = ai.collect_accounts(c, only_serial="T")
    assert reached == [] and connect_calls == []
    _is_refused_vmware(out["skipped"])


def test_S1_帳號收集_單台_一般主機照常(tmp_path, dns, qw_open, monkeypatch):
    import account_inventory as ai
    reached = []
    monkeypatch.setattr(ai, "_platform_for", lambda conn, ip, serial=None: reached.append(ip) or "unknown")
    c = world(tmp_path)
    ai.collect_accounts(c, only_serial="N")
    assert reached == [N]


def test_S1_帳號收集_判斷出錯_寫判不出來不寫VMware(tmp_path, dns, qw_open, monkeypatch, connect_calls):
    import account_inventory as ai
    dns.boom.add(T)
    monkeypatch.setattr(ai, "_platform_for", lambda *a, **k: pytest.fail("判不出來不可以往下走"))
    c = world(tmp_path)
    out = ai.collect_accounts(c, only_serial="T")
    hit = [e for e in out["skipped"] if e.get("asset_serial") == "T"][0]
    assert hit["vmware"] is False and hit["vmware_unknown"] is True
    assert hit["reason"] == oe.JUDGE_ERROR_WHY and connect_calls == []


# ================================================================ S1：服務盤點、軟體盤點（only_serial）
@pytest.mark.parametrize("modname,fn", [("service_inventory", "collect_services"), ("software_inventory", "collect_software")])
def test_S1_服務軟體盤點_單台_反解名在名單_不連(tmp_path, dns, qw_open, monkeypatch, connect_calls, modname, fn):
    import importlib
    import service_inventory
    mod = importlib.import_module(modname)
    reached = []
    monkeypatch.setattr(service_inventory, "_platform_for", lambda conn, ip, serial=None: reached.append(ip) or "unknown")
    c = world(tmp_path)
    out = getattr(mod, fn)(c, only_serial="T")
    assert reached == [] and connect_calls == []
    _is_refused_vmware(out["skipped"])


@pytest.mark.parametrize("modname,fn", [("service_inventory", "collect_services"), ("software_inventory", "collect_software")])
def test_S1_服務軟體盤點_單台_一般主機照常(tmp_path, dns, qw_open, monkeypatch, modname, fn):
    import importlib
    import service_inventory
    mod = importlib.import_module(modname)
    reached = []
    monkeypatch.setattr(service_inventory, "_platform_for", lambda conn, ip, serial=None: reached.append(ip) or "unknown")
    c = world(tmp_path)
    getattr(mod, fn)(c, only_serial="N")
    assert reached == [N]


# ================================================================ S1：目錄清理掃描（_gate：scan_host、夜間）
def test_S1_目錄清理_單台_反解名在名單_不掃(tmp_path, dns, connect_calls):
    import datetime as dt
    import dir_housekeeping as hk

    class Boom:
        def __getattr__(self, name):
            pytest.fail(f"不可以連線（runner.{name}）")

    c = world(tmp_path)
    host, why = hk._gate(c, "T")
    assert host is None and "VMware" in why
    out = hk.scan_host(c, "T", runner=Boom(), win_runner=Boom(), now=dt.datetime(2026, 12, 5, 19, 0, 0))
    assert out["status"] == "failed" and "VMware" in out["note"]
    assert connect_calls == []


def test_S1_目錄清理_單台_一般主機照常(tmp_path, dns):
    import dir_housekeeping as hk
    c = world(tmp_path)
    host, why = hk._gate(c, "N")
    assert why is None and host["ip"] == N


def test_S1_目錄清理_只顯示的輪詢不做名稱查詢(tmp_path, dns):
    import dir_housekeeping as hk
    c = world(tmp_path)
    dns.rev_calls.clear()
    hk.host_latest(c, N)
    assert dns.rev_calls == []                 # 每 10 秒輪詢：不反解（真的掃描時 scan_host 才反解）


# ================================================================ S1：硬體規格、OS 重建、Windows 排程（only_serial）
def test_S1_硬體規格_單台_反解名在名單_不連(tmp_path, dns, qw_open, monkeypatch, connect_calls):
    import host_spec_collector as hs
    got = []
    monkeypatch.setattr(hs, "_collect_targets", lambda conn, targets, *a, **k: got.extend(t["ip"] for t in targets))
    c = world(tmp_path)
    out = hs.run_collection(c, only_serial="T")
    assert got == [] and connect_calls == [] and out["unsupported"] == 1


def test_S1_硬體規格_單台_一般主機照常(tmp_path, dns, qw_open, monkeypatch):
    import host_spec_collector as hs
    got = []
    monkeypatch.setattr(hs, "_collect_targets", lambda conn, targets, *a, **k: got.extend(t["ip"] for t in targets))
    c = world(tmp_path)
    hs.run_collection(c, only_serial="N")
    assert got == [N]


def test_S1_OS重建_單台_反解名在名單_不連(tmp_path, dns, monkeypatch, connect_calls):
    import os_rebuild_collector as orc
    reached = []
    monkeypatch.setattr(manage_state, "collect_platform_of", lambda conn, ip, *a, **k: reached.append(ip) or "aix")
    c = world(tmp_path)
    out = orc.run_collection(c, only_serial="T")
    assert reached == [] and connect_calls == []
    hit = _is_refused_vmware(out["unsupported_detail"])
    assert hit["reason"] == orc.ESXI_SKIP_REASON


def test_S1_OS重建_單台_一般主機照常(tmp_path, dns, monkeypatch):
    import os_rebuild_collector as orc
    reached = []
    monkeypatch.setattr(manage_state, "collect_platform_of", lambda conn, ip, *a, **k: reached.append(ip) or "aix")
    c = world(tmp_path)
    orc.run_collection(c, only_serial="N")
    assert reached == [N]


def test_S1_Windows排程_單台_反解名在名單_不連(tmp_path, dns, monkeypatch, connect_calls):
    import schedule_inventory as si
    reached = []
    monkeypatch.setattr(manage_state, "collect_platform_of", lambda conn, ip, *a, **k: reached.append(ip) or "linux")
    c = world(tmp_path, os_=WIN)
    out = si.collect_windows(c, only_serial="T", runner=lambda *a, **k: pytest.fail("不可以連線"))
    assert reached == [] and connect_calls == []
    _is_refused_vmware(out["unsupported_detail"])


def test_S1_Windows排程_單台_一般主機照常(tmp_path, dns, monkeypatch):
    import schedule_inventory as si
    reached = []
    monkeypatch.setattr(manage_state, "collect_platform_of", lambda conn, ip, *a, **k: reached.append(ip) or "linux")
    c = world(tmp_path, os_=WIN)
    si.collect_windows(c, only_serial="N")
    assert reached == [N]


# ================================================================ S1：儲存設備憑證（單一 IP）
class _Body:
    def __init__(self, ip):
        self.ip, self.credential, self.username, self.password = ip, "stor1", None, None


def test_S1_儲存設備憑證_反解名在名單_不交出憑證(tmp_path, dns, monkeypatch):
    import _app_shared
    import credential_store
    from fastapi import HTTPException
    monkeypatch.setattr(_app_shared, "_can_edit_nav", lambda *a, **k: True)
    monkeypatch.setattr(credential_store, "resolve_storage", lambda *a, **k: pytest.fail("不可以取用憑證"))
    c = world(tmp_path)
    with pytest.raises(HTTPException) as ei:
        _app_shared.resolve_storage_login(c, _Body(T), {"username": "admin"})
    assert ei.value.status_code == 400 and "VMware" in str(ei.value.detail)


def test_S1_儲存設備憑證_一般位址照常(tmp_path, dns, monkeypatch):
    import _app_shared
    import credential_store
    monkeypatch.setattr(_app_shared, "_can_edit_nav", lambda *a, **k: True)
    monkeypatch.setattr(credential_store, "resolve_storage", lambda conn, name, ip: ("u", "p"))
    monkeypatch.setattr(credential_store, "audit_use", lambda *a, **k: None)
    c = world(tmp_path)
    assert _app_shared.resolve_storage_login(c, _Body(N), {"username": "admin"}) == ("u", "p")


# ================================================================ S1：檔案傳送（抓回、列目錄＝單台；只勾一台）
from test_transfer_q94 import env  # noqa: E402,F401


def _vc_reverse(env, monkeypatch, ip="10.99.8.1"):
    c = env.conn()
    c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)", (json.dumps({"esxi_host": VC_NAME}),))
    c.commit()
    c.close()
    fleet_cache.clear()
    monkeypatch.setattr(oe, "_resolve_ips", lambda p: {oe.canon_ip(p.strip())} if oe.canon_ip(p.strip()) else set())
    monkeypatch.setattr(oe, "_reverse_names", lambda x: {VC_NAME} if x == ip else set())
    monkeypatch.setattr(oe, "_ptr_lookup", lambda x: set())


def test_S1_抓回_單台_反解名在名單_不連(env, monkeypatch, connect_calls):
    env.fake.put("10.99.8.1", "/tmp", "a.dump", b"D" * 10)
    _vc_reverse(env, monkeypatch)
    r = env.admin.post("/api/transfer/pull", json={"ip": "10.99.8.1", "name": "a.dump"})
    assert r.status_code == 400 and "VMware" in r.text, r.text
    assert env.fake.calls == [] and connect_calls == []


def test_S1_列目錄_單台_反解名在名單_不連(env, monkeypatch, connect_calls):
    _vc_reverse(env, monkeypatch)
    r = env.admin.get("/api/transfer/host-files", params={"ip": "10.99.8.1"})
    assert r.status_code == 400 and "VMware" in r.text, r.text
    assert env.fake.calls == [] and connect_calls == []


def test_S1_抓回與列目錄_一般主機照常(env, monkeypatch):
    env.fake.put("10.99.8.1", "/tmp", "a.dump", b"D" * 10)
    _vc_reverse(env, monkeypatch, ip="10.99.8.2")          # 名單上的是另一台
    r = env.admin.get("/api/transfer/host-files", params={"ip": "10.99.8.1"})
    assert r.status_code == 200, r.text
    assert any(x[1] == "10.99.8.1" for x in env.fake.calls)


def test_S1_只勾一台的傳送預檢也反解_兩台以上維持批次(env, monkeypatch):
    import transfer_service as svc
    _vc_reverse(env, monkeypatch)
    c = env.conn()
    try:
        with pytest.raises(svc.TransferError) as ei:
            svc.resolve_hosts(c, ["10.99.8.1"])
        assert "VMware" in str(ei.value)
        assert len(svc.resolve_hosts(c, ["10.99.8.1", "10.99.8.2"])) == 2      # 批次：維持不反解（入口表寫明）
    finally:
        c.close()


# ================================================================ S4：週基準遇判斷出錯
def test_S4_週基準_某幾台判斷出錯_略過寫原因_其他台照跑(tmp_path, monkeypatch, caplog, connect_calls):
    import health_baseline as hb

    c = world(tmp_path)
    monkeypatch.setattr(hb, "_target_ips", lambda conn: [T, N])
    real = oe.vmware_targets

    def judge(conn, hosts, *a, **k):
        if T in hosts:
            raise RuntimeError("假的判斷故障")
        return real(conn, hosts, *a, **k)

    monkeypatch.setattr(oe, "vmware_targets", judge)
    monkeypatch.setattr(manage_state, "collect_platform_of", lambda conn, ip, *a, **k: "linux")
    probed = []
    with caplog.at_level(logging.WARNING, logger="health_baseline"):
        out = hb.run_weekly_baseline(c, _check_batch=lambda ips, **k: probed.extend(ips) or [])
    assert probed == [N]                                    # 其他台照跑
    assert out["skipped_unjudged"] == [{"ip": T, "reason": oe.JUDGE_ERROR_WHY}]
    assert out["skipped_vmware"] == 0                       # 判不出來不算成 VMware
    assert any(T in r.getMessage() and "RuntimeError" in r.getMessage() for r in caplog.records)
    assert connect_calls == []


def test_S4_週基準_整份名單讀不到_全部略過_不當成功(tmp_path, monkeypatch, caplog):
    import account_inventory
    import health_baseline as hb

    c = world(tmp_path)
    monkeypatch.setattr(account_inventory, "list_collectable_hosts",
                        lambda conn: (_ for _ in ()).throw(RuntimeError("database is locked")))
    called = []
    with caplog.at_level(logging.WARNING, logger="health_baseline"):
        out = hb.run_weekly_baseline(c, _check_batch=lambda ips, **k: called.append(ips) or [])
    assert called == []
    assert out["failed"] is True and out["error"] == hb.LIST_READ_FAIL_WHY and out["saved"] == 0
    assert not (db.get_setting(c, hb._LAST_RUN_KEY, "") or "")          # 不記「本週跑過」：下一輪重試
    assert any("database is locked" in r.getMessage() for r in caplog.records)


def test_S4_排程_名單讀不到不標已依排程執行(tmp_path, monkeypatch):
    import health_baseline as hb
    import quiet_window as qw
    import scan_service

    c = world(tmp_path)
    monkeypatch.setattr(hb, "baseline_due", lambda conn, now: True)
    monkeypatch.setattr(qw, "defer_if_quiet", lambda *a, **k: False)
    ran = []
    monkeypatch.setattr(hb, "run_weekly_baseline", lambda conn: ran.append(1) or {
        "targets": 0, "saved": 0, "failed": True, "error": "讀不到要收的主機名單"})
    done = []
    monkeypatch.setattr(qw, "pending_finish", lambda *a, **k: done.append(a))
    scan_service._health_baseline_tick(c)
    assert ran == [1] and done == []
