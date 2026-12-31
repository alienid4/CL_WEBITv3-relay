"""W-FIX-U136 M1：排程自動納管「跳過」不是「VMware 拒絕」。

改前（308bac2f）：跳過 E2（作業系統版本不明／未登記）與疑似設備時寫一筆 onboard_audit stage="refused"——跟 VMware 天條
（onboard_engine.ESXI_REFUSED_STAGE）同一個字。收集分派的 _credential_outcome 看到 refused 就判成 VMware、歸 ESXi 頁簽，
win_onboard.refusal（platform_refusal 會走到）再擋人工單台納管：AlmaLinux、只寫 Ubuntu Linux、OS 未登記這些合法 Linux
排程跑一輪就被標成 VMware、人工也納管不了。

這裡釘住：
  · 跳過不寫稽核（連跑三輪，這幾台的 onboard_audit 列數一直是 0）；明細照寫原因；6.1 待納管那一列帶 auto_skip 原因
  · 跳過的主機在 6.1 不在 ESXi 頁簽、platform_refusal／login_target_refusal 都不擋（人工單台納管跟改前一樣可以做）
  · 真正 VMware 照舊：明細寫 ESXi 拒絕、稽核 stage＝ESXI_REFUSED_STAGE、收集分派歸 ESXi 頁簽、人工兩道都擋
  · 排程自己的其他「不登入」（DNS 不健康、IP 欄寫壞、登入前關卡擋下但不是 VMware）寫 AUTO_REFUSED_STAGE，不寫 refused
  · 已經寫成 refused、其實不是 VMware 的舊列：讀取時不再判成 VMware（不改寫資料）；真的 VMware 舊列照舊是 VMware
全部假資料、假位址 10.99.x、假的納管執行器（不連線）。
"""
import socket
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402

P = "10.99.232."
#: (尾碼, 作業系統) —— 1～3 是 E2、4 是一般 RHEL、5 是疑似設備、6 是 VMware
HOSTS = [(1, "Ubuntu Linux (64-bit)"), (2, "AlmaLinux 9"), (3, None), (4, "Red Hat Enterprise Linux 8 (64-bit)"),
         (5, "Other Linux (64-bit)"), (6, "VMware ESXi 7.0")]
E2 = [P + "1", P + "2", P + "3"]
SUSPECT = P + "5"
ESXI = P + "6"


def _no_dns(*a, **k):
    raise socket.gaierror(socket.EAI_NONAME, "test: no dns")


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in ("getaddrinfo", "gethostbyaddr", "gethostbyname", "gethostbyname_ex"):
        monkeypatch.setattr(socket, name, _no_dns)
    import onboard_eligibility as oe
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    monkeypatch.setattr(oe, "resolver_health", lambda conn: ("ok", "vc.example"))
    import quiet_window
    import root_key
    monkeypatch.setattr(quiet_window, "checkpoint", lambda *a, **k: True)
    monkeypatch.setattr(root_key, "deploy_enabled", lambda *a, **k: True)
    p = tmp_path / "m1.db"
    db.init_db(p)
    c = db.get_connection(p)
    import collect_log
    c.executescript(collect_log.TABLE_SQL)
    import auto_onboard as ao
    ao.save_segment(c, P)
    # 同一次掃描用同一個時間（W-FIX-U136b：逐台 datetime('now') 跨秒時，只認最新一次掃描的地方會把前面幾台當成沒掃到——偶發紅）
    scan_t = c.execute("SELECT datetime('now','localtime')").fetchone()[0]
    for n, os_ in HOSTS:
        db.insert_hardware(c, asset_serial=f"M{n}", hostname=f"m{n}", ip=P + str(n), os=os_, collect_ok=0,
                           asset_status="使用中", environment="測試")
        c.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) "
                  "VALUES (?, ?, 1, '22')", (scan_t, P + str(n)))
    c.commit()
    yield c
    c.close()


def _auto(c):
    import auto_onboard as ao
    import onboard_engine as eng

    def _ex(host, **kw):
        return eng.OnboardResult(False, "execute", "fake executor (no connection)", "")
    return ao.run_auto_onboard(c, "10.99.0.9", pubkey="ssh-ed25519 AAAATEST x", executor=_ex,
                               cred_lookup=lambda ip: ("c", "u", "FAKE-PW"))


def _dispatch(c):
    import collect_dispatch as cd
    cd.run_dispatch(c, ",".join(P + str(n) for n, _ in HOSTS), prober=lambda ip: [22], ttl_prober=lambda ip: None,
                    gap_seconds=0, ssh_prober=lambda ip, *a, **k: (False, "fake"), winrm_runner=lambda *a, **k: None)
    return {r["ip"]: r for r in cd.latest_run(c)["results"]}


def _audit_n(c, ips):
    q = ",".join("?" * len(ips))
    return c.execute(f"SELECT COUNT(*) FROM onboard_audit WHERE target_ip IN ({q})", ips).fetchone()[0]


def test_skips_write_no_audit_and_do_not_grow_over_rounds(env):
    c = env
    r1 = _auto(c)
    det = {d["ip"]: d for d in r1["details"]}
    for ip in E2 + [SUSPECT]:
        assert det[ip]["action"] == "skipped", det[ip]
    assert "不自動納管" in det[P + "1"]["message"] and "疑似設備" in det[SUSPECT]["message"]
    n1 = _audit_n(c, E2 + [SUSPECT])
    _auto(c)
    _auto(c)
    assert n1 == 0 and _audit_n(c, E2 + [SUSPECT]) == 0, "跳過不寫稽核；連跑三輪也不長"


def test_after_auto_round_e2_hosts_are_not_vmware_and_manual_onboard_allowed(env):
    c = env
    _auto(c)
    rows = _dispatch(c)
    import collect_dispatch as cd
    import onboard_eligibility as oe
    for ip in E2:
        assert rows[ip]["tab"] != cd.TAB_ESXI and rows[ip].get("not_onboardable_kind") != "esxi", rows[ip]
        assert oe.login_target_refusal(c, ip)[1] is None
        assert oe.platform_refusal(c, ip, ip, "linux") is None, "E2 跳過的主機人工單台納管要可以做"
    # 疑似設備照擋（所有入口）
    assert rows[SUSPECT]["tab"] == cd.TAB_SUSPECT
    assert oe.platform_refusal(c, SUSPECT, SUSPECT, "linux")


def test_real_vmware_unchanged(env):
    c = env
    import collect_dispatch as cd
    import onboard_eligibility as oe
    import onboard_engine as eng
    r = _auto(c)
    d = next(x for x in r["details"] if x["ip"] == ESXI)
    assert d["action"] == "skipped" and d["message"].startswith(eng.ESXI_REFUSED_MESSAGE)
    st = [x[0] for x in c.execute("SELECT stage FROM onboard_audit WHERE target_ip = ?", (ESXI,))]
    assert st == [eng.ESXI_REFUSED_STAGE]
    rows = _dispatch(c)
    assert rows[ESXI]["tab"] == cd.TAB_ESXI
    assert oe.login_target_refusal(c, ESXI)[1] and oe.platform_refusal(c, ESXI, ESXI, "linux")


def test_pending_list_shows_why_not_auto_onboarded(env):
    c = env
    _auto(c)
    _dispatch(c)
    import v2_onboard
    pd = {r["ip"]: r for r in v2_onboard.pending(c)["results"]}
    for ip in E2:
        assert "不自動納管" in (pd[ip].get("auto_skip") or ""), pd[ip]
    assert not pd[P + "4"].get("auto_skip")


def test_own_non_vmware_refusals_use_auto_refused_stage(env, monkeypatch):
    """DNS 不健康那一輪：每台留稽核，stage＝AUTO_REFUSED_STAGE（不是 VMware 那個字）；VMware 候選照舊寫 ESXI_REFUSED_STAGE。"""
    c = env
    import auto_onboard as ao
    import onboard_eligibility as oe
    import onboard_engine as eng
    monkeypatch.setattr(oe, "resolver_health", lambda conn: ("fail", "vc.example"))
    _auto(c)
    st = dict(c.execute("SELECT target_ip, stage FROM onboard_audit"))
    assert st[P + "4"] == ao.AUTO_REFUSED_STAGE != eng.ESXI_REFUSED_STAGE
    assert st[ESXI] == eng.ESXI_REFUSED_STAGE
    rows = _dispatch(c)
    assert rows[P + "4"].get("not_onboardable_kind") != "esxi"


def test_platform_refusal_non_vmware_reason_not_written_as_vmware(env, monkeypatch):
    """登入前共用關卡擋下但原因不是 VMware（例：判不出來那幾種）→ AUTO_REFUSED_STAGE。"""
    c = env
    import auto_onboard as ao
    import onboard_eligibility as oe
    monkeypatch.setattr(oe, "platform_refusal", lambda *a, **k: oe.ELIGIBILITY_FAIL_ERROR)
    _auto(c)
    assert c.execute("SELECT stage FROM onboard_audit WHERE target_ip = ?", (P + "4",)).fetchone()[0] == ao.AUTO_REFUSED_STAGE


@pytest.mark.parametrize("msg,is_vm", [
    ("作業系統版本不明／未登記，不自動納管（作業系統分組：未登記）", False),
    ("疑似設備・待確認：資產登記 S5 的「作業系統」寫「Other Linux (64-bit)」", False),
    ("DNS 異常，本輪不納管（解析不到 vc.example）", False),
    ("不自動納管：只接受 IPv4 位址（010.99.0.1）（資產登記的 IP 欄：010.99.0.1）", False),
    ("無法確認資格（資格判定失敗），不登入", False),
    ("ESXi 不可納管，請改由 vCenter／RVTools 取得（未建帳號、未佈金鑰、未改 sudoers）｜依據", True),
    ("VMware 平台（ESXi／vCenter）——不登入、不納管", True),
    ("某個認不得的拒絕原因", True),          # 認不得＝照舊當 VMware（不少擋）
])
def test_old_refused_rows_read_side(env, msg, is_vm):
    """舊列（stage＝refused）讀的時候：認得出不是 VMware 的才不當 VMware；不改寫資料。"""
    c = env
    import collect_dispatch as cd
    ip = P + "4"
    c.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message) "
              "VALUES (?, 'linux', 'auto', 0, 'refused', ?)", (ip, msg))
    c.commit()
    _st, _msg, kind = cd._credential_outcome(c, ip, "原本的訊息")
    assert (kind == "esxi") is is_vm, (_st, _msg)
    assert c.execute("SELECT stage FROM onboard_audit WHERE target_ip = ?", (ip,)).fetchone()[0] == "refused"


def test_stale_stored_esxi_row_from_old_audit_reopened_and_manual_allowed(env):
    """舊版排程寫了 refused（其實是 E2 跳過）→ 舊版收集分派存成 VMware。現在讀取（6.1、win_onboard.refusal）不再當 VMware。"""
    c = env
    import collect_dispatch as cd
    import onboard_eligibility as oe
    ip = P + "1"
    c.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message) VALUES "
              "(?, 'linux', 'auto', 0, 'refused', '作業系統版本不明／未登記，不自動納管（作業系統分組：Linux（版本不明））')", (ip,))
    c.commit()
    import auto_onboard as ao
    monkey_old = oe.audit_vmware

    def _old_style(conn, ip_):          # 模擬舊版：最新一筆 refused 一律當 VMware（存進收集分派結果）
        got = conn.execute("SELECT stage, message, created_at FROM onboard_audit WHERE target_ip = ? ORDER BY id DESC LIMIT 1",
                           (ip_,)).fetchone()
        return dict(got) if got and got["stage"] == "refused" else None
    oe.audit_vmware = _old_style
    try:
        rows = _dispatch(c)
    finally:
        oe.audit_vmware = monkey_old
    stored = c.execute("SELECT not_onboardable_kind FROM collect_dispatch_result WHERE ip = ? ORDER BY id DESC LIMIT 1",
                       (ip,)).fetchone()[0]
    assert stored == "esxi", "前提：資料庫裡存著舊版判的 VMware"
    rows = {r["ip"]: r for r in cd.latest_run(c)["results"]}
    assert rows[ip]["tab"] != cd.TAB_ESXI and rows[ip].get("not_onboardable_kind") != "esxi", rows[ip]
    assert oe.platform_refusal(c, ip, ip, "linux") is None
    assert ao  # noqa: B018
