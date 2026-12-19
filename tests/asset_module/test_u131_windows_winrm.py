"""W-U131：判斷為 Windows 的主機，不論 22 有沒有開，一律歸「WinRM 收集」頁簽。

判斷用畫面 OS 欄那一份（v2_onboard.os_codes：實測優先、登記其次）＋SSH 標頭自報 for_Windows。
只改歸類與下一步，**不改連線**：所有會連到目標主機的入口都換成記錄替身，逐情境確認呼叫次數跟改前一樣。
人工指定優先；已做 Windows 納管的照舊；VMware／OCP 等擋下的照擋；SSH 已收得到資料的照舊。
收集當下（run_dispatch）與讀舊一輪（latest_run）兩處結論一致。
"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import manage_state  # noqa: E402
import os_override  # noqa: E402
import pipeline  # noqa: E402
import ssh_mux  # noqa: E402
import verify_numbers as vn  # noqa: E402
import win_onboard  # noqa: E402

REAL_SSH_GATE = True  # 驗的是「沒納管不試」守門下的歸類，不要被 conftest 打開

WIN_OS = "Windows Server 2019 Standard"
LIN_OS = "Red Hat Enterprise Linux 8.10"


@pytest.fixture
def trap(monkeypatch):
    """所有會連到目標主機的入口都記下來（SSH 試連、平台實問、WinRM）。"""
    calls = []
    real_run = subprocess.run

    def _uname(host, *a, **k):
        calls.append(("probe_uname", host))
        return "Linux"

    def _collect(host, *a, **k):
        calls.append(("probe_collect", host))
        return True, None

    def _mux(argv, host, *a, **k):
        calls.append(("ssh_mux.run", host))
        raise AssertionError("不該走到 ssh_mux.run")

    def _sub(argv, *a, **k):
        if isinstance(argv, (list, tuple)) and argv and str(argv[0]).lower().endswith(("ssh", "ssh.exe")):
            calls.append(("subprocess ssh", " ".join(map(str, argv[-2:]))))
            raise AssertionError("不該用 subprocess 發 ssh")
        return real_run(argv, *a, **k)

    def _winrm(*a, **k):
        calls.append(("winrm", a[:1]))
        raise AssertionError("不該登入 WinRM")

    monkeypatch.setattr(manage_state, "probe_uname", _uname)
    monkeypatch.setattr(manage_state, "probe_collect", _collect)
    monkeypatch.setattr(ssh_mux, "run", _mux)
    monkeypatch.setattr(subprocess, "run", _sub)
    monkeypatch.setattr(manage_state, "local_ips", lambda: {"127.0.0.1", "localhost"})
    monkeypatch.setattr(cd, "_do_winrm", _winrm)
    return calls


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _seed(conn, ip, serial, os_=None, collect_ok=None, status="使用中", host=None):
    db.insert_hardware(conn, asset_serial=serial, ip=ip, os=os_, collect_ok=collect_ok,
                       hostname=host or ("h" + serial), environment="測試", asset_status=status)
    if collect_ok == 1:
        conn.execute("UPDATE hardware SET collect_checked_at='2026-12-01 00:00:00' WHERE asset_serial=?", (serial,))
    conn.commit()


def _run(conn, ip, ports=(22, 445, 5985)):
    out = cd.run_dispatch(conn, ip, prober=lambda _ip: list(ports), ttl_prober=lambda _ip: None, gap_seconds=0)
    return out["results"][0]


def _read(conn, ip):
    from fleet_cache import clear
    clear()
    out = cd.latest_run(conn)
    return next(r for r in out["results"] if r["ip"] == ip), out


# ---------- 收集當下 ----------

@pytest.mark.parametrize("ports", [(22, 445, 5985), (22, 5985), (22, 445)])
def test_登記Windows_22開_沒納管_有5985或445_歸WinRM待納管_零連線(conn, trap, ports):
    # 只開 445（沒開 5985）照現有 WinRM 那條路對「只有 445」的處理：待納管（choose_route 445 也走 WinRM）
    _seed(conn, "10.99.31.1", "W-1", WIN_OS)
    r = _run(conn, "10.99.31.1", ports)
    assert trap == []                                   # 改前改後都不連（沒納管不試）
    assert r["route"] == cd.ROUTE_WINRM and r["status"] == cd.STATUS_WIN_PENDING
    assert "判斷為 Windows" in r["message"] and "作業系統欄是 Windows" in r["message"]
    assert "還沒納管" in r["message"]                    # SSH 那條原本的結論接在後面
    row, out = _read(conn, "10.99.31.1")
    assert row["tab"] == cd.TAB_WINRM and row["status"] == cd.STATUS_WIN_PENDING
    assert out["by_tab"][cd.TAB_SSH] == 0


@pytest.mark.parametrize("ports", [(22,), (22, 3389)])
def test_登記Windows_只開22_5985沒開_歸WinRM待開WinRM_不叫人做Windows納管(conn, trap, ports):
    """W-U131-FIX 必修 1（審查 test_A）：5985、445 都沒開，Windows 納管一定連不上——結論是「待開 WinRM（5985）」。"""
    _seed(conn, "10.99.31.1", "W-1", WIN_OS)
    r = _run(conn, "10.99.31.1", ports)
    assert trap == []
    assert r["route"] == cd.ROUTE_WINRM and r["status"] == cd.STATUS_NEEDS_WINRM_PORT
    assert "請開 WinRM（5985）" in r["message"] and "判斷為 Windows" in r["message"]
    assert "還沒納管" in r["message"]                    # SSH 那條原本的結論保留
    assert "勾選後按納管" not in r["message"]
    row, out = _read(conn, "10.99.31.1")
    assert row["tab"] == cd.TAB_WINRM and row["status"] == cd.STATUS_NEEDS_WINRM_PORT
    assert out["by_tab"][cd.TAB_SSH] == 0
    import v2_onboard
    pr = next(x for x in v2_onboard.pending(conn)["results"] if x["ip"] == "10.99.31.1")
    assert pr["status"] == cd.STATUS_NEEDS_WINRM_PORT     # 6.1 待納管那頁的下一步＝開通 WinRM，不是勾選後 Windows 納管


def test_SSH已納管_這輪收集帳號進不去_不改歸_留SSH待佈身分(conn, trap, monkeypatch):
    """W-U131-FIX 必修 2（審查 test_D）：collect_ok=1 的 Windows，這一輪進不去＝待佈身分，不可講成「未納管：勾選後按納管」。"""
    _seed(conn, "10.99.31.20", "W-20", WIN_OS, collect_ok=1)
    monkeypatch.setattr(manage_state, "probe_collect", lambda *a, **k: (False, "Permission denied (publickey)"))
    r = _run(conn, "10.99.31.20")
    assert r["route"] == cd.ROUTE_SSH and r["status"] == cd.STATUS_NEEDS_CREDENTIAL
    assert "進不去" in r["message"] and "未納管" not in r["message"]
    row, out = _read(conn, "10.99.31.20")
    assert row["tab"] == cd.TAB_SSH and row["status"] == cd.STATUS_NEEDS_CREDENTIAL
    assert "未納管" not in row["message"]
    got = _inv(conn, "SSH 收集頁簽沒有判斷為 Windows")
    assert got and all(x["ok"] for x in got)             # 核對的除外條件也認得這種列


def test_SSH已納管之後取消納管_讀取時依現況改歸(conn, trap, monkeypatch):
    """存的是 SSH 那條的事實；之後取消納管（_ssh_onboarded 不成立）讀取時就照現況歸 WinRM。"""
    _seed(conn, "10.99.31.21", "W-21", WIN_OS, collect_ok=1)
    monkeypatch.setattr(manage_state, "probe_collect", lambda *a, **k: (False, "Permission denied (publickey)"))
    _run(conn, "10.99.31.21")
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message) "
                 "VALUES ('10.99.31.21','linux','revoke',1,'revoke','取消納管')")
    conn.commit()
    row, _ = _read(conn, "10.99.31.21")
    assert row["tab"] == cd.TAB_WINRM and row["status"] == cd.STATUS_WIN_PENDING


def test_登記Linux_22開_照舊SSH(conn, trap):
    _seed(conn, "10.99.31.2", "L-2", LIN_OS)
    r = _run(conn, "10.99.31.2")
    assert trap == []
    assert r["route"] == cd.ROUTE_SSH and r["status"] == cd.STATUS_NEEDS_CREDENTIAL
    assert _read(conn, "10.99.31.2")[0]["tab"] == cd.TAB_SSH


def test_沒登記OS_上次掃描SSH標頭自報Windows_歸WinRM(conn, trap):
    _seed(conn, "10.99.31.3", "U-3", None)
    conn.execute("INSERT INTO scan_history (ip, scan_ok, open_ports, os_guess) VALUES (?,1,'22',?)",
                 ("10.99.31.3", cd._WIN_BANNER_GUESS))
    conn.commit()
    r = _run(conn, "10.99.31.3", (22,))
    assert trap == []
    assert r["route"] == cd.ROUTE_WINRM and "SSH 標頭自報 for_Windows" in r["message"]


def test_最新一次掃描不是Windows標頭_不算(conn, trap):
    _seed(conn, "10.99.31.4", "U-4", None)
    conn.execute("INSERT INTO scan_history (ip, scan_time, scan_ok, os_guess) VALUES (?,'2026-01-01 00:00:00',1,?)",
                 ("10.99.31.4", cd._WIN_BANNER_GUESS))
    conn.execute("INSERT INTO scan_history (ip, scan_time, scan_ok, os_guess) VALUES (?,'2026-12-01 00:00:00',1,?)",
                 ("10.99.31.4", "Linux/Unix（SSH banner 自報）"))
    conn.commit()
    r = _run(conn, "10.99.31.4", (22,))
    assert r["route"] == cd.ROUTE_SSH


def test_人工指定成Linux_照人留在SSH(conn, trap):
    _seed(conn, "10.99.31.5", "W-5", WIN_OS)
    os_override.set_override(conn, "hW-5", "10.99.31.5", "W-5", pipeline.OS_LINUX, None, "人看過是 Linux", "tester")
    conn.commit()
    r = _run(conn, "10.99.31.5")
    assert r["route"] == cd.ROUTE_SSH and r["status"] == cd.STATUS_NEEDS_CREDENTIAL
    row = _read(conn, "10.99.31.5")[0]
    assert row["tab"] == cd.TAB_SSH
    assert row["route"] == cd.ROUTE_SSH and row["status"] == cd.STATUS_NEEDS_CREDENTIAL   # 讀取時也照人，不改成待納管


def test_已做Windows納管_只開22_照舊不改去試5985(conn, trap):
    _seed(conn, "10.99.31.6", "W-6", WIN_OS)
    win_onboard._upsert(conn, "10.99.31.6", opted_in=1)
    conn.commit()
    r = _run(conn, "10.99.31.6", (22,))
    assert trap == []                                   # 不會因為改歸 WinRM 多登入一次
    assert r["route"] == cd.ROUTE_SSH
    assert _read(conn, "10.99.31.6")[0]["route"] == cd.ROUTE_SSH


def test_VMware歷史登記_照擋不改歸(conn, trap):
    _seed(conn, "10.99.31.7", "W-7", WIN_OS)
    _seed(conn, "10.99.31.7", "E-7", "VMware ESXi 8.0.3", status="報廢", host="esx7")
    r = _run(conn, "10.99.31.7")
    assert trap == []
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and r["not_onboardable_kind"] == "esxi"
    assert _read(conn, "10.99.31.7")[0]["tab"] == cd.TAB_ESXI


def test_上次納管被VMware擋_照擋不改歸(conn, trap):
    _seed(conn, "10.99.31.8", "W-8", WIN_OS)
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message) "
                 "VALUES (?,?,?,?,?,?)", ("10.99.31.8", "linux", "manual", 0, "refused", "偵測到 VMware ESXi"))
    conn.commit()
    r = _run(conn, "10.99.31.8")
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and r["not_onboardable_kind"] == "esxi"


def test_上次SSH納管失敗的Windows_歸WinRM_保留原結論(conn, trap):
    _seed(conn, "10.99.31.9", "W-9", WIN_OS)
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message) "
                 "VALUES (?,?,?,?,?,?)", ("10.99.31.9", "linux", "manual", 0, "execute", "腳本執行失敗"))
    conn.commit()
    r = _run(conn, "10.99.31.9")
    assert trap == []
    assert r["route"] == cd.ROUTE_WINRM and r["status"] == cd.STATUS_WIN_PENDING
    assert "納管失敗" in r["message"]


def test_SSH已收得到資料的Windows_照舊走SSH(conn, trap):
    _seed(conn, "10.99.31.10", "W-10", WIN_OS, collect_ok=1)
    r = _run(conn, "10.99.31.10")
    assert ("probe_collect", "10.99.31.10") in trap      # 改前就會試連，改後一樣
    assert r["route"] == cd.ROUTE_SSH and r["status"] == cd.STATUS_COLLECTED


# ---------- 讀舊一輪 ----------

def test_舊一輪存成SSH的Windows_讀取時歸WinRM_不改資料庫(conn, trap):
    _seed(conn, "10.99.31.11", "W-11", None)            # 收集當下還沒登記 OS → 歸 SSH
    assert _run(conn, "10.99.31.11")["route"] == cd.ROUTE_SSH
    conn.execute("UPDATE hardware SET os=? WHERE asset_serial='W-11'", (WIN_OS,))
    conn.commit()
    row, out = _read(conn, "10.99.31.11")
    assert row["tab"] == cd.TAB_WINRM and row["status"] == cd.STATUS_WIN_PENDING
    assert out["merged"]["win_rerouted"] == 1
    stored = conn.execute("SELECT route, status FROM collect_dispatch_result WHERE ip='10.99.31.11'").fetchone()
    assert (stored["route"], stored["status"]) == (cd.ROUTE_SSH, cd.STATUS_NEEDS_CREDENTIAL)


def test_收集當下與讀取結論一致(conn, trap):
    cases = {"10.99.32.1": WIN_OS, "10.99.32.2": LIN_OS, "10.99.32.3": None}
    for i, (ip, os_) in enumerate(cases.items()):
        _seed(conn, ip, f"S-{i}", os_)
    out = cd.run_dispatch(conn, ",".join(cases), prober=lambda _ip: [22, 5985], ttl_prober=lambda _ip: None,
                          gap_seconds=0)
    now = {r["ip"]: (r["route"], r["status"]) for r in out["results"]}
    from fleet_cache import clear
    clear()
    later = {r["ip"]: (r["route"], r["status"]) for r in cd.latest_run(conn)["results"]}
    assert now == later
    assert now["10.99.32.1"][0] == cd.ROUTE_WINRM and now["10.99.32.2"][0] == cd.ROUTE_SSH


def test_實測OS優先於登記(conn, trap, monkeypatch):
    import collected_os
    _seed(conn, "10.99.31.12", "W-12", LIN_OS)          # 登記寫 Linux，實測是 Windows
    monkeypatch.setattr(collected_os, "measured_map",
                        lambda c: {"W-12": {"platform": "windows", "os": "Windows Server 2022", "source": "collect",
                                            "strong": True}})
    assert _run(conn, "10.99.31.12")["route"] == cd.ROUTE_WINRM


# ---------- verify_numbers 不變式 ----------

def _inv(conn, name_part):
    vn.RESULTS.clear()
    vn.check_adopt_tabs(conn)
    return [r for r in vn.RESULTS if name_part in r["name"]]


def test_verify_numbers_SSH頁簽沒有Windows_改後綠(conn, trap):
    _seed(conn, "10.99.33.1", "W-31", WIN_OS)
    _seed(conn, "10.99.33.2", "L-32", LIN_OS)
    cd.run_dispatch(conn, "10.99.33.1,10.99.33.2", prober=lambda _ip: [22],
                    ttl_prober=lambda _ip: None, gap_seconds=0)
    from fleet_cache import clear
    clear()
    got = _inv(conn, "SSH 收集頁簽沒有判斷為 Windows")
    assert got and all(r["ok"] for r in got)
    tot = _inv(conn, "各頁簽加總")
    assert tot and all(r["ok"] for r in tot)


def test_verify_numbers_拿掉改歸就紅(conn, trap, monkeypatch):
    _seed(conn, "10.99.33.3", "W-33", WIN_OS)
    monkeypatch.setattr(cd, "apply_win_reroute", lambda *a, **k: 0)
    cd.run_dispatch(conn, "10.99.33.3", prober=lambda _ip: [22], ttl_prober=lambda _ip: None, gap_seconds=0)
    from fleet_cache import clear
    clear()
    got = _inv(conn, "SSH 收集頁簽沒有判斷為 Windows")
    assert got and not got[0]["ok"] and "10.99.33.3" in got[0]["detail"]


# ---------- W-U131-FIX（4）：改歸不寫進資料庫，讀取時兩個方向都依現況重判 ----------

def test_收集當下改歸_資料庫存的仍是SSH那條的事實(conn, trap):
    _seed(conn, "10.99.34.1", "W-341", WIN_OS)
    r = _run(conn, "10.99.34.1")
    assert r["route"] == cd.ROUTE_WINRM                  # 回傳的這一列改歸
    stored = conn.execute("SELECT route, status, message FROM collect_dispatch_result WHERE ip='10.99.34.1'").fetchone()
    assert (stored["route"], stored["status"]) == (cd.ROUTE_SSH, cd.STATUS_NEEDS_CREDENTIAL)
    assert "判斷為 Windows" not in stored["message"]


def test_存檔後人工指定成Linux_讀取時回SSH_狀態與下一步也回SSH(conn, trap):
    """審查 test_F2：以前改歸存進庫，人工指定成 Linux 後頁簽變 SSH、狀態與下一步還是 Windows 的。"""
    _seed(conn, "10.99.34.2", "W-342", WIN_OS)
    _run(conn, "10.99.34.2")
    os_override.set_override(conn, "hW-342", "10.99.34.2", "W-342", pipeline.OS_LINUX, None, "人看過是 Linux", "tester")
    conn.commit()
    row, _ = _read(conn, "10.99.34.2")
    assert row["tab"] == cd.TAB_SSH and row["route"] == cd.ROUTE_SSH and row["status"] == cd.STATUS_NEEDS_CREDENTIAL
    assert "判斷為 Windows" not in row["message"] and "勾選後按納管" not in row["message"]
    vn.RESULTS.clear()
    vn.check_adopt_tabs(conn)
    bad = [(x["name"], x.get("detail")) for x in vn.RESULTS if not x["ok"]]
    assert vn.RESULTS and not bad, bad


def test_存檔後登記改正成Linux_讀取時回SSH(conn, trap):
    """審查 test_F3：以前登記改正後要等下次收集才回 SSH。"""
    _seed(conn, "10.99.34.3", "W-343", WIN_OS)
    _run(conn, "10.99.34.3")
    conn.execute("UPDATE hardware SET os=? WHERE asset_serial='W-343'", (LIN_OS,))
    conn.commit()
    row, _ = _read(conn, "10.99.34.3")
    assert row["tab"] == cd.TAB_SSH and row["status"] == cd.STATUS_NEEDS_CREDENTIAL
    assert "判斷為 Windows" not in row["message"]


def test_讀取不改資料庫(conn, trap):
    _seed(conn, "10.99.34.4", "W-344", WIN_OS)
    _run(conn, "10.99.34.4")
    before = [tuple(x) for x in conn.execute("SELECT * FROM collect_dispatch_result ORDER BY id")]
    _read(conn, "10.99.34.4")
    _read(conn, "10.99.34.4")
    assert [tuple(x) for x in conn.execute("SELECT * FROM collect_dispatch_result ORDER BY id")] == before


# ---------- W-U131-FIX（6）：連線訊息自報 for_Windows ----------

def _store(conn, ip, message, status=None, serial=None, ports="22,445,5985"):
    run = conn.execute("INSERT INTO collect_dispatch_run (trigger, status) VALUES ('manual','ok')").lastrowid
    conn.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, open_ports, route, status, asset_serial, "
                 "registered, message) VALUES (?,?,1,?,?,?,?,?,?)",
                 (run, ip, ports, cd.ROUTE_SSH, status or cd.STATUS_NEEDS_CREDENTIAL, serial, 1 if serial else 0,
                  message))
    conn.commit()


def test_連線訊息自報for_Windows_算Windows依據(conn, trap):
    """舊一輪（還會用收集帳號試登入的年代）存下的訊息帶 banner：SSH-2.0-OpenSSH_for_Windows。登記沒寫 OS。"""
    _seed(conn, "10.99.35.1", "U-351", None)
    _store(conn, "10.99.35.1", "22 通、但收集帳號 webit3scan 進不去（banner: SSH-2.0-OpenSSH_for_Windows_8.1）"
                               "——請對這台執行納管", serial="U-351")
    row, _ = _read(conn, "10.99.35.1")
    assert row["tab"] == cd.TAB_WINRM and "SSH 標頭自報 for_Windows" in row["message"]
    assert cd.windows_evidence(conn, [{"ip": "10.99.35.1", "message": "SSH-2.0-OpenSSH_for_Windows_8.1"}])


def test_連線訊息沒有for_Windows_不算(conn, trap):
    _seed(conn, "10.99.35.2", "U-352", None)
    _store(conn, "10.99.35.2", "22 通、但收集帳號 webit3scan 進不去（banner: SSH-2.0-OpenSSH_8.0）", serial="U-352")
    row, _ = _read(conn, "10.99.35.2")
    assert row["tab"] == cd.TAB_SSH


# ---------- W-U131-FIX（7）：同一位址多筆登記，用資產序號認登記 ----------

def test_同一位址多筆登記_用資產序號認是哪一筆(conn, trap):
    _seed(conn, "10.99.36.1", "L-361", LIN_OS, host="hlin361")
    _seed(conn, "10.99.36.1", "W-362", WIN_OS, host="hwin362")
    ev_win = cd.windows_evidence(conn, [{"ip": "10.99.36.1", "asset_serial": "W-362"}])
    ev_lin = cd.windows_evidence(conn, [{"ip": "10.99.36.1", "asset_serial": "L-361"}])
    assert "10.99.36.1" in ev_win and "10.99.36.1" not in ev_lin


# ---------- W-U131-FIX（5）：verify_numbers 新不變式的除外條件 ----------

def test_verify_numbers_除外_已做Windows納管的留在SSH不算紅(conn, trap):
    _seed(conn, "10.99.37.1", "W-371", WIN_OS)
    win_onboard._upsert(conn, "10.99.37.1", opted_in=1)
    conn.commit()
    cd.run_dispatch(conn, "10.99.37.1", prober=lambda _ip: [22], ttl_prober=lambda _ip: None, gap_seconds=0)
    row, _ = _read(conn, "10.99.37.1")
    assert row["tab"] == cd.TAB_SSH
    got = _inv(conn, "SSH 收集頁簽沒有判斷為 Windows")
    assert got and got[0]["ok"], got


def test_verify_numbers_除外_人工指定成SSH的Windows不算紅(conn, trap):
    _seed(conn, "10.99.37.2", "W-372", WIN_OS)
    os_override.set_override(conn, "hW-372", "10.99.37.2", "W-372", pipeline.OS_LINUX, None, "人看過", "tester")
    conn.commit()
    cd.run_dispatch(conn, "10.99.37.2", prober=lambda _ip: [22], ttl_prober=lambda _ip: None, gap_seconds=0)
    row, _ = _read(conn, "10.99.37.2")
    assert row["tab"] == cd.TAB_SSH
    got = _inv(conn, "SSH 收集頁簽沒有判斷為 Windows")
    assert got and got[0]["ok"], got


def test_verify_numbers_待納管卻沒開5985與445就紅(conn, trap, monkeypatch):
    _seed(conn, "10.99.37.3", "W-373", WIN_OS)
    monkeypatch.setattr(cd, "WIN_REROUTE_ONBOARD_PORTS", frozenset({5985, 445, 22}))   # 突變：只開 22 也給待納管
    cd.run_dispatch(conn, "10.99.37.3", prober=lambda _ip: [22], ttl_prober=lambda _ip: None, gap_seconds=0)
    from fleet_cache import clear
    clear()
    got = _inv(conn, "WinRM 收集頁簽的「待納管」都開著 5985 或 445")
    assert got and not got[0]["ok"] and "10.99.37.3" in got[0]["detail"]

# ---------- W-U131-FIX：改歸前整批篩「SSH 納管證據」不可漏判 ----------

def test_整批篩SSH納管證據_三條證據各自都認得(conn, trap):
    """_ssh_onboard_maybe 是 _ssh_onboarded 三條放行證據的超集合；任一條在，就要交給 _ssh_onboarded 逐台判。"""
    _seed(conn, "10.99.38.1", "W-381", WIN_OS, collect_ok=1)          # 證據 1
    _seed(conn, "10.99.38.2", "W-382", WIN_OS)                        # 證據 2：納管後收集紀錄
    import collect_log
    conn.executescript(collect_log.TABLE_SQL)
    conn.execute("INSERT INTO collect_attempt_log (at, target, kind, ok) "
                 "VALUES ('2026-02-01 00:00:00', 'W-382', 'post_onboard', 1)")
    _seed(conn, "10.99.38.3", "W-383", WIN_OS)                        # 證據 3：納管成功紀錄
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message) "
                 "VALUES ('10.99.38.3','linux','manual',1,'done','ok')")
    _seed(conn, "10.99.38.4", "W-384", WIN_OS)                        # 沒有任何證據
    conn.commit()
    got = cd._ssh_onboard_maybe(conn, ["10.99.38.1", "10.99.38.2", "10.99.38.3", "10.99.38.4"])
    assert got == {"10.99.38.1", "10.99.38.2", "10.99.38.3"}


def test_整批篩出錯_整批逐台判_不會少判(conn, trap, monkeypatch):
    _seed(conn, "10.99.38.5", "W-385", WIN_OS)

    def _boom(*a, **k):
        raise RuntimeError("壞掉")

    monkeypatch.setattr(cd, "_asset_rows_by_ip", _boom)
    assert cd._ssh_onboard_maybe(conn, ["10.99.38.5"]) == {"10.99.38.5"}


def test_納管成功紀錄當證據_SSH已納管不改歸(conn, trap, monkeypatch):
    """只有位址鍵的納管成功紀錄（沒有 collect_ok）也要被認成 SSH 已納管。"""
    _seed(conn, "10.99.38.6", "W-386", WIN_OS)
    conn.execute("UPDATE hardware SET created_at = '2026-01-01 00:00:00' WHERE asset_serial = 'W-386'")
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message, created_at) "
                 "VALUES ('10.99.38.6','linux','manual',1,'done','ok','2026-02-01 00:00:00')")
    conn.commit()
    assert cd._ssh_onboarded(conn, "10.99.38.6", None)
    monkeypatch.setattr(manage_state, "probe_collect", lambda *a, **k: (False, "Permission denied (publickey)"))
    r = _run(conn, "10.99.38.6")
    assert r["route"] == cd.ROUTE_SSH and r["status"] == cd.STATUS_NEEDS_CREDENTIAL