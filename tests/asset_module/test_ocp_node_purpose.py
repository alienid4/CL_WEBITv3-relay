"""從 CIA「用途」欄認 OCP 節點（2.114.1，U91，含 Antigravity 檢核 12 點修正）。

實況（假資料重現）：OCP 節點的作業系統欄常登記成 RHEL（甚至一台寫 Windows），用途欄才寫著
「OCP 4.12 <叢集> Master01」「OCP Worker (<叢集>)」；同一台還可能有三筆登記、其中一筆是空白的。
規則：用途有 OCP＋節點角色字（Master／Worker／Infra／control-plane／bootstrap，可帶編號）→ OpenShift 節點，不納管、不試連；
Bastion／kong／AP／DB／Jenkins 之類、沒寫角色的照舊是一般主機。
順序：VMware 天條最先 → 設備類不改判 → 人工指定最後說了算（漏斗、首頁、批次納管、收集分派、帳號盤點、資產分類、架構頁一致）。
主機名稱刻意不帶 ocp（帶的話是另一條舊規則，會混淆這裡要驗的東西），除非該例就是要驗名稱規則。
"""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import account_inventory  # noqa: E402
import arch  # noqa: E402
import asset_classify  # noqa: E402
import batch_onboard_service as bos  # noqa: E402
import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import manage_state  # noqa: E402
import onboard_eligibility as oe  # noqa: E402
import os_override  # noqa: E402
import pipeline  # noqa: E402

RHEL = "Red Hat Enterprise Linux 8 (64-bit)"
WIN = "Windows Server 2016 Standard"
RETIRED = sorted(manage_state.RETIRED_STATUS)[0]


@pytest.fixture()
def conn():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        c = db.get_connection(p)
        try:
            yield c
        finally:
            c.close()


def _hw(c, serial, host, ip, os_, purpose, env="測試", status="使用中", device_model=None, name=None):
    db.insert_hardware(c, asset_serial=serial, hostname=host, ip=ip, os=os_, asset_name=name,
                       asset_purpose=purpose, environment=env, asset_status=status, device_model=device_model)


@pytest.fixture()
def hostname_mode(conn):
    """主機名口徑（同名＝同一台，不管 IP）：legacy 口徑下沒 IP 的那筆本來就算另一台（machine_key 是唯一一把尺）。"""
    import machine_identity
    conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('machine_key_mode', 'hostname')")
    conn.commit()
    machine_identity.refresh(conn)
    yield
    conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('machine_key_mode', 'legacy')")
    conn.commit()
    machine_identity.refresh(conn)


def _scan(c, ip, ports):
    c.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) VALUES (?,?,1,?)",
              ("2026-12-15 10:00:00", ip, ports))


def _funnel(c):
    return {it["asset_serial"]: it for it in pipeline.summarize(c)["items"]}


def _home(c):
    return {x["asset_serial"]: x for x in manage_state.summarize(c)["items"] if x.get("asset_serial")}


def _dispatch(c, ip, ports):
    """跑一次收集分派；回 (結果列, 有沒有被試連)。"""
    tried = []
    res = cd.run_dispatch(c, ip, prober=lambda _ip: ports,
                          ssh_prober=lambda _ip: tried.append(_ip) or (True, None),
                          winrm_runner=lambda host, ps: tried.append(host) or "")
    return res["results"][0], bool(tried)


def _batch_bucket(c, ip):
    out = bos.classify_targets(c, [ip])
    for k, v in out.items():
        if isinstance(v, list) and any(x.get("ip") == ip for x in v):
            return k, next(x for x in v if x.get("ip") == ip)
    return None, None


def _ocp_everywhere(c, serial, ip) -> dict:
    """同一台在七個判定點的結論（True＝當成 OCP 節點）。"""
    k, x = _batch_bucket(c, ip)
    r, _ = _dispatch(c, ip, [22])
    return {
        "漏斗": _funnel(c)[serial]["os_type"] == pipeline.OS_OPENSHIFT,
        "首頁": _home(c)[serial]["os_type"] == pipeline.OS_OPENSHIFT,
        "首頁豁免": _home(c)[serial]["state"] == manage_state.EXEMPT,
        "批次納管": k == "excluded" and x.get("kind") == "immutable",
        "收集分派": r["status"] == cd.STATUS_NOT_ONBOARDABLE and r.get("not_onboardable_kind") == "immutable",
        "帳號盤點": ip in account_inventory.ocp_ips(c),
        "資產分類": asset_classify.classify_all(c)[serial]["os_type"] == pipeline.OS_OPENSHIFT,
        "架構頁": any(n["asset_serial"] == serial for cl in arch.ocp_topology(c)["clusters"] for n in cl["nodes"]),
    }


# ===== 規則本身（#10）=====

@pytest.mark.parametrize("purpose", [
    "OCP 4.12 demo-nh Master01", "OCP 4.12 demo-nh worker01", "OCP 4.12 demo-nh Infra01",
    "OCP Master (demo-pf)", "OCP Infra(Demo-pf)", "OCP Worker (Demo-pf)", "ocp worker-03",
    "OCP control-plane 01", "OCP bootstrap",
])
def test_用途寫明OCP節點角色_認成節點(purpose):
    assert oe.is_ocp_node_purpose(purpose), purpose


@pytest.mark.parametrize("purpose", [
    "OCP Bastion (demo-pf)", "OCP 4.12 demo-nh bastion", "OCP kong (Demo-nh)", "ocp-bastion",
    "OCP ap-worker", "demo-proxy infra OCP", "OCP Worker (ap-pf)",          # 連字號也算分隔：排除字照樣排除
    "OCP DB Master", "OCP Jenkins Worker", "OCP Harbor Master", "OCP Redis Master", "OCP MQ Worker",
    "技術中台 OCP4.12 demo-bq1 AP 09",   # 沒有角色字
    "OCP etcd 01",                       # etcd 不列進角色字
    "Master DB", "OCP infrastructure", "DOCP Master", "", None,
])
def test_Bastion_kong_AP_應用名_沒角色字_不認(purpose):
    assert not oe.is_ocp_node_purpose(purpose), purpose


def test_漏斗的VMware字樣跟正典同一條():
    assert pipeline._NAME_VMWARE.pattern == oe.VMWARE_TEXT.pattern


# ===== 情境：OS 寫 RHEL、用途寫 OCP Worker =====

def test_RHEL加OCP_Worker_七個判定點都當OCP_不試連(conn):
    _hw(conn, "S-1", "node-w1", "10.99.40.1", RHEL, "OCP 4.12 demo-nh worker01")
    _scan(conn, "10.99.40.1", "22")
    conn.commit()

    it = _funnel(conn)["S-1"]
    assert it["onboard_block"]["kind"] == "immutable" and "用途" in it["onboard_block"]["reason"]
    k, x = _batch_bucket(conn, "10.99.40.1")
    assert k == "excluded" and oe.OCP_PURPOSE_WHY in x["reason"] and "demo-nh worker01" in x["reason"]
    r, tried = _dispatch(conn, "10.99.40.1", [22])
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and not tried, "不可以 SSH 試連 OCP 節點"
    got = _ocp_everywhere(conn, "S-1", "10.99.40.1")
    assert all(got.values()), got
    t = arch.ocp_topology(conn)
    assert t["clusters"][0]["cluster"] == "demo-nh"
    assert arch.ocp_siblings(conn, "S-1")["is_ocp"] is True


# ===== 情境：OS 寫 Windows、用途寫 OCP Infra =====

def test_Windows加OCP_Infra_是OpenShift節點_不進Windows納管(conn):
    _hw(conn, "S-2", "node-i1", "10.99.40.2", WIN, "OCP 4.12 demo-nh Infra01")
    _scan(conn, "10.99.40.2", "5985,3389")
    conn.commit()

    assert _funnel(conn)["S-2"]["os_type"] == pipeline.OS_OPENSHIFT
    blk = oe.judge_for_asset(conn, conn.execute("SELECT * FROM hardware WHERE asset_serial='S-2'").fetchone())
    assert blk and blk[0] == "immutable"
    out = bos.classify_targets(conn, ["10.99.40.2"])
    assert not out["windows"] and not out["run"]
    assert [x["kind"] for x in out["excluded"] if x["ip"] == "10.99.40.2"] == ["immutable"]
    r, tried = _dispatch(conn, "10.99.40.2", [445, 3389, 5985])
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and not tried


# ===== 情境：Bastion／kong／AP／ocp-bastion 不受影響（#10）=====

@pytest.mark.parametrize("purpose", ["OCP Bastion (demo-pf)", "OCP kong (Demo-nh)", "技術中台 OCP4.12 demo-bq1 AP 09",
                                     "ocp-bastion", "OCP DB Master"])
def test_周邊主機照舊是Linux_可以納管(conn, purpose):
    _hw(conn, "S-3", "jump-01", "10.99.40.3", RHEL, purpose)
    _scan(conn, "10.99.40.3", "22")
    conn.commit()
    assert _funnel(conn)["S-3"]["os_type"] == pipeline.OS_LINUX
    assert oe.judge_for_asset(conn, conn.execute("SELECT * FROM hardware").fetchone()) is None
    assert [x["ip"] for x in bos.classify_targets(conn, ["10.99.40.3"])["run"]] == ["10.99.40.3"]
    got = _ocp_everywhere(conn, "S-3", "10.99.40.3")
    assert not any(got.values()), got


# ===== 情境：同一台重複登記、其中一筆空白或 N/A（#6 #12）=====

@pytest.mark.parametrize("blank_first", [True, False])
@pytest.mark.parametrize("blank_purpose", [None, "N/A"])
def test_重複登記其中一筆空白_整台仍是OCP_分群看得到叢集名(conn, blank_first, blank_purpose):
    rows = [("S-4A", "客製化系統", blank_purpose, None), ("S-4B", "CoreOS 4.18", "OCP Worker (Demo-pf)", "使用中"),
            ("S-4C", "CoreOS 4.18", "OCP Worker (Demo-pf)", "使用中")]
    if not blank_first:
        rows = rows[1:] + rows[:1]
    for sn, os_, purpose, st in rows:
        db.insert_hardware(conn, asset_serial=sn, hostname="node-w9", ip="10.99.40.9", os=os_,
                           asset_purpose=purpose, asset_status=st, environment="正式")
    # 空白那筆就算被收集成功（漏斗挑代表時會優先），整台仍是 OCP
    conn.execute("UPDATE hardware SET collect_ok = 1, collect_checked_at = '2026-12-15 09:00:00' "
                 "WHERE asset_serial = 'S-4A'")
    conn.commit()

    items = [it for it in pipeline.summarize(conn)["items"] if it["hostname"] == "node-w9"]
    assert len(items) == 1, "同一台只算一台"
    assert items[0]["os_type"] == pipeline.OS_OPENSHIFT, items[0]
    topo = arch.ocp_topology(conn)
    assert [c["cluster"] for c in topo["clusters"]] == ["demo-pf"]
    assert topo["clusters"][0]["nodes"][0]["role"] == "Worker"
    assert topo["clusters"][0]["nodes"][0]["purpose"] == "OCP Worker (Demo-pf)", "代表列是 N/A 也要拿到真正的用途"
    assert arch.ocp_siblings(conn, "S-4A")["is_ocp"] is True
    assert "10.99.40.9" in account_inventory.ocp_ips(conn)
    assert all(x["os_type"] == pipeline.OS_OPENSHIFT for x in _home(conn).values())
    assert all(v["os_type"] == pipeline.OS_OPENSHIFT for v in asset_classify.classify_all(conn).values())
    one = asset_classify.classify_one(conn, "S-4A")
    assert one["os_type"] == pipeline.OS_OPENSHIFT, "單台版（資產明細）跟全機隊版同一個答案"
    assert bos.classify_targets(conn, ["10.99.40.9"])["run"] == []


def test_帳號盤點的OS類型_用途空白那筆也判得出OCP(conn, hostname_mode):
    _hw(conn, "S-5A", "node-w5", "10.99.40.50", RHEL, None)
    _hw(conn, "S-5B", "node-w5", None, RHEL, "OCP Worker (demo-pf)")
    conn.commit()
    rows = [{"ip": "10.99.40.50", "username": "u1", "hostname": "node-w5"}]
    account_inventory._add_context(conn, rows)
    assert rows[0]["os_type"] == pipeline.OS_OPENSHIFT


# ===== 情境：單欄多 IP、同一台的用途寫在沒有 IP 的那筆（#5）=====

def test_單欄多IP_第二個IP也擋(conn):
    _hw(conn, "S-6", "node-m6", "10.99.41.1,10.99.41.2", RHEL, "OCP Master (demo-pf)")
    _scan(conn, "10.99.41.2", "22")
    conn.commit()
    k, x = _batch_bucket(conn, "10.99.41.2")
    assert k == "excluded" and x["kind"] == "immutable"
    assert {"10.99.41.1", "10.99.41.2"} <= account_inventory.ocp_ips(conn)


def test_同一台用途寫在沒有IP那筆_有IP那筆照樣擋(conn, hostname_mode):
    _hw(conn, "S-7A", "node-m7", "10.99.41.7", RHEL, None)
    _hw(conn, "S-7B", "node-m7", None, RHEL, "OCP Master (demo-pf)")
    _scan(conn, "10.99.41.7", "22")
    conn.commit()
    k, x = _batch_bucket(conn, "10.99.41.7")
    assert k == "excluded" and x["kind"] == "immutable"
    r, tried = _dispatch(conn, "10.99.41.7", [22])
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and not tried
    f = _funnel(conn)
    assert any(f.get(sn, {}).get("os_type") == pipeline.OS_OPENSHIFT for sn in ("S-7A", "S-7B"))


# ===== 人工指定最後說了算，而且七個判定點一致（#3 #4 #7）=====

def test_人工指定成Linux_七個判定點都放行(conn):
    _hw(conn, "S-8", "node-m8", "10.99.42.8", RHEL, "OCP Master (demo-pf)")
    _scan(conn, "10.99.42.8", "22")
    conn.commit()
    os_override.set_override(conn, "node-m8", "10.99.42.8", "S-8", pipeline.OS_LINUX,
                             pipeline.OS_OPENSHIFT, "測試：其實是一般主機", "tester")
    it = _funnel(conn)["S-8"]
    assert it["os_type"] == pipeline.OS_LINUX and it["os_type_auto"] == pipeline.OS_OPENSHIFT
    assert it["onboard_block"] is None, "人工改回 Linux，漏斗的不納管也要清掉"
    assert _home(conn)["S-8"]["state"] != manage_state.EXEMPT, "人工改回 Linux 就不算豁免"
    got = _ocp_everywhere(conn, "S-8", "10.99.42.8")
    assert not any(got.values()), got
    assert [x["ip"] for x in bos.classify_targets(conn, ["10.99.42.8"])["run"]] == ["10.99.42.8"], "批次放行"
    r, tried = _dispatch(conn, "10.99.42.8", [22])
    assert r["status"] != cd.STATUS_NOT_ONBOARDABLE and tried, "分派放行（真的試連一次）"


def test_人工指定成OpenShift_一般RHEL也擋(conn):
    _hw(conn, "S-9", "app-09", "10.99.42.9", RHEL, "一般主機")
    _scan(conn, "10.99.42.9", "22")
    conn.commit()
    os_override.set_override(conn, "app-09", "10.99.42.9", "S-9", pipeline.OS_OPENSHIFT,
                             pipeline.OS_LINUX, "測試：其實是 OCP 節點", "tester")
    assert _funnel(conn)["S-9"]["onboard_block"]["kind"] == "immutable"
    got = _ocp_everywhere(conn, "S-9", "10.99.42.9")
    assert all(got.values()), got


# ===== VMware 天條：每個判定點都不可以被 OCP 用途蓋掉（#1 #2 #7 #11）=====

def _vm_platform(conn, monkeypatch):
    """大類是虛擬化平台（OS 寫 Photon＝VCSA），用途寫 OCP Worker。"""
    _hw(conn, "V-1", "node-v1", "10.99.43.1", "Photon OS 3.0", "OCP Worker (demo-pf)")
    return "V-1", "10.99.43.1"


def _vm_vcenter_list(conn, monkeypatch):
    """vCenter（RVTools）名單列為 ESXi 主機，登記卻是 RHEL＋用途 OCP Worker。"""
    monkeypatch.setattr(oe, "esxi_host_names", lambda c: {"NODE-V2", "10.99.43.2"})
    _hw(conn, "V-2", "node-v2", "10.99.43.2", RHEL, "OCP Worker (demo-pf)")
    return "V-2", "10.99.43.2"


def _vm_sibling(conn, monkeypatch):
    """同一台另一筆登記是 ESXi（OCP 用途那筆先登記，代表列／第一筆都會挑到它）。"""
    _hw(conn, "V-3A", "node-v3", "10.99.43.3", RHEL, "OCP Worker (demo-pf)")
    _hw(conn, "V-3B", "node-v3", "10.99.43.3", "VMware ESXi 7.0", None)
    return "V-3A", "10.99.43.3"


def _vm_name(conn, monkeypatch):
    """主機名稱是 vCenter（字樣），用途寫 OCP Master。"""
    _hw(conn, "V-4", "vcenter-04", "10.99.43.4", RHEL, "OCP Master (demo-pf)")
    return "V-4", "10.99.43.4"


@pytest.mark.parametrize("setup, vmware_blocks", [(_vm_platform, True), (_vm_vcenter_list, True),
                                                 (_vm_sibling, True), (_vm_name, False)],
                         ids=["大類虛擬化平台", "vCenter名單", "同台另一列是ESXi", "名稱字樣"])
def test_VMware加OCP用途_每個判定點都不是OCP(conn, monkeypatch, setup, vmware_blocks):
    """VMware 跡象成立時，OCP 用途一律不採用。名稱字樣這一例：VMware 原本的擋法不看名稱（登記 OS 是 RHEL），
    所以它照改版前的行為處理（會試連）——這裡只驗「不被當成 OCP」，不擴大 VMware 的擋法。"""
    serial, ip = setup(conn, monkeypatch)
    _scan(conn, ip, "22,443")
    conn.commit()
    got = _ocp_everywhere(conn, serial, ip)
    assert not any(got.values()), got
    if vmware_blocks:
        r, tried = _dispatch(conn, ip, [22, 443])
        assert not tried, "VMware 不可以試連"
        k, _x = _batch_bucket(conn, ip)
        assert k != "run"


def test_同台另一列是ESXi_漏斗與分派標成VMware(conn):
    _vm_sibling(conn, None)
    _scan(conn, "10.99.43.3", "22")
    conn.commit()
    items = [it for it in pipeline.summarize(conn)["items"] if it["hostname"] == "node-v3"]
    assert len(items) == 1 and items[0]["os_type"] == pipeline.OS_ESXI
    assert items[0]["onboard_block"]["kind"] == "esxi"
    r, _ = _dispatch(conn, "10.99.43.3", [22])
    assert r["not_onboardable_kind"] == "esxi"


def test_ESXi_用途寫OCP_Worker_仍是VMware(conn):
    _hw(conn, "S-10", "esx-01", "10.99.43.10", "VMware ESXi 7.0", "OCP Worker (demo-pf)")
    _scan(conn, "10.99.43.10", "22,443")
    conn.commit()
    it = _funnel(conn)["S-10"]
    assert it["os_type"] == pipeline.OS_ESXI and it["onboard_block"]["kind"] == "esxi"
    assert [x["kind"] for x in bos.classify_targets(conn, ["10.99.43.10"])["excluded"]] == ["esxi"]
    got = _ocp_everywhere(conn, "S-10", "10.99.43.10")
    assert not any(got.values()), got


# ===== 儲存／網通設備＋OCP 用途不改判（#11）=====

@pytest.mark.parametrize("os_, dm", [("EMC Unity OE 5.1", None), ("Cisco IOS XE", None), (RHEL, "IBM FlashSystem 7200")])
def test_儲存網通設備加OCP用途_不改判成OCP(conn, os_, dm):
    _hw(conn, "D-1", "dev-01", "10.99.44.1", os_, "OCP Worker (demo-pf)", device_model=dm)
    _scan(conn, "10.99.44.1", "22")
    conn.commit()
    assert _funnel(conn)["D-1"]["os_type"] != pipeline.OS_OPENSHIFT
    got = _ocp_everywhere(conn, "D-1", "10.99.44.1")
    assert not any(got.values()), got


# ===== 退役與 IP 重配（#5：釘住目前行為）=====

def test_退役登記的用途不算證據(conn):
    _hw(conn, "S-11", "node-old", "10.99.45.1", RHEL, "OCP Worker (demo-pf)", status=RETIRED)
    _hw(conn, "S-12", "node-new", "10.99.45.1", RHEL, "一般主機")
    _scan(conn, "10.99.45.1", "22")
    conn.commit()
    assert oe.OcpIndex.from_conn(conn).ip_ocp("10.99.45.1") is None, "IP 已給別台用，退役那筆的用途不能擋新的一台"
    assert "10.99.45.1" not in account_inventory.ocp_ips(conn)
    assert [x["ip"] for x in bos.classify_targets(conn, ["10.99.45.1"])["run"]] == ["10.99.45.1"]


def test_IP重配_退役那筆主機名有OCP字樣_目前照舊會擋(conn):
    """2026-10-22 名稱規則的舊行為（連退役也擋）維持——這裡釘住，改行為要先改這支測試。"""
    _hw(conn, "S-13", "old-ocp-w1", "10.99.45.2", RHEL, None, status=RETIRED)
    _hw(conn, "S-14", "app-new", "10.99.45.2", RHEL, "一般主機")
    _scan(conn, "10.99.45.2", "22")
    conn.commit()
    k, x = _batch_bucket(conn, "10.99.45.2")
    assert k == "excluded" and x["kind"] == "immutable" and oe.OCP_NAME_WHY in x["reason"]


def test_IP重配_退役那筆是ESXi加OCP名稱_不當成OCP(conn):
    _hw(conn, "S-15", "ocp-esx-old", "10.99.45.3", "VMware ESXi 6.7", None, status=RETIRED)
    _hw(conn, "S-16", "app-new3", "10.99.45.3", RHEL, "一般主機")
    conn.commit()
    assert oe.OcpIndex.from_conn(conn).ip_ocp("10.99.45.3") is None, "VMware 那筆的 OCP 名稱不算"


# ===== 批次與分派預載，不逐 IP 查資料庫（#9）=====

def test_批次納管整批只查一次vCenter名單(conn, monkeypatch):
    for i in range(1, 6):
        _hw(conn, f"N-{i}", f"app-{i}", f"10.99.46.{i}", RHEL, "一般主機")
        _scan(conn, f"10.99.46.{i}", "22")
    conn.commit()
    calls = {"n": 0}
    orig = oe.esxi_host_names

    def counted(c):
        calls["n"] += 1
        return orig(c)
    monkeypatch.setattr(oe, "esxi_host_names", counted)
    bos.classify_targets(conn, [f"10.99.46.{i}" for i in range(1, 6)])
    assert calls["n"] == 1, "vCenter 名單整批只查一次"


def test_人工指定只影響名稱用途這層_白名單外的CoreOS改Linux批次照樣擋(conn):
    """批次納管的白名單只讀資產登記（test_adopt_move 釘住）：人工指定可以取消「用途／名稱」的擋，
    但不會把登記 OS 是 CoreOS 的機器變成可自動建帳號。分派（只是唯讀試連）照人工指定放行。"""
    _hw(conn, "S-17", "node-c17", "10.99.47.1", "CoreOS 4.18", "OCP Worker (demo-pf)")
    _scan(conn, "10.99.47.1", "22")
    conn.commit()
    os_override.set_override(conn, "node-c17", "10.99.47.1", "S-17", pipeline.OS_LINUX,
                             pipeline.OS_OPENSHIFT, "測試", "tester")
    k, x = _batch_bucket(conn, "10.99.47.1")
    assert k == "excluded" and x["kind"] == "immutable", "白名單照舊擋 CoreOS"
    assert _funnel(conn)["S-17"]["os_type"] == pipeline.OS_LINUX
