"""W-B11A（使用者 2027-01-01「乙類照建議做」）。

a. 每週收集超過 60 分鐘沒有任何動靜 → 自動收尾成「可能已中斷」；只改紀錄，不再連主機、不自動重跑。
b. 資產登記或探測已確認是 VMware 設備（ESXi／vCenter）的，除了 ping 以外都不碰：不連 22 埠、不讀歡迎字。
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import api  # noqa: E402,F401
import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import dispatch_weekly  # noqa: E402
import fingerprint  # noqa: E402
import host_ping  # noqa: E402
import net_scan  # noqa: E402
import onboard_eligibility as oe  # noqa: E402
import run_real_scan  # noqa: E402

ESXI = "10.99.5.10"       # 資產登記是 ESXi
PLAIN = "10.99.5.11"      # 一般主機
PROBED = "10.99.5.12"     # 登記看不出來、納管時探測到 VMware 而拒絕


@pytest.fixture()
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    try:
        yield c
    finally:
        c.close()


def _asset(conn, serial, ip, host, os_):
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, os) VALUES (?,?,?,?)", (serial, host, ip, os_))
    conn.commit()


@pytest.fixture()
def hosts(conn):
    _asset(conn, "S-ESXI", ESXI, "node-a", "VMware ESXi, 8.0.3")
    _asset(conn, "S-PLAIN", PLAIN, "node-b", "Red Hat Enterprise Linux 8")
    _asset(conn, "S-PROBED", PROBED, "node-c", "")
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, ok, stage, message, created_at, trigger) "
                 "VALUES (?, 'vmkernel', 0, 'refused', '這台是 VMware ESXi', '2026-12-30 10:00:00', 'manual')", (PROBED,))
    conn.commit()
    assert oe.audit_vmware(conn, PROBED), "前提：這筆稽核要認得出是 VMware"
    return conn


@pytest.fixture()
def wire(monkeypatch):
    """假的網路：記下每一個 TCP 連線嘗試與 ping；22 埠一律「連得上」，其餘「被拒」。"""
    log = SimpleNamespace(tcp=[], ping=[])

    class FakeSocket:
        def __init__(self, *a, **k):
            pass

        def setblocking(self, *a):
            pass

        def settimeout(self, *a):
            pass

        def connect_ex(self, addr):
            log.tcp.append(tuple(addr))
            return 0 if addr[1] == 22 else 10061

        def connect(self, addr):
            log.tcp.append(tuple(addr))

        def close(self):
            pass

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_create_connection(addr, *a, **k):
        log.tcp.append(tuple(addr))
        return FakeConnection()

    monkeypatch.setattr("socket.socket", FakeSocket)
    monkeypatch.setattr("socket.create_connection", fake_create_connection)
    monkeypatch.setattr(net_scan, "host_ping_alive", lambda ip, timeout=1.0: log.ping.append(ip) or True)
    return log


def _touched(log, ip):
    return [a for a in log.tcp if a[0] == ip]


def _ts(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _running(conn, minutes, *, trigger="weekly", next_batch=None, now=None):
    now = now or datetime.now()
    cur = conn.execute(
        "INSERT INTO collect_dispatch_run (trigger, target_count, status, started_at, batch_total, "
        "batch_done, done_count, heartbeat_at, next_batch_at) VALUES (?, 100, 'running', ?, 10, 3, 30, ?, ?)",
        (trigger, _ts(now - timedelta(hours=5)), _ts(now - timedelta(minutes=minutes)), next_batch))
    conn.commit()
    return cur.lastrowid


def _row(conn, rid):
    return dict(conn.execute("SELECT * FROM collect_dispatch_run WHERE id=?", (rid,)).fetchone())


# ===== a. 沒動靜自動收尾 =====

def test_59分不標_61分標(conn):
    now = datetime(2027, 1, 6, 18, 0, 0)
    young = _running(conn, 59, now=now)
    old = _running(conn, 61, now=now)
    assert cd.finalize_stalled(conn, now=now) == [old]
    assert _row(conn, young)["status"] == "running"
    r = _row(conn, old)
    assert r["status"] == cd.STATUS_INTERRUPTED and r["finished_at"] and r["next_batch_at"] is None
    assert r["error"].startswith("可能已中斷（超過 60 分鐘沒有動靜）：停在第 4/10 批（已寫入 30/100 台）")
    assert f"最後動靜 {_ts(now - timedelta(minutes=61))}" in r["error"]
    log = conn.execute("SELECT ok, message FROM collect_attempt_log WHERE target=?", (f"run#{old}",)).fetchone()
    assert log and not log["ok"] and log["message"] == r["error"]


def test_手動那種收集不自動收尾_批次間隔中也不誤判(conn):
    now = datetime(2027, 1, 6, 18, 0, 0)
    manual = _running(conn, 600, trigger="manual", now=now)
    waiting = _running(conn, 61, next_batch=_ts(now - timedelta(minutes=59)), now=now)
    assert cd.finalize_stalled(conn, now=now) == []
    assert {_row(conn, manual)["status"], _row(conn, waiting)["status"]} == {"running"}


def test_分鐘數是系統設定(conn):
    assert cd.dispatch_settings(conn)["stall_close_minutes"] == 60
    assert cd.save_dispatch_settings(conn, {"stall_close_minutes": 120}) is not None
    now = datetime(2027, 1, 6, 18, 0, 0)
    rid = _running(conn, 61, now=now)
    assert cd.finalize_stalled(conn, now=now) == []
    assert cd.finalize_stalled(conn, now=now + timedelta(minutes=60)) == [rid]


def test_排程每分鐘那一下會收尾_而且不重跑(conn):
    rid = _running(conn, 61)
    started = []
    dispatch_weekly.tick(conn, starter=lambda *a, **k: started.append(1))
    assert _row(conn, rid)["status"] == cd.STATUS_INTERRUPTED
    assert not started, "沒有開每週排程：收尾不可以順便重跑"


def test_標了之後_醒來的那條執行緒不再連任何主機_也不蓋掉紀錄(conn):
    logins, queued = [], []

    def ssh(ip):
        logins.append(ip)
        # 正在登入第一台時，排程判定這一輪沒動靜
        assert cd.finalize_stalled(conn, now=datetime.now() + timedelta(minutes=61))
        return True, ""

    cd.run_dispatch(conn, "10.99.6.1,10.99.6.2,10.99.6.3", prober=lambda ip: [22], ssh_prober=ssh,
                    ttl_prober=lambda ip: None, gap_seconds=0, batch_size=16, trigger="weekly",
                    post_onboard_enqueue=lambda *a, **k: queued.append(a))
    assert logins == ["10.99.6.1"]
    assert not queued
    r = conn.execute("SELECT status, error FROM collect_dispatch_run ORDER BY id DESC LIMIT 1").fetchone()
    assert r["status"] == cd.STATUS_INTERRUPTED and r["error"].startswith("可能已中斷")
    assert not cd._stalled_runs


def test_放掉收集中旗標_別輪握著的不動(conn, monkeypatch):
    now = datetime(2027, 1, 6, 18, 0, 0)
    mine, other = object(), object()
    for owner, expect in ((mine, False), (other, True)):
        rid = _running(conn, 61, now=now)
        monkeypatch.setattr(cd, "_bg_running", True)
        monkeypatch.setattr(cd, "_bg_owner", owner)
        monkeypatch.setattr(cd, "_bg_runs", {rid: mine})
        assert cd.finalize_stalled(conn, now=now) == [rid]
        assert cd.background_running() is expect


# ===== b. 已確認是 VMware：只 ping =====

def test_共用判定_登記與探測到的都算_一般主機不算(hosts):
    got = oe.ping_only_targets(hosts, [ESXI, PLAIN, PROBED])
    assert set(got) == {ESXI, PROBED}


def test_開始收集_VMware一個埠都不連_仍列為ESXi(hosts, wire):
    cd.run_dispatch(hosts, f"{ESXI},{PLAIN},{PROBED}", ttl_prober=lambda ip: None, ssh_prober=lambda ip: (True, ""),
                    gap_seconds=0, batch_size=16)
    assert _touched(wire, ESXI) == [] and _touched(wire, PROBED) == []
    assert ESXI in wire.ping and PROBED in wire.ping
    assert (PLAIN, 22) in wire.tcp, "一般主機照舊"
    kinds = {r["ip"]: (r["alive"], r["not_onboardable_kind"], r["open_ports"]) for r in
             hosts.execute("SELECT ip, alive, not_onboardable_kind, open_ports FROM collect_dispatch_result")}
    assert kinds[ESXI] == (1, "esxi", None) and kinds[PROBED] == (1, "esxi", None)


def test_網段掃描_VMware不探埠不讀歡迎字(hosts, wire, monkeypatch):
    banners = []
    monkeypatch.setattr(fingerprint, "grab_banner", lambda ip, port=22, timeout=2.0: banners.append(ip))
    monkeypatch.setattr(fingerprint, "probe_ttl", lambda ip, runner=None: None)
    monkeypatch.setattr(fingerprint, "read_arp_table", lambda *a, **k: {})
    monkeypatch.setattr(net_scan, "_hostname", lambda ip: None)
    hosts.execute("INSERT INTO connections (name, connection_type, target) VALUES ('t', '網路掃描', '10.99.5.8/29')")
    hosts.commit()
    (source,) = run_real_scan.scan_targets(hosts)
    found = {r.ip: r.open_ports for r in source.scan()}
    assert _touched(wire, ESXI) == [] and _touched(wire, PROBED) == []
    assert ESXI not in banners and PROBED not in banners and PLAIN in banners
    assert found[ESXI] is None and ESXI in wire.ping


def _fake_ping_cmd(monkeypatch, cmds):
    def run(cmd, **kw):
        cmds.append(cmd)
        return SimpleNamespace(returncode=0, stdout="3 packets transmitted, 3 received", stderr="")

    monkeypatch.setattr(host_ping.subprocess, "run", run)


def test_偵測存活_單台與批次_VMware只ping(hosts, wire, monkeypatch):
    from routers import system

    cmds = []
    _fake_ping_cmd(monkeypatch, cmds)
    for ip in (ESXI, PROBED):
        out = system.alive_check_endpoint(system.AliveCheckBody(ip=ip), session={"username": "t"}, conn=hosts)
        assert out["alive"] is True and out["tcp"]["ran"] is False and out["tcp"]["ports_tried"] == []
    system.alive_check_batch(system.AliveBatchBody(ips=[ESXI, PROBED, PLAIN]), session={"username": "t"}, conn=hosts)
    assert _touched(wire, ESXI) == [] and _touched(wire, PROBED) == []
    assert (PLAIN, 22) in wire.tcp and cmds


def test_偵測存活_ping不通的VMware講沒有回應_不是無法判斷():
    no = lambda cmd, timeout: (1, "3 packets transmitted, 0 received")
    out = host_ping.check(ESXI, runner=no, ping_only=True)
    assert out["alive"] is False and "只做 ping" in out["verdict"]


def test_連線重新檢查_VMware的22埠改用ping_其他埠照舊(hosts, wire):
    from routers import collect_scan

    def make(ip, port):
        cur = hosts.execute("INSERT INTO connections (name, connection_type, target, port) VALUES ('c','x',?,?)",
                            (ip, port))
        hosts.commit()
        return cur.lastrowid

    collect_scan.test_connection_endpoint(make(ESXI, 22), session={"username": "t"}, conn=hosts)
    assert wire.tcp == [] and wire.ping == [ESXI]
    collect_scan.test_connection_endpoint(make(ESXI, 443), session={"username": "t"}, conn=hosts)
    collect_scan.test_connection_endpoint(make(PLAIN, 22), session={"username": "t"}, conn=hosts)
    assert wire.tcp == [(ESXI, 443), (PLAIN, 22)]


def test_新增資產的網段掃描_nmap排除VMware(hosts, monkeypatch):
    from routers import assets

    cmds = []

    def run(cmd, **kw):
        cmds.append(cmd)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(assets.subprocess, "run", run)
    assets.scan_discover(assets.ScanDiscoverBody(cidr="10.99.5.8/29"), session={"username": "t"}, conn=hosts)
    (cmd,) = cmds
    assert set(cmd[cmd.index("--exclude") + 1].split(",")) == {ESXI, PROBED}
    assert cmd[-1] == "10.99.5.8/29"


def test_事故清查的偵測_VMware只ping(hosts, monkeypatch):
    seen = {}
    monkeypatch.setattr(host_ping, "check_many", lambda targets, **kw: seen.update(kw) or [])
    import incident

    monkeypatch.setattr(incident, "_writable", lambda *a: None)
    monkeypatch.setattr(incident, "get_event", lambda *a: {"scope": {}})
    monkeypatch.setattr(incident, "World", lambda c: None)
    monkeypatch.setattr(incident, "expand", lambda w, s: {"machines": [
        {"ip": ip, "key": ip, "name": ip} for ip in (ESXI, PLAIN)]})
    incident.run_check(hosts, 1, by="t")
    assert set(seen["ping_only"]) == {ESXI}


# ===== W-B11F：稽核曾以 VMware 拒絕、登記寫 RHEL 的那種，也一個 22 埠都不能碰 =====
AUDITED = "10.99.5.13"    # 登記寫 RHEL，納管稽核曾以 VMware 拒絕
GUEST = "10.99.5.14"      # VMware 客體 VM（機型寫 VMware）——不是 VMware 設備


@pytest.fixture()
def audited(hosts):
    _asset(hosts, "S-AUD", AUDITED, "node-d", "Red Hat Enterprise Linux 8")
    hosts.execute("INSERT INTO onboard_audit (target_ip, platform, ok, stage, message, created_at, trigger) "
                  "VALUES (?, 'vmkernel', 0, 'refused', '這台是 VMware ESXi', '2026-12-30 10:00:00', 'manual')", (AUDITED,))
    _asset(hosts, "S-GUEST", GUEST, "node-e", "Red Hat Enterprise Linux 8")
    hosts.execute("UPDATE hardware SET device_model = 'VMware Virtual Platform' WHERE asset_serial = 'S-GUEST'")
    hosts.execute("UPDATE hardware SET asset_status = '使用中'")
    hosts.commit()
    return hosts


def _override_esxi(conn, serial, ip, host):
    import os_override

    os_override.set_override(conn, host, ip, serial, "VMware", None, None, "t")
    conn.commit()


def test_客體VM不算VMware設備(audited):
    assert set(oe.ping_only_targets(audited, [AUDITED, GUEST, PLAIN])) == {AUDITED}
    assert oe.login_target_refusal(audited, GUEST) == (GUEST, None)
    assert oe.vmware_connect_refusal(audited, "S-GUEST") is None
    audited.execute("UPDATE hardware SET os = 'Windows Server 2019', device_model = 'VMware7,1' "
                    "WHERE asset_serial = 'S-GUEST'")
    audited.commit()
    assert oe.ping_only_targets(audited, [GUEST]) == {}
    assert oe.login_target_refusal(audited, GUEST) == (GUEST, None)


def test_登入與連線關卡_三種都擋(audited):
    _override_esxi(audited, "S-PLAIN", PLAIN, "node-b")
    for ip, serial in ((AUDITED, "S-AUD"), (PLAIN, "S-PLAIN")):
        target, why = oe.login_target_refusal(audited, ip)
        assert target is None and "VMware" in why, (ip, why)
        assert oe.login_target_refusal(audited, ip, device_ok=True)[0] is None
        assert oe.vmware_connect_refusal(audited, serial)[0] == "vmware"


def test_V2批次偵測存活_稽核拒絕過的不偵測(audited, wire, monkeypatch):
    import v2_alive

    cmds = []
    _fake_ping_cmd(monkeypatch, cmds)
    v2_alive.reset_cache()
    report = v2_alive.run(audited, ["S-AUD", "S-PLAIN"], "t")
    v2_alive.reset_cache()
    assert _touched(wire, AUDITED) == [] and (PLAIN, 22) in wire.tcp
    assert [r["state"] for r in report["rows"] if r["ip"] == AUDITED] == ["excluded"]
    assert all(AUDITED not in c for c in cmds)


def test_納管前研判_不讀歡迎字_不連22(audited, wire, monkeypatch):
    from fastapi import HTTPException

    from routers import onboard

    banners = []
    monkeypatch.setattr(fingerprint, "grab_banner", lambda ip, port=22, timeout=2.0: banners.append(ip))
    with pytest.raises(HTTPException) as got:
        onboard.onboard_hint(AUDITED, session={"username": "t"}, conn=audited)
    assert got.value.status_code == 400 and "VMware" in got.value.detail
    assert banners == [] and wire.tcp == []


def test_golive_上游擋下_不看22埠(audited, monkeypatch):
    import golive_run

    monkeypatch.setattr(golive_run, "enabled", lambda c: True)
    with pytest.raises(golive_run.Denied) as got:
        golive_run.check_allowed(audited, "S-AUD", "check", "t", ticket="T-1")
    assert got.value.code == "vmware"


def test_批次納管預覽_VMware不講成沒開22(audited):
    import batch_onboard_service as bos

    out = bos.classify_targets(audited, [ESXI, AUDITED, PROBED])
    assert out["run"] == [] and out["other"] == [] and out["windows"] == []
    why = {x["ip"]: (x["kind"], x["reason"]) for x in out["excluded"]}
    assert set(why) == {ESXI, AUDITED, PROBED}
    for kind, reason in why.values():
        assert kind == "esxi" and "VMware 設備不可納管" in reason


def test_收尾後醒來的舊執行緒_不改台數(conn):
    def ssh(ip):
        if ip.endswith(".2"):
            assert cd.finalize_stalled(conn, now=datetime.now() + timedelta(minutes=61))
        return True, ""

    cd.run_dispatch(conn, "10.99.6.1,10.99.6.2,10.99.6.3", prober=lambda ip: [22], ssh_prober=ssh,
                    ttl_prober=lambda ip: None, gap_seconds=0, batch_size=16, trigger="weekly")
    r = conn.execute("SELECT id, error, done_count, batch_done FROM collect_dispatch_run ORDER BY id DESC LIMIT 1").fetchone()
    rows = conn.execute("SELECT COUNT(*) FROM collect_dispatch_result WHERE run_id = ?", (r["id"],)).fetchone()[0]
    assert r["done_count"] == rows == 1 and r["batch_done"] == 0
    assert "已寫入 1/3 台" in r["error"]


def test_同一位址另一筆登記是VMware_也擋(audited, wire):
    _asset(audited, "S-SIB", PLAIN, "node-b", "VMware ESXi 8.0")
    audited.execute("UPDATE hardware SET asset_status = '使用中'")
    audited.commit()
    target, why = oe.login_target_refusal(audited, PLAIN)
    assert target is None and "VMware" in why
    assert oe.vmware_connect_refusal(audited, "S-PLAIN")[0] == "vmware"
    assert wire.tcp == []


def test_批次試連與預檢_稽核與人工指定的不登入(audited, monkeypatch):
    import onboard_engine
    import precheck_service
    from routers import onboard

    _override_esxi(audited, "S-PLAIN", PLAIN, "node-b")
    tried = []
    monkeypatch.setattr(onboard_engine, "batch_probe_credentials",
                        lambda targets, **kw: tried.extend(x["ip"] for x in targets) or [])
    monkeypatch.setattr(precheck_service, "run",
                        lambda ips, *a, **kw: tried.extend(ips) or {"results": [], "auto_stopped": False,
                                                                    "auth_rejected": 0})
    who = {"username": "t"}
    fake = "not-a-real-password"
    onboard.onboard_batch_probe(onboard.BatchProbeBody(ips=[AUDITED, PLAIN], username="fakeacct",
                                                       passwords=[fake]), session=who, conn=audited)
    onboard.onboard_precheck(onboard.PrecheckBody(ips=[AUDITED, PLAIN], username="fakeacct", password=fake),
                             session=who, conn=audited)
    assert tried == []


# ===== W4-2：由登記／人工指定推得的拒絕，改正後不可以因為那筆稽核永遠黏住 =====
def _gate_refused(conn, ip, trigger="revoke"):
    """走真的登入關卡讓它寫稽核（取消納管就是這一支）。"""
    from fastapi import HTTPException

    from routers import onboard

    with pytest.raises(HTTPException):
        onboard._login_gate(conn, {"username": "t"}, ip, "linux", "fakeacct", trigger=trigger)
    r = conn.execute("SELECT stage FROM onboard_audit WHERE target_ip = ? ORDER BY id DESC LIMIT 1", (ip,)).fetchone()
    assert r["stage"] == "refused", "前提：關卡有留稽核"


def _assert_free(conn, ip, serial):
    assert oe.audit_vmware(conn, ip) is None
    assert oe.login_target_refusal(conn, ip) == (ip, None)
    assert oe.vmware_connect_refusal(conn, serial) is None
    assert oe.platform_refusal(conn, ip, ip, "linux") is None
    assert oe.ping_only_targets(conn, [ip]) == {}


def test_人工指定ESXi被擋後取消指定_就不再擋(audited):
    import os_override

    _override_esxi(audited, "S-PLAIN", PLAIN, "node-b")
    _gate_refused(audited, PLAIN)
    assert os_override.clear(audited, "node-b", PLAIN, "S-PLAIN", "t") == 1
    _assert_free(audited, PLAIN, "S-PLAIN")


def _sibling_vmware(conn, col="os"):
    """同一台（主機名相同、另一個位址）的另一筆登記寫 VMware ESXi：直接比位址比不到，只有「同一台」判得到。"""
    import machine_identity

    conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('machine_key_mode', 'hostname')")
    _asset(conn, "S-SIB", "10.99.5.99", "node-b", "")
    conn.execute(f"UPDATE hardware SET {col} = 'VMware ESXi 8.0' WHERE asset_serial = 'S-SIB'")
    conn.execute("UPDATE hardware SET asset_status = '使用中'")
    conn.commit()
    machine_identity.refresh(conn)


def test_同一台另一筆登記是VMware被擋後改正登記_就不再擋(audited):
    _sibling_vmware(audited)
    _gate_refused(audited, PLAIN)
    got = audited.execute("SELECT message FROM onboard_audit WHERE target_ip = ?", (PLAIN,)).fetchone()
    assert oe.SIBLING_VMWARE_WHY in got["message"], "前提：走的是「同一台的其他登記」那一句"
    audited.execute("UPDATE hardware SET os = 'Red Hat Enterprise Linux 8' WHERE asset_serial = 'S-SIB'")
    audited.commit()
    _assert_free(audited, PLAIN, "S-PLAIN")


def test_登記本身寫錯成ESXi被擋後改正_登入與連線關卡放開(audited):
    audited.execute("UPDATE hardware SET os = 'VMware ESXi 8.0' WHERE asset_serial = 'S-PLAIN'")
    audited.commit()
    _gate_refused(audited, PLAIN)
    audited.execute("UPDATE hardware SET os = 'Red Hat Enterprise Linux 8' WHERE asset_serial = 'S-PLAIN'")
    audited.commit()
    assert oe.login_target_refusal(audited, PLAIN) == (PLAIN, None)
    assert oe.vmware_connect_refusal(audited, "S-PLAIN") is None
    assert oe.ping_only_targets(audited, [PLAIN]) == {}


def _add_audit(conn, ip, platform, message):
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, ok, stage, message, trigger) "
                 "VALUES (?, ?, 0, 'refused', ?, 'auto')", (ip, platform, message))
    conn.commit()


def test_推得的拒絕句都不算探測證據_探測到的照舊算(conn):
    import onboard_engine as eng

    derived = [
        ("linux", "VMware 設備不可納管，沒有登入：依據：同一台的其他登記是 VMware 設備"),
        ("linux", "VMware 平台（ESXi／vCenter）——不登入、不納管"),
        ("linux", f"2-1 收集判定這台是 VMware——{cd.NOT_ONBOARDABLE_TEXT}；不登入、不納管"),
        ("linux", f"VMware（vCenter 名單）——{cd.NOT_ONBOARDABLE_TEXT}；不登入、不納管"),
        ("windows", f"VMware（資產登記）——{cd.NOT_ONBOARDABLE_TEXT}；不登入、不納管"),
        ("linux", oe.audit_vmware_why({"created_at": "2026-12-01 00:00:00"})),
        ("linux", f"人工指定為「ESXi」——{cd.NOT_ONBOARDABLE_TEXT}，不走 Linux／AIX 納管（a 於 b）"),
        ("linux", oe.VMWARE_CONNECT_WHY),
        ("linux", "批次自動納管（第 7 批）失敗：VMware 平台（ESXi／vCenter）——不登入、不納管｜這次選了不佈 root 收集金鑰"),
        ("esxi", f"{eng.ESXI_REFUSED_MESSAGE}｜依據：作業系統 VMware ESXi"),
        ("esxi", f"{oe.DNS_UNHEALTHY_ERROR}（解析不到 vc.example）"),
    ]
    probed = [
        ("linux", eng.ESXI_REFUSED_MESSAGE),
        ("linux", f"{eng.ESXI_REFUSED_MESSAGE}｜{eng.ROOT_KEY_OPT_OUT_NOTE}"),
        ("windows", eng.ESXI_REFUSED_MESSAGE),
        ("aix", eng.VCSA_REFUSED_MESSAGE),
        ("esxi", eng.ESXI_REFUSED_MESSAGE),
    ]
    for n, (plat, msg) in enumerate(derived):
        _add_audit(conn, f"10.99.20.{n + 1}", plat, msg)
        assert oe.audit_vmware_map(conn, [f"10.99.20.{n + 1}"], probed_only=True) == {}, (plat, msg)
    for n, (plat, msg) in enumerate(probed):
        ip = f"10.99.21.{n + 1}"
        _add_audit(conn, ip, plat, msg)
        _add_audit(conn, ip, "linux", "VMware 平台（ESXi／vCenter）——不登入、不納管")   # 後面的推得句洗不掉
        assert oe.audit_vmware_map(conn, [ip], probed_only=True), (plat, msg)


# ===== W4-5：讀納管稽核出錯＝登入與連線關卡不連（掃描的只 ping 判定維持原本做法） =====
def test_讀不到納管稽核_登入與連線關卡不連(audited, wire, monkeypatch):
    monkeypatch.setattr(oe, "audit_vmware_map", lambda conn, ips: {ip: dict(oe.AUDIT_VMWARE_ERROR) for ip in ips})
    for device_ok in (False, True):
        target, why = oe.login_target_refusal(audited, PLAIN, device_ok=device_ok)
        assert target is None and why == oe.AUDIT_READ_ERROR_WHY
    got = oe.vmware_connect_refusal(audited, "S-PLAIN")
    assert got == ("error", oe.JUDGE_ERROR_WHY), "判不出來，不寫成 VMware"
    assert oe.ping_only_targets(audited, [PLAIN]) == {}
    assert wire.tcp == []


# ===== W4-3：登記寫「虛擬化平台」（作業系統、資產名稱、機型）的維持只 ping，確定是客體 VM 的才放行 =====
@pytest.mark.parametrize("col,value", [("os", "虛擬化平台"), ("asset_name", "虛擬化平台"),
                                       ("asset_name", "VMware虛擬化平台主機"), ("device_model", "虛擬化平台")])
def test_寫虛擬化平台的登記_掃描只ping(audited, wire, col, value):
    audited.execute(f"UPDATE hardware SET {col} = ? WHERE asset_serial = 'S-PLAIN'", (value,))
    audited.commit()
    assert set(oe.ping_only_targets(audited, [PLAIN, GUEST])) == {PLAIN}
    cd.run_dispatch(audited, PLAIN, ttl_prober=lambda ip: None, ssh_prober=lambda ip: (True, ""),
                    gap_seconds=0, batch_size=16)
    assert _touched(wire, PLAIN) == [] and PLAIN in wire.ping


@pytest.mark.parametrize("model", ["VMware Virtual Platform", "VMware7,1"])
def test_資產名稱寫虛擬化平台但機型是客體VM_照舊(audited, model):
    audited.execute("UPDATE hardware SET asset_name = '虛擬化平台', device_model = ? WHERE asset_serial = 'S-PLAIN'",
                    (model,))
    audited.commit()
    assert oe.ping_only_targets(audited, [PLAIN]) == {}


# ===== W4-4：同一台另一筆只有 CIA 作業系統寫 VMware ESXi，收集分派也要只 ping =====
def test_同一台另一筆只有CIA作業系統是ESXi_收集分派也只ping(audited, wire):
    _sibling_vmware(audited, "os_cia")
    assert oe.login_target_refusal(audited, PLAIN)[0] is None, "前提：登入關卡本來就擋得到"
    cd.run_dispatch(audited, PLAIN, ttl_prober=lambda ip: None, ssh_prober=lambda ip: (True, ""),
                    gap_seconds=0, batch_size=16)
    assert _touched(wire, PLAIN) == [] and PLAIN in wire.ping
