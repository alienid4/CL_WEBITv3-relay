"""U108：看得出是設備的不列進 6.1「待納管 › SSH 收集」，判不出來的不叫人去納管。

起因（2026-12-16 使用者在正式機 6.1 看到）：兩台業務系統＝「儲存設備」、開 22 的位址被列在 SSH 收集，
原因欄寫「22 通、這台還沒納管——未用 … 試登入…請對這台執行納管」——叫人去對儲存設備建帳號。

這裡驗：
  A1 業務系統全部是設備類 → 歸儲存／網路設備頁簽、不試連；混著一般系統、包含比對 → 照舊
  A2 機型依作業系統大類規則判成儲存／網路 → 同上；作業系統登記成伺服器的不改判
  優先順序：人工搬移分類 > VMware 天條／VMware 歷史 > OCP > A1／A2
  B  沒納管、作業系統判不出是伺服器 → 原因欄不寫「請對這台執行納管」；Linux 照舊
  C  舊批次存下來的列，讀取時（latest_run／6.1 pending）一樣歸對；各頁簽加總＝列數
  設定檔缺那一段／格式壞掉 → 當沒有設備類業務系統（不擋、不炸）
全部用 10.99.x 與虛構名稱；連到目標主機的入口都換成「一呼叫就記下來」的替身。
"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import fleet_cache  # noqa: E402
import manage_state  # noqa: E402
import onboard_eligibility as oe  # noqa: E402
import os_class  # noqa: E402
import os_override  # noqa: E402
import ssh_mux  # noqa: E402
import v2_onboard  # noqa: E402

REAL_SSH_GATE = True  # 驗的是「沒納管不試」那條之後的講法，不要被 conftest 打開

OLD_NEXT = cd.GATED_NEXT_ONBOARD


@pytest.fixture
def trap(monkeypatch):
    calls = []
    real_run = subprocess.run

    def _uname(host, *a, **k):
        calls.append(("probe_uname", host))
        return "Linux"

    def _collect(host, *a, **k):
        calls.append(("probe_collect", host))
        return False, "Permission denied"

    def _mux(argv, host, *a, **k):
        calls.append(("ssh_mux.run", host))
        raise AssertionError("不該走到 ssh_mux.run")

    def _sub(argv, *a, **k):
        if isinstance(argv, (list, tuple)) and argv and str(argv[0]).lower().endswith(("ssh", "ssh.exe")):
            calls.append(("subprocess ssh", " ".join(map(str, argv[-2:]))))
            raise AssertionError("不該用 subprocess 發 ssh")
        return real_run(argv, *a, **k)

    monkeypatch.setattr(manage_state, "probe_uname", _uname)
    monkeypatch.setattr(manage_state, "probe_collect", _collect)
    monkeypatch.setattr(ssh_mux, "run", _mux)
    monkeypatch.setattr(subprocess, "run", _sub)
    monkeypatch.setattr(manage_state, "local_ips", lambda: {"127.0.0.1", "localhost", "10.99.50.1"})
    monkeypatch.setattr(fleet_cache, "enabled", lambda: False)   # 讀取結果每次現算（設定改了要立刻看得到）
    return calls


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    c.execute("INSERT INTO business_system (api_id, name) VALUES ('Z-STO', '儲存設備')")
    c.execute("INSERT INTO business_system (api_id, name) VALUES ('Z-NET', '網路設備')")
    c.execute("INSERT INTO business_system (api_id, name) VALUES ('Z-APP', '示範交易系統')")
    c.execute("INSERT INTO business_system (api_id, name) VALUES ('Z-MON', '儲存設備監控主機')")
    c.commit()
    yield c
    c.close()


def _seed(conn, ip, serial, *, host=None, os=None, model=None, api=None, status="使用中", purpose=None):
    db.insert_hardware(conn, asset_serial=serial, ip=ip, hostname=host or ("demo-" + serial.lower()),
                       os=os, device_model=model, api_id=api, environment="正式", asset_status=status,
                       asset_purpose=purpose)


def _run(conn, *ips):
    out = cd.run_dispatch(conn, "\n".join(ips), prober=lambda _ip: [22], ttl_prober=lambda _ip: None, gap_seconds=0)
    return {r["ip"]: r for r in out["results"]}


def _view(conn):
    d = cd.latest_run(conn)
    return d, {r["ip"]: r for r in d["results"]}


# ---------- A1 業務系統 ----------

def test_A1_業務系統全為儲存設備_歸儲存_不試連_不叫人納管(conn, trap):
    _seed(conn, "10.99.60.1", "S-1", api="Z-STO", host="demo-sp01")
    _seed(conn, "10.99.60.1", "S-1b", api="Z-STO", host="demo-sp01")      # 同一台兩筆登記、兩筆都是儲存
    r = _run(conn, "10.99.60.1")["10.99.60.1"]
    assert trap == []
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and r["not_onboardable_kind"] == "storage"
    assert "依據：業務系統為「儲存設備」" in r["message"]
    assert "請對這台執行納管" not in r["message"]
    _, by = _view(conn)
    assert by["10.99.60.1"]["tab"] == cd.TAB_STORAGE
    assert trap == []


def test_A1_業務系統全為網路設備_歸網路設備(conn, trap):
    _seed(conn, "10.99.60.2", "N-1", api="Z-NET")
    r = _run(conn, "10.99.60.2")["10.99.60.2"]
    assert trap == []
    assert r["not_onboardable_kind"] == "network"
    _, by = _view(conn)
    assert by["10.99.60.2"]["tab"] == cd.TAB_NETWORK


def test_A1_業務系統混著一般系統_照舊不擋(conn, trap):
    _seed(conn, "10.99.60.3", "M-1", api="Z-STO", host="demo-mix")
    _seed(conn, "10.99.60.3", "M-2", api="Z-APP", host="demo-mix")
    r = _run(conn, "10.99.60.3")["10.99.60.3"]
    assert trap == []                                   # 沒納管本來就不試（U106）
    assert r["status"] == cd.STATUS_NEEDS_CREDENTIAL and r["not_onboardable_kind"] is None
    _, by = _view(conn)
    assert by["10.99.60.3"]["tab"] == cd.TAB_SSH


def test_A1_完整名稱相等才算_包含比對不擋(conn, trap):
    _seed(conn, "10.99.60.4", "W-1", api="Z-MON")       # 「儲存設備監控主機」是一般伺服器
    r = _run(conn, "10.99.60.4")["10.99.60.4"]
    assert r["status"] == cd.STATUS_NEEDS_CREDENTIAL
    _, by = _view(conn)
    assert by["10.99.60.4"]["tab"] == cd.TAB_SSH


def test_A1_作業系統登記成伺服器_不改判_照舊請人納管(conn, trap):
    _seed(conn, "10.99.60.5", "L-1", api="Z-STO", os="Red Hat Enterprise Linux 8")
    r = _run(conn, "10.99.60.5")["10.99.60.5"]
    assert trap == []
    assert r["status"] == cd.STATUS_NEEDS_CREDENTIAL
    # U109：照舊請人納管，句尾再補「業務系統全是設備類」的提醒（頁簽與狀態不變）
    assert r["message"].endswith(OLD_NEXT + "。業務系統為「儲存設備」" + cd.GATED_BIZ_HINT_TAIL)


# ---------- A2 機型 ----------

def test_A2_機型是儲存設備_歸儲存(conn, trap):
    _seed(conn, "10.99.61.1", "P-1", model="HPE 3PAR Service Processor")
    r = _run(conn, "10.99.61.1")["10.99.61.1"]
    assert trap == []
    assert r["not_onboardable_kind"] == "storage" and "依據：機型「HPE 3PAR Service Processor」" in r["message"]


def test_A2_機型是網路設備_歸網路設備(conn, trap):
    _seed(conn, "10.99.61.2", "P-2", model="Cisco Catalyst 9300")
    r = _run(conn, "10.99.61.2")["10.99.61.2"]
    assert trap == []
    assert r["not_onboardable_kind"] == "network"


def test_A2_judge_for_asset_沒指定device_其他呼叫點行為不變():
    a = {"ip": "10.99.61.3", "device_model": "HPE 3PAR Service Processor", "os": None}
    assert oe.judge_for_asset(None, a, esxi_names=frozenset()) is None
    got = oe.judge_for_asset(None, a, esxi_names=frozenset(), device=True)
    assert got and got[0] == "storage"


# ---------- 優先順序 ----------

def test_人工搬移成SSH_放行_照舊請人納管(conn, trap):
    _seed(conn, "10.99.62.1", "O-1", api="Z-STO", host="demo-ov1")
    os_override.set_override(conn, "demo-ov1", "10.99.62.1", "O-1", cd.os_type_for_tab(cd.TAB_SSH), None, "測試", "tester")
    conn.commit()
    r = _run(conn, "10.99.62.1")["10.99.62.1"]
    assert trap == []
    assert r["status"] == cd.STATUS_NEEDS_CREDENTIAL and r["not_onboardable_kind"] is None
    assert r["message"].endswith(OLD_NEXT)
    _, by = _view(conn)
    assert by["10.99.62.1"]["tab"] == cd.TAB_SSH and by["10.99.62.1"]["message"].endswith(OLD_NEXT)


def test_VMware優先_機型是ESXi_業務系統是儲存_仍判ESXi(conn, trap):
    _seed(conn, "10.99.62.2", "V-1", api="Z-STO", model="Dell ESXi host")
    r = _run(conn, "10.99.62.2")["10.99.62.2"]
    assert r["not_onboardable_kind"] == "esxi"


def test_VMware歷史優先_退役那筆是ESXi(conn, trap):
    _seed(conn, "10.99.62.3", "V-2", api="Z-STO", host="demo-new")
    _seed(conn, "10.99.62.3", "V-2old", host="demo-old", os="VMware ESXi 7.0", status="報廢")
    r = _run(conn, "10.99.62.3")["10.99.62.3"]
    assert r["not_onboardable_kind"] == "esxi"


def test_OCP優先_主機名稱有OCP字樣_業務系統是儲存_仍判OCP(conn, trap):
    _seed(conn, "10.99.62.4", "C-1", api="Z-STO", host="worker01.ocp.demo.local")
    r = _run(conn, "10.99.62.4")["10.99.62.4"]
    assert r["not_onboardable_kind"] == "immutable"


def test_OCP優先_同一台其他登記寫明是OCP節點(conn, trap):
    # 這筆登記沒填作業系統、業務系統是儲存（A1 會成立）；同一台另一筆登記用途寫明是 OCP 節點 → OCP 優先
    #（機型是儲存的那種，既有規則 purpose_overridable 本來就不讓用途改判成 OCP，不在這裡驗）
    _seed(conn, "10.99.62.5", "C-2", api="Z-STO", host="demo-node5")
    _seed(conn, "10.99.62.5", "C-2b", host="demo-node5", os="Red Hat Enterprise Linux 8",
          purpose="OCP 4.12 demo Master01")
    r = _run(conn, "10.99.62.5")["10.99.62.5"]
    assert r["not_onboardable_kind"] == "immutable"


# ---------- B 判不出來的不叫人納管 ----------

def test_B_作業系統沒登記_原因欄不叫人納管(conn, trap):
    _seed(conn, "10.99.63.1", "U-1")
    r = _run(conn, "10.99.63.1")["10.99.63.1"]
    assert trap == []
    assert r["status"] == cd.STATUS_NEEDS_CREDENTIAL
    assert "請對這台執行納管" not in r["message"]
    assert "作業系統沒登記" in r["message"] and cd.GATED_NEXT_UNKNOWN in r["message"]
    assert r["message"].startswith(cd.GATED_HEAD)


def test_B_沒有資產登記_原因欄不叫人納管(conn, trap):
    r = _run(conn, "10.99.63.2")["10.99.63.2"]
    assert trap == []
    assert "請對這台執行納管" not in r["message"] and "沒有資產登記" in r["message"]


def test_B_Linux_照舊原句(conn, trap):
    _seed(conn, "10.99.63.3", "U-3", os="Rocky Linux 9")
    r = _run(conn, "10.99.63.3")["10.99.63.3"]
    assert trap == []
    assert r["message"].endswith(OLD_NEXT)


def test_B_AIX_照舊原句(conn, trap):
    _seed(conn, "10.99.63.4", "U-4", os="AIX 7.2")
    r = _run(conn, "10.99.63.4")["10.99.63.4"]
    assert trap == []
    assert r["message"].endswith(OLD_NEXT)


# ---------- C 舊紀錄補歸類、同一把尺 ----------

def _old_run(conn, monkeypatch, *ips):
    """模擬 U108 之前跑的那一輪：不看業務系統／機型，原因欄是舊句。"""
    with monkeypatch.context() as m:
        m.setattr(oe, "device_evidence", lambda *a, **k: None)
        out = _run(conn, *ips)
    for ip, r in out.items():
        if r["status"] == cd.STATUS_NEEDS_CREDENTIAL:
            head = r["message"].split("。", 1)[0]
            conn.execute("UPDATE collect_dispatch_result SET message = ? WHERE ip = ?", (f"{head}。{OLD_NEXT}", ip))
    conn.commit()
    return out


def test_C_舊批次_待佈身分_依新證據讀成設備頁簽(conn, trap, monkeypatch):
    _seed(conn, "10.99.64.1", "R-1", api="Z-STO")
    _seed(conn, "10.99.64.2", "R-2", model="Cisco Catalyst 9300")
    _seed(conn, "10.99.64.3", "R-3")                                     # 作業系統沒登記、沒有設備證據
    _seed(conn, "10.99.64.4", "R-4", os="Red Hat Enterprise Linux 8")
    old = _old_run(conn, monkeypatch, "10.99.64.1", "10.99.64.2", "10.99.64.3", "10.99.64.4")
    assert all(r["status"] == cd.STATUS_NEEDS_CREDENTIAL for r in old.values())
    stored = {r[0]: r[1] for r in conn.execute("SELECT ip, message FROM collect_dispatch_result")}
    assert all(m.endswith(OLD_NEXT) for m in stored.values())
    d, by = _view(conn)
    assert by["10.99.64.1"]["tab"] == cd.TAB_STORAGE and by["10.99.64.1"]["not_onboardable_kind"] == "storage"
    assert by["10.99.64.2"]["tab"] == cd.TAB_NETWORK
    assert by["10.99.64.3"]["tab"] == cd.TAB_SSH
    assert "請對這台執行納管" not in by["10.99.64.3"]["message"] and "作業系統沒登記" in by["10.99.64.3"]["message"]
    assert by["10.99.64.4"]["tab"] == cd.TAB_SSH and by["10.99.64.4"]["message"].endswith(OLD_NEXT)
    # 只在讀取時改，不改存著的結果
    assert {r[0]: r[1] for r in conn.execute("SELECT ip, message FROM collect_dispatch_result")} == stored
    assert sum(d["by_tab"].values()) == len(d["results"])
    assert trap == []


def test_C_6點1待納管_跟收集結果同一個結論_頁簽數字等於下鑽列數(conn, trap, monkeypatch):
    _seed(conn, "10.99.65.1", "Q-1", api="Z-STO")
    _seed(conn, "10.99.65.2", "Q-2", api="Z-NET")
    _seed(conn, "10.99.65.3", "Q-3")
    _seed(conn, "10.99.65.4", "Q-4", os="Red Hat Enterprise Linux 9")
    _old_run(conn, monkeypatch, "10.99.65.1", "10.99.65.2", "10.99.65.3", "10.99.65.4")
    p = v2_onboard.pending(conn)
    ips_ssh = {r["ip"] for r in p["results"] if r["tab"] == cd.TAB_SSH}
    assert ips_ssh == {"10.99.65.3", "10.99.65.4"}            # 設備兩台不在 SSH 收集
    for t, n in p["counts"]["by_tab"].items():
        assert n == sum(1 for r in p["results"] if r["tab"] == t), t
    by = {r["ip"]: r for r in p["results"]}
    assert "請對這台執行納管" not in by["10.99.65.3"]["message"]
    d, _ = _view(conn)
    assert sum(d["by_tab"].values()) == len(d["results"])
    assert d["by_tab"][cd.TAB_SSH] == p["counts"]["by_tab"][cd.TAB_SSH]


def test_C_舊批次_人工搬移成SSH的不重判(conn, trap, monkeypatch):
    _seed(conn, "10.99.65.5", "Q-5", api="Z-STO", host="demo-ov5")
    _old_run(conn, monkeypatch, "10.99.65.5")
    os_override.set_override(conn, "demo-ov5", "10.99.65.5", "Q-5", cd.os_type_for_tab(cd.TAB_SSH), None, "測試", "tester")
    conn.commit()
    _, by = _view(conn)
    assert by["10.99.65.5"]["tab"] == cd.TAB_SSH and by["10.99.65.5"]["message"].endswith(OLD_NEXT)


# ---------- 設定檔 ----------

def _rules_with(device_biz, *, drop=False):
    import copy
    cfg = copy.deepcopy(os_class.load_rules())
    ag = cfg.setdefault("adopt_groups", {})
    if drop:
        ag.pop("device_biz", None)
    else:
        ag["device_biz"] = device_biz
    return cfg


def test_設定預設值_儲存設備與網路設備():
    r = oe.device_biz_rules()
    assert r == {"storage": frozenset({"儲存設備"}), "network": frozenset({"網路設備"})}


@pytest.mark.parametrize("bad", [None, "儲存設備", {"storage": "儲存設備"}, {"storage": [1, None, ""]}, ["儲存設備"]])
def test_設定缺那一段或格式壞掉_當沒有設備類業務系統_不擋不炸(conn, trap, monkeypatch, bad):
    cfg = _rules_with(bad, drop=bad is None)
    monkeypatch.setattr(os_class, "load_rules", lambda: cfg)
    assert oe.device_biz_rules() == {}
    _seed(conn, "10.99.66.1", "K-1", api="Z-STO")
    r = _run(conn, "10.99.66.1")["10.99.66.1"]
    assert r["status"] == cd.STATUS_NEEDS_CREDENTIAL and r["not_onboardable_kind"] is None
    assert trap == []


def test_設定讀不到_回空不丟例外(monkeypatch):
    def _boom():
        raise ValueError("壞掉的設定檔")
    monkeypatch.setattr(os_class, "load_rules", _boom)
    assert oe.device_biz_rules() == {}


def test_設定清空那一段_回到改前結果(conn, trap, monkeypatch):
    _seed(conn, "10.99.66.2", "K-2", api="Z-STO")
    cfg = _rules_with({"storage": [], "network": []})
    monkeypatch.setattr(os_class, "load_rules", lambda: cfg)
    r = _run(conn, "10.99.66.2")["10.99.66.2"]
    assert r["status"] == cd.STATUS_NEEDS_CREDENTIAL


def test_業務系統兩種設備混著_仍算設備_歸其他設備(conn, trap):
    _seed(conn, "10.99.66.3", "K-3", api="Z-STO", host="demo-k3")
    _seed(conn, "10.99.66.3", "K-3b", api="Z-NET", host="demo-k3")
    r = _run(conn, "10.99.66.3")["10.99.66.3"]
    assert trap == []
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and r["not_onboardable_kind"] == "appliance"
