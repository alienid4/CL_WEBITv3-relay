"""W-FIX-U136c（B-1）：登記寫一般 Linux、只靠 PTR 反解（IP → vCenter 名單上的 ESXi 完整名稱）才認得出是 ESXi 的主機——
DNS 壞掉時每個入口都不可以登入（執行器／登入函式呼叫 0 次）；DNS 恢復後判成 VMware 並擋。

DNS 用 socket 層的假函式模擬（真的 _ptr_lookup／_resolve_ips／resolver_health 照跑）：
  broken＝反查逾時（socket.timeout）＋正解暫時失敗（EAI_AGAIN）；ptr_broken＝正解正常、只有反查逾時；
  ok＝反查回名單上的 ESXi 名稱。
改前（6a5f6037／主線）：人在場的入口（單台、取消納管、批次、試密碼、預檢）把反查失敗當成「沒有名稱」→ 會登入（真少擋）。
收集分派（run_dispatch）整機隊不做反查（設計如此、主線相同）：DNS 好壞結果一樣、反查 0 次——寫在最後一支。

W-FIX-U136d（D1）：這道改成系統設定 onboard_ptr_fail_closed 開的時候才生效（預設關＝主線），而且只有四個入口
（人工單台納管、批次啟動＋背景每台、試密碼、預檢）。這支測試整支在「開」的設定下跑（fixture 寫設定）；
取消納管不在四個入口裡（主管裁定維持主線），從「DNS 壞＝不登入」那支拿掉，改在 test_u136d_ptr_setting.py 驗「開也照主線」。
「關」的對照（每個入口＝主線行為）也在 test_u136d_ptr_setting.py。
全部假資料、假位址 10.99.x；不連線（socket 全擋、執行器只記錄）。
"""
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402

RHEL = "Red Hat Enterprise Linux 8.6"
T = "10.99.177.10"                       # 只靠 PTR 才認得出的 ESXi（登記寫 RHEL）
ESX_FQDN = "esx-ptr01.lab.example"       # vCenter 名單上的名稱（只有 FQDN）
ESX_FWD = "10.99.177.200"                # 名單名稱正解出來的位址（不是 T：T 只能靠反解對上）
_PW = "p"                                # 假的，不會送到任何地方（登入函式全部換掉）


class Dns:
    def __init__(self):
        self.mode = "ok"
        self.rev_calls: list = []

    def gethostbyaddr(self, ip):
        self.rev_calls.append(ip)
        if self.mode in ("broken", "ptr_broken"):
            raise socket.timeout("test: reverse lookup timed out")
        if ip == T:
            return ESX_FQDN, [], [ip]
        raise socket.herror(1, "test: host not found")

    def getaddrinfo(self, host, *a, **k):
        if self.mode == "broken":
            raise socket.gaierror(socket.EAI_AGAIN, "test: temporary failure")
        if str(host).rstrip(".").lower() == ESX_FQDN:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ESX_FWD, 0))]
        raise socket.gaierror(socket.EAI_NONAME, "test: no such name")


def _no_net(*a, **k):
    raise OSError("test: no connect")


@pytest.fixture
def env(monkeypatch, tmp_path):
    d = Dns()
    monkeypatch.setattr(socket, "gethostbyaddr", d.gethostbyaddr)
    monkeypatch.setattr(socket, "getaddrinfo", d.getaddrinfo)
    for name in ("gethostbyname", "gethostbyname_ex", "create_connection"):
        monkeypatch.setattr(socket, name, _no_net)
    monkeypatch.setattr(socket.socket, "connect", lambda self, *a, **k: _no_net())
    import manage_state
    import onboard_eligibility as oe
    import quiet_window
    import root_key
    monkeypatch.setattr(oe, "_local_only_names", lambda: set())       # 不讀本機 hosts 檔
    monkeypatch.setattr(manage_state, "probe_uname", lambda *a, **k: None)
    monkeypatch.setattr(quiet_window, "checkpoint", lambda *a, **k: True)
    monkeypatch.setattr(quiet_window, "confirm_from_request", lambda *a, **k: None)
    monkeypatch.setattr(root_key, "deploy_enabled", lambda *a, **k: True)
    p = tmp_path / "b1.db"
    db.init_db(p)
    c = db.get_connection(p)
    import auto_onboard as ao
    import collect_log
    import json
    c.executescript(collect_log.TABLE_SQL)
    ao.save_segment(c, "10.99.177.")
    db.insert_hardware(c, asset_serial="B1", hostname="lx-ptr01", ip=T, os=RHEL, collect_ok=0,
                       asset_status="使用中", environment="測試")
    c.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) VALUES (datetime('now','localtime'), ?, 1, '22')",
              (T,))
    c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)", (json.dumps({"esxi_host": ESX_FQDN}),))
    c.commit()
    db.set_setting(c, oe.PTR_FAIL_CLOSED_SETTING, "1")     # W-FIX-U136d（D1）：這支整支在「開」的設定下跑
    from fleet_cache import clear
    clear()
    yield SimpleNamespace(c=c, dns=d, path=p)
    c.close()


MODES_BROKEN = ["broken", "ptr_broken"]


# ── 前提：判定本身 ──────────────────────────────────────────────────────────────
def test_premise_dns_ok_is_vmware_dns_broken_is_unknown(env):
    import onboard_eligibility as oe
    env.dns.mode = "ok"
    _t, why = oe.login_target_refusal(env.c, T, allow_hostname=True, ptr_fail_closed=True)
    assert why and oe.is_vmware_text(why) and not oe.is_vmware_unknown_text(why), why
    for m in MODES_BROKEN:
        env.dns.mode = m
        _t, why = oe.login_target_refusal(env.c, T, allow_hostname=True, ptr_fail_closed=True)
        assert why == f"沒有登入：{oe.PTR_UNKNOWN_WHY}", (m, why)
        assert oe.is_vmware_unknown_text(why) and not oe.audit_row_is_vmware("refused", why, "linux", 0)
    # 名單外、反查正常沒有 PTR 的一般主機照常可以登入（不是全部擋）
    env.dns.mode = "ok"
    assert oe.login_target_refusal(env.c, "10.99.177.11", allow_hostname=True, ptr_fail_closed=True)[1] is None


# ── 排程自動納管 ────────────────────────────────────────────────────────────────
def _sched(c):
    import auto_onboard as ao
    import onboard_engine as eng
    calls = []

    def ex(host, **kw):
        calls.append(host)
        return eng.OnboardResult(False, "execute", "fake executor (no connection)", "")
    ao.run_auto_onboard(c, "10.99.0.9", pubkey="ssh-ed25519 AAAATEST x", executor=ex,
                        cred_lookup=lambda ip: ("c", "u", _PW))
    return calls


@pytest.mark.parametrize("mode", MODES_BROKEN)
def test_scheduler_dns_broken_no_executor(env, mode):
    env.dns.mode = mode
    assert _sched(env.c) == []


def test_scheduler_dns_ok_blocks_as_vmware(env):
    import onboard_eligibility as oe
    env.dns.mode = "ok"
    assert _sched(env.c) == []
    assert oe.audit_vmware(env.c, T), "DNS 正常：反解對上名單＝VMware，寫 refused"


# ── 人工單台 /api/onboard 與取消納管 /api/onboard/revoke ───────────────────────
def _manual(c, monkeypatch, *, revoke=False):
    import onboard_engine as eng
    from fastapi import HTTPException
    from routers import onboard as ro
    calls = []
    monkeypatch.setattr(eng, "onboard", lambda *a, **k: calls.append(("onboard", a, k)))
    monkeypatch.setattr(eng, "revoke", lambda *a, **k: calls.append(("revoke", a, k)))
    monkeypatch.setattr(eng, "resolve_collector_ip", lambda conn: "10.99.0.9")   # 關卡沒擋就會走到執行器（不被環境設定先擋下）
    monkeypatch.setenv("ASSET_COLLECTOR_IP", "10.99.0.9")
    body = SimpleNamespace(ip=T, platform="linux", username="admin", password=_PW, credential=None,
                           deploy_root_key=True, confirm="YES")
    with pytest.raises(HTTPException) as ei:
        if revoke:
            ro.revoke_endpoint(body, {"username": "tester"}, c)
        else:
            ro.onboard_endpoint(body, None, False, {"username": "tester"}, c)
    return calls, ei.value


# W-FIX-U136d（D1）：取消納管不在四個入口裡（主管裁定維持主線）——拿掉 revoke 那一格，「開也照主線放行」在 test_u136d_ptr_setting.py
@pytest.mark.parametrize("revoke", [False], ids=["onboard"])
@pytest.mark.parametrize("mode", MODES_BROKEN)
def test_manual_and_revoke_dns_broken_not_logged_in(env, monkeypatch, mode, revoke):
    import onboard_eligibility as oe
    env.dns.mode = mode
    calls, err = _manual(env.c, monkeypatch, revoke=revoke)
    assert calls == [] and err.status_code == 400 and oe.PTR_UNKNOWN_WHY in str(err.detail)
    # 寫進稽核的是「判不出來」，之後不會被永久當成 VMware
    row = env.c.execute("SELECT stage, message FROM onboard_audit WHERE target_ip = ? ORDER BY id DESC LIMIT 1", (T,)).fetchone()
    assert row["stage"] == "refused" and oe.PTR_UNKNOWN_WHY in row["message"]
    assert oe.audit_vmware(env.c, T) is None


@pytest.mark.parametrize("revoke", [False, True], ids=["onboard", "revoke"])
def test_manual_and_revoke_dns_ok_blocks_as_vmware(env, monkeypatch, revoke):
    import onboard_eligibility as oe
    env.dns.mode = "ok"
    calls, err = _manual(env.c, monkeypatch, revoke=revoke)
    assert calls == [] and err.status_code == 400 and oe.is_vmware_text(str(err.detail))
    assert oe.audit_vmware(env.c, T)


# ── 批次自動納管：啟動（start）＋背景每台登入前（_do_batch）────────────────────
def _batch_start(c, monkeypatch):
    import batch_onboard_service as bos
    import threading
    started = []
    real = threading.Thread

    def fake_thread(*a, **k):
        # 只攔批次自己的背景執行緒；反查用的 ThreadPoolExecutor 照常（不然反查永遠逾時＝假的 DNS 壞）
        if k.get("target") is getattr(bos, "_do_batch", None) or "batch" in str(k.get("name") or "").lower():
            return type("T", (), {"start": lambda self: started.append(k)})()
        return real(*a, **k)
    with monkeypatch.context() as m:
        m.setattr(bos.threading, "Thread", fake_thread)
        try:
            out = bos.start(c, [T], "root", [_PW], False, "tester", include_ips=[T])
        except ValueError as exc:       # 整批都被擋＝不啟動（原因照講）
            out = {"will_run": [], "refused": [{"ip": T, "reason": str(exc)}]}
    return out, started


def _batch_worker(env, monkeypatch):
    import batch_onboard_service as bos
    import onboard_bundle
    import onboard_engine as eng
    calls = []
    monkeypatch.setattr(eng, "batch_auto_onboard", lambda targets, **kw: calls.append(targets) or [])
    monkeypatch.setattr(onboard_bundle, "bundle_for", lambda conn, **_k: "#!/bin/sh\n")
    monkeypatch.setattr(eng, "collector_pubkey", lambda *a, **k: "ssh-ed25519 AAAA test")
    monkeypatch.setattr(eng, "resolve_collector_ip", lambda conn: "10.99.0.221")
    c = env.c
    c.execute("INSERT INTO batch_onboard_run (triggered_by, target_count, unify, status, started_at, targets_json) "
              "VALUES ('t', 1, 0, 'running', '2026-12-19 01:00:00', '[]')")
    run_id = c.execute("SELECT MAX(id) FROM batch_onboard_run").fetchone()[0]
    c.commit()
    monkeypatch.setattr(bos, "get_connection", lambda p: db.get_connection(env.path))
    bos._do_batch(env.path, run_id, [{"ip": T}], "root", [_PW], False)
    row = c.execute("SELECT fail_stage, fail_reason FROM batch_onboard_result WHERE ip = ?", (T,)).fetchone()
    return calls, row


@pytest.mark.parametrize("mode", MODES_BROKEN)
def test_batch_dns_broken_not_logged_in(env, monkeypatch, mode):
    import onboard_eligibility as oe
    env.dns.mode = mode
    out, _started = _batch_start(env.c, monkeypatch)
    assert T not in (out.get("will_run") or []), out
    assert any(r["ip"] == T and oe.PTR_UNKNOWN_WHY in r["reason"] for r in out.get("refused") or []), out
    calls, row = _batch_worker(env, monkeypatch)
    assert calls == [], "背景每台登入前那道也擋（排隊後 DNS 才壞的情況）"
    assert row is not None and row["fail_stage"] == "refused" and oe.PTR_UNKNOWN_WHY in row["fail_reason"]


def test_batch_dns_ok_blocks_as_vmware(env, monkeypatch):
    import onboard_eligibility as oe
    env.dns.mode = "ok"
    out, _started = _batch_start(env.c, monkeypatch)
    assert T not in (out.get("will_run") or []), out
    calls, row = _batch_worker(env, monkeypatch)
    assert calls == [] and row is not None and oe.is_vmware_text(row["fail_reason"])


# ── 試密碼（batch-probe）與預檢（precheck）────────────────────────────────────
@pytest.mark.parametrize("mode", MODES_BROKEN + ["ok"])
def test_batch_probe_and_precheck(env, monkeypatch, mode):
    import onboard_eligibility as oe
    import onboard_engine as eng
    from routers import onboard as ro
    env.dns.mode = mode
    seen = []
    monkeypatch.setattr(eng, "batch_probe_credentials", lambda targets, **k: [seen.append(t["ip"]) or {} for t in targets])
    monkeypatch.setattr(eng, "probe_target", lambda ip, *a, **k: seen.append(ip) or {})
    monkeypatch.setattr(eng, "resolve_collector_ip", lambda c: "10.99.0.9")
    b = SimpleNamespace(ips=[T], username="root", passwords=[_PW], password=_PW, platform="linux")
    out = ro.onboard_batch_probe(b, None, env.c)
    row = next(r for r in out["results"] if r["ip"] == T)
    out2 = ro.onboard_precheck(b, None, env.c)
    row2 = next(r for r in out2["results"] if r["ip"] == T)
    assert seen == [], (mode, seen)
    if mode == "ok":
        assert row["vmware"] is True and row2["vmware"] is True
    else:
        assert row["vmware"] is False and row["vmware_unknown"] is True and oe.PTR_UNKNOWN_WHY in row["error"]
        assert row2["vmware"] is False and row2["vmware_unknown"] is True and oe.PTR_UNKNOWN_WHY in row2["reason"]


# ── 收集分派（run_dispatch）：整機隊不反解（主線相同），DNS 好壞結果一樣 ──────────
def test_dispatch_never_reverses_and_dns_state_does_not_change_result(env):
    import collect_dispatch as cd
    got = {}
    for mode in ("ok", "broken"):
        env.dns.mode = mode
        env.dns.rev_calls.clear()
        ssh = []
        cd.run_dispatch(env.c, T, prober=lambda ip: [22], ttl_prober=lambda ip: None, gap_seconds=0,
                        ssh_prober=lambda ip, *a, **k: ssh.append(ip) or (False, "fake"),
                        winrm_runner=lambda *a, **k: None)
        r = {x["ip"]: x for x in cd.latest_run(env.c)["results"]}[T]
        assert env.dns.rev_calls == [], "收集分派不做 PTR 反查"
        got[mode] = (r["status"], r.get("not_onboardable_kind"), len(ssh))
    assert got["ok"] == got["broken"], got
