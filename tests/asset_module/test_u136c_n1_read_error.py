"""W-FIX-U136c（N1）：讀納管稽核出錯一次，不可以把這個位址永久當成 VMware。

起因（第三次獨立審查 N1）：audit_vmware_map 讀取出錯 → 關卡回「VMware 判定：讀取納管紀錄時出錯…」→ 排程把它寫成 stage=refused →
之後讀回時含 VMware 字樣、被當成 VMware 證據——洗不掉、原因還寫錯（主線沒有這個永久標記）。

這裡釘住：
  · 出錯的**那一次**照樣不登入（executor 0 次），寫進稽核的是「判不出來」那一類（refused_auto、is_vmware_unknown_text）
  · 之後讀得到時：不算 VMware（關卡放行、6.1 不歸 ESXi、批次照常分類、排程照常納管）
  · 人工入口把那句寫成 refused 也不算；6a5f6037 寫過的舊句也不算
  · 原因文字講「讀取紀錄出錯、這次不登入」，不講「曾被判定為 VMware」
全部假資料、假位址 10.99.x；socket 全擋、uname 探測換成不連線的假函式、納管執行器只記錄。
"""
import socket
import sqlite3
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402

RHEL = "Red Hat Enterprise Linux 8.6"
#: 6a5f6037 關卡寫過的那句（那版沒上過任何機器；舊資料萬一有也不算 VMware）
OLD_6A5F_TEXT = "VMware 判定：讀取納管紀錄時出錯，無法確認是不是 VMware 設備——不登入、不納管"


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
    p = tmp_path / "n1.db"
    db.init_db(p)
    c = db.get_connection(p)
    import collect_log
    import auto_onboard as ao
    c.executescript(collect_log.TABLE_SQL)
    ao.save_segment(c, "10.99.150.")
    return c


def _host(c, serial, ip):
    db.insert_hardware(c, asset_serial=serial, hostname=serial.lower(), ip=ip, os=RHEL, collect_ok=0,
                       asset_status="使用中", environment="測試")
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
    r = ao.run_auto_onboard(c, "10.99.0.9", pubkey="ssh-ed25519 AAAATEST x", executor=ex,
                            cred_lookup=lambda ip: ("c", "u", "FAKE-PW"))
    return calls, r


def _deny_audit_platform(hit):
    """只擋「讀 onboard_audit.platform」那一欄＝讀稽核歷史那一刻出錯（DatabaseError，不是「沒有這張表」）。"""
    def deny(action, a1, a2, dbn, trg):
        if action == sqlite3.SQLITE_READ and a1 == "onboard_audit" and a2 == "platform":
            hit.append(1)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    return deny


def test_read_error_round_blocks_once_then_not_vmware(env):
    import batch_onboard_service as bos
    import collect_dispatch as cd
    import onboard_eligibility as oe
    import onboard_failures as of
    c = env
    ip = "10.99.150.11"
    _host(c, "E11", ip)
    hit = []
    c.set_authorizer(_deny_audit_platform(hit))
    calls1, r1 = _sched(c)
    c.set_authorizer(None)
    assert hit, "前提：讀稽核那一刻真的出錯了"
    assert calls1 == [], "讀不到稽核的那一次照樣不登入（fail-closed）"
    msg1 = next(d["message"] for d in r1["details"] if d["ip"] == ip)
    assert msg1 == oe.AUDIT_READ_ERROR_WHY and "曾在納管時被判定為 VMware" not in msg1, msg1
    rows = c.execute("SELECT stage, message FROM onboard_audit WHERE target_ip = ?", (ip,)).fetchall()
    assert [tuple(x) for x in rows] == [("refused_auto", oe.AUDIT_READ_ERROR_WHY)], "排程寫的是判不出來那一類，不是 refused"
    # 之後讀得到：不算 VMware
    assert oe.audit_vmware(c, ip) is None
    assert oe.platform_refusal(c, ip, ip, "linux") is None
    assert oe.platform_refusal(c, ip, ip, "windows") is None
    cd.run_dispatch(c, ip, prober=lambda x: [22], ttl_prober=lambda x: None, gap_seconds=0,
                    ssh_prober=lambda x, *a, **k: (False, "fake"), winrm_runner=lambda *a, **k: None)
    r = {x["ip"]: x for x in cd.latest_run(c)["results"]}[ip]
    assert r["tab"] != cd.TAB_ESXI and r.get("not_onboardable_kind") != "esxi", r
    assert of.last_attempts(c, [ip])[ip]["fail"]["short"] != of.SHORT_VMWARE
    b = bos.classify_targets(c, [ip])
    assert ip in {x["ip"] for x in b["run"]}, b
    calls2, _r2 = _sched(c)
    assert calls2 == [ip], "下一輪讀得到、不是 VMware：照常納管（不被永久擋）"


@pytest.mark.parametrize("stage", ["refused", "refused_auto"])
@pytest.mark.parametrize("msg_kind", ["new", "old_6a5f", "batch_wrapped"])
def test_read_error_text_written_by_any_entry_is_not_vmware_evidence(env, stage, msg_kind):
    """人工單台（_login_gate／_platform_refusal 寫 refused）、排程（refused_auto）、批次包一層——讀回都不算 VMware。"""
    import onboard_eligibility as oe
    import onboard_engine as eng
    c = env
    ip = "10.99.150.12"
    _host(c, "E12", ip)
    msg = {"new": oe.AUDIT_READ_ERROR_WHY, "old_6a5f": OLD_6A5F_TEXT,
           "batch_wrapped": f"批次自動納管（第 3 批）失敗：{oe.AUDIT_READ_ERROR_WHY}｜{eng.ROOT_KEY_OPT_OUT_NOTE}"}[msg_kind]
    c.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, stage, message, output) "
              "VALUES (?, 'linux', 'admin', 'manual', 't', 0, ?, ?, '')", (ip, stage, msg))
    c.commit()
    assert oe.is_vmware_unknown_text(msg) and not oe.is_vmware_text(msg)
    assert oe.audit_row_is_vmware(stage, msg, "linux", 0) is False
    assert oe.audit_vmware(c, ip) is None
    assert oe.platform_refusal(c, ip, ip, "linux") is None


def test_gate_says_read_error_not_vmware_history(env, monkeypatch):
    """關卡（win_onboard.refusal → platform_refusal）讀稽核出錯：照樣擋，原因是讀取出錯、不是「曾被判定為 VMware」。"""
    import onboard_eligibility as oe
    c = env
    ip = "10.99.150.13"
    _host(c, "E13", ip)
    monkeypatch.setattr(oe, "audit_vmware_map", lambda conn, ips: {i: dict(oe.AUDIT_VMWARE_ERROR) for i in ips})
    why = oe.platform_refusal(c, ip, ip, "linux")
    assert why == oe.AUDIT_READ_ERROR_WHY, why
    assert not oe.is_vmware_text(why) and oe.is_vmware_unknown_text(why)


def test_dispatch_and_batch_do_not_store_read_error_as_vmware(env, monkeypatch):
    import batch_onboard_service as bos
    import collect_dispatch as cd
    import onboard_eligibility as oe
    import onboard_failures as of
    c = env
    ip = "10.99.150.14"
    _host(c, "E14", ip)
    c.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, stage, message, output) "
              "VALUES (?, 'linux', 'admin', 'manual', 't', 0, 'execute', 'Permission denied', '')", (ip,))
    c.commit()
    monkeypatch.setattr(oe, "audit_vmware_map", lambda conn, ips: {i: dict(oe.AUDIT_VMWARE_ERROR) for i in ips})
    st, msg, kind = cd._credential_outcome(c, ip, "原本的訊息")
    assert st == cd.STATUS_NEEDS_CREDENTIAL and kind is None and oe.AUDIT_READ_ERROR_WHY in msg, (st, msg, kind)
    b = bos.classify_targets(c, [ip])
    ex = {x["ip"]: x for x in b["excluded"]}
    assert ex[ip]["kind"] == "judge_error" and ex[ip]["reason"] == oe.AUDIT_READ_ERROR_WHY, ex
    assert ip not in {x["ip"] for x in b["run"]}, "讀不到稽核的那一次批次照樣不跑"
    assert of.last_attempts(c, [ip])[ip]["fail"]["short"] != of.SHORT_VMWARE
    assert all(x.get("reason") != of.REASON_NOT_ONBOARDABLE
               for x in of.current_failures(c, include_resolved=True, include_elsewhere=True) if x["ip"] == ip)
