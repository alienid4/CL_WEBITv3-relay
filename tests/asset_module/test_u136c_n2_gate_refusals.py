"""W-FIX-U136c（N2）：關卡自己的非 VMware 拒絕（豁免、退役／報廢、批次包一層）寫成 refused 之後，不可以被永久當成 VMware。

重現（第三次獨立審查 N2，revF/scen.py 的 D_*）：用真的寫入函式（單台 _login_gate／_log_onboard、批次 _opt_out_audit）寫下拒絕，
再把原因拿掉（取消豁免、改回使用中）——之後關卡要放行、6.1 不歸 ESXi、批次照常分類、排程照常納管（執行器被叫到）。
對照：同樣流程寫的是 VMware 拒絕 → 照擋（VMware 字樣永遠先判）。
全部假資料、假位址 10.99.x；socket 全擋、uname 探測換成不連線的假函式、納管執行器只記錄。
"""
import socket
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402

RHEL = "Red Hat Enterprise Linux 8.6"


def _no_net(*a, **k):
    raise socket.gaierror(socket.EAI_NONAME, "test: no network")


@pytest.fixture
def env(monkeypatch, tmp_path):
    for name in ("getaddrinfo", "gethostbyaddr", "gethostbyname", "gethostbyname_ex", "create_connection"):
        monkeypatch.setattr(socket, name, _no_net)
    monkeypatch.setattr(socket.socket, "connect", lambda self, *a, **k: (_ for _ in ()).throw(OSError("no connect")))
    import manage_state
    import onboard_eligibility as oe
    import quiet_window
    import root_key
    monkeypatch.setattr(manage_state, "probe_uname", lambda *a, **k: None)
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    monkeypatch.setattr(oe, "resolver_health", lambda conn: ("ok", "vc.example"))
    monkeypatch.setattr(quiet_window, "checkpoint", lambda *a, **k: True)
    monkeypatch.setattr(root_key, "deploy_enabled", lambda *a, **k: True)
    p = tmp_path / "n2.db"
    db.init_db(p)
    c = db.get_connection(p)
    import auto_onboard as ao
    import collect_log
    c.executescript(collect_log.TABLE_SQL)
    ao.save_segment(c, "10.99.150.")
    return c


def _host(c, serial, ip, status="使用中"):
    db.insert_hardware(c, asset_serial=serial, hostname=serial.lower(), ip=ip, os=RHEL, collect_ok=0,
                       asset_status=status, environment="測試")
    c.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) VALUES (datetime('now','localtime'), ?, 1, '22')",
              (ip,))
    c.commit()


def _sched(c):
    import auto_onboard as ao
    import onboard_engine as eng
    calls = []

    def ex(host, **kw):
        calls.append(host)
        return eng.OnboardResult(False, "execute", "fake executor (no connection)", "")
    ao.run_auto_onboard(c, "10.99.0.9", pubkey="ssh-ed25519 AAAATEST x", executor=ex,
                        cred_lookup=lambda ip: ("c", "u", "FAKE-PW"))
    return calls


def _write_refusal(c, ip, why, how):
    """用真的寫入函式寫下拒絕（不是自己拼 SQL）。"""
    if how == "manual":
        from _app_shared import _log_onboard
        _log_onboard(c, hardware_ip=ip, platform="linux", who="tester", ok=False, stage="refused", message=why,
                     trigger="manual", login_user="admin")
    elif how == "gate":
        from fastapi import HTTPException
        from routers import onboard as ro
        with pytest.raises(HTTPException):
            ro._login_gate(c, {"username": "tester"}, ip, "linux", "admin")
    elif how == "revoke_gate":
        from fastapi import HTTPException
        from routers import onboard as ro
        with pytest.raises(HTTPException):
            ro._login_gate(c, {"username": "tester"}, ip, "linux", "admin", trigger="revoke")
    else:
        import batch_onboard_service as bos
        bos._opt_out_audit(c, ip, None, "admin", "tester", 3, ok=False, stage="refused", detail=why)
    c.commit()


def _assert_not_vmware_and_onboardable(c, ip):
    import batch_onboard_service as bos
    import collect_dispatch as cd
    import onboard_eligibility as oe
    import onboard_failures as of
    assert oe.audit_vmware(c, ip) is None
    assert oe.platform_refusal(c, ip, ip, "linux") is None
    assert oe.platform_refusal(c, ip, ip, "windows") is None
    cd.run_dispatch(c, ip, prober=lambda x: [22], ttl_prober=lambda x: None, gap_seconds=0,
                    ssh_prober=lambda x, *a, **k: (False, "fake"), winrm_runner=lambda *a, **k: None)
    r = {x["ip"]: x for x in cd.latest_run(c)["results"]}[ip]
    assert r["tab"] != cd.TAB_ESXI and r.get("not_onboardable_kind") != "esxi", r
    # 取消納管（trigger=revoke）的那一列不算納管嘗試，last_attempts 不列——有列才比
    assert ((of.last_attempts(c, [ip]).get(ip) or {}).get("fail") or {}).get("short") != of.SHORT_VMWARE
    assert ip in {x["ip"] for x in bos.classify_targets(c, [ip])["run"]}
    assert _sched(c) == [ip], "原因拿掉之後排程照常納管（不被永久當成 VMware）"


@pytest.mark.parametrize("how", ["manual", "batch"])
def test_exempt_refusal_not_permanent_vmware(env, how):
    import onboard_eligibility as oe
    import onboard_exempt
    c = env
    ip = "10.99.150.21"
    _host(c, "D21", ip)
    onboard_exempt.add(c, ["D21"], "測試豁免", None, "tester")
    c.commit()
    why = oe.platform_refusal(c, ip, ip, "linux")
    assert why == oe.EXEMPT_REFUSAL
    _write_refusal(c, ip, why, how)
    onboard_exempt.remove(c, ["D21"], "tester")
    c.commit()
    _assert_not_vmware_and_onboardable(c, ip)


@pytest.mark.parametrize("how", ["gate", "revoke_gate", "manual", "batch"])
@pytest.mark.parametrize("status", ["報廢", "停用"])
def test_retired_refusal_not_permanent_vmware(env, how, status):
    import onboard_eligibility as oe
    c = env
    ip = "10.99.150.22"
    _host(c, "D22", ip, status=status)
    _t, why = oe.login_target_refusal(c, ip, allow_hostname=True)
    assert why and why.startswith(oe.RETIRED_REFUSAL_CORE), why
    _write_refusal(c, ip, why, how)
    assert c.execute("SELECT COUNT(*) FROM onboard_audit WHERE target_ip = ? AND stage = 'refused'", (ip,)).fetchone()[0] == 1
    c.execute("UPDATE hardware SET asset_status = '使用中' WHERE asset_serial = 'D22'")
    c.commit()
    _assert_not_vmware_and_onboardable(c, ip)


@pytest.mark.parametrize("how", ["manual", "batch"])
def test_retired_fixed_text_not_vmware(env, how):
    import onboard_eligibility as oe
    c = env
    ip = "10.99.150.23"
    _host(c, "D23", ip)
    _write_refusal(c, ip, oe.RETIRED_TARGET_ERROR, how)
    _assert_not_vmware_and_onboardable(c, ip)


@pytest.mark.parametrize("how", ["manual", "batch"])
def test_vmware_refusal_written_the_same_way_still_blocks(env, how):
    """對照：同樣的寫法寫的是 VMware 拒絕（含「豁免」「退役」字樣也一樣）→ 照擋、排程不登入。"""
    import onboard_eligibility as oe
    import onboard_engine as eng
    c = env
    ip = "10.99.150.24"
    _host(c, "D24", ip)
    for why in (eng.ESXI_REFUSED_MESSAGE, f"{oe.EXEMPT_REFUSAL}；VMware 設備不可納管",
                f"{oe.RETIRED_TARGET_ERROR}｜ESXi 不可納管"):
        _write_refusal(c, ip, why, how)
        assert oe.audit_vmware(c, ip), why
    assert oe.platform_refusal(c, ip, ip, "linux")
    assert _sched(c) == []


def test_host_dns_fail_refusal_not_vmware():
    """打主機名稱解析不到 IPv4（_login_address）寫進稽核（_login_gate 寫的是名稱）——讀回不算 VMware。"""
    import onboard_eligibility as oe
    m = f"主機名稱 host-a {oe.HOST_DNS_FAIL_CORE}"
    assert oe.audit_row_is_vmware("refused", m, "linux", 0) is False
    assert oe.audit_row_is_vmware("refused", f"批次自動納管（第 1 批）失敗：{m}｜這次選了不佈 root 收集金鑰", "linux", 0) is False


def test_auto_writes_override_esxi_as_refused(env, monkeypatch):
    """排程挑寫哪個 stage 跟讀回同一支：「人工指定為「ESXi」」（沒有 VMware 字樣）寫 refused、讀回算 VMware（主線也算）。"""
    import onboard_eligibility as oe
    import win_onboard
    c = env
    ip = "10.99.150.25"
    _host(c, "D25", ip)
    why = "人工指定為「ESXi」——另有納管方式，不走 Linux／AIX 納管（a 於 b）"
    orig = win_onboard.refusal
    win_onboard.refusal = lambda *a, **k: why
    try:
        assert _sched(c) == []
    finally:
        win_onboard.refusal = orig
    row = c.execute("SELECT stage, message FROM onboard_audit WHERE target_ip = ? ORDER BY id DESC LIMIT 1", (ip,)).fetchone()
    assert tuple(row) == ("refused", why)
    assert oe.audit_vmware(c, ip)
