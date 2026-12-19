"""W-B122-BE-R8：Antigravity 出版前檢核十點的修正。

- P1：主機分析改走含反解的共用判斷；判不出來照實回原因。納管當下的健康基準也走同一支。
- P2：上線設定送出——鎖外留登記快照，鎖內重讀比對；鎖內不做名稱查詢，但拿鎖外查到的名稱與位址再比一次。
- P3：同一輪只重用名稱正反解，不重用「可不可以連」的結論。
- P4：判不出來不寫成 VMware；出錯要留得下來（日誌帶哪一台＋例外訊息）；上線設定判斷出錯另一個代碼。
- M1：名單空也先檢查段數。M2：位址預篩用正規化後的位址。M3：守門測試三個結構漏洞。M4：給人看的文字白話。
- M5：conftest 的假連線記下每次連線（connect_calls）。

名稱解析、反查一律假的（計數）；連線一律假的並斷言零次。例子位址一律 10.99.x。
"""
import datetime as dt
import json
import logging
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import db  # noqa: E402
import fleet_cache  # noqa: E402
import manage_state  # noqa: E402
import onboard_eligibility as oe  # noqa: E402

RHEL = "Red Hat Enterprise Linux 9.4"
ESX = "VMware ESXi 7.0.3"
T = "10.99.9.50"
NOW = dt.datetime(2026, 12, 5, 19, 0, 0)
#: 33 段的位址格（超過 CELL_MAX_PARTS＝32）
BIG_CELL = ",".join([T] + [f"10.99.20.{i}" for i in range(1, 33)])


class Dns:
    """假的正解／反解：記下每次真的去問（IP 字面值不算），可指定表格。"""

    def __init__(self):
        self.fwd_calls: list[str] = []
        self.rev_calls: list[str] = []
        self.fwd: dict[str, set] = {}
        self.rev: dict[str, set] = {}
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
        add_vc(c, v)
    c.commit()
    return c


def add_vc(c, name):
    c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)", (json.dumps({"esxi_host": name}),))
    c.commit()
    fleet_cache.clear()


def _boom(*a, **k):
    raise RuntimeError("假的判斷錯誤 xyz")


# ================================================================ P1：主機分析
class _Reached(Exception):
    pass


def _host_diag(monkeypatch):
    from routers import system
    reached = []

    def target(conn, ip):
        reached.append(ip)
        raise _Reached(ip)

    monkeypatch.setattr(system, "_host_diag_target", target)
    return system, reached


def test_P1_主機分析_反解名稱在名單上_不連(tmp_path, dns, monkeypatch, connect_calls):
    from fastapi import HTTPException

    system, reached = _host_diag(monkeypatch)
    dns.rev[T] = {"esx-hd.example"}
    c = world(tmp_path, [("L1", T, "lx-a", RHEL, "使用中")], ["esx-hd.example"])
    with pytest.raises(HTTPException) as e:
        system.host_diag_run(system.HostDiagBody(ip=T, kind="cpu"), session=None, conn=c)
    assert e.value.status_code == 409 and "VMware" in e.value.detail
    assert reached == [] and connect_calls == []
    assert T in dns.rev_calls


def test_P1_主機分析_判斷出錯_白話原因_不連(tmp_path, dns, monkeypatch, connect_calls):
    from fastapi import HTTPException

    system, reached = _host_diag(monkeypatch)
    c = world(tmp_path, [("L1", T, "lx-a", RHEL, "使用中")])
    monkeypatch.setattr(oe, "vmware_targets", _boom)
    with pytest.raises(HTTPException) as e:
        system.host_diag_run(system.HostDiagBody(ip=T, kind="cpu"), session=None, conn=c)
    assert e.value.status_code == 409 and e.value.detail == oe.JUDGE_ERROR_WHY
    assert reached == [] and connect_calls == []


def test_P1_主機分析_一般主機照常往下(tmp_path, dns, monkeypatch):
    system, reached = _host_diag(monkeypatch)
    c = world(tmp_path, [("L1", T, "lx-a", RHEL, "使用中")], ["esx-other"])
    with pytest.raises(_Reached):
        system.host_diag_run(system.HostDiagBody(ip=T, kind="cpu"), session=None, conn=c)
    assert reached == [T]


def _fake_post_collectors(monkeypatch, called):
    import account_inventory
    import config_audit
    import host_spec_collector
    import os_rebuild_collector
    import post_onboard
    import schedule_inventory
    import service_inventory
    import software_inventory

    def rec(name):
        return lambda *a, **k: called.append(name) or {"ok": True}

    monkeypatch.setattr(host_spec_collector, "run_collection", rec("spec"))
    monkeypatch.setattr(service_inventory, "collect_services", rec("service"))
    monkeypatch.setattr(software_inventory, "collect_software", rec("software"))
    monkeypatch.setattr(account_inventory, "collect_accounts", rec("account"))
    monkeypatch.setattr(schedule_inventory, "collect_windows", rec("schedule"))
    monkeypatch.setattr(os_rebuild_collector, "run_collection", rec("rebuild"))
    monkeypatch.setattr(post_onboard, "_is_windows", lambda conn, s: False)
    monkeypatch.setattr(manage_state, "collect_platform_explain",
                        lambda *a, **k: {"platform": "linux", "basis": "measured", "note": None})
    monkeypatch.setattr(config_audit, "collect_from_host",
                        lambda conn, serial, by=None, runner=None: called.append("config_audit") or
                        {"total": 1, "counts": {}})


def test_P1_納管當下的健康基準_反解名稱在名單上_不健檢(tmp_path, dns, monkeypatch, connect_calls):
    import health_probe
    import post_onboard

    probed = []
    monkeypatch.setattr(health_probe, "check_one", lambda ip, **k: probed.append(ip) or {"ip": ip})
    _fake_post_collectors(monkeypatch, [])
    c = world(tmp_path, [("T", T, "h-t", RHEL, "使用中")])
    # 一般主機：健檢照做（確認這條路走得到）
    post_onboard.run_now(c, "T", source="onboard")
    assert probed == [T]
    # 反解名稱在名單上：六樣略過，健康基準也不連
    dns.rev[T] = {"esx-base.example"}
    add_vc(c, "esx-base.example")
    probed.clear()
    post_onboard.run_now(c, "T", source="onboard")
    assert probed == [] and connect_calls == []


# ================================================================ P2：上線設定送出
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


def _between(monkeypatch, fn):
    """在鎖外判完、進鎖之後（_begin 之後）做 fn——模擬兩次之間有人改了資料。"""
    import golive_run as gr

    orig = gr._begin

    def begin(conn):
        orig(conn)
        fn(conn)

    monkeypatch.setattr(gr, "_begin", begin)


def _jobs(c):
    return c.execute("SELECT COUNT(*) FROM golive_run_job").fetchone()[0]


def test_P2_鎖外沒有這筆_進鎖前才建立_不放行(golive, dns, monkeypatch, connect_calls):
    import golive_run as gr

    _between(monkeypatch, lambda conn: conn.execute(
        "INSERT INTO hardware (asset_serial, asset_status, environment, hostname, os, ip) VALUES "
        "('N2','待上線','測試','late02',?, '10.99.31.12')", (RHEL,)))
    with pytest.raises(gr.Denied) as e:
        gr.submit(golive, "N2", "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert e.value.code == "changed" and e.value.message == gr.CHANGED_WHY
    assert _jobs(golive) == 0
    assert connect_calls == []                 # R8（M5）：沒有任何連線嘗試


@pytest.mark.parametrize("sql", [
    "UPDATE hardware SET ip = '10.99.31.99' WHERE asset_serial = 'N1'",
    "UPDATE hardware SET hostname = 'renamed01' WHERE asset_serial = 'N1'",
], ids=["位址被改", "主機名被改"])
def test_P2_兩次之間位址或主機名被改_不放行(golive, dns, monkeypatch, sql):
    import golive_run as gr

    _between(monkeypatch, lambda conn: conn.execute(sql))
    with pytest.raises(gr.Denied) as e:
        gr.submit(golive, "N1", "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert e.value.code == "changed"
    assert _jobs(golive) == 0


def test_P2_兩次之間名單新增_只靠查到的名稱對得上_照樣擋_鎖內零次查詢(golive, dns, monkeypatch, connect_calls):
    import golive_run as gr

    dns.rev["10.99.31.11"] = {"esx-late.example"}
    seen = []
    dns.hook = lambda kind, x: seen.append((kind, x, gr._LOCKS_GUARD.locked()))
    _between(monkeypatch, lambda conn: add_vc(conn, "esx-late.example"))
    with pytest.raises(gr.Denied) as e:
        gr.submit(golive, "N1", "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert e.value.code == "vmware"
    assert _jobs(golive) == 0
    assert [s for s in seen if s[2]] == [], seen                 # 鎖內沒有查名稱
    assert ("rev", "10.99.31.11", False) in seen                 # 鎖外查過
    assert connect_calls == []                 # R8（M5）：沒有任何連線嘗試


def test_P2_沒有變動_照常送出_鎖內零次查詢(golive, dns):
    import golive_run as gr

    seen = []
    dns.hook = lambda kind, x: seen.append((kind, x, gr._LOCKS_GUARD.locked()))
    job = gr.submit(golive, "N1", "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert job and _jobs(golive) == 1
    assert [s for s in seen if s[2]] == [] and len(seen) == 2, seen     # 一正一反，都在鎖外


def test_P2_鎖內要的名稱不在範圍裡_判不出來_不放行(golive, dns, monkeypatch):
    """防呆：鎖內要的查詢結果不在這次範圍裡（不該發生）→ 判不出來、不寫入，不另外查。"""
    import golive_run as gr

    orig = oe.vmware_connect_refusal

    def wrapped(conn, *a, **k):
        if k.get("resolve") == "cached":
            oe._JUDGE_SCOPE.get().clear()           # 把鎖外查過的結果清掉
        return orig(conn, *a, **k)

    monkeypatch.setattr(oe, "vmware_connect_refusal", wrapped)
    seen = []
    dns.hook = lambda kind, x: seen.append((kind, x, gr._LOCKS_GUARD.locked()))
    with pytest.raises(gr.Denied) as e:
        gr.submit(golive, "N1", "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert e.value.code == gr.VMWARE_UNKNOWN_CODE
    assert [s for s in seen if s[2]] == [] and _jobs(golive) == 0


# ================================================================ P3：同一輪不重用「可不可以連」
@pytest.mark.parametrize("change", ["os", "same_ip_esxi", "vcenter_list"])
def test_P3_一輪中途變成VMware_下一項就不連(tmp_path, dns, monkeypatch, connect_calls, change):
    import host_spec_collector
    import post_onboard

    called = []
    _fake_post_collectors(monkeypatch, called)
    dns.rev[T] = {"esx-mid.example"}
    c = world(tmp_path, [("T", T, "h-t", RHEL, "使用中")])

    def spec(*a, **k):
        called.append("spec")
        if change == "os":
            c.execute("UPDATE hardware SET os = ? WHERE asset_serial = 'T'", (ESX,))
        elif change == "same_ip_esxi":
            c.execute("INSERT INTO hardware (asset_serial, asset_status, hostname, os, ip) VALUES "
                      "('E1','使用中','esx-1',?, ?)", (ESX, T))
        else:
            add_vc(c, "esx-mid.example")
        c.commit()
        fleet_cache.clear()
        return {"ok": True}

    monkeypatch.setattr(host_spec_collector, "run_collection", spec)
    res = post_onboard.run_now(c, "T", source="manual")
    assert called == ["spec"], called                      # 第一項之後一項都沒連
    later = [r for r in res if r["job"] != "spec"]
    assert later and all(r["skipped"] and "VMware" in r["message"] for r in later), res
    assert connect_calls == []
    assert dns.fwd_calls == ["h-t"] and dns.rev_calls == [T], (dns.fwd_calls, dns.rev_calls)   # 一正一反


def test_P3_同一輪名稱只查一次(tmp_path, dns, monkeypatch):
    import post_onboard

    called = []
    _fake_post_collectors(monkeypatch, called)
    c = world(tmp_path, [("T", T, "h-t", RHEL, "使用中")])
    post_onboard.run_now(c, "T", source="manual")
    assert "spec" in called and "config_audit" in called
    assert dns.fwd_calls == ["h-t"] and dns.rev_calls == [T]


# ================================================================ P4a：判不出來不寫成 VMware
def test_P4a_段數超過上限_回判不出來_不是VMware(tmp_path, dns):
    c = world(tmp_path, [("L1", BIG_CELL, "lx-a", RHEL, "使用中")])
    got = oe.vmware_connect_refusal(c, "L1")
    assert got == ("error", oe.CELL_TOO_MANY_WHY)


def test_P4a_收集分派_段數超過上限_標籤不是VMware(tmp_path):
    import collect_dispatch as cd

    c = world(tmp_path, [("L1", BIG_CELL, "lx-a", RHEL, "使用中")])
    blk = cd._vmware_cell_block(c, T, set())
    assert blk is not None and blk[0] == "esxi"                     # 照樣不試連
    assert blk[1] == cd.VMWARE_UNKNOWN_LABEL != oe.NOT_ONBOARDABLE_LABEL["esxi"]
    assert blk[2] == oe.CELL_TOO_MANY_WHY


def test_P4a_登入前判斷_段數超過上限_不寫成VMware(tmp_path, dns):
    c = world(tmp_path, [("L1", BIG_CELL, "lx-a", RHEL, "使用中")])
    targets, why = oe.login_targets(c, T)              # 打的是 T，登記那一格超過上限
    assert targets == [] and why and not why.startswith("VMware") and oe.is_vmware_unknown_text(why)
    assert not oe.is_vmware_text(why)
    w = oe.platform_refusal(c, T, T, "linux")
    assert w == oe.CELL_TOO_MANY_WHY and not oe.is_vmware_text(w)


def test_P4a_預檢_判不出來那列_vmware旗標是False():
    import precheck_service

    out = precheck_service.run(["10.99.9.70"], "u", "p", refused={"10.99.9.70": oe.CELL_TOO_MANY_WHY},
                               runner=lambda *a, **k: pytest.fail("不可以連"))
    r = out["results"][0]
    assert r["vmware"] is False and r["vmware_unknown"] is True and r["verdict"] == precheck_service.V_NO
    assert not r["reason"].startswith("VMware")


# ================================================================ P4b：出錯要留得下來
def test_P4b_VMware歷史判斷出錯_日誌有哪一台與例外訊息(tmp_path, monkeypatch, caplog):
    import collect_dispatch as cd

    c = world(tmp_path, [("L1", T, "lx-a", RHEL, "使用中")])
    monkeypatch.setattr(oe, "is_vmware_platform", _boom)
    with caplog.at_level(logging.WARNING, logger="collect_dispatch"):
        assert cd._vmware_history(c, T) is True                    # 照樣當 VMware 不連
    assert any(T in r.getMessage() and "假的判斷錯誤 xyz" in r.getMessage() for r in caplog.records), caplog.text


def test_P4b_重新驗證讀不到清單_照實寫原因(tmp_path, monkeypatch):
    import transfer_runner as rn
    import transfer_service as svc
    import transfer_store as st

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
    st.ensure_tables(c)
    c.commit()
    c.close()
    monkeypatch.setattr(svc, "background_allowed", lambda conn: True)
    monkeypatch.setattr(svc, "_get_job", lambda conn, jid: {"id": jid, "file_id": None, "dest_folder": "/tmp",
                                                             "file_name": "a.bin", "size": 1})
    monkeypatch.setattr(svc, "make_target", lambda conn, h: rn.Target(ip=h["ip"], platform="linux"))
    monkeypatch.setattr(svc, "list_hosts", _boom)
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
    text = json.dumps(updates, ensure_ascii=False)
    assert "開始前讀不到可選主機清單" in text and "沒有連線" in text, text
    assert "不在可選主機內" not in text


# ================================================================ P4c：日誌補哪一台與例外訊息
def test_P4c_連線前判斷出錯_日誌有序號位址與例外訊息(tmp_path, dns, monkeypatch, caplog):
    c = world(tmp_path, [("L1", T, "lx-a", RHEL, "使用中")])
    monkeypatch.setattr(oe, "vmware_targets", _boom)
    with caplog.at_level(logging.WARNING, logger="onboard_eligibility"):
        got = oe.vmware_connect_refusal(c, "L1")
    assert got == ("error", oe.JUDGE_ERROR_WHY)
    msg = caplog.text
    assert "L1" in msg and T in msg and "假的判斷錯誤 xyz" in msg, msg


def test_P4c_機型大類判不出_日誌有序號位址與例外訊息(monkeypatch, caplog):
    import os_class

    monkeypatch.setattr(os_class, "classify", _boom)
    monkeypatch.setattr(oe, "_device_biz_for", lambda asset, ip: None)
    with caplog.at_level(logging.WARNING, logger="onboard_eligibility"):
        got = oe.device_evidence({"asset_serial": "S9", "ip": "10.99.9.77", "os": "", "device_model": "X1"},
                                 ip="10.99.9.77")
    assert got is None
    assert "S9" in caplog.text and "10.99.9.77" in caplog.text and "假的判斷錯誤 xyz" in caplog.text, caplog.text


# ================================================================ P4d：上線設定判斷出錯另一個代碼
def test_P4d_上線設定_判斷出錯不是vmware代碼(golive, dns, monkeypatch, connect_calls):
    import golive_run as gr

    monkeypatch.setattr(oe, "vmware_targets", _boom)
    with pytest.raises(gr.Denied) as e:
        gr.check_allowed(golive, "N1", "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert e.value.code == gr.VMWARE_UNKNOWN_CODE != "vmware"
    assert e.value.message == oe.JUDGE_ERROR_WHY
    with pytest.raises(gr.Denied) as e2:
        gr.submit(golive, "N1", "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert e2.value.code == gr.VMWARE_UNKNOWN_CODE and _jobs(golive) == 0
    assert connect_calls == []                 # R8（M5）：沒有任何連線嘗試


def test_P4d_路由_判斷出錯回400_訊息是後端白話(golive, dns, monkeypatch):
    import golive_run as gr
    from routers import onboard

    monkeypatch.setattr(oe, "vmware_targets", _boom)
    h = onboard._golive_denied(gr.Denied(gr.VMWARE_UNKNOWN_CODE, oe.JUDGE_ERROR_WHY))
    assert h.status_code == 400 and h.detail == {"code": "vmware_unknown", "message": oe.JUDGE_ERROR_WHY}


# ================================================================ M1：名單空也先檢查段數
def test_M1_名單空也檢查段數(tmp_path):
    c = world(tmp_path, [("L1", BIG_CELL, "lx-a", RHEL, "使用中")])
    assert oe.esxi_host_names(c) == set() or not oe.esxi_host_names(c)
    assert oe.vmware_cell_reason(c, [T]) == oe.CELL_TOO_MANY_WHY


# ================================================================ M2：位址預篩用正規化後的位址
def test_M2_位址預篩_IPv4對應寫法對得到登記(tmp_path):
    c = world(tmp_path, [("E1", T, "esx-1", ESX, "使用中")])
    rows = oe._hw_rows_by_ips(c, ["::ffff:10.99.9.50"])
    assert [r["asset_serial"] for r in rows] == ["E1"]
    assert oe.vmware_cell_reason(c, ["::ffff:10.99.9.50"]) == oe.VMWARE_REG_WHY


# ================================================================ M3：守門測試三個結構漏洞
_SYN = {
    "onboard_eligibility.py": (
        "def vmware_targets(conn, hosts):\n    return {}\n"
        "def cell_vmware_reason(rows, names):\n    return None\n"),
    "collect_dispatch.py": (
        "def _vmware_history(conn, ip):\n    return False\n"
        "def _vmware_cell(conn, ip, names):\n    return False\n"),
    "app.py": (
        "import paramiko\nimport threading\nimport onboard_eligibility as oe\nimport collect_dispatch as cd\n"
        "router = None\n"
        "def _connect(ip):\n    c = paramiko.SSHClient()\n    c.connect(ip)\n"
        "@router.post('/x')\ndef route_x(ip):\n    _connect(ip)\n"
        "def caller(ip):\n    if oe.vmware_targets(None, [ip]):\n        return\n    route_x(ip)\n"
        "def worker(ip):\n    _connect(ip)\n"
        "def starter(ip):\n    if oe.vmware_targets(None, [ip]):\n        return\n"
        "    threading.Thread(target=worker, args=(ip,)).start()\n"
        "def half_list(ip):\n    if oe.cell_vmware_reason([], [ip]):\n        return\n    _connect(ip)\n"
        "def half_os(ip):\n    if cd._vmware_history(None, ip):\n        return\n    _connect(ip)\n"
        "def both_halves(ip):\n    if cd._vmware_history(None, ip):\n        return\n"
        "    if cd._vmware_cell(None, ip, set()):\n        return\n    _connect(ip)\n"
        "def nested(ip):\n    def chk():\n        return oe.vmware_targets(None, [ip])\n    _connect(ip)\n"
        "def in_lambda(ip):\n    f = lambda: oe.vmware_targets(None, [ip])\n    _connect(ip)\n    return f\n"),
}


@pytest.fixture
def syn_graph(tmp_path):
    import test_vmware_gate_coverage as gc

    for name, src in _SYN.items():
        (tmp_path / name).write_text(src, encoding="utf-8")
    g = gc.Graph(tmp_path, manual={})
    return gc, g, set(gc.violations(g))


def test_M3a_路由函式就算有人呼叫也是入口(syn_graph):
    gc, g, v = syn_graph
    assert ("app", "route_x") in v                       # caller 判過，但路由本身也打得到
    assert ("app", "caller") not in v


def test_M3a_註冊成背景工作的函式是入口(syn_graph):
    gc, g, v = syn_graph
    assert ("app", "worker") in g.registered and ("app", "worker") in v
    assert ("app", "starter") not in v


def test_M3b_只判一半不算_兩半都判才算(syn_graph):
    gc, g, v = syn_graph
    assert ("app", "half_list") in v and ("app", "half_os") in v
    assert ("app", "both_halves") not in v


def test_M3c_巢狀函式與lambda裡的判斷不算外層判過(syn_graph):
    gc, g, v = syn_graph
    assert ("app", "nested") in v and ("app", "in_lambda") in v


# ================================================================ M4：給操作人員看的文字
@pytest.mark.parametrize("text", [
    "CELL_TOO_MANY_WHY", "JUDGE_ERROR_WHY", "NO_TARGET_WHY", "VMWARE_CONNECT_WHY", "VMWARE_SIBLING_REASON",
    "VMWARE_LEGACY_REASON",
])
def test_M4_拒絕文字白話(text):
    s = getattr(oe, text)
    assert "天條" not in s and "fail-closed" not in s and "Error" not in s


def test_M4_判斷出錯回給人看的文字不帶例外名稱(tmp_path, dns, monkeypatch):
    c = world(tmp_path, [("L1", T, "lx-a", RHEL, "使用中")])
    monkeypatch.setattr(oe, "vmware_targets", _boom)
    kind, why = oe.vmware_connect_refusal(c, "L1")
    assert kind == "error" and "RuntimeError" not in why and "天條" not in why and "xyz" not in why


# ================================================================ M5：假連線記錄
def test_M5_假ssh會記進connect_calls(connect_calls):
    import subprocess

    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "u@10.99.9.88", "true"], capture_output=True, text=True)
    assert r.returncode == 255
    assert connect_calls == [("ssh", "10.99.9.88")]
