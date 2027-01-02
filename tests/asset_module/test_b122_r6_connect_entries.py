"""W-B122-BE-R6（全新獨立複審：倒查所有會連線的入口，天條）。

必修 1：收集帳號探測／切換（probe_one／switch_one、批次探測）連線前沒有任何 VMware 判斷。
必修 2：一鍵組態檢核 collect_from_host（含 Windows 分支）、納管後組態檢核 _platform_skip、發 agent 安裝包只判這一筆。
必修 3：收集分派 run_dispatch 漏擋位址寫全形數字、或作業系統是 ESXi 但位址格用全形逗號／帶埠號的登記。
中 1：段內切出的子字串（root、ssh）不做名稱解析。中 2：多目標時命中一個不可提前結束。中 3：一格段數上限。

測試一律走到「會連線的那一行」並用假的連線函式斷言零次呼叫；名稱解析、反查一律假的。例子位址一律 10.99.x。
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_account_migration as cam  # noqa: E402
import collect_dispatch as cd  # noqa: E402
import config_audit  # noqa: E402
import db  # noqa: E402
import fleet_cache  # noqa: E402
import manage_state  # noqa: E402
import onboard_eligibility as oe  # noqa: E402
import post_onboard  # noqa: E402

RHEL = "Red Hat Enterprise Linux 8"
ESX = "VMware ESXi 7.0.3"
WIN = "Microsoft Windows Server 2019"
T = "10.99.9.50"


class Resolver:
    def __init__(self, table=None):
        self.calls: list[str] = []
        self.table = {k.lower(): v for k, v in (table or {}).items()}

    def __call__(self, part):
        h = part.strip().rstrip(".")
        c = oe.canon_ip(h)
        if c is not None:
            return {c}
        self.calls.append(h)
        return set(self.table.get(h.lower(), ()))


@pytest.fixture
def res(monkeypatch):
    r = Resolver()
    monkeypatch.setattr(oe, "_resolve_ips", r)
    monkeypatch.setattr(oe, "_reverse_names", lambda ip: set())
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    return r


class Calls(list):
    """假的連線函式：記下每次被叫，回一個「連不上」的結果。"""

    def probe(self, ip, account, key):
        self.append(("probe", ip, account))
        return False, "fake"

    def runner(self, ip, cmd):
        self.append(("runner", ip))
        return ""


@pytest.fixture
def calls(monkeypatch):
    c = Calls()
    # 平台判斷可能實問 uname（也是連線）——判 VMware 之前一次都不可以叫
    monkeypatch.setattr(manage_state, "collect_platform_for",
                        lambda *a, **k: c.append(("platform_for",)) or "linux")
    monkeypatch.setattr(cam, "_default_probe", c.probe)
    monkeypatch.setattr(cam, "_host_alive", lambda ip: c.append(("alive", ip)) or False)
    return c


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


#: (情境名, 其他登記, 名單)；另外一律有一筆 T：位址 10.99.9.50、RHEL、主機名 h-t
SCEN = [
    ("混寫格名單上有主機名", [("M1", "esx-n1, 10.99.9.50", "h-m1", RHEL, "使用中")], ["esx-n1"]),
    ("同位址另一筆是ESXi", [("E1", T, "h-e", ESX, "使用中")], []),
    ("ESXi登記全形逗號", [("E1", "10.99.9.51，10.99.9.50", "h-e", ESX, "使用中")], []),
    ("ESXi登記帶埠號", [("E1", "10.99.9.50:22", "h-e", ESX, "使用中")], []),
    ("全形數字混寫名單", [("M1", "１０.９９.９.５０, esx-n1", "h-m1", RHEL, "使用中")], ["esx-n1"]),
]
SIDS = [s[0] for s in SCEN]


def _w(tmp_path, rows, vc, t_os=RHEL):
    return world(tmp_path, list(rows) + [("T", T, "h-t", t_os, "使用中")], vc)


# ================================================================ 必修 1：收集帳號探測／切換
@pytest.mark.parametrize("name,rows,vc", SCEN, ids=SIDS)
def test_必修1_probe_one_不連線_記成VMware(tmp_path, res, calls, name, rows, vc):
    c = _w(tmp_path, rows, vc)
    got = cam.probe_one(c, "T", T, None)
    assert calls == [], calls
    assert got["state"] == cam.VMWARE and "VMware" in (got["new_err"] or "")


def test_必修1_probe_one_呼叫端已給平台_也不連線(tmp_path, res, calls):
    c = _w(tmp_path, *SCEN[0][1:])
    got = cam.probe_one(c, "T", T, "linux", _probe=calls.probe)
    assert calls == [] and got["state"] == cam.VMWARE


@pytest.mark.parametrize("name,rows,vc", SCEN, ids=SIDS)
def test_必修1_switch_one_不連線_不切換(tmp_path, res, calls, name, rows, vc):
    c = _w(tmp_path, rows, vc)
    with pytest.raises(ValueError, match="VMware"):
        cam.switch_one(c, "T", by="t", _probe=calls.probe)
    assert calls == [], calls
    assert c.execute("SELECT collect_account FROM hardware WHERE asset_serial='T'").fetchone()[0] is None


def test_必修1_判斷出錯_不連線(tmp_path, res, calls, monkeypatch):
    c = _w(tmp_path, [], [])

    def boom(*a, **k):
        raise RuntimeError("fake")

    monkeypatch.setattr(oe, "vmware_targets", boom)
    got = cam.probe_one(c, "T", T, None)
    # R7（低）：判斷出錯另記「判斷出錯、未探測」，不記成 VMware 設備
    assert calls == [] and got["state"] == cam.NOT_JUDGED and "出錯" in got["new_err"]
    with pytest.raises(ValueError):
        cam.switch_one(c, "T", _probe=calls.probe)
    assert calls == []


def test_必修1_批次探測_不連線(tmp_path, res, calls):
    from routers import accounts

    c = _w(tmp_path, *SCEN[0][1:])
    out = accounts.collect_account_migration_probe(asset_serial="T", limit=10, session=None, conn=c)
    assert calls == [], calls
    assert all("error" not in x for x in out["items"]), out["items"]


def test_必修1_一般主機照常探測(tmp_path, res, calls):
    c = _w(tmp_path, [], ["esx-n1"])
    got = cam.probe_one(c, "T", T, None)
    assert ("platform_for",) in calls and sum(1 for x in calls if x[0] == "probe") == 2
    assert got["state"] != cam.VMWARE


# ================================================================ 必修 2：組態檢核、納管後步驟、agent 安裝包
@pytest.fixture
def fcb(monkeypatch, tmp_path):
    s = tmp_path / "fcb_rhelV999.sh"
    s.write_text("echo hi\n", encoding="utf-8")
    monkeypatch.setattr(config_audit, "_latest_fcb_rhel", lambda: s)
    monkeypatch.setattr(config_audit, "_latest_fcb_aix", lambda: s)
    monkeypatch.setattr(manage_state, "collect_platform_of", lambda *a, **k: "linux")


@pytest.mark.parametrize("name,rows,vc", SCEN, ids=SIDS)
def test_必修2_組態檢核_不連線(tmp_path, res, calls, fcb, name, rows, vc):
    c = _w(tmp_path, rows, vc)
    with pytest.raises(ValueError, match="VMware"):
        config_audit.collect_from_host(c, "T", runner=calls.runner)
    assert calls == [], calls


def test_必修2_組態檢核_Windows分支_也在判斷之後(tmp_path, res, calls, monkeypatch):
    c = _w(tmp_path, *SCEN[1][1:], t_os=WIN)
    monkeypatch.setattr(manage_state, "collect_platform_of", lambda *a, **k: "windows")
    monkeypatch.setattr(config_audit, "_collect_windows", lambda *a, **k: calls.append(("winrm",)) or {})
    with pytest.raises(ValueError, match="VMware"):
        config_audit.collect_from_host(c, "T", runner=calls.runner)
    assert calls == [], calls


def test_必修2_組態檢核_判斷出錯_不連線(tmp_path, res, calls, fcb, monkeypatch):
    c = _w(tmp_path, [], [])

    def boom(*a, **k):
        raise RuntimeError("fake")

    monkeypatch.setattr(oe, "vmware_targets", boom)
    with pytest.raises(ValueError, match="判斷是不是 VMware 設備時出錯"):      # R8（M4）：白話，不帶「天條」
        config_audit.collect_from_host(c, "T", runner=calls.runner)
    assert calls == []


def test_必修2_組態檢核_一般主機照常連線(tmp_path, res, calls, fcb):
    c = _w(tmp_path, [], ["esx-n1"])
    with pytest.raises(ValueError):          # 假 runner 回空＝收不到輸出
        config_audit.collect_from_host(c, "T", runner=calls.runner)
    assert calls == [("runner", T)]


@pytest.mark.parametrize("name,rows,vc", SCEN, ids=SIDS)
def test_必修2_納管後組態檢核_略過不連線(tmp_path, res, calls, monkeypatch, name, rows, vc):
    c = _w(tmp_path, rows, vc)
    monkeypatch.setattr(config_audit, "collect_from_host", lambda *a, **k: calls.append(("ca",)) or {})
    ok, msg = post_onboard._collect_one_inner(c, "config_audit", "T")
    assert ok is post_onboard.SKIPPED and "VMware" in msg, (ok, msg)
    assert calls == []


def test_必修2_agent安裝包_不發金鑰(tmp_path, res, monkeypatch):
    import agent_auth
    from fastapi import HTTPException

    from _app_shared import AgentPackageBody
    from routers import collect_scan

    issued = []
    monkeypatch.setattr(agent_auth, "issue_host_key", lambda conn, serial: issued.append(serial) or "k")
    c = _w(tmp_path, *SCEN[0][1:])
    with pytest.raises(HTTPException) as e:
        collect_scan.collect_agent_package(AgentPackageBody(ip=T), session=None, conn=c)
    assert e.value.status_code == 400 and "VMware" in e.value.detail
    assert issued == []


# ================================================================ 必修 3：收集分派 run_dispatch 實跑
DISP = [
    ("全形數字混寫名單", [("M1", "１０.９９.９.５０, esx-n1", "h-m1", RHEL, "使用中")], ["esx-n1"]),
    ("ESXi登記全形逗號", [("E1", "10.99.9.51，10.99.9.50", "h-e", ESX, "使用中")], []),
    ("ESXi登記帶埠號", [("E1", "10.99.9.50:22", "h-e", ESX, "使用中")], []),
    ("ESXi登記全形數字", [("E1", "１０.９９.９.５０", "h-e", ESX, "使用中")], []),
    ("ESXi登記IPv4-mapped十六進位", [("E1", "::ffff:a63:932", "h-e", ESX, "使用中")], []),
]


@pytest.mark.parametrize("name,rows,vc", DISP, ids=[d[0] for d in DISP])
def test_必修3_收集分派實跑_不連線(tmp_path, res, monkeypatch, name, rows, vc):
    called = []
    monkeypatch.setattr(cd, "_do_ssh", lambda conn, ip, *a, **k: called.append(("ssh", ip)) or ("ssh_fake", "x"))
    monkeypatch.setattr(cd, "_do_winrm", lambda conn, ip, *a, **k: called.append(("winrm", ip)) or ("winrm_fake", "x"))
    c = _w(tmp_path, rows, vc)
    r = cd.run_dispatch(c, T, prober=lambda _ip: [22], ttl_prober=lambda _ip: None,
                        ssh_prober=lambda h: (True, None), gap_seconds=0)
    res0 = r["results"][0]
    assert res0["status"] == cd.STATUS_NOT_ONBOARDABLE and called == [], (res0, called)


@pytest.mark.parametrize("name,rows,vc", DISP, ids=[d[0] for d in DISP])
def test_必修3_平台拒絕_補撈的列也判作業系統(tmp_path, res, name, rows, vc):
    """platform_refusal（逐台試連前那一支）：沒有名單時，作業系統登記為 ESXi、位址格寫成全形逗號／帶埠號的那筆也要擋。"""
    c = _w(tmp_path, rows, vc)
    assert oe.platform_refusal(c, T, T)


@pytest.mark.parametrize("name,rows,vc", DISP[1:], ids=[d[0] for d in DISP[1:]])
def test_必修3_VMware歷史_沒有索引時也找得到(tmp_path, res, name, rows, vc):
    c = _w(tmp_path, rows, vc)
    assert cd._vmware_history(c, T) is True


def test_必修3_不誤擋_一般主機照常連線(tmp_path, res, monkeypatch):
    called = []
    monkeypatch.setattr(cd, "_do_ssh", lambda conn, ip, *a, **k: called.append(("ssh", ip)) or ("ssh_fake", "x"))
    c = _w(tmp_path, [("M1", "srv-app01, 10.99.9.51", "h-m1", RHEL, "使用中")], ["esx-n1"])
    cd.run_dispatch(c, T, prober=lambda _ip: [22], ttl_prober=lambda _ip: None,
                    ssh_prober=lambda h: (True, None), gap_seconds=0)
    assert called == [("ssh", T)], called
    assert cd._vmware_history(c, T) is False


# ================================================================ 中 1：子字串不解析
@pytest.mark.parametrize("cell", ["root@srv-app01 10.99.9.50", "srv-app01:ssh, 10.99.9.50", "root@srv-app01",
                                  "srv-app01:ssh"])
def test_中1_子字串不解析_不因DNS誤擋(tmp_path, res, cell):
    res.table.update({"root": {"10.99.9.70"}, "ssh": {"10.99.9.70"}})
    c = world(tmp_path, [("S", cell, "srv-app01", RHEL, "使用中"), ("E", "10.99.9.70", "esx-z", ESX, "使用中")])
    kept, skipped = manage_state.drop_vmware_targets(c, [{"asset_serial": "S", "ip": cell}])
    assert skipped == [], skipped
    assert not {"root", "ssh"} & {x.lower() for x in res.calls}, res.calls


def test_中1_子字串照樣比名單(tmp_path, res):
    c = world(tmp_path, [], ["esx-n1", "root"])
    assert "root@esx-n1, 10.99.9.50" in oe.vmware_targets(c, ["root@esx-n1, 10.99.9.50"])
    assert "x:root" in oe.vmware_targets(c, ["x:root"])
    assert res.calls == []


def test_中1_整段乾淨的主機名照樣解析(tmp_path, res):
    res.table["alias-x"] = {"10.99.9.20"}
    c = world(tmp_path, [], ["10.99.9.20"])
    for t in ["alias-x", "(alias-x)", "alias-x:22", "alias-x, 10.99.9.71", "ａｌｉａｓ－ｘ"]:
        assert t in oe.vmware_targets(c, [t]), t


# ================================================================ 中 2：命中一個不可提前結束
def test_中2_多個目標_每個都判(tmp_path, res):
    c = world(tmp_path, [("E1", "10.99.9.60", "esx-h6", ESX, "使用中")], ["esx-n1"])
    got = oe.vmware_targets(c, ["esx-n1", "10.99.9.60", "10.99.9.61"])
    assert set(got) == {"esx-n1", "10.99.9.60"}, got


def test_中2_drop第一台就是VMware_後面照常判(tmp_path, res):
    c = world(tmp_path, [("E1", "10.99.9.60", "esx-h6", ESX, "使用中"), ("R1", "10.99.9.70", "h-r", RHEL, "使用中"),
                         ("M1", "esx-n1, 10.99.9.80", "h-m", RHEL, "使用中")], ["esx-n1"])
    rows = [{"asset_serial": "E1", "ip": "10.99.9.60"}, {"asset_serial": "R1", "ip": "10.99.9.70"},
            {"asset_serial": "M1", "ip": "10.99.9.80"}]
    kept, skipped = manage_state.drop_vmware_targets(c, rows)
    assert [r["asset_serial"] for r in kept] == ["R1"]
    assert sorted(s["asset_serial"] for s in skipped) == ["E1", "M1"]


# ================================================================ 中 3：一格段數上限
#: 上限的推估值寫死在測試裡（不讀 oe.CELL_MAX_PARTS：上限被拿掉時測試自己也不會跟著產生十億段卡住）
MAX_PARTS = 32


def _many(n):
    return ", ".join(f"10.99.{8 + i // 250}.{i % 250 + 1}" for i in range(n))


def test_中3_上限值就是推估的32():
    assert oe.CELL_MAX_PARTS == MAX_PARTS


def test_中3_目標超過上限_直接擋_不解析(tmp_path, res):
    c = world(tmp_path, [], ["esx-n1"])
    big = _many(MAX_PARTS) + ", host-x"
    got = oe.vmware_targets(c, [big])
    assert got.get(big) == oe.CELL_TOO_MANY_WHY
    assert res.calls == []


def test_中3_剛好上限_照常判(tmp_path, res):
    c = world(tmp_path, [], ["esx-n1"])
    assert oe.vmware_targets(c, [_many(MAX_PARTS)]) == {}


# ================================================================ 守門測試（test_vmware_gate_coverage）抓到、複審沒列的入口
def test_守門抓到_逐主機收集健檢_不連線(tmp_path, res, monkeypatch):
    import collect_probe
    from fastapi import HTTPException

    from routers import accounts

    called = []
    monkeypatch.setattr(collect_probe, "probe", lambda *a, **k: called.append(a) or {})
    c = _w(tmp_path, *SCEN[1][1:])
    with pytest.raises(HTTPException) as e:
        accounts.diagnose_account_host("T", session=None, conn=c)
    assert e.value.status_code == 400 and "VMware" in e.value.detail
    assert called == []


def test_守門抓到_種agent_不發金鑰(tmp_path, res, monkeypatch):
    import agent_auth
    from fastapi import HTTPException

    from _app_shared import AgentStageBody
    from routers import onboard

    issued = []
    monkeypatch.setattr(agent_auth, "issue_host_key", lambda conn, serial: issued.append(serial) or "k")
    c = _w(tmp_path, *SCEN[0][1:])
    with pytest.raises(HTTPException) as e:
        onboard.agent_stage(AgentStageBody(asset_serial="T"), session=None, conn=c)
    assert e.value.status_code == 400 and "VMware" in e.value.detail
    assert issued == []


@pytest.mark.parametrize("name,rows,vc", SCEN[:2], ids=SIDS[:2])
def test_守門抓到_上線設定_同位址另一筆是ESXi_不連線(tmp_path, res, monkeypatch, name, rows, vc, connect_calls):
    import golive_run as gr

    c = _w(tmp_path, rows, vc)
    monkeypatch.setattr(gr, "enabled", lambda conn: True)
    monkeypatch.setattr(gr, "executor_mode", lambda conn: "demo")
    with pytest.raises(gr.Denied) as e:
        gr.check_allowed(c, "T", "a", "admin")
    assert e.value.code == "vmware"
    assert connect_calls == []                 # R8（M5）：沒有任何連線嘗試


@pytest.mark.parametrize("has_esx", [True, False], ids=["同位址多一筆ESXi_不連", "一般主機_照常連"])
def test_守門抓到_重新驗證_連線前再驗資格(tmp_path, monkeypatch, has_esx):
    """傳完之後，同一位址多了一筆 ESXi 登記（或被判成 VMware）：重新驗證不可再連這台。"""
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
    if has_esx:
        db.insert_hardware(c, asset_serial="E1", hostname="esx-q", ip="10.99.8.1", os=ESX, asset_status="使用中",
                           environment="正式")
    import transfer_store as st

    st.ensure_tables(c)
    monkeypatch.setattr(svc, "background_allowed", lambda conn: True)
    monkeypatch.setattr(svc, "_get_job", lambda conn, jid: {"id": jid, "file_id": None, "dest_folder": "/tmp",
                                                             "file_name": "a.bin", "size": 1})
    monkeypatch.setattr(svc, "make_target", lambda conn, h: rn.Target(ip=h["ip"], platform="linux"))
    c.commit()
    c.close()
    hosts = [{"id": 1, "ip": "10.99.8.1", "asset_serial": "L1", "hostname": "lx1", "platform": "linux"}]

    class Rows:
        def fetchall(self):
            return hosts

    class W:
        """真的資料庫（hardware 給 list_hosts 判資格），只有 ft_job_host 的查詢／更新換成假的。"""

        def __init__(self):
            self.conn = db.get_connection(p)

        def __getattr__(self, k):
            return getattr(self.conn, k)

        def execute(self, sql, *a):
            if "FROM ft_job_host WHERE job_id" in sql:
                return Rows()
            if sql.lstrip().startswith("UPDATE ft_job_host"):
                return None
            return self.conn.execute(sql, *a)

    monkeypatch.setattr(svc, "_open", lambda path: W())
    svc.run_reverify(p, 1, False, runner=R())
    assert calls == ([] if has_esx else ["10.99.8.1"]), calls


def test_中3_登記格超過上限_用其中一個位址進來也擋(tmp_path, res):
    c = world(tmp_path, [("B1", _many(MAX_PARTS + 1), "h-b", RHEL, "使用中")], ["esx-n1"])
    assert "10.99.8.1" in oe.vmware_targets(c, ["10.99.8.1"])
    kept, skipped = manage_state.drop_vmware_targets(c, [{"asset_serial": "B1", "ip": "10.99.8.1"}])
    assert kept == [] and len(skipped) == 1
