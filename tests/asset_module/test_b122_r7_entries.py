"""W-B122-BE-R7：SSH 測連線工具（K1）、連線前判斷的三個邊角（M-4）、鎖內不做名稱解析（M-2）、
同一輪／同一批重用判斷結果（M-3）、帳號探測判斷出錯另記狀態、週基準先判 VMware 才判平台。

名稱解析、反查一律假的（計數）；連線函式一律假的並斷言零次呼叫。例子位址一律 10.99.x。
"""
import datetime as dt
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import fleet_cache  # noqa: E402
import manage_state  # noqa: E402
import onboard_eligibility as oe  # noqa: E402

RHEL = "Red Hat Enterprise Linux 9.4"
ESX = "VMware ESXi 7.0.3"
T = "10.99.9.50"
NOW = dt.datetime(2026, 12, 5, 19, 0, 0)


class Dns:
    """假的正解／反解：記下每次真的去問（IP 字面值不算），可指定表格。"""

    def __init__(self, fwd=None, rev=None):
        self.fwd_calls: list[str] = []
        self.rev_calls: list[str] = []
        self.fwd = {k.lower(): set(v) for k, v in (fwd or {}).items()}
        self.rev = {k: set(v) for k, v in (rev or {}).items()}
        self.hook = None

    def resolve(self, part):
        h = part.strip().rstrip(".")
        c = oe.canon_ip(h)
        if c is not None:
            return {c}
        self.fwd_calls.append(h)
        if self.hook:
            self.hook("fwd", h)
        return set(self.fwd.get(h.lower(), ()))

    def reverse(self, ip):
        self.rev_calls.append(ip)
        if self.hook:
            self.hook("rev", ip)
        return set(self.rev.get(ip, ()))


@pytest.fixture
def dns(monkeypatch):
    d = Dns()
    monkeypatch.setattr(oe, "_resolve_ips", d.resolve)
    monkeypatch.setattr(oe, "_reverse_names", d.reverse)
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    return d


def world(tmp_path, rows, vc=()):
    fleet_cache.clear()
    p = tmp_path / f"t{len(list(tmp_path.iterdir()))}.db"
    db.init_db(p)
    c = db.get_connection(p)
    for serial, ip, host, os_, status in rows:
        db.insert_hardware(c, asset_serial=serial, ip=ip, hostname=host, environment="測試",
                           asset_status=status, collect_ok=1, os=os_)
    for v in vc:
        c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)", (json.dumps({"esxi_host": v}),))
    c.commit()
    return c


# ================================================================ K1：SSH 測連線工具
def _ssh_probe(monkeypatch):
    import ssh_probe
    called = []
    monkeypatch.setattr(ssh_probe, "run", lambda host, port=22: called.append((host, port)) or {
        "ip": host, "port": port, "verdict": "x", "modern": {"code": 0, "lines": []}, "legacy": {"code": None}})
    return called


@pytest.mark.parametrize("rows,vc,rev", [
    ([("E1", T, "esx-a", ESX, "使用中")], [], {}),                            # 同位址登記是 ESXi
    ([("L1", T, "lx-a", RHEL, "使用中")], ["esx-b.example"], {T: {"esx-b.example"}}),   # 反解名稱在 vCenter 名單上
    ([], ["esx-c"], {T: {"esx-c"}}),                                        # 沒登記，反解名稱在名單上
], ids=["同位址登記ESXi", "登記RHEL但反解名在名單", "沒登記但反解名在名單"])
def test_K1_SSH測連線_VMware不連(tmp_path, dns, monkeypatch, rows, vc, rev):
    from fastapi import HTTPException

    from _app_shared import SshProbeBody
    from routers import system

    dns.rev.update(rev)
    called = _ssh_probe(monkeypatch)
    c = world(tmp_path, rows, vc)
    with pytest.raises(HTTPException) as e:
        system.ssh_probe_endpoint(SshProbeBody(ip=T), session=None, conn=c)
    assert e.value.status_code == 409 and "VMware" in e.value.detail
    assert called == []
    log = c.execute("SELECT ok, message FROM collect_attempt_log WHERE kind='ssh_probe'").fetchall()
    assert [tuple(x) for x in log] == [(0, "沒有連線：" + e.value.detail)]


def test_K1_SSH測連線_判斷出錯也不連(tmp_path, dns, monkeypatch):
    from fastapi import HTTPException

    from _app_shared import SshProbeBody
    from routers import system

    called = _ssh_probe(monkeypatch)
    c = world(tmp_path, [("L1", T, "lx-a", RHEL, "使用中")])

    def boom(*a, **k):
        raise RuntimeError("fake")

    monkeypatch.setattr(oe, "vmware_targets", boom)
    with pytest.raises(HTTPException) as e:
        system.ssh_probe_endpoint(SshProbeBody(ip=T), session=None, conn=c)
    assert e.value.status_code == 409 and e.value.detail == oe.JUDGE_ERROR_WHY      # R8（M4）：白話
    assert called == []


def test_K1_SSH測連線_一般主機照常_非IP照舊400(tmp_path, dns, monkeypatch):
    from fastapi import HTTPException

    from _app_shared import SshProbeBody
    from routers import system

    called = _ssh_probe(monkeypatch)
    c = world(tmp_path, [("L1", T, "lx-a", RHEL, "使用中")], ["esx-z"])
    out = system.ssh_probe_endpoint(SshProbeBody(ip=T), session=None, conn=c)
    assert out["ip"] == T and called == [(T, 22)]
    with pytest.raises(HTTPException) as e:
        system.ssh_probe_endpoint(SshProbeBody(ip="host-x"), session=None, conn=c)
    assert e.value.status_code == 400 and called == [(T, 22)]


# ================================================================ M-4：連線前判斷的三個邊角
def test_M4_連線前判斷一定做反解(tmp_path, dns):
    """登記是 RHEL、位址本身不在名單，只有反解出的名稱在 vCenter 名單上——一定要擋（reverse=True）。"""
    dns.rev[T] = {"esx-r7.example"}
    c = world(tmp_path, [("L1", T, "lx-a", RHEL, "使用中")], ["esx-r7.example"])
    assert oe.vmware_connect_refusal(c, "L1") == ("vmware", oe.VMWARE_CONNECT_WHY)
    assert T in dns.rev_calls


def test_M4_沒有位址也沒有主機名_不放行(tmp_path, dns):
    c = world(tmp_path, [("X1", "", "", RHEL, "使用中")])
    got = oe.vmware_connect_refusal(c, "X1")
    assert got is not None and got[0] == "error"
    assert oe.vmware_connect_refusal(c, row={"asset_serial": "Y", "ip": None, "hostname": None})[0] == "error"


def test_M4_重新驗證讀不到清單_不放行(tmp_path, monkeypatch):
    import transfer_runner as rn
    import transfer_service as svc

    calls = []

    class R(rn.FakeRunner):
        def probe(self, t, folder, name=None):
            calls.append(t.ip)
            return {"exists": False}

    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    db.insert_hardware(c, asset_serial="L1", hostname="lx1", ip="10.99.8.1", os=RHEL, asset_status="使用中",
                       environment="正式", collect_ok=1)
    import transfer_store as st

    st.ensure_tables(c)
    c.commit()
    c.close()
    monkeypatch.setattr(svc, "background_allowed", lambda conn: True)
    monkeypatch.setattr(svc, "_get_job", lambda conn, jid: {"id": jid, "file_id": None, "dest_folder": "/tmp",
                                                             "file_name": "a.bin", "size": 1})
    monkeypatch.setattr(svc, "make_target", lambda conn, h: rn.Target(ip=h["ip"], platform="linux"))

    def boom(conn):
        raise RuntimeError("清單讀不到")

    monkeypatch.setattr(svc, "list_hosts", boom)
    hosts = [{"id": 1, "ip": "10.99.8.1", "asset_serial": "L1", "hostname": "lx1", "platform": "linux"}]
    updates = []

    class Rows:
        def fetchall(self):
            return hosts

    class W:
        def __init__(self):
            self.conn = db.get_connection(p)

        def __getattr__(self, k):
            return getattr(self.conn, k)

        def execute(self, sql, *a):
            if "FROM ft_job_host WHERE job_id" in sql:
                return Rows()
            if sql.lstrip().startswith("UPDATE ft_job_host"):
                updates.append(a)
                return None
            return self.conn.execute(sql, *a)

    monkeypatch.setattr(svc, "_open", lambda path: W())
    svc.run_reverify(p, 1, False, runner=R())
    assert calls == []
    # R8（P4b）：讀不到清單照實寫，不再寫成「不在可選主機內（VMware…）」
    assert any("開始前讀不到可選主機清單" in json.dumps(u, ensure_ascii=False) for u in updates), updates


# ================================================================ M-2：上線設定鎖內不做名稱解析
@pytest.fixture
def golive(tmp_path, monkeypatch):
    import golive_run as gr

    p = tmp_path / "g.db"
    monkeypatch.setenv("ASSET_DB_PATH", str(p))
    db.init_db(p)
    c = db.get_connection(p)
    c.execute("UPDATE feature_flags SET enabled = 1 WHERE module_key = 'golive_run'")
    gr.set_config(c, {"operators": ["sp1"]}, "boss", NOW)
    c.execute("INSERT INTO hardware (asset_serial, asset_status, environment, hostname, os, ip) VALUES (?,?,?,?,?,?)",
              ("N1", "待上線", "測試", "newhost01", RHEL, "10.99.31.11"))
    c.commit()
    yield c
    c.close()


def test_M2_送出_鎖內零次名稱解析_鎖外判過(golive, dns):
    import golive_run as gr

    seen = []
    dns.hook = lambda kind, x: seen.append((kind, x, gr._LOCKS_GUARD.locked()))
    gr.submit(golive, "N1", "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    in_lock = [s for s in seen if s[2]]
    assert in_lock == [], in_lock
    assert ("rev", "10.99.31.11", False) in seen and ("fwd", "newhost01", False) in seen, seen


def test_M2_送出_鎖外判出VMware就不進鎖(golive, dns, connect_calls):
    import golive_run as gr

    dns.rev["10.99.31.11"] = {"esx-g1"}
    golive.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)", (json.dumps({"esxi_host": "esx-g1"}),))
    golive.commit()
    with pytest.raises(gr.Denied) as e:
        gr.submit(golive, "N1", "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert e.value.code == "vmware"
    assert golive.execute("SELECT COUNT(*) FROM golive_run_job").fetchone()[0] == 0
    assert connect_calls == []                 # R8（M5）：沒有任何連線嘗試


def test_M2_鎖內只比登記與名單_送出前同位址多一筆ESXi照樣擋(golive, dns, monkeypatch, connect_calls):
    """鎖外判完到進鎖之間，同位址多了一筆 ESXi 登記：鎖內（不解析）照樣擋。"""
    import golive_run as gr

    orig = oe.vmware_connect_refusal

    def wrapped(conn, *a, **k):
        got = orig(conn, *a, **k)
        if k.get("resolve", True) is True:   # 鎖外那次判完 → 模擬這時候有人加了一筆 ESXi 登記（R8：鎖內是 "cached"）
            conn.execute("INSERT INTO hardware (asset_serial, asset_status, hostname, os, ip) VALUES "
                         "('E9','使用中','esx-late',?, '10.99.31.11')", (ESX,))
        return got

    monkeypatch.setattr(oe, "vmware_connect_refusal", wrapped)
    with pytest.raises(gr.Denied) as e:
        gr.submit(golive, "N1", "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert e.value.code == "vmware"
    assert connect_calls == []                 # R8（M5）：沒有任何連線嘗試


def test_M2_畫面兩顆按鈕_名稱解析只做一次(golive, dns):
    import golive_run as gr

    gr.buttons(golive, "N1", "sp1", now=NOW, market_hours=False)
    assert dns.rev_calls.count("10.99.31.11") == 1, dns.rev_calls
    assert dns.fwd_calls.count("newhost01") == 1, dns.fwd_calls


# ================================================================ M-3：同一輪／同一批重用
def _fake_post_collectors(monkeypatch, c, gate_calls):
    import account_inventory
    import config_audit
    import host_spec_collector
    import os_rebuild_collector
    import post_onboard
    import schedule_inventory
    import service_inventory
    import software_inventory

    ok = lambda *a, **k: {"ok": True}  # noqa: E731
    monkeypatch.setattr(host_spec_collector, "run_collection", ok)
    monkeypatch.setattr(service_inventory, "collect_services", ok)
    monkeypatch.setattr(software_inventory, "collect_software", ok)
    monkeypatch.setattr(account_inventory, "collect_accounts", ok)
    monkeypatch.setattr(schedule_inventory, "collect_windows", ok)
    monkeypatch.setattr(os_rebuild_collector, "run_collection", ok)
    monkeypatch.setattr(post_onboard, "_is_windows", lambda conn, s: False)
    monkeypatch.setattr(manage_state, "collect_platform_explain",
                        lambda *a, **k: {"platform": "linux", "basis": "measured", "note": None})

    def ca(conn, serial, by=None, runner=None):
        # 真的組態檢核開頭那道判斷（同一支、同樣的參數）；之後的連線不做
        row = conn.execute("SELECT * FROM hardware WHERE asset_serial = ?", (serial,)).fetchone()
        gate_calls.append(oe.vmware_connect_refusal(conn, row=row))
        return {"total": 1, "counts": {}}

    monkeypatch.setattr(config_audit, "collect_from_host", ca)


def test_M3_納管後收集一台一輪_名稱只解析一次(tmp_path, dns, monkeypatch):
    import post_onboard

    c = world(tmp_path, [("T", T, "h-t", RHEL, "使用中")])
    gate = []
    _fake_post_collectors(monkeypatch, c, gate)
    res = post_onboard.run_now(c, "T", source="manual")
    assert len(res) == len(post_onboard.JOBS) and gate == [None]
    assert dns.fwd_calls == ["h-t"], dns.fwd_calls
    assert dns.rev_calls == [T], dns.rev_calls


def test_M3_不跨輪沿用(tmp_path, dns, monkeypatch):
    import post_onboard

    c = world(tmp_path, [("T", T, "h-t", RHEL, "使用中")])
    _fake_post_collectors(monkeypatch, c, [])
    post_onboard.run_now(c, "T", source="manual")
    post_onboard.run_now(c, "T", source="manual")
    assert dns.rev_calls == [T, T], dns.rev_calls          # 第二輪重新判（登記與名單隨時會變）


def test_M3_一輪中途變成VMware_下一輪就擋(tmp_path, dns, monkeypatch, connect_calls):
    import post_onboard

    c = world(tmp_path, [("T", T, "h-t", RHEL, "使用中")])
    gate = []
    _fake_post_collectors(monkeypatch, c, gate)
    post_onboard.run_now(c, "T", source="manual")
    db.insert_hardware(c, asset_serial="E1", ip=T, hostname="esx-1", os=ESX, asset_status="使用中", environment="測試")
    c.commit()
    res = post_onboard.run_now(c, "T", source="manual")
    assert all(r["skipped"] and "VMware" in r["message"] for r in res), res
    assert connect_calls == []                 # R8（M5）：沒有任何連線嘗試


def test_M3_帳號切換批次探測_同一批不重複解析同一個名字(tmp_path, dns, monkeypatch):
    import collect_account_migration as cam
    from routers import accounts

    monkeypatch.setattr(manage_state, "collect_platform_for", lambda *a, **k: "linux")
    monkeypatch.setattr(cam, "_default_probe", lambda ip, acct, key: (False, "fake"))
    monkeypatch.setattr(cam, "_host_alive", lambda ip: False)
    # 同一台登記成兩筆（同位址、同主機名）＋另一台
    c = world(tmp_path, [("A1", T, "h-t", RHEL, "使用中"), ("A2", T, "h-t", RHEL, "使用中"),
                         ("B1", "10.99.9.51", "h-u", RHEL, "使用中")])
    out = accounts.collect_account_migration_probe(asset_serial=None, limit=10, session=None, conn=c)
    assert out["probed"] == 3
    assert sorted(dns.fwd_calls) == ["h-t", "h-u"], dns.fwd_calls
    assert sorted(dns.rev_calls) == [T, "10.99.9.51"], dns.rev_calls


# ================================================================ 低：帳號探測判斷出錯另記狀態
def test_低_帳號探測判斷出錯_不記成VMware(tmp_path, dns, monkeypatch):
    import collect_account_migration as cam

    c = world(tmp_path, [("T", T, "h-t", RHEL, "使用中")])
    monkeypatch.setattr(oe, "vmware_targets", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("fake")))
    got = cam.probe_one(c, "T", T, None, _probe=lambda *a: pytest.fail("不可以連"))
    assert got["state"] == cam.NOT_JUDGED != cam.VMWARE
    assert "出錯" in cam._why(dict(got)) and "VMware 設備（ESXi" not in cam._why(dict(got))
    assert cam.summary(c)["counts"].get(cam.NOT_JUDGED) == 1


# ================================================================ 週基準：先判 VMware 才判平台（守門測試嚴格版抓到）
def test_週基準_VMware不會先被問平台(tmp_path, dns, monkeypatch, connect_calls):
    import health_baseline

    c = world(tmp_path, [("E1", "10.99.9.60", "esx-h6", ESX, "使用中"), ("L1", "10.99.9.61", "lx", RHEL, "使用中")])
    asked = []
    monkeypatch.setattr(health_baseline, "_target_ips", lambda conn: ["10.99.9.60", "10.99.9.61"])
    monkeypatch.setattr(manage_state, "collect_platform_of", lambda conn, ip, *a, **k: asked.append(ip) or "linux")
    probed = []

    def batch(ips, **k):
        probed.extend(ips)
        return []

    out = health_baseline.run_weekly_baseline(c, _check_batch=batch)
    assert "10.99.9.60" not in asked, asked
    assert probed == ["10.99.9.61"] and out["skipped_vmware"] == 1
    assert connect_calls == []                 # R8（M5）：沒有任何連線嘗試


# ================================================================ run_dispatch 索引一定還原
def test_低_收集分派_中斷也還原索引(tmp_path, monkeypatch):
    import collect_dispatch as cd

    c = world(tmp_path, [("L1", T, "lx", RHEL, "使用中")])

    class Stop(BaseException):
        pass

    def boom(*a, **k):
        assert cd._OE_INDEX.get() is not None          # 索引已經建好了才中斷
        raise Stop()

    monkeypatch.setattr(cd, "_known_asset", boom)       # 逐台迴圈裡（索引建好之後）中斷
    before = (cd._OE_INDEX.get(), cd._ASSET_INDEX.get(), oe._DEVICE_BIZ.get())
    assert before == (None, None, None)
    with pytest.raises(Stop):
        cd.run_dispatch(c, T, prober=lambda _ip: [22], ttl_prober=lambda _ip: None,
                        ssh_prober=lambda h: (True, None), gap_seconds=0)
    # 三個整輪有效的索引都要還原（之前 _ASSET_INDEX／設備業務系統證據留著，下一支測試就拿到舊的登記索引）
    assert (cd._OE_INDEX.get(), cd._ASSET_INDEX.get(), oe._DEVICE_BIZ.get()) == before
