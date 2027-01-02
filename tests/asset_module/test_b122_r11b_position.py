"""W-B122-BE-R11b（第十一輪審查退回）：佔位字要分「位置」與「可不可能是真的名字」。

- G1：只有「在 _BLANK 裡、而且不是合法主機名格式」的字才算佔位字。`na`、`n.a.` 是合法主機名（DNS 搜尋尾碼可能把它解析到
  某台 ESXi、也可能真有 ESXi 叫 na），在所有位置（位址欄、連線目標、vCenter 名單、反解結果）一律照 2.122.0 當名字比。
- G2：位址欄寫的也是佔位字、主機名也是佔位字或空白 → 判不出來（NO_TARGET_WHY），不可回「可連」。
- 以 n 或 - 開頭的正常名字（nas01、node-esx01、na01、n）不受影響。

例子位址一律 10.99.x、主機名虛構；名稱解析一律假的（表格指定）；不連任何主機。
"""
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
G = "10.99.9.10"
G2 = "10.99.9.11"
E = "10.99.9.20"
IS_BLANK = ["", "-", "--", "n/a", "N/A", " n/a ", "無", "不明", "未知"]
NOT_BLANK = ["na", "NA", " na ", "n.a.", "N.A.", " n.a. ", "nas01", "node-esx01", "na01", "n"]


class Dns:
    """假的名稱解析：fwd[名字小寫] = 位址集合；rev[位址] = 名稱集合。"""

    def __init__(self):
        self.fwd: dict = {}
        self.rev: dict = {}
        self.fwd_calls: list = []

    def resolve(self, part):
        h = part.strip().rstrip(".")
        c = oe.canon_ip(h)
        if c is not None:
            return {c}
        self.fwd_calls.append(h)
        return set(self.fwd.get(h.lower(), ()))

    def reverse(self, ip):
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
    p = tmp_path / f"w{len(list(tmp_path.iterdir()))}.db"
    db.init_db(p)
    c = db.get_connection(p)
    for s, ip, h, os_ in rows:
        db.insert_hardware(c, asset_serial=s, ip=ip, hostname=h, environment="測試",
                           asset_status="使用中", collect_ok=1, os=os_)
    for v in vc:
        c.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)", (json.dumps({"esxi_host": v}),))
    c.commit()
    fleet_cache.clear()
    return c


# ================================================================ (m) 兩組字釘住
@pytest.mark.parametrize("w", IS_BLANK)
def test_m_算佔位字(w):
    assert oe.is_blank_name(w), repr(w)


@pytest.mark.parametrize("w", NOT_BLANK)
def test_m_不算佔位字(w):
    assert not oe.is_blank_name(w), repr(w)


# ================================================================ (i) 位址欄寫 na、DNS 把 na 指到 ESXi
@pytest.mark.parametrize("word", ["na", "n.a."])
def test_i_位址欄na_解析到ESXi_三條路都擋(tmp_path, dns, word):
    dns.fwd["na"] = {E}
    dns.fwd["n.a"] = {E}
    c = world(tmp_path, [("G1", word, "lx-g01", RHEL), ("E1", E, "esx-e01", ESX)])
    assert oe.vmware_connect_refusal(c, "G1")[0] == "vmware"
    assert word in oe.vmware_targets(c, [word], reverse=True)
    rows, why = manage_state._explicit_target(c, "G1")
    assert rows == [] and why[0] == "vmware", why


def test_i_位址欄na_主機名也是佔位字_照樣解析後擋(tmp_path, dns):
    dns.fwd["na"] = {E}
    c = world(tmp_path, [("G1", "na", "N/A", RHEL), ("E1", E, "esx-e01", ESX)])
    assert oe.vmware_connect_refusal(c, "G1")[0] == "vmware"


# ================================================================ (j) vCenter 名單有 na
def test_j_名單有na_反解得到na_擋(tmp_path, dns):
    dns.rev[G] = {"na"}
    c = world(tmp_path, [("G1", G, "lx-g01", ""), ("G2", G2, "N/A", RHEL)], vc=["na", "N/A"])
    assert "NA" in oe.esxi_host_names(c)
    assert "N/A" not in oe.esxi_host_names(c)
    assert oe.vmware_connect_refusal(c, "G1")[0] == "vmware"
    assert oe.vmware_connect_refusal(c, "G2") is None          # 名單上的 N/A 不會擋主機名 N/A 的一般主機


def test_j_名單只有na_位址就是那台_擋(tmp_path, dns):
    dns.rev[G] = {"na"}
    c = world(tmp_path, [("G1", G, "", "")], vc=["na"])
    assert oe.vmware_connect_refusal(c, "G1")[0] == "vmware"


# ================================================================ (k) 位址也是佔位字＝判不出來
@pytest.mark.parametrize("addr", ["-", "N/A", "無"])
@pytest.mark.parametrize("name", ["N/A", "-", ""])
@pytest.mark.parametrize("with_esx", [False, True])
def test_k_位址與主機名都是佔位字_判不出來(tmp_path, dns, addr, name, with_esx):
    rows = [("G1", addr, name, RHEL)] + ([("E1", E, "N/A", ESX)] if with_esx else [])
    c = world(tmp_path, rows)
    assert oe.vmware_connect_refusal(c, "G1") == ("error", oe.NO_TARGET_WHY)
    assert oe.vmware_connect_refusal(c, "G1", resolve=False) == ("error", oe.NO_TARGET_WHY)


def test_k_位址是佔位字_主機名像樣_照名字判(tmp_path, dns):
    c = world(tmp_path, [("G1", "-", "srv-k01", RHEL), ("E1", E, "srv-k01", ESX)])
    assert oe.vmware_connect_refusal(c, "G1")[0] == "vmware"
    c2 = world(tmp_path, [("G1", "-", "srv-k02", RHEL), ("E1", E, "N/A", ESX)])
    assert oe.vmware_connect_refusal(c2, "G1") is None


# ================================================================ (l) n／- 開頭的正常名字
@pytest.mark.parametrize("name", ["nas01", "node-esx01", "na01", "n", "na"])
def test_l_同名ESXi登記_單台擋(tmp_path, dns, name):
    c = world(tmp_path, [("G1", G, name, RHEL), ("E1", E, name, ESX)])
    assert oe.vmware_connect_refusal(c, "G1")[0] == "vmware"
    assert oe.vmware_connect_refusal(c, "G1", resolve=False)[0] == "vmware"


@pytest.mark.parametrize("name", ["nas01", "node-esx01", "na01", "n", "na"])
def test_l_名單上的名字_單台與批次都擋(tmp_path, dns, name):
    c = world(tmp_path, [("G1", G, name, RHEL)], vc=[name])
    assert oe.vmware_connect_refusal(c, "G1")[0] == "vmware"
    kept, _ = manage_state.drop_vmware_targets(c, [dict(r) for r in c.execute("SELECT asset_serial, ip FROM hardware")])
    assert kept == []
    assert G in oe.vmware_targets(c, [G])
