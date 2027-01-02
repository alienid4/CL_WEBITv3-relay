"""U95（2.117.0）：6.1 待納管把 OpenShift 節點獨立成「OCP 收集」一類；單台納管等登入入口擋 OCP。

判定一律是 onboard_eligibility.OcpIndex.ip_ocp（帶人工指定；跟 2.1「OCP 節點」標籤、批次自動納管排除同一支）。
守五件事：
1. OCP 節點進 OCP 收集、不進 SSH／WinRM／Push Agent 的數字；各類加總＝待納管總數（加總＝下鑽）。
2. 收集分派已經歸 OCP 頁簽的列也列進 OCP 收集（以前從待納管消失）。
3. 單台納管、Windows 納管、批次試密碼、預檢：OCP 節點（含證據只在同一台其他登記上）零次連線，訊息講「請到叢集頁看」。
4. 人工指定成 Linux：待納管、批次分類、單台登入前判定三處一致（都是同一支函式）。
5. VMware 天條不受影響（有 VMware 跡象就不是 OCP，照原本 VMware 的路走）。
全部假資料（10.99.x、demo-sit）。"""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "asset_module"))
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import batch_onboard_service as bos  # noqa: E402
import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import onboard_eligibility as oe  # noqa: E402
import os_override  # noqa: E402
import pipeline  # noqa: E402
import v2_onboard  # noqa: E402
import win_onboard  # noqa: E402

RHEL = "Red Hat Enterprise Linux 8 (64-bit)"
WIN = "Windows Server 2016 Standard"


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


@pytest.fixture()
def hostname_mode(conn):
    """主機名口徑（同名＝同一台）：證據寫在同一台「沒有 IP 的那筆」登記時才看得到是同一台。"""
    import machine_identity
    conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('machine_key_mode', 'hostname')")
    conn.commit()
    machine_identity.refresh(conn)
    yield
    conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('machine_key_mode', 'legacy')")
    conn.commit()
    machine_identity.refresh(conn)


def _hw(c, serial, host, ip, os_, purpose=None, status="使用中", env="測試"):   # 測試環境：批次分類才不因「正式」擋
    db.insert_hardware(c, asset_serial=serial, hostname=host, ip=ip, os=os_, asset_purpose=purpose,
                       asset_status=status, environment=env)


def _res(ip, tab, status="needs_credential", serial=None, host=None, message="22 通，但收集帳號進不去"):
    route = {"ssh": "ssh", "winrm": "winrm", "agent": "agent"}.get(tab, "ssh")
    return {"ip": ip, "tab": tab, "status": status, "route": route, "asset_serial": serial, "hostname": host,
            "message": message, "open_ports": "22", "collected_at": "2026-12-15 10:00:00"}


def _fake_latest(monkeypatch, results):
    payload = {"results": results, "actionable_tabs": list(cd.ACTIONABLE_TABS), "tab_label": dict(cd.TAB_LABEL),
               "merged": None, "run": {"finished_at": "2026-12-15 10:00:00"}}
    monkeypatch.setattr(cd, "latest_run", lambda c, run_id=None: payload)


def _by_tab(p):
    out = {}
    for r in p["results"]:
        out.setdefault(r["tab"], []).append(r["ip"])
    return out


# ===== 1. 待納管：OCP 獨立一類，加總＝總數 =====

def test_OCP節點進OCP收集_不進SSH與WinRM_加總等於總數(conn, monkeypatch):
    _hw(conn, "O-1", "node-w1", "10.99.60.1", RHEL, "OCP 4.12 demo-sit Worker01")       # 用途寫 OCP 節點
    _hw(conn, "O-2", "node-w2", "10.99.60.2", "Red Hat Enterprise Linux CoreOS")         # 登記 OS 是 CoreOS
    _hw(conn, "O-3", "node-i3", "10.99.60.3", WIN, "OCP 4.12 demo-sit Infra01")           # 一台寫成 Windows 的 OCP 節點
    _hw(conn, "L-1", "web01", "10.99.60.11", RHEL, "一般主機")
    _hw(conn, "L-2", "jump01", "10.99.60.12", RHEL, "OCP Bastion (demo-sit)")              # 周邊主機不是節點
    conn.commit()
    _fake_latest(monkeypatch, [
        _res("10.99.60.1", "ssh", serial="O-1"), _res("10.99.60.2", "ssh", serial="O-2"),
        _res("10.99.60.3", "winrm", serial="O-3"), _res("10.99.60.11", "ssh", serial="L-1"),
        _res("10.99.60.12", "ssh", serial="L-2"), _res("10.99.60.13", "agent", status="needs_agent"),
        _res("10.99.60.14", "ssh", status="collected"),                       # 已收到：不在待納管
        _res("10.99.60.15", "storage", status="not_onboardable"),             # 儲存：不在待納管總數（U113 起列在「儲存設備」另一份清單）
    ])
    p = v2_onboard.pending(conn)
    t = _by_tab(p)
    assert sorted(t["ocp"]) == ["10.99.60.1", "10.99.60.2", "10.99.60.3"]
    assert sorted(t["ssh"]) == ["10.99.60.11", "10.99.60.12"]
    assert "winrm" not in t and t["agent"] == ["10.99.60.13"]
    # U113：收集方式那排在 OCP 之後多大型主機／儲存設備／網路設備三顆（各自另一份清單）
    assert p["pending_tabs"] == ["ssh", "winrm", "agent", "ocp", "mainframe", "storage", "network", "suspect"] and p["tab_label"]["ocp"] == "OCP 收集"
    assert p["actionable_tabs"] == list(cd.ACTIONABLE_TABS), "可處理三條路不變（不把 OCP 當可納管）"
    assert sum(len(t.get(k, [])) for k in p["pending_tabs"]) == len(p["results"]) == 7
    assert t["storage"] == ["10.99.60.15"]
    # U95-R1 M-1：待納管總數只算可處理三條路；OCP 收集另一份、不加進去
    assert p["counts"]["pending"] == 3 == sum(len(t.get(k, [])) for k in p["actionable_tabs"])
    assert p["counts"]["ocp"] == 3 == len(t["ocp"])
    assert p["counts"]["by_tab"] == {"ssh": 2, "winrm": 0, "agent": 1, "ocp": 3, "mainframe": 0, "storage": 1, "network": 0, "suspect": 0}
    src = (ROOT / "APP" / "asset-module" / "backend" / "v2_onboard.py").read_text(encoding="utf-8")
    assert "PENDING_OCP_TAB = _cd.TAB_OCP" in src and 'PENDING_OCP_TAB = "' not in src, "小-2：同一個常數，不各寫一份"
    o = {r["ip"]: r for r in p["results"]}
    assert o["10.99.60.1"]["ocp"]["cluster"] == "demo-sit" and o["10.99.60.1"]["route_tab"] == "ssh"
    assert oe.OCP_PURPOSE_WHY in o["10.99.60.1"]["ocp"]["why"]
    assert "ocp" not in o["10.99.60.11"]


def test_叢集判不出來_cluster是None(conn, monkeypatch):
    _hw(conn, "O-5", "node-x5", "10.99.60.5", "Red Hat Enterprise Linux CoreOS")
    conn.commit()
    _fake_latest(monkeypatch, [_res("10.99.60.5", "ssh", serial="O-5")])
    r = v2_onboard.pending(conn)["results"][0]
    assert r["tab"] == "ocp" and r["ocp"]["cluster"] is None      # 畫面就連到叢集總表，不猜


def test_收集分派已歸OCP頁簽的列_也列進OCP收集(conn):
    """真的走 latest_run：舊 run 存成「待佈身分」的 OCP 節點，讀取時重判成不納管（OCP 頁簽）——以前從待納管消失。"""
    _hw(conn, "O-6", "node-w6", "10.99.60.6", RHEL, "OCP Worker (demo-sit)")
    _hw(conn, "L-6", "app06", "10.99.60.16", RHEL, "一般主機")
    rid = conn.execute("INSERT INTO collect_dispatch_run (trigger, status, target_count) VALUES ('manual','ok',2)").lastrowid
    for ip in ("10.99.60.6", "10.99.60.16"):
        conn.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, open_ports, route, status, registered, message) "
                     "VALUES (?,?,1,'22','ssh','needs_credential',1,'22 通，但收集帳號進不去')", (rid, ip))
    conn.commit()
    p = v2_onboard.pending(conn)
    t = _by_tab(p)
    assert t["ocp"] == ["10.99.60.6"] and t["ssh"] == ["10.99.60.16"]
    assert sum(len(v) for v in t.values()) == len(p["results"]) == 2


# ===== 4. 人工指定成 Linux：三處一致 =====

def test_人工指定成Linux_待納管留在SSH_跟批次分類一致(conn, monkeypatch, hostname_mode):
    """證據只在同一台另一筆（沒有 IP）登記的用途上；人工指定這台是 Linux → 不因用途擋（人工最後說了算）。"""
    _hw(conn, "S-7A", "node-m7", "10.99.61.7", RHEL, None)
    _hw(conn, "S-7B", "node-m7", None, RHEL, "OCP Master (demo-sit)")
    conn.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) VALUES ('2026-12-15 10:00:00','10.99.61.7',1,'22')")
    conn.commit()
    os_override.set_override(conn, "node-m7", "10.99.61.7", "S-7A", pipeline.OS_LINUX,
                             pipeline.OS_OPENSHIFT, "測試：其實是一般主機", "tester")
    _fake_latest(monkeypatch, [_res("10.99.61.7", "ssh", serial="S-7A", host="node-m7")])
    assert v2_onboard.pending(conn)["results"][0]["tab"] == "ssh"
    assert [x["ip"] for x in bos.classify_targets(conn, ["10.99.61.7"])["run"]] == ["10.99.61.7"]
    assert oe.platform_refusal(conn, "10.99.61.7", "10.99.61.7", "linux") is None, "單台／批次登入前同一支：放行"


def test_人工指定成Linux但這筆登記自己寫OCP用途_單台與批次登入前都照舊擋(conn):
    """既有行為（不放寬，D1）：登入前那道 judge_for_asset 看這筆登記本身的用途，不看人工指定；單台與批次登入前是同一支。"""
    _hw(conn, "S-8", "node-m8", "10.99.61.8", RHEL, "OCP Master (demo-sit)")
    conn.commit()
    os_override.set_override(conn, "node-m8", "10.99.61.8", "S-8", pipeline.OS_LINUX,
                             pipeline.OS_OPENSHIFT, "測試", "tester")
    why = oe.platform_refusal(conn, "10.99.61.8", "10.99.61.8", "linux")
    assert why and why.startswith(win_onboard.OCP_REFUSAL)


# ===== 3. 登入前判定（單台、批次、Windows 共用）=====

def test_OCP證據在同一台另一筆登記_單台登入前也擋(conn, hostname_mode):
    """以前只看這個 IP 對到的那一筆（judge_for_asset），同一台用途寫在另一筆的會放行到連線後才被 RHCOS 探測擋。"""
    _hw(conn, "S-9A", "node-m9", "10.99.61.9", RHEL, None)
    _hw(conn, "S-9B", "node-m9", None, RHEL, "OCP Master (demo-sit)")
    conn.commit()
    for plat in ("linux", "aix", "windows"):
        why = oe.platform_refusal(conn, "10.99.61.9", "10.99.61.9", plat)
        assert why and why.startswith(win_onboard.OCP_REFUSAL) and cd.NOT_ONBOARDABLE_TEXT in why, (plat, why)
    assert win_onboard.refusal(conn, "10.99.61.9", win_onboard._asset_for_ip(conn, "10.99.61.9"))


def test_一般Linux_登入前不擋(conn):
    _hw(conn, "L-9", "web09", "10.99.61.19", RHEL, "一般主機")
    conn.commit()
    assert oe.platform_refusal(conn, "10.99.61.19", "10.99.61.19", "linux") is None


# ===== 5. VMware 天條 =====

def test_VMware加OCP用途_不算OCP_照VMware擋(conn, monkeypatch):
    _hw(conn, "V-3A", "node-v3", "10.99.62.3", RHEL, "OCP Worker (demo-sit)")
    _hw(conn, "V-3B", "node-v3", "10.99.62.3", "VMware ESXi 7.0", None)
    conn.commit()
    _fake_latest(monkeypatch, [_res("10.99.62.3", "ssh", serial="V-3A")])
    # U113-F1（天條：VMware 不出現在納管頁）：同一個位址有 ESXi 登記＝VMware 平台，整列不列（更嚴：既不標 OCP、也不留在 SSH）
    assert [r for r in v2_onboard.pending(conn)["results"] if r["ip"] == "10.99.62.3"] == [], "有 VMware 登記就不列（天條優先）"
    why = oe.platform_refusal(conn, "10.99.62.3", "10.99.62.3", "linux")
    assert why and "VMware" in why and not why.startswith(win_onboard.OCP_REFUSAL), why   # 擋，而且講 VMware（不講成 OCP）


# ===== (h) 主機頁 machine.ocp：跟 2.1 清單同一支判定 =====

def test_主機頁_CoreOS節點帶ocp與叢集_一般與VMware與人工指定Linux沒有(conn):
    import v2_views
    _hw(conn, "C-1", "node-c1.demo-sit.ocpt.example", "10.99.63.1", "CoreOS 4.12")
    _hw(conn, "L-1", "web63", "10.99.63.2", RHEL, "一般主機")
    _hw(conn, "V-1A", "node-v63", "10.99.63.3", RHEL, "OCP Worker (demo-sit)")
    _hw(conn, "V-1B", "node-v63", "10.99.63.3", "VMware ESXi 7.0", None)
    _hw(conn, "S-1", "node-m63", "10.99.63.4", RHEL, "OCP Master (demo-sit)")
    conn.commit()
    os_override.set_override(conn, "node-m63", "10.99.63.4", "S-1", pipeline.OS_LINUX, pipeline.OS_OPENSHIFT, "測試", "tester")
    m = v2_views.machine(conn, "10.99.63.1")
    assert m["mode"] == "machine" and m["ocp"] == {"cluster": "demo-sit"} and m["vmware"] is False
    assert v2_views.machine(conn, "10.99.63.2")["ocp"] is None
    vm = v2_views.machine(conn, "10.99.63.3")
    assert vm["vmware"] is True and vm["ocp"] is None, "VMware 天條優先，不標 OCP"
    assert v2_views.machine(conn, "10.99.63.4")["ocp"] is None, "人工指定成 Linux：人最後說了算（同 2.1 清單）"


@pytest.mark.parametrize("mode", ["hostname", "legacy"])
@pytest.mark.parametrize("case", ["diff_ip", "same_ip", "noip_ocp", "ov_rep", "ov_nonrep"])
def test_R1_彙整方式_多筆登記只有非代表那筆是OCP_2點1清單與主機頁一致(conn, mode, case):
    """U95-R1 查證：主機頁「這台任何一筆登記是 OCP 就算」，2.1 清單只看代表那筆的 IP／序號。
    OcpIndex.ip_ocp 本身已經把同一台（machine_key）其他登記的證據併進來，所以兩邊結果一致——這裡釘住。"""
    import machine_identity
    import v2_hosts
    import v2_views
    conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('machine_key_mode', ?)", (mode,))
    conn.commit()
    machine_identity.refresh(conn)
    try:
        _r1_body(conn, mode, case)
    finally:
        # 主機名口徑是行程內的全域設定：測完還原，不外洩給同一個行程裡後面的測試
        # （U113 發現：xdist 分到同一個 worker 時 test_verify_numbers::test_placeholder_ip_not_merged 會被帶成主機名口徑而紅）
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('machine_key_mode', 'legacy')")
        conn.commit()
        machine_identity.refresh(conn)


def _r1_body(conn, mode, case):
    import machine_identity
    import v2_hosts
    import v2_views
    _hw(conn, "M-1A", "node-m64", "10.99.64.1", RHEL, "一般主機")       # 先登記＝代表那筆，不是 OCP
    if case == "diff_ip":
        _hw(conn, "M-1B", "node-m64", "10.99.64.2", "CoreOS 4.12")
    elif case == "same_ip":
        _hw(conn, "M-1B", "node-m64", "10.99.64.1", RHEL, "OCP Worker (demo-sit)")
    elif case == "noip_ocp":
        _hw(conn, "M-1B", "node-m64", None, "CoreOS 4.12")
    else:
        _hw(conn, "M-1B", "node-m64", "10.99.64.2", RHEL, "OCP Worker (demo-sit)")
    conn.commit()
    if case == "ov_rep":
        os_override.set_override(conn, "node-m64", "10.99.64.1", "M-1A", pipeline.OS_LINUX, pipeline.OS_OPENSHIFT, "測試", "tester")
    elif case == "ov_nonrep":
        os_override.set_override(conn, "node-m64", "10.99.64.2", "M-1B", pipeline.OS_LINUX, pipeline.OS_OPENSHIFT, "測試", "tester")
    machine_identity.refresh(conn)
    rows = v2_hosts.listing(conn, tab="all")["rows"]
    assert rows
    for r in rows:
        page = v2_views.machine(conn, r["serial"])
        assert page["mode"] == "machine"
        assert bool(page["ocp"]) == bool(r["ocp"]), (mode, case, r["serial"], r["ocp"], page["ocp"])
    if mode == "hostname" and case in ("diff_ip", "same_ip", "noip_ocp"):
        assert rows[0]["ocp"] is True, "同一台：非代表那筆是 OCP，整台算 OCP（兩邊都是）"


def test_R1_M4_共用OCP索引_同一請求只建一次_沒傳照舊自己建(conn, monkeypatch, hostname_mode):
    _hw(conn, "S-9A", "node-m9", "10.99.61.9", RHEL, None)
    _hw(conn, "S-9B", "node-m9", None, RHEL, "OCP Master (demo-sit)")
    _hw(conn, "L-9", "web09", "10.99.61.19", RHEL, "一般主機")
    conn.commit()
    built = []
    real = oe.OcpIndex.from_conn.__func__

    def _count(cls, *a, **k):
        built.append(1)
        return real(cls, *a, **k)
    monkeypatch.setattr(oe.OcpIndex, "from_conn", classmethod(_count))
    shared = oe.shared_ocp_index(conn)
    assert len(built) == 1
    got = {ip: oe.platform_refusal(conn, ip, ip, "linux", ocpx=shared) for ip in ("10.99.61.9", "10.99.61.19")}
    assert len(built) == 1, "傳了共用索引就不再重建"
    assert win_onboard.OCP_REFUSAL in got["10.99.61.9"] and got["10.99.61.19"] is None
    # 沒傳：每次呼叫自己建一次（行為同以前，結論一樣）
    assert win_onboard.OCP_REFUSAL in oe.platform_refusal(conn, "10.99.61.9", "10.99.61.9", "linux")
    assert len(built) == 2
    assert win_onboard.OCP_REFUSAL in win_onboard.refusal(conn, "10.99.61.9", None, platform="linux")
    assert len(built) == 3


def test_R1_M4_共用索引建不起來_各台fail_closed不放行(conn, monkeypatch):
    _hw(conn, "L-9", "web09", "10.99.61.19", RHEL, "一般主機")
    conn.commit()

    def _boom(cls, *a, **k):
        raise RuntimeError("壞了")
    monkeypatch.setattr(oe.OcpIndex, "from_conn", classmethod(_boom))
    assert oe.shared_ocp_index(conn) is None
    assert oe.platform_refusal(conn, "10.99.61.19", "10.99.61.19", "linux", ocpx=None) == oe.ELIGIBILITY_FAIL_ERROR


def test_R1_M4_批次每台登入前不拿共用索引(conn):
    """長時間跑的批次：啟動時那次共用、每台登入前那次每次重建（中途改人工指定要看得到）。"""
    src = (ROOT / "APP" / "asset-module" / "backend" / "batch_onboard_service.py").read_text(encoding="utf-8")
    calls = [ln.strip() for ln in src.splitlines() if "platform_refusal(" in ln]
    # W-U136：第一支是分堆（classify_targets，E2 那堆先講 VMware）用分堆自己那份索引；其後才是啟動時與每台登入前
    assert len(calls) == 3
    assert "ocpx=ocpx" in calls[0], calls
    assert "ocpx=_ocpx" in calls[1] and "ocpx" not in calls[2], calls


def test_R1_M1_verify_numbers_待納管三條對帳_有漏或OCP算進去會紅(conn, monkeypatch):
    import verify_numbers as vn
    _hw(conn, "O-1", "node-w1", "10.99.60.1", RHEL, "OCP 4.12 demo-sit Worker01")
    _hw(conn, "L-1", "web01", "10.99.60.11", RHEL, "一般主機")
    conn.commit()
    _fake_latest(monkeypatch, [_res("10.99.60.1", "ssh", serial="O-1"), _res("10.99.60.11", "ssh", serial="L-1"),
                               _res("10.99.60.13", "agent", status="needs_agent")])

    def _run():
        vn.RESULTS.clear()
        vn.FAILS = 0
        try:
            vn.check_v2_batch3(conn)
        except Exception:  # noqa: BLE001 - 這支只看 6.1 待納管那幾條；其他段落在空庫上可能缺資料
            pass
        return {r["name"]: r["ok"] for r in vn.RESULTS if r["page"] == "6.1 待納管"}
    ok = _run()
    assert ok and all(ok.values()), ok
    real = v2_onboard.pending

    def _ocp_counted(c):        # 退步：OCP 被算進待納管總數
        p = real(c)
        p["counts"]["pending"] += p["counts"]["ocp"]
        return p
    monkeypatch.setattr(v2_onboard, "pending", _ocp_counted)
    bad = _run()
    assert bad["可處理三類（SSH／WinRM／Push Agent）按鈕加總 = 待納管總數"] is False

    def _dropped(c):            # 退步：某一列被漏掉（不是同一份清單自己加自己，會紅）
        p = real(c)
        p["results"] = [r for r in p["results"] if r["ip"] != "10.99.60.13"]
        p["counts"]["pending"] -= 1
        p["counts"]["by_tab"]["agent"] -= 1
        return p
    monkeypatch.setattr(v2_onboard, "pending", _dropped)
    bad = _run()
    # U113：原「待納管總數＋OCP＝原始」改成七顆合計＝原始（多了大型主機／儲存／網路三份清單），同一個退步照樣紅
    assert bad["8 顆合計 = 收集分派原始這 8 個頁簽未收到資料的位址數（沒漏、沒重複）"] is False   # W-FIX-U136：名稱照實際顆數


# ===== 端點：每個登入入口零次連線 =====

from test_v2_port_b23_review4 import env  # noqa: E402,F401  (fixture：假 onboard／revoke／win，記每一次連線)

OCP_IP = "10.99.0.31"


def test_端點_OCP節點每個納管入口零次連線(env):
    client, tried, tmp = env
    import machine_identity
    c = db.get_connection(Path(tmp) / "t.db")
    c.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('machine_key_mode', 'hostname')")
    db.insert_hardware(c, asset_serial="E-31A", hostname="node-e31", ip=OCP_IP, os=RHEL, asset_status="使用中")
    db.insert_hardware(c, asset_serial="E-31B", hostname="node-e31", ip=None, os=RHEL, asset_status="使用中",
                       asset_purpose="OCP Worker (demo-sit)")
    c.commit()
    machine_identity.refresh(c)
    c.close()
    r = client.post("/api/onboard", json={"ip": OCP_IP, "platform": "linux", "username": "root", "password": "x1x"})
    assert r.status_code == 400 and win_onboard.OCP_REFUSAL in r.text, r.text
    # Windows 納管：這個 fixture 把 win_onboard.onboard_one 整支換成假的（擋在它裡面的 refusal），Windows 那道直接驗 refusal
    # （見 test_OCP證據在同一台另一筆登記_單台登入前也擋）
    bp = client.post("/api/onboard/batch-probe", json={"ips": [OCP_IP], "username": "root", "passwords": ["x1x"]}).json()
    assert win_onboard.OCP_REFUSAL in bp["results"][0]["error"]
    pc = client.post("/api/onboard/precheck", json={"ips": [OCP_IP], "username": "root", "password": "x1x"}).json()
    assert pc["results"][0]["onboardable"] is False
    assert tried == [], tried


def test_端點_主機頁納管按鈕打的單台納管_CoreOS節點零次連線(env):
    """(h) 主機頁 H6／T1 的［納管］＝OnboardModal → /api/onboard（含預覽）。登記 OS 是 CoreOS 的節點：400、不連線。"""
    client, tried, tmp = env
    c = db.get_connection(Path(tmp) / "t.db")
    db.insert_hardware(c, asset_serial="C-32", hostname="node-c32", ip="10.99.0.32", os="CoreOS 4.12", asset_status="使用中")
    c.commit()
    c.close()
    pv = client.post("/api/onboard/preview", json={"ip": "10.99.0.32", "platform": "linux"})
    assert pv.status_code == 200 and win_onboard.OCP_REFUSAL in pv.text, pv.text
    r = client.post("/api/onboard", json={"ip": "10.99.0.32", "platform": "linux", "username": "root", "password": "x1x"})
    assert r.status_code == 400 and win_onboard.OCP_REFUSAL in r.text, r.text
    assert tried == [], tried


@pytest.mark.parametrize("ocp_kind", ["coreos_self", "sibling_purpose"])
def test_R1_小1_PushAgent安裝包_OCP節點400_不發金鑰不建資產(env, ocp_kind):
    client, tried, tmp = env
    import machine_identity
    c = db.get_connection(Path(tmp) / "t.db")
    if ocp_kind == "coreos_self":
        db.insert_hardware(c, asset_serial="C-33", hostname="node-c33", ip="10.99.0.33", os="CoreOS 4.12", asset_status="使用中")
    else:   # 這筆登記本身看不出來，證據在同一台另一筆（主機名口徑）
        c.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('machine_key_mode', 'hostname')")
        db.insert_hardware(c, asset_serial="C-33A", hostname="node-c33", ip="10.99.0.33", os=RHEL, asset_status="使用中")
        db.insert_hardware(c, asset_serial="C-33B", hostname="node-c33", ip=None, os=RHEL, asset_purpose="OCP Master (demo-sit)", asset_status="使用中")
    c.commit()
    machine_identity.refresh(c)
    keys0 = c.execute("SELECT COUNT(*) FROM host_api_key").fetchone()[0]
    hw0 = c.execute("SELECT COUNT(*) FROM hardware").fetchone()[0]
    c.close()
    r = client.post("/api/collect/agent-package", json={"ip": "10.99.0.33"})
    assert r.status_code == 400 and win_onboard.OCP_REFUSAL in r.text, r.text
    c = db.get_connection(Path(tmp) / "t.db")
    assert c.execute("SELECT COUNT(*) FROM host_api_key").fetchone()[0] == keys0
    assert c.execute("SELECT COUNT(*) FROM hardware").fetchone()[0] == hw0
    c.close()


def test_R1_小1_PushAgent安裝包_一般主機照舊給(env):
    client, tried, tmp = env
    r = client.post("/api/collect/agent-package", json={"ip": "10.99.0.34"})
    assert r.status_code == 200 and r.json()["files"]["agent_key"], r.text
