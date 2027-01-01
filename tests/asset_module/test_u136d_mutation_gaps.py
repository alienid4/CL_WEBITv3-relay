"""W-FIX-U136d（D4）：第四次獨立審查 revG/g_mut.py 有三個突變沒有任何測試會紅（mut_result_small.json）——各補一支會紅的。

  M11（6.1 讀稽核出錯不跳過）              → test_m11_61_read_error_keeps_stored_row
  M12（批次的 VMware 桶不排除讀錯）         → test_m12_batch_vm_reason_ignores_read_error
  M17（排程略過稽核的條件改回舊判斷）       → test_m17_skip_candidate_vmware_gate_still_audited

M12 的說明：classify_targets 現在的順序是「讀錯／VMware 歷史先整個排除（if ip in _avm）」再走 _vm_reason，
所以照目前順序 _vm_reason 碰不到讀錯那一筆（突變在行為上等價）。這支用「第一次問 ip in _avm 回 False」的對照表
模擬「有人把那道排除挪到後面」，釘住 _vm_reason 自己也不把讀錯當 VMware（深度防禦那一行）。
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
    p = tmp_path / "d4.db"
    db.init_db(p)
    c = db.get_connection(p)
    import auto_onboard as ao
    import collect_log
    c.executescript(collect_log.TABLE_SQL)
    ao.save_segment(c, "10.99.192.")
    yield c
    c.close()


def _host(c, serial, ip):
    db.insert_hardware(c, asset_serial=serial, hostname=serial.lower(), ip=ip, os=RHEL, collect_ok=0,
                       asset_status="使用中", environment="測試")
    c.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) VALUES (datetime('now','localtime'), ?, 1, '22')",
              (ip,))
    c.commit()


# ── M11 ───────────────────────────────────────────────────────────────────────
def test_m11_61_read_error_keeps_stored_row(env, monkeypatch):
    """6.1 讀取時重判：讀稽核出錯＝判不出來——存著的「待佈身分」照舊（SSH 頁簽），不改成 VMware。"""
    import collect_dispatch as cd
    import onboard_eligibility as oe
    c = env
    ip = "10.99.192.11"
    _host(c, "M11", ip)
    cd.run_dispatch(c, ip, prober=lambda i: [22], ttl_prober=lambda i: None, gap_seconds=0,
                    ssh_prober=lambda i, *a, **k: (False, "Permission denied (publickey)"), winrm_runner=lambda *a, **k: None)
    before = {x["ip"]: x for x in cd.latest_run(c)["results"]}[ip]
    assert before["status"] in (cd.STATUS_NEEDS_CREDENTIAL, cd.STATUS_ONBOARD_FAILED) and before["tab"] == cd.TAB_SSH
    monkeypatch.setattr(oe, "audit_vmware_map", lambda conn, ips: {i: dict(oe.AUDIT_VMWARE_ERROR) for i in ips})
    after = {x["ip"]: x for x in cd.latest_run(c)["results"]}[ip]
    assert (after["status"], after["tab"], after.get("not_onboardable_kind")) == \
        (before["status"], before["tab"], before.get("not_onboardable_kind")), after
    assert oe.AUDIT_READ_ERROR_WHY not in str(after.get("message") or "")


# ── M12 ───────────────────────────────────────────────────────────────────────
class _FirstMembershipFalse(dict):
    """第一次問「ip in 這張表」回 False（模擬 classify_targets 的整個排除被挪到後面），之後照實。"""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._asked = set()

    def __contains__(self, k):
        if k not in self._asked:
            self._asked.add(k)
            return False
        return dict.__contains__(self, k)


def test_m12_batch_vm_reason_ignores_read_error(env, monkeypatch):
    import batch_onboard_service as bos
    import onboard_eligibility as oe
    c = env
    ip = "10.99.192.12"
    _host(c, "M12", ip)
    monkeypatch.setattr(oe, "audit_vmware_map",
                        lambda conn, ips: _FirstMembershipFalse({i: dict(oe.AUDIT_VMWARE_ERROR) for i in ips}))
    b = bos.classify_targets(c, [ip])
    kinds = {x["ip"]: x.get("kind") for x in b["excluded"]}
    assert kinds.get(ip) != "esxi", ("讀稽核出錯不可以被 _vm_reason 歸進 VMware 桶", kinds)
    # 對照：真的有 VMware 歷史（不是讀錯）→ _vm_reason 歸 VMware
    real = {ip: {"id": 1, "stage": "refused", "platform": "linux", "created_at": "2026-12-01 00:00:00",
                 "message": "ESXi 不可納管"}}
    monkeypatch.setattr(oe, "audit_vmware_map", lambda conn, ips: _FirstMembershipFalse(real))
    b2 = bos.classify_targets(c, [ip])
    assert {x["ip"]: x.get("kind") for x in b2["excluded"]}.get(ip) == "esxi"


# ── M17 ───────────────────────────────────────────────────────────────────────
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


@pytest.mark.parametrize("why", [
    "人工指定為「ESXi」——另有納管方式，不走 Linux／AIX 納管（a 於 b）",     # VMware、但沒有「VMware」字樣
    "某個以後才加的拒絕原因",                                              # 認不得＝照主線當 VMware
])
def test_m17_skip_candidate_vmware_gate_still_audited(env, monkeypatch, why):
    """本來就要跳過的候選（E2／疑似設備），關卡擋下的原因是 VMware（audit_refusal_is_vmware）——照樣寫 refused 稽核
    （VMware 優先），不可以因為沒有「VMware」字樣就靜默跳過（舊判斷 is_vmware_text）。"""
    import appliance_suspect
    import onboard_eligibility as oe
    import win_onboard
    c = env
    ip = "10.99.192.17"
    _host(c, "M17", ip)
    monkeypatch.setattr(appliance_suspect, "auto_os_skip",
                        lambda conn, items, *a, **k: {i["ip"]: f"{appliance_suspect.AUTO_OS_SKIP_WHY}（作業系統分組：未登記）"
                                                      for i in items})
    monkeypatch.setattr(win_onboard, "refusal", lambda *a, **k: why)
    assert oe.audit_refusal_is_vmware("refused", why) is True and oe.is_vmware_text(why) is False
    assert _sched(c) == []
    row = c.execute("SELECT stage, message FROM onboard_audit WHERE target_ip = ? ORDER BY id DESC LIMIT 1", (ip,)).fetchone()
    assert row is not None and tuple(row) == ("refused", why), row
    assert oe.audit_vmware(c, ip)


def test_m17_control_non_vmware_gate_on_skip_candidate_writes_nothing(env, monkeypatch):
    """對照：關卡原因不是 VMware（豁免）＋本來就要跳過——不寫稽核（不然每輪都寫一筆），照主線行為。"""
    import appliance_suspect
    import onboard_eligibility as oe
    import win_onboard
    c = env
    ip = "10.99.192.18"
    _host(c, "M17B", ip)
    monkeypatch.setattr(appliance_suspect, "auto_os_skip",
                        lambda conn, items, *a, **k: {i["ip"]: f"{appliance_suspect.AUTO_OS_SKIP_WHY}（作業系統分組：未登記）"
                                                      for i in items})
    monkeypatch.setattr(win_onboard, "refusal", lambda *a, **k: oe.EXEMPT_REFUSAL)
    assert _sched(c) == []
    assert c.execute("SELECT COUNT(*) FROM onboard_audit WHERE target_ip = ?", (ip,)).fetchone()[0] == 0
