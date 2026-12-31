"""U113（2.121.0）：6.1 待納管加回「大型主機（AIX／AS400）」「儲存設備」「網路設備」三份清單。

使用者 12-16：「以前不只有 SSH、WinRM 而已，還有 AIX、Storage，AS400 也是跟 AIX 放在一起，另外還有網路設備。
這樣我才好分類哪些可以一起納管，不然像我現在把網路設備單獨納管，將會出問題。」

守的事：
1. 三類各自一顆數字＝點下去的列數；0 台也列、位置固定（SSH／WinRM／Push Agent／OCP 之後）。
2. 待納管總數（counts.pending）口徑不變：只算三條路；新三類跟 OCP 一樣是另一份清單。
3. ESXi、其他另有方式、只能匯入、空位址不出現。
4. 頁簽、mainframe_onboardable、guide、vendor 沿用收集分派算好的，pending 不重判（不呼叫 dispatch_tab／nok_guidance）。
5. verify_numbers：七顆各自＝下鑽、合計＝原始、沒有其他頁簽；退步會紅。
6. 儲存／網路設備／AS400：單台納管、批次試密碼、預檢、登入前判定（Linux／AIX／Windows）一律拒絕、零次連線。
全部假資料（10.99.x）。"""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "asset_module"))
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import onboard_eligibility as oe  # noqa: E402
import v2_onboard  # noqa: E402
import win_onboard  # noqa: E402

RHEL = "Red Hat Enterprise Linux 8 (64-bit)"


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


def _res(ip, tab, status="needs_credential", route="ssh", **kw):
    r = {"ip": ip, "tab": tab, "status": status, "route": route, "asset_serial": None, "hostname": None,
         "message": "測試訊息", "open_ports": "22", "collected_at": "2026-12-16 10:00:00"}
    r.update(kw)
    return r


def _fake_latest(monkeypatch, results):
    payload = {"results": results, "actionable_tabs": list(cd.ACTIONABLE_TABS), "tab_label": dict(cd.TAB_LABEL),
               "merged": None, "run": {"finished_at": "2026-12-16 10:00:00"}}
    monkeypatch.setattr(cd, "latest_run", lambda c, run_id=None: payload)


STORAGE_GUIDE = {"kind": "storage", **cd._NOK_GUIDE["storage"]}
NETWORK_GUIDE = {"kind": "network", **cd._NOK_GUIDE["network"]}
IBMI_GUIDE = {"kind": "ibmi", **cd._NOK_GUIDE["ibmi"]}


def _mixed():
    return [
        _res("10.99.70.1", "ssh"), _res("10.99.70.2", "winrm", route="winrm"),
        _res("10.99.70.3", "agent", status="needs_agent", route="agent"),
        _res("10.99.70.11", "mainframe", mainframe_onboardable=True),                             # AIX 可佈帳號
        _res("10.99.70.12", "mainframe", status="not_onboardable", mainframe_onboardable=False,
             not_onboardable_kind="appliance", guide=IBMI_GUIDE),                                  # AS400
        _res("10.99.70.13", "mainframe", status="collected", mainframe_onboardable=True),        # 已收到：不列
        _res("10.99.70.21", "storage", status="not_onboardable", not_onboardable_kind="storage", guide=STORAGE_GUIDE,
             vendor={"vendor": "NetApp", "text": "儲存設備・NetApp", "category": "storage"}),
        _res("10.99.70.22", "storage", status="not_onboardable", not_onboardable_kind="storage", guide=STORAGE_GUIDE),
        _res("10.99.70.31", "network", status="not_onboardable", not_onboardable_kind="network", guide=NETWORK_GUIDE),
        _res("10.99.70.41", "esxi", status="not_onboardable", not_onboardable_kind="esxi"),        # 天條：不出現
        _res("10.99.70.42", "nok_other", status="not_onboardable", not_onboardable_kind="appliance"),
        _res("10.99.70.43", "import", status="import_only", route="import", registered=1),
        _res("10.99.70.44", "empty", status="import_only", route="import"),
    ]


def _by(p):
    out = {}
    for r in p["results"]:
        out.setdefault(r["tab"], []).append(r["ip"])
    return out


def test_三類各自一顆_位置固定_數字等於下鑽(conn, monkeypatch):
    _fake_latest(monkeypatch, _mixed())
    p = v2_onboard.pending(conn)
    assert p["pending_tabs"] == ["ssh", "winrm", "agent", "ocp", "mainframe", "storage", "network", "suspect"]   # W-U136：疑似設備
    assert p["tab_label"]["mainframe"] == "大型主機"
    assert p["tab_label"]["storage"] == cd.TAB_LABEL["storage"] and p["tab_label"]["network"] == cd.TAB_LABEL["network"]
    t = _by(p)
    assert sorted(t["mainframe"]) == ["10.99.70.11", "10.99.70.12"]
    assert sorted(t["storage"]) == ["10.99.70.21", "10.99.70.22"] and t["network"] == ["10.99.70.31"]
    for k in p["pending_tabs"]:
        assert p["counts"]["by_tab"][k] == len(t.get(k, [])), k
    assert sum(p["counts"]["by_tab"].values()) == len(p["results"]) == 8


def test_待納管總數口徑不變_只算三條路(conn, monkeypatch):
    _fake_latest(monkeypatch, _mixed())
    p = v2_onboard.pending(conn)
    assert p["counts"]["pending"] == 3 == sum(p["counts"]["by_tab"][k] for k in cd.ACTIONABLE_TABS)
    assert p["actionable_tabs"] == list(cd.ACTIONABLE_TABS), "可處理三條路不變（新三類不當成可納管）"
    assert p["counts"]["ocp"] == 0


def test_零台也列(conn, monkeypatch):
    _fake_latest(monkeypatch, [_res("10.99.70.1", "ssh")])
    p = v2_onboard.pending(conn)
    assert p["counts"]["by_tab"] == {"ssh": 1, "winrm": 0, "agent": 0, "ocp": 0, "mainframe": 0, "storage": 0, "network": 0, "suspect": 0}


def test_ESXi_其他另有方式_只能匯入_空位址不出現(conn, monkeypatch):
    _fake_latest(monkeypatch, _mixed())
    ips = {r["ip"] for r in v2_onboard.pending(conn)["results"]}
    for ip in ("10.99.70.41", "10.99.70.42", "10.99.70.43", "10.99.70.44", "10.99.70.13"):
        assert ip not in ips, ip
    assert not {r["tab"] for r in v2_onboard.pending(conn)["results"]} & {"esxi", "nok_other", "import", "empty"}


def test_沿用收集分派的判定_不重判(conn, monkeypatch):
    """mainframe_onboardable／guide／vendor 原樣帶出；pending 不呼叫 dispatch_tab、nok_guidance、_attach_vendor。"""
    _fake_latest(monkeypatch, _mixed())

    def _boom(*a, **k):
        raise AssertionError("pending 不可重判頁簽／指路／廠牌")
    for name in ("dispatch_tab", "nok_guidance", "_attach_vendor", "summarize"):
        monkeypatch.setattr(cd, name, _boom)
    o = {r["ip"]: r for r in v2_onboard.pending(conn)["results"]}
    assert o["10.99.70.11"]["mainframe_onboardable"] is True
    assert o["10.99.70.12"]["mainframe_onboardable"] is False and o["10.99.70.12"]["guide"]["kind"] == "ibmi"
    assert o["10.99.70.21"]["guide"]["page"] == cd._NOK_GUIDE["storage"]["page"]
    assert o["10.99.70.21"]["vendor"]["text"] == "儲存設備・NetApp" and o["10.99.70.21"]["not_onboardable_kind"] == "storage"
    assert o["10.99.70.31"]["guide"]["how"] is None and o["10.99.70.31"]["guide"]["note"]


def test_大類寫錯的也不重判_收集分派說可佈就是可佈(conn, monkeypatch):
    """就算登記寫 AS400，收集分派那列寫可佈帳號 → 原樣（重判只在收集分派那一層，這裡只搬）。"""
    db.insert_hardware(conn, asset_serial="A-1", hostname="as400a", ip="10.99.70.51", os="OS/400 V7R3", asset_status="使用中")
    conn.commit()
    _fake_latest(monkeypatch, [_res("10.99.70.51", "mainframe", mainframe_onboardable=True, asset_serial="A-1")])
    r = v2_onboard.pending(conn)["results"][0]
    assert r["tab"] == "mainframe" and r["mainframe_onboardable"] is True


def test_新三類不被OCP改歸(conn, monkeypatch):
    """OCP 改歸只看三條路（U95 原樣）；儲存列就算登記寫 CoreOS 也照收集分派的儲存頁簽。"""
    db.insert_hardware(conn, asset_serial="S-1", hostname="node-s1", ip="10.99.70.61", os="Red Hat Enterprise Linux CoreOS",
                       asset_status="使用中")
    conn.commit()
    _fake_latest(monkeypatch, [_res("10.99.70.61", "storage", status="not_onboardable", not_onboardable_kind="storage",
                                    guide=STORAGE_GUIDE, asset_serial="S-1")])
    r = v2_onboard.pending(conn)["results"][0]
    assert r["tab"] == "storage" and "ocp" not in r


def test_真的走latest_run_儲存與網路列有指路(conn):
    rid = conn.execute("INSERT INTO collect_dispatch_run (trigger, status, target_count) VALUES ('manual','ok',3)").lastrowid
    for ip, kind in (("10.99.71.1", "storage"), ("10.99.71.2", "network")):
        conn.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, open_ports, route, status, registered, message, "
                     "not_onboardable_kind) VALUES (?,?,1,'22','ssh','not_onboardable',0,'設備',?)", (rid, ip, kind))
    conn.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, open_ports, route, status, registered, message) "
                 "VALUES (?,?,1,'22','ssh','needs_credential',0,'22 通')", (rid, "10.99.71.3"))
    conn.commit()
    p = v2_onboard.pending(conn)
    o = {r["ip"]: r for r in p["results"]}
    assert o["10.99.71.1"]["tab"] == "storage" and o["10.99.71.1"]["guide"]["kind"] == "storage"
    assert o["10.99.71.2"]["tab"] == "network" and o["10.99.71.2"]["guide"]["kind"] == "network"
    assert o["10.99.71.3"]["tab"] == "ssh"
    assert p["counts"]["pending"] == 1 and p["counts"]["by_tab"]["storage"] == 1 and p["counts"]["by_tab"]["network"] == 1


def test_回應欄位只多兩個(conn):
    assert "not_onboardable_kind" in v2_onboard.PENDING_FIELDS and "vendor" in v2_onboard.PENDING_FIELDS
    assert v2_onboard.PENDING_EXTRA_TABS == (cd.TAB_MAINFRAME, cd.TAB_STORAGE, cd.TAB_NETWORK, cd.TAB_SUSPECT)   # W-U136
    assert cd.TAB_ESXI not in v2_onboard.PENDING_EXTRA_TABS


# ===== verify_numbers =====

def _vn_run(conn):
    import verify_numbers as vn
    vn.RESULTS.clear()
    vn.FAILS = 0
    try:
        vn.check_v2_batch3(conn)
    except Exception:  # noqa: BLE001 - 這支只看 6.1 待納管那幾條；其他段落在空庫上可能缺資料
        pass
    return {r["name"]: r["ok"] for r in vn.RESULTS if r["page"] == "6.1 待納管"}


SEVEN = "8 顆按鈕（三條路＋OCP＋大型主機／儲存／網路／疑似設備）各自 = 點下去的列數"   # W-FIX-U136：名稱照實際顆數
TOTAL = "8 顆合計 = 收集分派原始這 8 個頁簽未收到資料的位址數（沒漏、沒重複）"
OTHER = "清單沒有其他頁簽（ESXi／其他另有方式／只能匯入／空位址不列）"
PEND = "可處理三類（SSH／WinRM／Push Agent）按鈕加總 = 待納管總數"


def test_verify_numbers_正例全綠(conn, monkeypatch):
    _fake_latest(monkeypatch, _mixed())
    ok = _vn_run(conn)
    for k in (SEVEN, TOTAL, OTHER, PEND):
        assert ok.get(k) is True, (k, ok)


def test_verify_numbers_新三類算進待納管總數_紅(conn, monkeypatch):
    _fake_latest(monkeypatch, _mixed())
    real = v2_onboard.pending

    def _bad(c):
        p = real(c)
        p["counts"]["pending"] += p["counts"]["by_tab"]["storage"]
        return p
    monkeypatch.setattr(v2_onboard, "pending", _bad)
    assert _vn_run(conn)[PEND] is False


def test_verify_numbers_漏一列儲存_紅(conn, monkeypatch):
    _fake_latest(monkeypatch, _mixed())
    real = v2_onboard.pending

    def _bad(c):
        p = real(c)
        p["results"] = [r for r in p["results"] if r["ip"] != "10.99.70.22"]
        p["counts"]["by_tab"]["storage"] -= 1
        return p
    monkeypatch.setattr(v2_onboard, "pending", _bad)
    assert _vn_run(conn)[TOTAL] is False


def test_verify_numbers_按鈕數字跟下鑽兩份算_紅(conn, monkeypatch):
    _fake_latest(monkeypatch, _mixed())
    real = v2_onboard.pending

    def _bad(c):
        p = real(c)
        p["counts"]["by_tab"]["network"] += 1
        return p
    monkeypatch.setattr(v2_onboard, "pending", _bad)
    assert _vn_run(conn)[SEVEN] is False


def test_verify_numbers_ESXi混進來_紅(conn, monkeypatch):
    _fake_latest(monkeypatch, _mixed())
    real = v2_onboard.pending

    def _bad(c):
        p = real(c)
        p["results"].append({"ip": "10.99.70.41", "tab": "esxi", "status": "not_onboardable"})
        return p
    monkeypatch.setattr(v2_onboard, "pending", _bad)
    assert _vn_run(conn)[OTHER] is False


# ===== U113-F1（天條）：VMware 被人工搬到儲存／網路／大型主機也不出現；F2：逐頁簽獨立對帳 =====

PER_TAB = "8 顆按鈕逐顆 = 收集分派原始該頁簽未收到資料的位址數（獨立重算，不經待納管清單）"
NO_VMW = "清單內沒有 VMware 類的列（ESXi／vCenter，不論被搬到哪個頁簽）"
VMW_OS = {"ESXi": "VMware ESXi 8.0", "vCenter": "VMware vCenter Server Appliance 8.0"}


def _vmw_moved(conn):
    """登記是 ESXi／vCenter，人工把收集分派頁簽搬到儲存／網路／大型主機（kind 也跟著變，指路不是 esxi）。"""
    rows = [_res("10.99.70.1", "ssh")]
    n = 0
    for name, os_ in VMW_OS.items():
        for tab, kind, guide in (("storage", "storage", STORAGE_GUIDE), ("network", "network", NETWORK_GUIDE),
                                 ("mainframe", "appliance", IBMI_GUIDE)):
            n += 1
            ip, sn = f"10.99.72.{n}", f"V-{n}"
            db.insert_hardware(conn, asset_serial=sn, hostname=f"{name.lower()}{n}", ip=ip, os=os_, asset_status="使用中")
            rows.append(_res(ip, tab, status="not_onboardable", not_onboardable_kind=kind, guide=guide, asset_serial=sn))
    # 審查者實測那種：頁簽是儲存、但 kind／指路還是 esxi
    rows.append(_res("10.99.72.90", "storage", status="not_onboardable", not_onboardable_kind="esxi",
                     guide={"kind": "esxi", **(cd._NOK_GUIDE.get("esxi") or {})}))
    rows.append(_res("10.99.72.91", "network", status="not_onboardable", not_onboardable_kind="network",
                     guide={"kind": "esxi"}))
    conn.commit()
    return rows


def test_F1_ESXi_vCenter人工搬到儲存網路大型主機_都不列_台數不含(conn, monkeypatch):
    _fake_latest(monkeypatch, _vmw_moved(conn))
    p = v2_onboard.pending(conn)
    assert [r["ip"] for r in p["results"]] == ["10.99.70.1"]
    assert p["counts"]["by_tab"] == {"ssh": 1, "winrm": 0, "agent": 0, "ocp": 0, "mainframe": 0, "storage": 0, "network": 0, "suspect": 0}


def test_F1_VMware判斷例外_當成VMware不列(conn, monkeypatch):
    db.insert_hardware(conn, asset_serial="S-9", hostname="sto9", ip="10.99.72.99", os="NetApp ONTAP 9.8", asset_status="使用中")
    conn.commit()
    _fake_latest(monkeypatch, [_res("10.99.70.1", "ssh"),
                               _res("10.99.72.99", "storage", status="not_onboardable", not_onboardable_kind="storage",
                                    guide=STORAGE_GUIDE, asset_serial="S-9")])

    def _boom(a):
        raise RuntimeError("大類規則讀不到")
    monkeypatch.setattr(oe, "is_vmware_platform", _boom)
    ips = [r["ip"] for r in v2_onboard.pending(conn)["results"]]
    assert "10.99.72.99" not in ips


def test_F1_一般儲存與VM客體照列(conn, monkeypatch):
    """排除只針對 VMware 平台本身；跑在 VMware 上的 Linux 客體（型號 VMware Virtual Platform）、一般儲存照列。"""
    db.insert_hardware(conn, asset_serial="G-1", hostname="web9", ip="10.99.72.81", os=RHEL,
                       device_model="VMware Virtual Platform", asset_status="使用中")
    db.insert_hardware(conn, asset_serial="S-1", hostname="sto1", ip="10.99.72.82", os="NetApp ONTAP 9.8", asset_status="使用中")
    conn.commit()
    _fake_latest(monkeypatch, [_res("10.99.72.81", "ssh", asset_serial="G-1"),
                               _res("10.99.72.82", "storage", status="not_onboardable", not_onboardable_kind="storage",
                                    guide=STORAGE_GUIDE, asset_serial="S-1")])
    assert sorted(r["ip"] for r in v2_onboard.pending(conn)["results"]) == ["10.99.72.81", "10.99.72.82"]


def test_F1F2_verify_numbers_VMware搬家_正例全綠(conn, monkeypatch):
    _fake_latest(monkeypatch, _vmw_moved(conn) + _mixed()[1:])
    ok = _vn_run(conn)
    for k in (SEVEN, TOTAL, OTHER, PEND, PER_TAB, NO_VMW):
        assert ok.get(k) is True, (k, ok)


def test_F1_verify_numbers_VMware混進清單_紅(conn, monkeypatch):
    _fake_latest(monkeypatch, _vmw_moved(conn))
    real = v2_onboard.pending

    def _bad(c):
        p = real(c)
        p["results"].append({"ip": "10.99.72.1", "tab": "storage", "status": "not_onboardable", "not_onboardable_kind": "storage"})
        p["counts"]["by_tab"]["storage"] += 1
        return p
    monkeypatch.setattr(v2_onboard, "pending", _bad)
    assert _vn_run(conn)[NO_VMW] is False


def test_F2_審查者反例_SSH列連數字一起改歸儲存_紅(conn, monkeypatch):
    """列、by_tab、counts 三者一致地把一台 SSH 改歸儲存——只比合計會全綠，逐頁簽獨立比對要紅。"""
    _fake_latest(monkeypatch, _mixed())
    real = v2_onboard.pending

    def _bad(c):
        p = real(c)
        for r in p["results"]:
            if r["ip"] == "10.99.70.1":
                r["tab"] = "storage"
        p["counts"]["by_tab"]["ssh"] -= 1
        p["counts"]["by_tab"]["storage"] += 1
        p["counts"]["pending"] -= 1
        return p
    monkeypatch.setattr(v2_onboard, "pending", _bad)
    ok = _vn_run(conn)
    assert ok[TOTAL] is True and ok[SEVEN] is True and ok[PEND] is True, "這個反例本來就騙得過合計"
    assert ok[PER_TAB] is False


def test_F2_逐頁簽對帳_OCP改歸算對(conn, monkeypatch):
    """三條路的列被 OcpIndex 判成 OpenShift 節點→原始那邊也改歸 OCP，逐頁簽仍綠。"""
    db.insert_hardware(conn, asset_serial="O-1", hostname="ocp-worker1", ip="10.99.72.71",
                       os="Red Hat Enterprise Linux CoreOS 4.14", asset_status="使用中")
    conn.commit()
    _fake_latest(monkeypatch, _mixed() + [_res("10.99.72.71", "ssh", asset_serial="O-1")])
    p = v2_onboard.pending(conn)
    assert {r["ip"]: r["tab"] for r in p["results"]}["10.99.72.71"] == "ocp"
    ok = _vn_run(conn)
    assert ok[PER_TAB] is True and ok[TOTAL] is True, ok


# ===== W-AGY-BE（Antigravity 檢核）：VMware 排除跟收集端同口徑（含退役）＋vCenter 名單；名單取不到不清空也不放行 =====

def _vc(conn, esxi_host):
    import json
    conn.execute("INSERT INTO source_record (source, payload) VALUES ('vcenter', ?)",
                 (json.dumps({"vm_name": "x", "esxi_host": esxi_host}),))
    conn.commit()


def _pips(conn):
    return sorted(r["ip"] for r in v2_onboard.pending(conn)["results"])


def test_AGY_同位址退役ESXi加現役Linux_不列(conn, monkeypatch):
    db.insert_hardware(conn, asset_serial="E-OLD", hostname="esx-old", ip="10.99.73.1", os="VMware ESXi 7.0", asset_status="報廢")
    db.insert_hardware(conn, asset_serial="L-NEW", hostname="lnx-new", ip="10.99.73.1", os=RHEL, asset_status="使用中")
    conn.commit()
    _fake_latest(monkeypatch, [_res("10.99.70.1", "ssh"), _res("10.99.73.1", "ssh", asset_serial="L-NEW")])
    assert _pips(conn) == ["10.99.70.1"]
    assert cd._vmware_history(conn, "10.99.73.1") is True, "跟收集端同口徑"


@pytest.mark.parametrize("tab,kind,guide", [("ssh", None, None), ("storage", "storage", STORAGE_GUIDE),
                                            ("network", "network", NETWORK_GUIDE), ("mainframe", "appliance", IBMI_GUIDE)])
def test_AGY_OS空白但主機名在vCenter名單_搬到各頁簽都不列(conn, monkeypatch, tab, kind, guide):
    db.insert_hardware(conn, asset_serial="N-1", hostname="esx-n1.example.local", ip="10.99.73.11", os=None, asset_status="使用中")
    conn.commit()
    _vc(conn, "ESX-N1.example.local")
    kw = {"asset_serial": "N-1"}
    if kind:
        kw.update(status="not_onboardable", not_onboardable_kind=kind, guide=guide)
    _fake_latest(monkeypatch, [_res("10.99.70.1", "ssh"), _res("10.99.73.11", tab, **kw)])
    assert _pips(conn) == ["10.99.70.1"]


def test_AGY_位址在vCenter名單_沒登記也不列(conn, monkeypatch):
    _vc(conn, "10.99.73.21")
    _fake_latest(monkeypatch, [_res("10.99.70.1", "ssh"), _res("10.99.73.21", "ssh", hostname="whatever")])
    assert _pips(conn) == ["10.99.70.1"]


def test_AGY_F1_一格兩位址_第二個在名單_兩個都不列(conn, monkeypatch):
    db.insert_hardware(conn, asset_serial="M-1", hostname="dual-m1", ip="10.99.98.7, 10.99.98.200", os=None, asset_status="使用中")
    conn.commit()
    _vc(conn, "10.99.98.200")
    _fake_latest(monkeypatch, [_res("10.99.70.1", "ssh"), _res("10.99.98.7", "ssh", asset_serial="M-1"),
                               _res("10.99.98.200", "ssh", asset_serial="M-1")])
    assert _pips(conn) == ["10.99.70.1"]


def test_AGY_F1_一格兩位址_都不在名單_照列(conn, monkeypatch):
    db.insert_hardware(conn, asset_serial="M-2", hostname="dual-m2", ip="10.99.98.8, 10.99.98.201", os=RHEL, asset_status="使用中")
    conn.commit()
    _vc(conn, "10.99.98.250")
    _fake_latest(monkeypatch, [_res("10.99.98.8", "ssh", asset_serial="M-2"), _res("10.99.98.201", "ssh", asset_serial="M-2")])
    assert _pips(conn) == ["10.99.98.201", "10.99.98.8"]


def test_AGY_收集結果的主機名在名單_不列(conn, monkeypatch):
    _vc(conn, "esx-r9")
    _fake_latest(monkeypatch, [_res("10.99.70.1", "ssh"), _res("10.99.73.22", "ssh", hostname="ESX-R9.corp.example")])
    assert _pips(conn) == ["10.99.70.1"]


@pytest.mark.parametrize("model,os_", [("VMware Virtual Platform", RHEL), ("VMware7,1", "Microsoft Windows Server 2019"),
                                       ("VMware, Inc. VMware Virtual Platform", "Red Hat Enterprise Linux 9.2")])
def test_AGY_客體VM型號含VMware_照列可勾(conn, monkeypatch, model, os_):
    _vc(conn, "esx-other")
    db.insert_hardware(conn, asset_serial="G-1", hostname="app-g1", ip="10.99.73.31", os=os_, device_model=model,
                       asset_status="使用中")
    conn.commit()
    _fake_latest(monkeypatch, [_res("10.99.73.31", "ssh", asset_serial="G-1", hostname="app-g1")])
    rows = v2_onboard.pending(conn)["results"]
    assert [r["ip"] for r in rows] == ["10.99.73.31"] and rows[0]["tab"] == "ssh"


def test_AGY_名單查詢丟例外_整頁報錯_不清空也不放行(conn, monkeypatch):
    _fake_latest(monkeypatch, [_res("10.99.70.1", "ssh")])

    def _boom(c):
        raise RuntimeError("vCenter 名單讀取失敗")
    monkeypatch.setattr(oe, "esxi_host_names", _boom)
    with pytest.raises(RuntimeError):
        v2_onboard.pending(conn)


def test_AGY_沒有source_record表_當沒有名單證據(conn, monkeypatch):
    conn.execute("DROP TABLE source_record")
    conn.commit()
    _fake_latest(monkeypatch, [_res("10.99.70.1", "ssh")])
    assert _pips(conn) == ["10.99.70.1"]


# ===== 後端把關：儲存／網路／AS400 每個登入入口都拒絕 =====

def _dispatch_row(c, ip, kind):
    rid = c.execute("INSERT INTO collect_dispatch_run (trigger, status, target_count) VALUES ('manual','ok',1)").lastrowid
    c.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, open_ports, route, status, registered, message, "
              "not_onboardable_kind) VALUES (?,?,1,'22','ssh','not_onboardable',0,'設備',?)", (rid, ip, kind))
    c.commit()


@pytest.mark.parametrize("kind", ["storage", "network", "appliance"])
def test_登入前判定_收集分派判成設備_三平台都拒(conn, kind):
    ip = "10.99.72.1"
    _dispatch_row(conn, ip, kind)
    for plat in ("linux", "aix", "windows"):
        why = oe.platform_refusal(conn, ip, ip, plat)
        assert why and "另有納管方式" in why, (plat, why)
    assert win_onboard.refusal(conn, ip, None), "Windows 納管（onboard_one 內那道）同一支"


@pytest.mark.parametrize("os_", ["NetApp ONTAP 9.8", "Cisco IOS 15.2", "OS/400 V7R3"])
def test_登入前判定_登記是設備或AS400_拒(conn, os_):
    ip = "10.99.72.2"
    db.insert_hardware(conn, asset_serial="D-1", hostname="dev01", ip=ip, os=os_, asset_status="使用中")
    conn.commit()
    why = oe.platform_refusal(conn, ip, ip, "linux")
    assert why, os_


from test_v2_port_b23_review4 import env  # noqa: E402,F401  (fixture：假 onboard／revoke／win，記每一次連線)


@pytest.mark.parametrize("kind", ["storage", "network"])
def test_端點_設備列每個納管入口零次連線(env, kind):
    client, tried, tmp = env
    ip = "10.99.0.41"
    c = db.get_connection(Path(tmp) / "t.db")
    _dispatch_row(c, ip, kind)
    c.close()
    r = client.post("/api/onboard", json={"ip": ip, "platform": "linux", "username": "root", "password": "x1x"})
    assert r.status_code == 400 and "另有納管方式" in r.text, r.text
    pv = client.post("/api/onboard/preview", json={"ip": ip, "platform": "linux"})
    assert "另有納管方式" in pv.text, pv.text
    bp = client.post("/api/onboard/batch-probe", json={"ips": [ip], "username": "root", "passwords": ["x1x"]}).json()
    assert "另有納管方式" in bp["results"][0]["error"]
    pc = client.post("/api/onboard/precheck", json={"ips": [ip], "username": "root", "password": "x1x"}).json()
    assert pc["results"][0]["onboardable"] is False
    assert tried == [], tried


def test_批次與自動納管都走同一支登入前判定():
    """批次納管（啟動＋每台登入前）、排程／一鍵批次自動納管都呼叫 platform_refusal——只讀確認，不改。"""
    be = ROOT / "APP" / "asset-module" / "backend"
    # W-U136：分堆時 E2 那堆多一次（未登記但 2-1 判 VMware 的，原因先講 VMware）＝3
    assert (be / "batch_onboard_service.py").read_text(encoding="utf-8").count("platform_refusal(") == 3
    assert "platform_refusal(" in (be / "auto_onboard.py").read_text(encoding="utf-8")
