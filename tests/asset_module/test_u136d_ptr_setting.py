"""W-FIX-U136d（D1）：「人在場的入口 PTR 反查失敗＝判不出來、這次不登入」改成系統設定開關，**預設關**。

主管裁定：
  · 關（沒有設定、值不是 1／true／on／yes、讀設定出錯）：每個入口遇到反查失敗（herror(2)＝SERVFAIL、逾時、OSError）
    跟主線 06376c14 一樣——當成沒有名稱、照常往下走（執行器／登入函式被叫到）、DNS 反查次數一樣（每台 1 次）。
  · 開：只有四個入口生效——人工單台納管、批次（啟動＋背景每台）、試密碼 batch-probe、預檢 precheck；
    其他入口（取消納管、設備唯讀收集＝SAN／HMC 排程同一支、Windows 納管、驗證／貼上指令／公開 fetch／預覽同一支）不論開關都照主線。
  · 排程（ptr_strict）自己的嚴格反查不受開關影響。
DNS 用 socket 層假函式（真的 _ptr_lookup 照跑）；執行器、登入函式全換成只記錄的假物件；假位址 10.99.x；不連線。
「開」的時候四個入口的完整行為（判不出來、不留永久標記、DNS 好＝判 VMware）在 test_u136c_b1_ptr_dns.py（整支在開的設定下跑）。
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
T = "10.99.178.10"                       # 只靠 PTR 才認得出的 ESXi（登記寫 RHEL）
N = "10.99.178.11"                       # 一般 Linux 主機
ESX_FQDN = "esx-ptr02.lab.example"
ESX_FWD = "10.99.178.200"
_PW = "p"                                # 假的，不會送到任何地方
BROKEN = ["servfail", "timeout", "oserr"]


class Dns:
    def __init__(self):
        self.mode = {}
        self.rev: list = []

    def gethostbyaddr(self, ip):
        self.rev.append(ip)
        m = self.mode.get(ip, "nx")
        if m == "esx":
            return ESX_FQDN, [], [ip]
        if m == "nx":
            raise socket.herror(1, "test: Unknown host")
        if m == "servfail":
            raise socket.herror(2, "test: Host name lookup failure")
        if m == "timeout":
            raise socket.timeout("test: timed out")
        raise OSError("test: resolver unreachable")

    def getaddrinfo(self, host, *a, **k):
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
    monkeypatch.setattr(oe, "_local_only_names", lambda: set())
    monkeypatch.setattr(manage_state, "probe_uname", lambda *a, **k: None)
    monkeypatch.setattr(quiet_window, "checkpoint", lambda *a, **k: True)
    monkeypatch.setattr(quiet_window, "confirm_from_request", lambda *a, **k: None)
    monkeypatch.setattr(root_key, "deploy_enabled", lambda *a, **k: True)
    p = tmp_path / "d1.db"
    db.init_db(p)
    c = db.get_connection(p)
    import auto_onboard as ao
    import collect_log
    import json
    c.executescript(collect_log.TABLE_SQL)
    ao.save_segment(c, "10.99.178.")
    for sn, ip, hn in (("D1T", T, "lx-ptr02"), ("D1N", N, "lx-norm02")):
        db.insert_hardware(c, asset_serial=sn, hostname=hn, ip=ip, os=RHEL, collect_ok=0, asset_status="使用中",
                           environment="測試")
        c.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) VALUES (datetime('now','localtime'), ?, 1, '22')",
                  (ip,))
    c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)", (json.dumps({"esxi_host": ESX_FQDN}),))
    c.commit()
    from fleet_cache import clear
    clear()
    yield SimpleNamespace(c=c, dns=d, path=p)
    c.close()


def _set(c, value):
    import onboard_eligibility as oe
    if value is None:
        c.execute("DELETE FROM app_settings WHERE key = ?", (oe.PTR_FAIL_CLOSED_SETTING,))
        c.commit()
    else:
        db.set_setting(c, oe.PTR_FAIL_CLOSED_SETTING, value)


# ── 入口（每一個回 (有沒有走到執行器／登入函式, 拒絕原因)）──────────────────────
def _manual(env, monkeypatch, ip, *, revoke=False):
    import onboard_engine as eng
    from fastapi import HTTPException
    from routers import onboard as ro
    calls = []
    fake = lambda *a, **k: calls.append(1) or eng.OnboardResult(False, "execute", "fake executor (no connection)", "")  # noqa: E731
    monkeypatch.setattr(eng, "onboard", fake)
    monkeypatch.setattr(eng, "revoke", fake)
    monkeypatch.setattr(eng, "resolve_collector_ip", lambda conn: "10.99.0.9")
    monkeypatch.setenv("ASSET_COLLECTOR_IP", "10.99.0.9")
    body = SimpleNamespace(ip=ip, platform="linux", username="admin", password=_PW, credential=None,
                           deploy_root_key=True, confirm="YES")
    why = None
    try:
        if revoke:
            ro.revoke_endpoint(body, {"username": "tester"}, env.c)
        else:
            ro.onboard_endpoint(body, None, False, {"username": "tester"}, env.c)
    except HTTPException as exc:
        why = str(exc.detail)
    return bool(calls), why


def _batch_start(env, monkeypatch, ip):
    import batch_onboard_service as bos
    import threading
    real = threading.Thread

    def fake_thread(*a, **k):
        if k.get("target") is getattr(bos, "_do_batch", None) or "batch" in str(k.get("name") or "").lower():
            return type("T", (), {"start": lambda self: None})()
        return real(*a, **k)
    with monkeypatch.context() as m:
        m.setattr(bos.threading, "Thread", fake_thread)
        m.setattr(bos, "_running", False)      # 假執行緒不會跑完、不會清旗標：每次結束還原，不影響下一支
        try:
            out = bos.start(env.c, [ip], "root", [_PW], False, "tester", include_ips=[ip])
        except ValueError as exc:
            return False, str(exc)
    will = [x if isinstance(x, str) else x.get("ip") for x in (out.get("will_run") or [])]
    return ip in will, str(out.get("refused") or "")


def _batch_worker(env, monkeypatch, ip):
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
    bos._do_batch(env.path, run_id, [{"ip": ip}], "root", [_PW], False)
    row = c.execute("SELECT fail_stage, fail_reason FROM batch_onboard_result WHERE ip = ?", (ip,)).fetchone()
    return bool(calls), (row["fail_reason"] if row and row["fail_stage"] == "refused" else None)


def _probe_precheck(env, monkeypatch, ip, which):
    import onboard_engine as eng
    from routers import onboard as ro
    seen = []
    monkeypatch.setattr(eng, "batch_probe_credentials", lambda targets, **k: [
        seen.append(t["ip"]) or {"ip": t["ip"], "matched_password_index": None, "platform": None, "uid": None,
                                 "has_sudo": None, "needs_root": False, "error": "fake (no connection)"}
        for t in targets])
    monkeypatch.setattr(eng, "probe_target", lambda i, *a, **k: seen.append(i) or {})
    monkeypatch.setattr(eng, "resolve_collector_ip", lambda c: "10.99.0.9")
    b = SimpleNamespace(ips=[ip], username="root", passwords=[_PW], password=_PW, platform="linux")
    out = ro.onboard_batch_probe(b, None, env.c) if which == "probe" else ro.onboard_precheck(b, None, env.c)
    row = next(r for r in out["results"] if r["ip"] == ip)
    return bool(seen), (row.get("error") or row.get("reason")) if not seen else None


def _device(env, monkeypatch, ip):
    import onboard_eligibility as oe
    _t, why = oe.login_target_refusal(env.c, ip, device_ok=True)       # SAN／HMC 排程、Flash／VIOS／HMC／SAN 手動同一支
    return why is None, why


def _win_gate(env, monkeypatch, ip):
    from fastapi import HTTPException
    from routers import onboard as ro
    try:
        ro._win_login_gate(env.c, ip)                                 # Windows 納管、憑證測試
    except HTTPException as exc:
        return False, str(exc.detail)
    return True, None


def _verify_like(env, monkeypatch, ip):
    import onboard_eligibility as oe
    _ips, why = oe.login_targets(env.c, ip, allow_hostname=True)     # 驗證（onboard_verify）、貼上指令同一種呼叫
    return not why, why


def _fetch_like(env, monkeypatch, ip):
    import onboard_eligibility as oe
    _t, why = oe.login_target_refusal(env.c, ip)                     # 公開 fetch、提示、目標檢查同一種呼叫
    return why is None, why


FOUR = {
    "manual": lambda e, m, ip: _manual(e, m, ip),
    "batch_start": _batch_start, "batch_worker": _batch_worker,
    "probe": lambda e, m, ip: _probe_precheck(e, m, ip, "probe"),
    "precheck": lambda e, m, ip: _probe_precheck(e, m, ip, "precheck"),
}
OTHERS = {
    "revoke": lambda e, m, ip: _manual(e, m, ip, revoke=True),
    "device_gate": _device, "win_gate": _win_gate, "verify_like": _verify_like, "fetch_like": _fetch_like,
}
ALL = {**FOUR, **OTHERS}


# ── 設定本身 ────────────────────────────────────────────────────────────────────
def test_setting_default_off_and_values(env):
    import onboard_eligibility as oe
    c = env.c
    assert oe.PTR_FAIL_CLOSED_SETTING == "onboard_ptr_fail_closed"
    assert oe.ptr_fail_closed_enabled(c) is False, "沒有設定＝關"
    for v in ("1", "true", "TRUE", "on", "yes", " 1 "):
        _set(c, v)
        assert oe.ptr_fail_closed_enabled(c) is True, v
    for v in ("0", "", "false", "off", "no", "2", "enabled"):
        _set(c, v)
        assert oe.ptr_fail_closed_enabled(c) is False, v
    _set(c, None)
    assert oe.ptr_fail_closed_enabled(c) is False


def test_setting_read_error_is_off(env):
    import onboard_eligibility as oe

    class Broken:
        def execute(self, *a, **k):
            raise RuntimeError("test: settings table unreadable")
    assert oe.ptr_fail_closed_enabled(Broken()) is False
    assert oe.ptr_fail_closed_enabled(None) is False


def test_setting_read_error_is_off_at_entries(env, monkeypatch):
    """設定讀不到（例外）時，四個入口照主線放行（不是 fail-closed 擋下）。"""
    import onboard_eligibility as oe
    import db as _db
    env.dns.mode = {N: "servfail"}
    _set(env.c, "1")
    real = _db.get_setting

    def broken(conn, key, *a, **k):
        if key == oe.PTR_FAIL_CLOSED_SETTING:
            raise RuntimeError("test: settings unreadable")
        return real(conn, key, *a, **k)
    monkeypatch.setattr(_db, "get_setting", broken)
    for name in ("manual", "probe", "precheck"):
        ran, why = FOUR[name](env, monkeypatch, N)
        assert ran and not (why and oe.PTR_UNKNOWN_WHY in why), (name, why)


# ── 關（預設）：每個入口＝主線 ────────────────────────────────────────────────────
@pytest.mark.parametrize("mode", BROKEN)
@pytest.mark.parametrize("entry", list(ALL))
@pytest.mark.parametrize("setting", [None, "0"], ids=["no-key", "zero"])
def test_off_every_entry_is_mainline(env, monkeypatch, entry, mode, setting):
    """反查失敗（herror(2)／逾時／OSError）時，一般主機每個入口都放行；反查只查 1 次（同主線）。"""
    import onboard_eligibility as oe
    _set(env.c, setting)
    env.dns.mode = {N: mode, T: "esx"}
    n0 = len(env.dns.rev)
    ran, why = ALL[entry](env, monkeypatch, N)
    assert ran is True, (entry, mode, why)
    assert not (why and oe.PTR_UNKNOWN_WHY in str(why))
    assert env.dns.rev[n0:] == [N], (entry, env.dns.rev[n0:])
    assert not env.c.execute("SELECT 1 FROM onboard_audit WHERE message LIKE ?", (f"%{oe.PTR_UNKNOWN_WHY}%",)).fetchone()


def test_off_manual_audit_and_response_like_mainline(env, monkeypatch):
    """關：人工單台納管 herror(2)——關卡不寫拒絕稽核、交給引擎（稽核寫的是引擎結果），跟主線同一條路。"""
    import onboard_eligibility as oe
    env.dns.mode = {N: "servfail"}
    ran, why = _manual(env, monkeypatch, N)
    assert ran and not (why and oe.PTR_UNKNOWN_WHY in why), why
    rows = [tuple(r) for r in env.c.execute("SELECT stage, message FROM onboard_audit WHERE target_ip = ?", (N,))]
    assert rows and all(st != "refused" for st, _m in rows), rows
    assert ("execute", "fake executor (no connection)") in rows, rows


@pytest.mark.parametrize("mode", BROKEN)
def test_off_ptr_only_esxi_is_mainline_too(env, monkeypatch, mode):
    """關：只靠 PTR 才認得出的 ESXi、DNS 壞掉——跟主線一樣放行（主管已接受，另案處理）；DNS 好照擋。"""
    import onboard_eligibility as oe
    env.dns.mode = {T: mode}
    for entry in ("manual", "probe", "precheck", "fetch_like"):
        ran, _why = ALL[entry](env, monkeypatch, T)
        assert ran is True, entry
    env.dns.mode = {T: "esx"}
    _t, why = oe.login_target_refusal(env.c, T)
    assert why and oe.is_vmware_text(why)


# ── 開：只有四個入口生效 ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("mode", BROKEN)
@pytest.mark.parametrize("entry", list(FOUR))
def test_on_four_entries_refuse_unknown(env, monkeypatch, entry, mode):
    import onboard_eligibility as oe
    _set(env.c, "1")
    env.dns.mode = {N: mode}
    n0 = len(env.dns.rev)
    ran, why = FOUR[entry](env, monkeypatch, N)
    assert ran is False, (entry, mode)
    assert why and oe.PTR_UNKNOWN_WHY in str(why), (entry, why)
    assert env.dns.rev[n0:] == [N], "開也不多查"
    assert oe.audit_vmware(env.c, N) is None, "判不出來不留永久 VMware 標記"


@pytest.mark.parametrize("mode", BROKEN)
@pytest.mark.parametrize("entry", list(OTHERS))
def test_on_other_entries_unaffected(env, monkeypatch, entry, mode):
    import onboard_eligibility as oe
    _set(env.c, "1")
    env.dns.mode = {N: mode}
    ran, why = OTHERS[entry](env, monkeypatch, N)
    assert ran is True, (entry, mode, why)
    assert not (why and oe.PTR_UNKNOWN_WHY in str(why))


@pytest.mark.parametrize("entry", list(ALL))
def test_on_dns_ok_plain_host_still_allowed(env, monkeypatch, entry):
    """開：DNS 正常（沒有 PTR）的一般主機每個入口照常放行（不是全部擋）。"""
    _set(env.c, "1")
    env.dns.mode = {N: "nx"}
    ran, why = ALL[entry](env, monkeypatch, N)
    assert ran is True, (entry, why)


# ── 排程的嚴格反查不受開關影響 ────────────────────────────────────────────────────
@pytest.mark.parametrize("setting", [None, "1"])
@pytest.mark.parametrize("mode", BROKEN)
def test_scheduler_ptr_strict_unchanged(env, setting, mode):
    import onboard_eligibility as oe
    _set(env.c, setting)
    env.dns.mode = {N: mode}
    assert oe.login_targets(env.c, N, ptr_strict=True) == ([], oe.PTR_FAIL_ERROR)
    assert oe.login_targets(env.c, N, ptr_strict=True, ptr_fail_closed=True) == ([], oe.PTR_FAIL_ERROR)


def test_no_blanket_not_ptr_strict_left():
    """不可再用「not ptr_strict」一網打盡；四個入口以外的呼叫端不准傳 ptr_fail_closed。"""
    import re
    src = (BACKEND / "onboard_eligibility.py").read_text(encoding="utf-8")
    assert "ptr_fail_closed=not ptr_strict" not in src
    passers = {}
    for p in sorted(list(BACKEND.glob("*.py")) + list(BACKEND.glob("routers/*.py"))):
        if p.name == "onboard_eligibility.py":
            continue
        n = len(re.findall(r"ptr_fail_closed\s*=", p.read_text(encoding="utf-8")))
        if n:
            passers[p.relative_to(BACKEND).as_posix()] = n
    # routers/onboard.py：_login_gate 往下傳、onboard_endpoint、batch-probe、precheck；batch：啟動＋背景每台
    assert passers == {"routers/onboard.py": 4, "batch_onboard_service.py": 2}, passers
    rsrc = (BACKEND / "routers" / "onboard.py").read_text(encoding="utf-8")
    # 取消納管走同一個 _login_gate，但不傳（維持主線）
    rv = rsrc[rsrc.index("def revoke_endpoint("):]
    rv = rv[:rv.index("\ndef ", 1)] if "\ndef " in rv[1:] else rv
    assert "_login_gate(" in rv and "ptr_fail_closed" not in rv
