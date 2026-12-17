"""W-B122-BE-R11（2.122.1）：登記主機名是「N/A」這類佔位字的一般主機，單台操作不再被當成 VMware 擋下。

起因：單台判斷（vmware_connect_refusal）把主機名 `N/A` 也當身分去比登記與 vCenter 名單；全庫只要有一筆主機名 `N/A`
的 ESXi 登記，所有主機名寫 `N/A` 的一般主機都被當成同一台 VMware。
規則：佔位字（onboard_eligibility._BLANK）不是名字——不比登記主機名、不比 vCenter 名單、不做名稱正解。
安全面：VMware 登記本身仍靠作業系統／位址擋；沒有位址＋主機名是佔位字＝判不出來、不連；像樣的主機名行為不變。

例子位址一律 10.99.x、主機名虛構；名稱解析一律假的；連線一律假的並斷言零次。
"""
import datetime as dt
import json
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
G = "10.99.9.10"      # 一般主機（主機名 N/A）
E = "10.99.9.20"      # ESXi 登記（主機名也是 N/A）
BLANK_LIST = ["", "-", "--", "n/a", "na", "n.a.", "無", "不明", "未知"]   # = _BLANK（沒有擴大）
# R11b：只有不可能是連線目標的才算佔位字；na、n.a. 是合法主機名格式，不算（見 test_b122_r11b_position.py）
BLANKS = ["", "-", "--", "n/a", "無", "不明", "未知"]


class Dns:
    def __init__(self):
        self.fwd_calls: list[str] = []
        self.rev_calls: list[str] = []

    def resolve(self, part):
        h = part.strip().rstrip(".")
        c = oe.canon_ip(h)
        if c is not None:
            return {c}
        self.fwd_calls.append(h)
        return set()

    def reverse(self, ip):
        self.rev_calls.append(ip)
        return set()


@pytest.fixture
def dns(monkeypatch):
    d = Dns()
    monkeypatch.setattr(oe, "_resolve_ips", d.resolve)
    monkeypatch.setattr(oe, "_reverse_names", d.reverse)
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    return d


@pytest.fixture
def qw_open(monkeypatch):
    import quiet_window
    monkeypatch.setattr(quiet_window, "checkpoint", lambda *a, **k: True)


def world(tmp_path, gname="N/A", ename="N/A", vc=(), gip=G):
    fleet_cache.clear()
    p = tmp_path / f"w{len(list(tmp_path.iterdir()))}.db"
    db.init_db(p)
    c = db.get_connection(p)
    db.insert_hardware(c, asset_serial="G1", ip=gip, hostname=gname, environment="測試",
                       asset_status="使用中", collect_ok=1, os=RHEL)
    db.insert_hardware(c, asset_serial="E1", ip=E, hostname=ename, environment="測試",
                       asset_status="使用中", collect_ok=1, os=ESX)
    for v in vc:
        c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)", (json.dumps({"esxi_host": v}),))
    c.commit()
    fleet_cache.clear()
    return c


# ================================================================ (a)(b) 共用判斷
def test_a_一般主機主機名NA_另有NA的ESXi登記_可連(tmp_path, dns):
    c = world(tmp_path)
    assert oe.vmware_connect_refusal(c, "G1") is None
    assert oe.vmware_connect_refusal(c, "G1", resolve=False) is None
    assert dns.fwd_calls == []                       # 佔位字不做名稱正解


def test_b_主機名NA的ESXi登記自己_仍擋(tmp_path, dns):
    c = world(tmp_path)
    assert oe.vmware_connect_refusal(c, "E1") == ("vmware", oe.VMWARE_CONNECT_WHY)
    assert oe.vmware_connect_refusal(c, "E1", resolve=False)[0] == "vmware"
    # 只用位址問（不帶登記列）也擋：靠位址對到那筆 ESXi 登記，不靠名字
    assert E in oe.vmware_targets(c, [E])


def test_b_同位址另一筆是ESXi_主機名都是NA_仍擋(tmp_path, dns):
    c = world(tmp_path, gip=E)                       # 一般登記跟 ESXi 登記同一個位址
    assert oe.vmware_connect_refusal(c, "G1")[0] == "vmware"


# ================================================================ (c) 清單每一個字、大小寫與前後空白
@pytest.mark.parametrize("word", BLANKS)
@pytest.mark.parametrize("variant", ["same", "upper", "padded"])
def test_c_每個佔位字都一樣(tmp_path, dns, word, variant):
    w = {"same": word, "upper": word.upper(), "padded": f"  {word.upper()}  "}[variant]
    c = world(tmp_path, gname=w, ename=word)
    assert oe.vmware_connect_refusal(c, "G1") is None, (w, word)
    assert oe.vmware_connect_refusal(c, "E1")[0] == "vmware"


@pytest.mark.parametrize("word", BLANKS)
def test_c_判斷函式_大小寫與前後空白都認(word):
    for w in (word, word.upper(), f"  {word.upper()}  ", f"\t{word}\n"):
        assert oe.is_blank_name(w), repr(w)


def test_c_格子裡的na照樣當名字比_R11b翻過來(tmp_path, dns):
    c = world(tmp_path, gname="srv-g01", ename="na")
    assert f"{G} na" in oe.vmware_targets(c, [f"{G} na"])
    assert f"{G}, NA" in oe.vmware_targets(c, [f"{G}, NA"], resolve=False)
    # 同一格裡像樣的名字照比（回歸）
    c2 = world(tmp_path, gname="srv-g01", ename="esx-cell01")
    assert f"{G} esx-cell01" in oe.vmware_targets(c2, [f"{G} esx-cell01"])


def test_c_清單就是這幾個字_沒有擴大():
    assert oe._BLANK == set(BLANK_LIST)
    for w in ("localhost", "test", "ubuntu", "esx-a", "n/a-1", "nas"):
        assert not oe.is_blank_name(w), w


# ================================================================ (d) 沒有位址＋主機名佔位字＝判不出來
@pytest.mark.parametrize("word", ["N/A", "-", "無"])
def test_d_位址空白_主機名佔位字_判不出來不連(tmp_path, dns, word):
    c = world(tmp_path, gname=word, gip="")
    assert oe.vmware_connect_refusal(c, "G1") == ("error", oe.NO_TARGET_WHY)
    assert oe.vmware_connect_refusal(c, None, row={"asset_serial": "X", "ip": "", "hostname": word}) == (
        "error", oe.NO_TARGET_WHY)
    assert oe.vmware_connect_refusal(c, None, row={"asset_serial": "X", "ip": None}, hostname=word) == (
        "error", oe.NO_TARGET_WHY)


# ================================================================ (e) 像樣的主機名：行為不變
def test_e_像樣主機名同名ESXi_仍擋(tmp_path, dns):
    c = world(tmp_path, gname="srv-shared01", ename="srv-shared01")
    assert oe.vmware_connect_refusal(c, "G1")[0] == "vmware"
    assert oe.vmware_connect_refusal(c, "G1", resolve=False)[0] == "vmware"


def test_e_像樣主機名_FQDN對短名_仍擋(tmp_path, dns):
    c = world(tmp_path, gname="srv-shared01.example.local", ename="srv-shared01")
    assert oe.vmware_connect_refusal(c, "G1")[0] == "vmware"


# ================================================================ (f) vCenter 名單裡有佔位字
def test_f_名單裡有NA_不擋主機名NA的一般主機_名單正常名字仍擋(tmp_path, dns):
    c = world(tmp_path, ename="esx-real01", vc=["N/A", "n/a", " - ", "esx-list01"])
    assert oe.vmware_connect_refusal(c, "G1") is None
    names = oe.esxi_host_names(c)
    assert not ({"N/A", "-", ""} & names), names
    assert "ESX-LIST01" in names
    assert oe.judge_for_asset(c, dict(c.execute("SELECT * FROM hardware WHERE asset_serial='G1'").fetchone())) is None
    c2 = world(tmp_path, gname="esx-list01", ename="esx-real01", vc=["N/A", "esx-list01"])
    assert oe.vmware_connect_refusal(c2, "G1")[0] == "vmware"


# ================================================================ (g) 真實入口
def _boom_runner():
    class Boom:
        def __getattr__(self, name):
            pytest.fail(f"不可以連線（runner.{name}）")
    return Boom()


def test_g_目錄清理_gate_一般NA可掃_ESXi不掃(tmp_path, dns, connect_calls):
    import dir_housekeeping as hk
    c = world(tmp_path)
    host, why = hk._gate(c, "G1")
    assert why is None and host["ip"] == G
    host, why = hk._gate(c, "E1")
    assert host is None and "VMware" in why
    out = hk.scan_host(c, "E1", runner=_boom_runner(), win_runner=_boom_runner(), now=dt.datetime(2026, 12, 5, 19, 0, 0))
    assert out["status"] == "failed" and connect_calls == []


@pytest.mark.parametrize("modname,fn", [("service_inventory", "collect_services"),
                                        ("software_inventory", "collect_software")])
def test_g_單台收集_一般NA往下走_ESXi不連(tmp_path, dns, qw_open, monkeypatch, connect_calls, modname, fn):
    import importlib

    import service_inventory
    mod = importlib.import_module(modname)
    reached = []
    monkeypatch.setattr(service_inventory, "_platform_for", lambda conn, ip, serial=None: reached.append(ip) or "unknown")
    c = world(tmp_path)
    getattr(mod, fn)(c, only_serial="G1")
    assert reached == [G]
    reached.clear()
    getattr(mod, fn)(c, only_serial="E1")            # ESXi 那筆在挑對象時就排除（作業系統），不會走到平台判斷
    assert reached == [] and connect_calls == []


def test_g_帳號收集_一般NA往下走_ESXi不連(tmp_path, dns, qw_open, monkeypatch, connect_calls):
    import account_inventory as ai
    reached = []
    monkeypatch.setattr(ai, "_platform_for", lambda conn, ip, serial=None: reached.append(ip) or "unknown")
    c = world(tmp_path)
    ai.collect_accounts(c, only_serial="G1")
    assert reached == [G]
    reached.clear()
    ai.collect_accounts(c, only_serial="E1")
    assert reached == [] and connect_calls == []


def test_g_指名收集_一般NA可收_ESXi擋(tmp_path, dns):
    c = world(tmp_path)
    rows, why = manage_state._explicit_target(c, "G1")
    assert why is None and rows and rows[0]["asset_serial"] == "G1"
    rows, why = manage_state._explicit_target(c, "E1")
    assert rows == [] and why[0] == "vmware"


def test_g_SSH測連線_一般NA可連_ESXi不連(tmp_path, dns, monkeypatch):
    from fastapi import HTTPException

    import ssh_probe
    from _app_shared import SshProbeBody
    from routers import system
    called = []
    monkeypatch.setattr(ssh_probe, "run", lambda host, port=22: called.append((host, port)) or {
        "ip": host, "port": port, "verdict": "x", "modern": {"code": 0, "lines": []}, "legacy": {"code": None}})
    c = world(tmp_path)
    system.ssh_probe_endpoint(SshProbeBody(ip=G), session=None, conn=c)
    assert called == [(G, 22)]
    with pytest.raises(HTTPException) as e:
        system.ssh_probe_endpoint(SshProbeBody(ip=E), session=None, conn=c)
    assert e.value.status_code == 409 and called == [(G, 22)]


def test_g_打佔位字當目標_不拿去找同名登記(tmp_path, dns):
    c = world(tmp_path)
    assert oe.assets_for_target(c, None, "N/A") == []
    assert {a["asset_serial"] for a in oe.assets_for_target(c, E, E)} == {"E1"}


# ================================================================ (h) 批次路徑不變
def test_h_批次_只擋ESXi那筆(tmp_path, dns):
    c = world(tmp_path)
    kept, vm = manage_state.drop_vmware_targets(c, [dict(r) for r in c.execute("SELECT asset_serial, ip FROM hardware")])
    assert {r["asset_serial"] for r in kept} == {"G1"}
    assert set(oe.vmware_targets(c, [G, E])) == {E}


def test_佔位字本身不當目標(tmp_path, dns):
    c = world(tmp_path)
    assert oe.vmware_targets(c, ["N/A", "n/a", "-"]) == {}
    assert dns.fwd_calls == []
