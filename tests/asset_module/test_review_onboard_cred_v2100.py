"""2.100.0「納管與憑證」獨立審查 6 點（危險區 D1／D5）。

守的東西：
  #1 選「不佈 root 金鑰」但主機上還有舊的 root 金鑰：不可以清 root_key_at，訊息照實帶「仍有舊 root 金鑰」
  #2 資產層拒絕判定（onboard_eligibility.platform_refusal）單台、預覽、批次啟動＋每台登入前、batch-probe、預檢、
     排程自動納管同一支；未登記但 2-1 已判 VMware 的，勾進批次 include_ips 也不可登入
  #3 Windows 預覽挑了已設定的憑證：跟 /api/onboard 一樣不可用、同一句原因
  #4 DB 裡既有的不合規舊範圍（"10."、"10*"、"10.99.1.5/24"）：比對不命中、排程略過、畫面標「需修正」
  #5 即時健檢／週基準／主機即時診斷的 WinRM 登入要寫憑證使用稽核
  #6 授權網段「10.99.1.*」＝「10.99.1.」，存成同一段
範例 IP 一律 10.99.x。
"""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import auto_onboard as ao  # noqa: E402
import credential_store as cs  # noqa: E402
import db  # noqa: E402
import onboard_eligibility as oe  # noqa: E402
import onboard_engine as eng  # noqa: E402
import root_key  # noqa: E402

import test_g15_scope_rootkey_v2100 as g15  # noqa: E402  共用 API 測試環境（_setup／api_env）

api_env = g15.api_env
FAKE_PW = g15.FAKE_PW


@pytest.fixture(autouse=True)
def _no_real_dns(monkeypatch):
    """登入前判定會反解／查 PTR：測試不打真的 DNS。"""
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    monkeypatch.setattr(oe, "_reverse_names", lambda ip: set())
    monkeypatch.setattr(oe, "resolver_health", lambda conn: ("ok", "vc.example"))


def _conn(tmp):
    p = Path(tmp) / "t.db"
    db.init_db(p)
    return p, db.get_connection(p)


def _dispatch_esxi(conn, ip):
    """2-1 收集判定這台是 VMware（未登記：asset_serial NULL）。"""
    import collect_dispatch as cd
    conn.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, open_ports, route, status, registered, "
                 "message, not_onboardable_kind) VALUES (1, ?, 1, '22,443', 'ssh', ?, 0, 'VMware', 'esxi')",
                 (ip, cd.STATUS_NOT_ONBOARDABLE))
    conn.commit()


# ===== #1：有舊 root 金鑰時不清標記 =====
def test_審查1_選不佈但主機仍有舊root金鑰_不清標記():
    with tempfile.TemporaryDirectory() as tmp:
        _, conn = _conn(tmp)
        try:
            db.insert_hardware(conn, asset_serial="R1", ip="10.99.18.40", os="Red Hat Enterprise Linux 8")
            root_key.mark_host(conn, "10.99.18.40", True)
            conn.commit()
            got = root_key.record_after_onboard(conn, "10.99.18.40", "linux", False, old_present=True)
            assert got is True
            assert conn.execute("SELECT root_key_at FROM hardware WHERE ip='10.99.18.40'").fetchone()[0]
            # 對照：主機上沒有舊金鑰（old_present=False）才清——有 sudo 的主機重新納管回到收集帳號
            root_key.record_after_onboard(conn, "10.99.18.40", "linux", False)
            assert conn.execute("SELECT root_key_at FROM hardware WHERE ip='10.99.18.40'").fetchone()[0] is None
        finally:
            conn.close()


def test_審查1_引擎_選不佈看到舊金鑰標記_結果帶旗標與訊息_批次列也帶():
    out = f"...\n[!] {root_key.ROOT_KEY_OLD_MARK} xx\n完成。"

    def fake_exec(**kw):
        return eng.OnboardResult(True, "execute", "納管腳本執行完成", out)
    res = eng.onboard(host="10.99.18.41", platform="linux", username="root", password=FAKE_PW,
                      collector_ip="10.99.0.9", pubkey=g15.PUB, executor=fake_exec, script="#!/bin/sh\n",
                      deploy_root_key=False)
    assert res.root_key_old is True and root_key.ROOT_KEY_OLD_NOTE in res.message


def test_審查1_單台API_有舊金鑰_標記不被清(api_env, monkeypatch):
    client, db_path, calls = api_env

    def fake_onboard(**kw):
        calls.append(kw)
        r = eng.OnboardResult(True, "execute", "納管腳本執行完成", "")
        r.root_key_old = True
        return r
    monkeypatch.setattr(eng, "onboard", fake_onboard)
    conn = db.get_connection(db_path)
    try:
        root_key.mark_host(conn, "10.99.18.16", True)
        conn.commit()
    finally:
        conn.close()
    r = client.post("/api/onboard", json={"ip": "10.99.18.16", "platform": "linux", "credential": "ssh-exact",
                                          "deploy_root_key": False})
    assert r.status_code == 200, r.text
    conn = db.get_connection(db_path)
    try:
        assert conn.execute("SELECT root_key_at FROM hardware WHERE ip='10.99.18.16'").fetchone()[0]
    finally:
        conn.close()


def test_審查1_批次_有舊金鑰_旗標傳到標記函式(monkeypatch):
    seen = []
    svc = g15._batch_env(monkeypatch, {"10.99.18.16": {
        "ip": "10.99.18.16", "login_ok": True, "password_index": 0, "platform": "linux", "onboarded": True,
        "password_unified": False, "fail_stage": None, "fail_reason": None, "root_key": False, "root_key_old": True}})
    monkeypatch.setattr(oe, "platform_refusal", lambda *a, **k: None)
    monkeypatch.setattr(root_key, "record_after_onboard", lambda *a, **k: seen.append(k) or True)
    with tempfile.TemporaryDirectory() as tmp:
        p, conn = _conn(tmp)
        conn.close()
        rid = g15._run_row(p, 1)
        svc._do_batch(p, rid, [{"ip": "10.99.18.16", "environment": "測試"}], "root", ["pw"], False,
                      deploy_root_key=False, triggered_by="alice")
    assert seen and seen[0].get("old_present") is True


# ===== #2：資產層判定所有入口同一支 =====
def test_審查2_共用判定_2_1判VMware的未登記機_拒絕():
    with tempfile.TemporaryDirectory() as tmp:
        _, conn = _conn(tmp)
        try:
            _dispatch_esxi(conn, "10.99.30.5")
            why = oe.platform_refusal(conn, "10.99.30.5", "10.99.30.5", "linux")
            assert why and "VMware" in why
            assert oe.platform_refusal(conn, "10.99.30.6", "10.99.30.6", "linux") is None
        finally:
            conn.close()


def test_審查2_共用判定_自己就擋VMware登記_不靠第二道(monkeypatch):
    """只靠 platform_refusal 那一行（is_vmware_platform）才擋得到：把後面的 win_onboard.refusal 拿掉也要擋。
    審查把那一行改成 if False 時，舊測試沒紅（後面那道剛好也擋），這支會紅。"""
    import win_onboard
    monkeypatch.setattr(win_onboard, "refusal", lambda *a, **k: None)
    with tempfile.TemporaryDirectory() as tmp:
        _, conn = _conn(tmp)
        try:
            db.insert_hardware(conn, asset_serial="V9", ip="10.99.30.9", os="VMware ESXi 7.0")
            conn.commit()
            why = oe.platform_refusal(conn, "10.99.30.9", "10.99.30.9", "linux")
            assert why and "VMware" in why
        finally:
            conn.close()


def test_審查2_路由舊名仍指向共用那一支():
    import routers.onboard as ro
    with tempfile.TemporaryDirectory() as tmp:
        _, conn = _conn(tmp)
        try:
            _dispatch_esxi(conn, "10.99.30.5")
            assert ro._platform_refusal(conn, "10.99.30.5", "10.99.30.5", "linux") == \
                oe.platform_refusal(conn, "10.99.30.5", "10.99.30.5", "linux")
        finally:
            conn.close()


def test_審查2_批次_勾進include_ips的2_1判VMware未登記機_不登入(monkeypatch):
    import batch_onboard_service as svc
    import threading
    started = []
    monkeypatch.setattr(threading, "Thread", lambda *a, **k: started.append(k) or type("T", (), {"start": lambda s: None})())
    with tempfile.TemporaryDirectory() as tmp:
        _, conn = _conn(tmp)
        try:
            conn.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) "
                         "VALUES ('2026-12-10 10:00:00','10.99.30.5',1,'22')")
            _dispatch_esxi(conn, "10.99.30.5")
            # 第一道（login_target_refusal）看不到 2-1 的判定——只剩共用的資產層判定擋
            assert oe.login_target_refusal(conn, "10.99.30.5")[1] is None
            with pytest.raises(ValueError) as ei:
                svc.start(conn, ["10.99.30.5"], "root", ["pw"], unify_password=False, triggered_by="alice",
                          include_ips=["10.99.30.5"])
            assert "VMware" in str(ei.value)
            assert started == []
        finally:
            conn.close()


def test_審查2_批次背景_每台登入前再判_2_1剛判成VMware就不登入(monkeypatch):
    called = []
    svc = g15._batch_env(monkeypatch, {})
    monkeypatch.setattr(eng, "batch_auto_onboard", lambda targets, **k: called.append(targets) or [])
    with tempfile.TemporaryDirectory() as tmp:
        p, conn = _conn(tmp)
        _dispatch_esxi(conn, "10.99.30.5")
        conn.close()
        rid = g15._run_row(p, 1)
        svc._do_batch(p, rid, [{"ip": "10.99.30.5", "environment": "測試"}], "root", ["pw"], False,
                      deploy_root_key=True, triggered_by="alice")
        conn = db.get_connection(p)
        try:
            row = conn.execute("SELECT fail_stage, fail_reason, login_ok FROM batch_onboard_result WHERE run_id=?",
                               (rid,)).fetchone()
        finally:
            conn.close()
    assert called == []
    assert row["fail_stage"] == "refused" and "VMware" in row["fail_reason"] and row["login_ok"] == 0


def test_審查2_試密碼與預檢_2_1判VMware不登入(api_env, monkeypatch):
    import precheck_service
    client, db_path, calls = api_env
    conn = db.get_connection(db_path)
    try:
        _dispatch_esxi(conn, "10.99.30.5")
    finally:
        conn.close()
    probed, prechecked = [], []
    monkeypatch.setattr(eng, "batch_probe_credentials", lambda targets, **k: probed.append(targets) or [])
    orig = precheck_service.run
    monkeypatch.setattr(precheck_service, "run", lambda ips, *a, **k: prechecked.append(ips) or orig([], *a, **k))
    r = client.post("/api/onboard/batch-probe", json={"ips": ["10.99.30.5"], "username": "root", "passwords": ["x"]})
    assert r.status_code == 200, r.text
    row = r.json()["results"][0]
    assert row["matched_password_index"] is None and "VMware" in row["error"] and probed == []
    r = client.post("/api/onboard/precheck", json={"ips": ["10.99.30.5"], "username": "root", "password": "x"})
    assert r.status_code == 200, r.text
    row = r.json()["results"][0]
    assert row["onboardable"] is False and "VMware" in row["reason"] and prechecked == []


def test_審查2_單台與預覽_第一道沒擋到_共用判定仍擋(api_env, monkeypatch):
    client, db_path, calls = api_env
    conn = db.get_connection(db_path)
    try:
        _dispatch_esxi(conn, "10.99.30.5")
    finally:
        conn.close()
    j = client.post("/api/onboard/preview", json={"ip": "10.99.30.5", "platform": "linux"}).json()
    assert j["refusal"] and "VMware" in j["refusal"] and j["can_onboard"] is False
    r = client.post("/api/onboard", json={"ip": "10.99.30.5", "platform": "linux", "username": "root", "password": FAKE_PW})
    assert r.status_code == 400 and calls == []


def test_審查2_排程自動納管_2_1判VMware的已登記機_不登入():
    with tempfile.TemporaryDirectory() as tmp:
        _, conn = _conn(tmp)
        try:
            db.insert_hardware(conn, asset_serial="L5", ip="10.99.30.7", collect_ok=0, environment="正式",
                               asset_status="使用中")
            conn.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) "
                         "VALUES ('2026-12-10 10:00:00','10.99.30.7',1,'22')")
            _dispatch_esxi(conn, "10.99.30.7")
            ao.save_segment(conn, "10.99.30.")
            seen = []

            def ex(host, **kw):
                seen.append(host)
                return eng.OnboardResult(True, "execute", "ok", "")
            r = ao.run_auto_onboard(conn, "10.99.0.9", pubkey=g15.PUB, executor=ex,
                                    cred_lookup=lambda ip: ("ssh-lab", "svc", FAKE_PW))
            assert seen == [] and r["onboarded"] == 0
            assert any("VMware" in (d.get("message") or "") for d in r["details"])
        finally:
            conn.close()


# ===== #3：Windows 預覽挑憑證＝跟 /api/onboard 一樣不可用 =====
def test_審查3_Windows預覽挑憑證_不可用_原因跟納管API同一句(api_env, monkeypatch):
    import onboard_bundle
    import routers.onboard as ro
    client, db_path, calls = api_env
    monkeypatch.setattr(onboard_bundle, "bundle_for", lambda conn, **_k: g15._bundle())
    monkeypatch.setattr(eng, "collector_pubkey", lambda: g15.PUB)
    monkeypatch.setattr(eng, "resolve_account_comment", lambda conn: "test")
    for cred in ("win-far", "ssh-wide"):
        j = client.post("/api/onboard/preview", json={"ip": "10.99.7.20", "platform": "windows", "credential": cred}).json()
        assert j["chosen"]["usable"] is False and j["chosen"]["reason"] == ro.CRED_LINUX_ONLY_ERROR
        assert j["can_onboard"] is False
        r = client.post("/api/onboard", json={"ip": "10.99.7.20", "platform": "windows", "credential": cred})
        assert r.status_code == 400 and r.json()["detail"] == ro.CRED_LINUX_ONLY_ERROR
    # 沒挑憑證的 Windows 預覽不受影響
    j = client.post("/api/onboard/preview", json={"ip": "10.99.7.20", "platform": "windows"}).json()
    assert j["chosen"] is None


def test_審查3_前端_換成Windows就清掉已挑的憑證():
    src = (g15.FE / "components" / "OnboardModal.vue").read_text(encoding="utf-8")
    assert "watch(() => cred.platform, (p) => { if (p !== 'linux' && p !== 'aix') credential.value = '' })" in src


# ===== #4：DB 裡既有的不合規舊值 =====
@pytest.mark.parametrize("bad", ["10.", "10*", "10.99.1.5/24", "10.0.0.0/8"])
def test_審查4_不合規舊值_比對不命中(bad):
    assert cs.scope_problem(bad)
    assert cs.ip_pattern_match(bad, "10.99.1.5") is False
    assert cs.scope_allows(bad, "10.99.1.5") is False
    assert cs.scope_rank(bad, "10.99.1.5") is None


def test_審查4_主機名與IPv6舊寫法_憑證範圍照舊不標_授權網段才算不合規():
    # G15 檢核 #1：AD 同步、Dell Unity 的憑證範圍可能寫主機名／IPv6 字面前綴，不可以因為這次收緊而停擺
    assert cs.scope_problem("fd00::") is None and cs.ip_pattern_match("fd00::", "fd00::1")
    assert cs.scope_problem("unity01.example.test") is None
    assert cs.scope_problem("fd00::", allow_hostname=False)          # 授權網段只收 IPv4


def test_審查4_不合規舊值_挑憑證略過_排程略過_畫面標需修正():
    with tempfile.TemporaryDirectory() as tmp:
        _, conn = _conn(tmp)
        try:
            kp = str(Path(tmp) / "k.key")
            cs.save(conn, "old-wide", "ssh", "u1", FAKE_PW, scope="10.99.1.", key_path=kp)
            cs.save(conn, "old-good", "ssh", "u2", FAKE_PW, scope="10.99.", key_path=kp)
            # 繞過存檔驗證，模擬 2.100.0 前存進 DB 的舊值
            conn.execute("UPDATE collect_credential SET scope='10.' WHERE name='old-wide'")
            conn.execute("INSERT INTO auto_onboard_segment (prefix, enabled) VALUES ('10.', 1)")
            conn.execute("INSERT INTO auto_onboard_segment (prefix, enabled) VALUES ('10.99.1.5/24', 1)")
            conn.execute("INSERT INTO auto_onboard_segment (prefix, enabled) VALUES ('10.99.2.', 1)")
            conn.commit()
            d = cs.pick_detail(conn, "10.99.1.5", kind="ssh", use_pref=False)
            assert d["name"] == "old-good"                     # 不合規的那組不命中（原本 "10." 會被挑中）
            assert ao.authorized_prefixes(conn) == ["10.99.2."]
            assert ao.matches(ao.authorized_prefixes(conn), "10.99.1.5") is False
            segs = {s["prefix"]: s["scope_problem"] for s in ao.list_segments(conn)}
            assert segs["10."] and segs["10.99.1.5/24"] and segs["10.99.2."] is None
            pub = {c["name"]: c["scope_problem"] for c in cs.list_public(conn)}
            assert pub["old-wide"] and pub["old-good"] is None
        finally:
            conn.close()


def test_審查4_前端_憑證清單與授權網段標需修正():
    t = (g15.FE / "components" / "v2" / "CredentialsTable.vue").read_text(encoding="utf-8")
    a = (g15.FE / "components" / "v2" / "AutoOnboard.vue").read_text(encoding="utf-8")
    assert 'data-test="cred-scope-fix"' in t and "需修正" in t
    assert 'data-test="seg-scope-fix"' in a and "需修正" in a


# ===== #5：WinRM 登入要留憑證使用稽核 =====
def test_審查5_週基準與即時健檢共用取憑證_登入後寫使用稽核():
    import health_baseline as hb
    with tempfile.TemporaryDirectory() as tmp:
        _, conn = _conn(tmp)
        try:
            kp = str(Path(tmp) / "k.key")
            cs.save(conn, "win-lab", "winrm", "LAB\\svc", FAKE_PW, scope="10.99.7.", key_path=kp)
            conn.commit()
            orig = cs.get_for_use
            cs.get_for_use = lambda c, n, key_path=None: orig(c, n, key_path=kp)
            try:
                used: list = []
                creds_of = hb.winrm_creds_of(conn, used)
                assert creds_of("10.99.7.20") == ("LAB\\svc", FAKE_PW)
                assert creds_of("10.99.9.9") is None
            finally:
                cs.get_for_use = orig
            n = hb.audit_winrm_uses(conn, used, [{"ip": "10.99.7.20", "reachable": False, "error": "逾時"}], "即時健檢")
            assert n == 1
            row = conn.execute("SELECT credential_name, target_ip, ok, message FROM credential_use_audit").fetchone()
            assert row["credential_name"] == "win-lab" and row["target_ip"] == "10.99.7.20" and row["ok"] == 0
            assert "即時健檢" in row["message"] and FAKE_PW not in row["message"]
        finally:
            conn.close()


def test_審查5_週基準_Windows登入後有使用稽核(monkeypatch):
    import health_baseline as hb
    import quiet_window
    with tempfile.TemporaryDirectory() as tmp:
        _, conn = _conn(tmp)
        try:
            kp = str(Path(tmp) / "k.key")
            cs.save(conn, "win-lab", "winrm", "LAB\\svc", FAKE_PW, scope="10.99.7.", key_path=kp)
            conn.commit()
            orig = cs.get_for_use
            monkeypatch.setattr(cs, "get_for_use", lambda c, n, key_path=None: orig(c, n, key_path=kp))
            monkeypatch.setattr(hb, "_target_ips", lambda conn: ["10.99.7.20"])
            monkeypatch.setattr(quiet_window, "checkpoint", lambda *a, **k: True, raising=False)
            monkeypatch.setattr(hb, "save_snapshot", lambda *a, **k: None)

            def fake_batch(ips, platform_of=None, key_path=None, creds_of=None, **k):
                assert creds_of("10.99.7.20")
                return [{"ip": "10.99.7.20", "reachable": True, "error": None}]
            hb.run_weekly_baseline(conn, _check_batch=fake_batch)
            row = conn.execute("SELECT credential_name, ok, message FROM credential_use_audit").fetchone()
            assert row is not None and row["credential_name"] == "win-lab" and row["ok"] == 1 and "週基準" in row["message"]
        finally:
            conn.close()


def test_審查5_即時健檢API_WinRM登入寫使用稽核(api_env, monkeypatch):
    import health_probe
    import quiet_window
    import win_onboard
    client, db_path, calls = api_env
    conn = db.get_connection(db_path)
    try:
        cs.save(conn, "win-lab", "winrm", "LAB\\svc", FAKE_PW, scope="10.99.7.", key_path=cs.KEY_PATH_DEFAULT)
        conn.commit()
    finally:
        conn.close()
    monkeypatch.setattr(quiet_window, "in_quiet_window", lambda *a, **k: False)
    monkeypatch.setattr(win_onboard, "is_opted_in", lambda conn, ip, *a, **k: True)
    got = []

    def fake_batch(ips, platform_of=None, creds_of=None, **kw):
        got.append(creds_of("10.99.7.20"))
        return [{"ip": ip, "reachable": True, "error": None, "overall": "green", "ports": [], "disks": []} for ip in ips]
    monkeypatch.setattr(health_probe, "check_batch", fake_batch)
    r = client.post("/api/health-check/run", json={"ips": ["10.99.7.20"]})
    assert r.status_code == 200, r.text
    assert got and got[0] and got[0][0] == "LAB\\svc"
    conn = db.get_connection(db_path)
    try:
        row = conn.execute("SELECT credential_name, target_ip, ok, message FROM credential_use_audit "
                           "WHERE credential_name='win-lab'").fetchone()
    finally:
        conn.close()
    assert row is not None and row["target_ip"] == "10.99.7.20" and row["ok"] == 1 and "即時健檢" in row["message"]
    assert FAKE_PW not in row["message"]


def test_審查5_主機即時診斷_WinRM成功失敗都寫使用稽核(monkeypatch):
    from routers import system as rs
    import quiet_window
    import win_onboard
    import winrm_collector
    monkeypatch.setattr(win_onboard, "is_opted_in", lambda conn, ip, *a, **k: True)
    with tempfile.TemporaryDirectory() as tmp:
        _, conn = _conn(tmp)
        try:
            kp = str(Path(tmp) / "k.key")
            db.insert_hardware(conn, asset_serial="W7", hostname="win07", ip="10.99.7.21", os="Windows Server 2019")
            cs.save(conn, "win-lab", "winrm", "LAB\\svc", FAKE_PW, scope="10.99.7.", key_path=kp)
            conn.commit()
            orig = cs.get_for_use
            monkeypatch.setattr(cs, "get_for_use", lambda c, n, key_path=None: orig(c, n, key_path=kp))
            monkeypatch.setattr(quiet_window, "in_quiet_window", lambda *a, **k: False)
            monkeypatch.setattr(winrm_collector, "_run", lambda *a, **k: "")
            rs.host_diag_run(rs.HostDiagBody(ip="10.99.7.21", kind="cpu"), None, conn)

            def boom(*a, **k):
                raise RuntimeError(f"401 unauthorized pw={FAKE_PW}")
            monkeypatch.setattr(winrm_collector, "_run", boom)
            try:
                rs.host_diag_run(rs.HostDiagBody(ip="10.99.7.21", kind="fs"), None, conn)
            except Exception:  # noqa: BLE001 - 失敗由 host_diag 記成連線失敗或往上丟都可以，這裡只看稽核
                pass
            rows = conn.execute("SELECT ok, message FROM credential_use_audit WHERE credential_name='win-lab' "
                                "ORDER BY id").fetchall()
            assert [r["ok"] for r in rows] == [1, 0]
            assert "主機即時診斷" in rows[0]["message"] and FAKE_PW not in rows[1]["message"]
        finally:
            conn.close()


def test_審查5_說明寫實話_不再說所有收集器都會呼叫():
    doc = cs.audit_use.__doc__ or ""
    assert "不會自動被呼叫" in doc and "auto_onboard" in doc


# ===== #6：點加 * 正規化 =====
def test_審查6_點加星號存成同一段_重複擋下():
    with tempfile.TemporaryDirectory() as tmp:
        _, conn = _conn(tmp)
        try:
            ao.save_segment(conn, "10.99.1.*")
            assert [s["prefix"] for s in ao.list_segments(conn)] == ["10.99.1."]
            ao.save_segment(conn, "10.99.1.", note="同一筆更新")          # 同一段：更新那一筆，不新增
            assert len(ao.list_segments(conn)) == 1
            with pytest.raises(ValueError):
                ao.save_segment(conn, "10.99.1.0/24")                    # 換寫法：擋
            # 舊資料裡已有「x.y.z.*」：新存「x.y.z.」也算同一段
            conn.execute("INSERT INTO auto_onboard_segment (prefix, enabled) VALUES ('10.99.5.*', 1)")
            conn.commit()
            with pytest.raises(ValueError):
                ao.save_segment(conn, "10.99.5.")
            # 「10.99.1*」（* 前沒有點）會連 10.99.10～19 命中，語意不同，不改寫
            assert cs.dot_star_to_prefix("10.99.1*") == "10.99.1*"
            assert cs.canonical_ipv4_scope("10.99.1.*") == cs.canonical_ipv4_scope("10.99.1.")
        finally:
            conn.close()
