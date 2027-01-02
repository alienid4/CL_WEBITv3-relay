"""W-FIX-U136d（D2）：讀取時「依成功稽核疊成已納管」的列（_overlay_onboarded），只有**最後一次納管成功之後**又出現
VMware 拒絕時才重判成 VMware（ESXi 頁簽）；最後一次成功在最後一次 VMware 拒絕之後的，照主線 06376c14 顯示已納管。

起因（第四次獨立審查 revG/g_scen.py 的 D）：W-FIX-U136c（3dc48296）把這種列一律依「歷史上任何時候有過 VMware 拒絕」重判——
「待佈身分 → VMware 拒絕 → 納管成功、收集正常」主線顯示 SSH 頁簽、已收集，改後變 ESXi 頁簽（6.1 計數 {ssh:1} → {esxi:1}）。
**不動**：會去登入的關卡（人工、批次、排程、試密碼、預檢）對「歷史上有過 VMware 拒絕」的位址照舊一律擋（audit_vmware_map 規則不變）。

主線對照值（revG/scen_main.json 的 D：dispatch_needcred_then_vm_then_success、dispatch_collected_then_vm_then_success）：
status=collected、tab=ssh、6.1 頁簽計數 {ssh: 1}。
全部假資料、假位址 10.99.x；不連線（探測、SSH 都是假函式）。
"""
import socket
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import db  # noqa: E402

IP = "10.99.189.10"
RHEL = "Red Hat Enterprise Linux 8.6"


def _no_net(*a, **k):
    raise socket.gaierror(socket.EAI_NONAME, "test: no network")


@pytest.fixture
def conn(monkeypatch, tmp_path):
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
    p = tmp_path / "d2.db"
    db.init_db(p)
    c = db.get_connection(p)
    import auto_onboard as ao
    import collect_log
    c.executescript(collect_log.TABLE_SQL)
    ao.save_segment(c, "10.99.189.")
    db.insert_hardware(c, asset_serial="D2A", hostname="lx-d2a", ip=IP, os=RHEL, collect_ok=0, asset_status="使用中",
                       environment="測試")
    c.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) VALUES (datetime('now','localtime'), ?, 1, '22')",
              (IP,))
    c.commit()
    yield c
    c.close()


def _at(m):
    return (datetime.now() + timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S")


def _aud(c, *, ok, stage, msg, when, platform="linux"):
    c.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, stage, message, output, "
              "created_at) VALUES (?, ?, 'admin', 'manual', 't', ?, ?, ?, '', ?)", (IP, platform, ok, stage, msg, when))
    c.commit()


def _dispatch_needcred(c):
    import collect_dispatch as cd
    cd.run_dispatch(c, IP, prober=lambda i: [22], ttl_prober=lambda i: None, gap_seconds=0,
                    ssh_prober=lambda i, *a, **k: (False, "Permission denied (publickey)"), winrm_runner=lambda *a, **k: None)
    r = {x["ip"]: x for x in cd.latest_run(c)["results"]}[IP]
    assert r["status"] in (cd.STATUS_NEEDS_CREDENTIAL, cd.STATUS_ONBOARD_FAILED), r


def _collect_ok(c, when):
    c.execute("UPDATE hardware SET collect_ok = 1, collect_checked_at = ? WHERE ip = ?", (when, IP))
    c.commit()


def _view(c):
    import collect_dispatch as cd
    import v2_onboard
    lr = cd.latest_run(c)
    r = {x["ip"]: x for x in lr["results"]}[IP]
    counts = {}
    for x in lr["results"]:
        counts[x.get("tab")] = counts.get(x.get("tab"), 0) + 1
    pend = {x["ip"]: x for x in v2_onboard.pending(c)["results"]}.get(IP)
    return r, counts, pend


def _gates_still_block(c):
    """會去登入的關卡：歷史上有過 VMware 拒絕就照擋（不受 D2 影響），執行器 0 次。"""
    import auto_onboard as ao
    import batch_onboard_service as bos
    import onboard_eligibility as oe
    import onboard_engine as eng
    assert oe.audit_vmware(c, IP)
    for plat in ("linux", "windows"):
        why = oe.platform_refusal(c, IP, IP, plat)
        assert why and oe.is_vmware_text(why), (plat, why)
    b = bos.classify_targets(c, [IP])
    assert IP not in {x["ip"] for x in b["run"]}
    assert {x["ip"]: x["kind"] for x in b["excluded"]}.get(IP) == "esxi"
    calls = []
    ao.run_auto_onboard(c, "10.99.0.9", pubkey="ssh-ed25519 AAAATEST x",
                        executor=lambda host, **kw: calls.append(host) or eng.OnboardResult(False, "execute", "fake", ""),
                        cred_lookup=lambda ip: ("c", "u", "FAKE-PW"))
    assert calls == []


@pytest.mark.parametrize("platform", ["linux", "windows"])
def test_success_after_last_vmware_shows_onboarded_like_mainline(conn, platform):
    """待佈身分 → VMware 拒絕 → 納管成功、收集正常：主線＝已收集、SSH 頁簽、{ssh: 1}；這版一樣。"""
    import collect_dispatch as cd
    import onboard_engine as eng
    c = conn
    _dispatch_needcred(c)
    vm_msg = eng.ESXI_REFUSED_MESSAGE if platform == "linux" else "VMware 平台（ESXi／vCenter）——另有納管方式；不登入、不納管"
    _aud(c, ok=0, stage="refused", msg=vm_msg, when=_at(60), platform=platform)
    _aud(c, ok=1, stage="execute", msg="納管成功", when=_at(61))
    _collect_ok(c, _at(61))
    r, counts, pend = _view(c)
    assert r["status"] == cd.STATUS_COLLECTED and r["tab"] == cd.TAB_SSH and r.get("overlay_from"), r
    assert counts == {cd.TAB_SSH: 1}, counts
    assert pend is None or pend.get("tab") == cd.TAB_SSH, pend
    _gates_still_block(c)


def test_vmware_after_last_success_rejudged_esxi(conn):
    """待佈身分 → 納管成功 → VMware 拒絕（收集狀態仍是收得到，疊上已納管）：最後一次成功之後又有 VMware 拒絕＝重判 ESXi。"""
    import collect_dispatch as cd
    import onboard_engine as eng
    c = conn
    _dispatch_needcred(c)
    _aud(c, ok=1, stage="execute", msg="納管成功", when=_at(60))
    _collect_ok(c, _at(60))
    _aud(c, ok=0, stage="refused", msg=eng.ESXI_REFUSED_MESSAGE, when=_at(61))
    r, counts, _pend = _view(c)
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and r["not_onboardable_kind"] == "esxi", r
    assert r["tab"] == cd.TAB_ESXI and counts == {cd.TAB_ESXI: 1}, (r, counts)
    _gates_still_block(c)


def test_order_uses_last_of_each(conn):
    """VMware、成功、VMware、成功：看「最後一次」——最後是成功＝已納管；再來一筆 VMware＝重判。"""
    import collect_dispatch as cd
    import onboard_engine as eng
    c = conn
    _dispatch_needcred(c)
    for k, (ok, st, msg) in enumerate(((0, "refused", eng.ESXI_REFUSED_MESSAGE), (1, "execute", "納管成功"),
                                       (0, "refused", eng.ESXI_REFUSED_MESSAGE), (1, "verify", "驗證成功"))):
        _aud(c, ok=ok, stage=st, msg=msg, when=_at(60 + k))
    _collect_ok(c, _at(64))
    assert _view(c)[0]["status"] == cd.STATUS_COLLECTED
    _aud(c, ok=0, stage="refused", msg=eng.ESXI_REFUSED_MESSAGE, when=_at(65))
    assert _view(c)[0]["not_onboardable_kind"] == "esxi"


def test_revoke_success_is_not_onboard_success(conn):
    """最後一筆成功是「取消納管成功」（trigger=revoke）不算納管成功——疊加本來就不疊（主線），不會被誤當成已納管。"""
    import collect_dispatch as cd
    import onboard_engine as eng
    c = conn
    _dispatch_needcred(c)
    _aud(c, ok=0, stage="refused", msg=eng.ESXI_REFUSED_MESSAGE, when=_at(60))
    c.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, stage, message, output, "
              "created_at) VALUES (?, 'linux', 'admin', 'revoke', 't', 1, 'revoke', '取消納管', '', ?)", (IP, _at(61)))
    c.commit()
    _collect_ok(c, _at(61))
    r = _view(c)[0]
    assert r["status"] != cd.STATUS_COLLECTED, r


def test_revoke_success_after_vmware_does_not_count_for_order(conn):
    """納管成功 → VMware 拒絕 → 取消納管成功 → 一筆非 VMware 的失敗，之後收集帳號確認收得到（collect_ok 疊上已納管）：
    比先後時取消納管那筆不算「最後一次成功」——最後一次（真的）納管成功在 VMware 拒絕之前 → 重判 ESXi
    （突變 X11：把取消納管成功算進去會誤顯示已納管）。"""
    import collect_dispatch as cd
    import onboard_engine as eng
    c = conn
    _dispatch_needcred(c)
    _aud(c, ok=1, stage="execute", msg="納管成功", when=_at(60))
    _aud(c, ok=0, stage="refused", msg=eng.ESXI_REFUSED_MESSAGE, when=_at(61))
    c.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, stage, message, output, "
              "created_at) VALUES (?, 'linux', 'admin', 'revoke', 't', 1, 'revoke', '取消納管', '', ?)", (IP, _at(62)))
    c.commit()
    _aud(c, ok=0, stage="execute", msg="連線逾時", when=_at(63))
    _collect_ok(c, _at(64))
    r = _view(c)[0]
    # W-FIX-U136e：前提改看資料（收集帳號確認收得到、有納管成功稽核）；重判成 ESXi 的列不再帶疊上標記（見 test_u136e）。
    assert c.execute("SELECT collect_ok FROM hardware WHERE ip = ?", (IP,)).fetchone()[0] == 1
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and r["not_onboardable_kind"] == "esxi", r
    assert not r.get("overlay_from") and not r.get("overlay_at"), r


def test_last_success_ids_read_error_returns_none(conn):
    """_last_onboard_success_ids 讀取出錯＝回 None（呼叫端照上一版重判 VMware），不可以回「成功在後」（突變 X12）。
    另驗正常讀取：取消納管成功與失敗列不算，回最後一筆納管成功的 id。"""
    import collect_dispatch as cd

    class _Boom:
        def execute(self, *a, **k):
            raise RuntimeError("test: db unavailable")
    assert cd._last_onboard_success_ids(_Boom(), [IP]) is None
    c = conn
    _aud(c, ok=1, stage="execute", msg="納管成功", when=_at(60))
    first = c.execute("SELECT MAX(id) FROM onboard_audit WHERE target_ip = ?", (IP,)).fetchone()[0]
    _aud(c, ok=0, stage="execute", msg="連線逾時", when=_at(61))
    c.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, stage, message, output, "
              "created_at) VALUES (?, 'linux', 'admin', 'revoke', 't', 1, 'revoke', '取消納管', '', ?)", (IP, _at(62)))
    c.commit()
    assert cd._last_onboard_success_ids(c, [IP]) == {IP: first}


def test_no_vmware_history_overlay_unchanged(conn):
    import collect_dispatch as cd
    c = conn
    _dispatch_needcred(c)
    _aud(c, ok=1, stage="execute", msg="納管成功", when=_at(60))
    _collect_ok(c, _at(60))
    r, counts, _p = _view(c)
    assert r["status"] == cd.STATUS_COLLECTED and counts == {cd.TAB_SSH: 1}


def test_success_ids_read_error_falls_back_to_rejudge(conn, monkeypatch):
    """查「最後一次成功」出錯：照上一版（7c1213fe）重判成 VMware（不往放行那邊猜）。"""
    import collect_dispatch as cd
    import onboard_engine as eng
    c = conn
    _dispatch_needcred(c)
    _aud(c, ok=0, stage="refused", msg=eng.ESXI_REFUSED_MESSAGE, when=_at(60))
    _aud(c, ok=1, stage="execute", msg="納管成功", when=_at(61))
    _collect_ok(c, _at(61))
    monkeypatch.setattr(cd, "_last_onboard_success_ids", lambda conn, ips: None)
    assert _view(c)[0]["not_onboardable_kind"] == "esxi"
