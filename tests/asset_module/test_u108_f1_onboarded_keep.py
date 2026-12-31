"""W-U108-F1：U108 獨立審查兩個必修＋三個可之後修。

F2（必修 2）：已納管的位址不套 U108 新增的設備證據（業務系統 A1、機型 A2），照收——
  審查者實測：collect_ok=1、作業系統欄空白、業務系統只有「儲存設備」的主機，舊版這一輪 collected、
  U108 版變成 not_onboardable／storage，下一輪起就不收了。主管定：改變現有行為、沒有使用者的話就維持現狀。
  VMware 天條、OCP 照舊擋（已納管也一樣）。沒納管的照 U108 歸設備頁簽（原行為不退）。
F3(a) 建業務系統設備對照表出例外：這一輪照跑完、紀錄不卡 running、位址對照表復原、當作沒有設備類業務系統。
F3(b) 有給位址時只看那一個位址的業務系統，不看同一格其他位址。
F3(c) 名稱判不出、大類是虛擬化平台、業務系統又是儲存 → 仍判 VMware（esxi）。
全部 10.99.x 與虛構名稱；連目標主機的入口一律是替身。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))
sys.path.insert(0, str(ROOT / "tests" / "asset_module"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import onboard_eligibility as oe  # noqa: E402
import win_onboard  # noqa: E402
from test_u108_device_not_ssh_pending import conn, trap, _seed  # noqa: E402,F401

REAL_SSH_GATE = True


def _onboarded(conn, serial):
    conn.execute("UPDATE hardware SET collect_ok = 1 WHERE asset_serial = ?", (serial,))
    conn.commit()


def _run(conn, *ips, ok=True):
    seen = []

    def _ssh(ip):
        seen.append(ip)
        return (True, None) if ok else (False, "Permission denied")
    out = cd.run_dispatch(conn, "\n".join(ips), prober=lambda _ip: [22], ttl_prober=lambda _ip: None,
                          ssh_prober=_ssh, gap_seconds=0)
    return {r["ip"]: r for r in out["results"]}, seen


# ---------- F2 ----------

def test_F2_已納管_作業系統空白_業務系統全是儲存_照收(conn, trap):
    _seed(conn, "10.99.90.1", "K-1", api="Z-STO", host="demo-k1")
    _onboarded(conn, "K-1")
    assert cd._ssh_onboarded(conn, "10.99.90.1", cd._known_asset(conn, "10.99.90.1"))
    by, seen = _run(conn, "10.99.90.1")
    r = by["10.99.90.1"]
    assert r["status"] in cd.SUCCESS_STATUSES, r
    assert r["not_onboardable_kind"] is None and seen == ["10.99.90.1"]
    d = cd.latest_run(conn)
    row = {x["ip"]: x for x in d["results"]}["10.99.90.1"]
    assert row["status"] in cd.SUCCESS_STATUSES and row["tab"] == cd.TAB_SSH, "頁簽不變（讀取時也不重判）"


def test_F2_已納管_機型是儲存_照收(conn, trap):
    _seed(conn, "10.99.90.2", "K-2", model="HPE 3PAR Service Processor", host="demo-k2")
    assert oe.device_evidence({"os": None, "device_model": "HPE 3PAR Service Processor"}, "10.99.90.2"), "前提：機型判得出儲存"
    _onboarded(conn, "K-2")
    by, seen = _run(conn, "10.99.90.2")
    assert by["10.99.90.2"]["status"] in cd.SUCCESS_STATUSES and seen == ["10.99.90.2"]


def test_F2_沒納管_仍歸設備頁簽_原行為不退(conn, trap):
    _seed(conn, "10.99.90.3", "K-3", api="Z-STO", host="demo-k3")
    _seed(conn, "10.99.90.4", "K-4", model="HPE 3PAR Service Processor", host="demo-k4")
    by, seen = _run(conn, "10.99.90.3", "10.99.90.4")
    for ip in ("10.99.90.3", "10.99.90.4"):
        assert by[ip]["status"] == cd.STATUS_NOT_ONBOARDABLE and by[ip]["not_onboardable_kind"] == "storage", by[ip]
    assert seen == [] and trap == []


def test_F2_Windows已勾選納管_也不套設備證據(conn, trap, monkeypatch):
    _seed(conn, "10.99.90.5", "K-5", api="Z-STO", host="demo-k5")
    monkeypatch.setattr(win_onboard, "is_opted_in", lambda c, ip, *a, **k: ip == "10.99.90.5")
    asset = cd._known_asset(conn, "10.99.90.5")
    with oe.use_device_biz(conn):
        blk = cd._judge_or_block(conn, asset, "10.99.90.5", frozenset())
        assert oe.is_device_evidence(blk), "前提：沒處理前是設備證據"
        assert cd._drop_device_if_onboarded(conn, blk, "10.99.90.5", asset) is None


def test_F2_已納管的ESXi_仍照舊擋(conn, trap):
    _seed(conn, "10.99.90.6", "K-6", os="VMware ESXi 7.0", api="Z-STO", host="demo-k6")
    _onboarded(conn, "K-6")
    by, seen = _run(conn, "10.99.90.6")
    assert by["10.99.90.6"]["status"] == cd.STATUS_NOT_ONBOARDABLE and by["10.99.90.6"]["not_onboardable_kind"] == "esxi"
    assert seen == []


def test_F2_已納管_大類虛擬化平台_業務系統儲存_仍判VMware(conn, trap):
    """名稱判不出、機型是 VMware ESXi（大類虛擬化平台）、業務系統是儲存：已納管也照 VMware 擋。"""
    _seed(conn, "10.99.90.7", "K-7", model="VMware ESXi", api="Z-STO", host="demo-k7")
    _onboarded(conn, "K-7")
    by, seen = _run(conn, "10.99.90.7")
    assert by["10.99.90.7"]["not_onboardable_kind"] == "esxi" and seen == []


def test_F2_已納管的OCP節點_仍照舊擋(conn, trap):
    _seed(conn, "10.99.90.8", "K-8", os="Red Hat Enterprise Linux CoreOS", host="demo-k8")
    _onboarded(conn, "K-8")
    by, seen = _run(conn, "10.99.90.8")
    assert by["10.99.90.8"]["status"] == cd.STATUS_NOT_ONBOARDABLE and by["10.99.90.8"]["not_onboardable_kind"] == "immutable"
    assert seen == []


def test_F2_讀取時重判_已納管收集失敗的列也不套設備證據(conn, trap):
    """已納管、這一輪收集失敗（沒收到）：讀取時重判（_rejudge_block）也不因業務系統改判成設備。"""
    _seed(conn, "10.99.90.9", "K-9", api="Z-STO", host="demo-k9")
    _onboarded(conn, "K-9")
    rid = conn.execute("INSERT INTO collect_dispatch_run (trigger, status, target_count) VALUES ('manual','ok',1)").lastrowid
    conn.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, open_ports, route, status, registered, message) "
                 "VALUES (?,?,1,'22','ssh','failed',1,'收集失敗')", (rid, "10.99.90.9"))
    conn.commit()
    row = {x["ip"]: x for x in cd.latest_run(conn)["results"]}["10.99.90.9"]
    assert row["status"] != cd.STATUS_NOT_ONBOARDABLE and row.get("not_onboardable_kind") is None, row


# ---------- F3 ----------

def test_F3a_設備對照表建表出例外_這一輪照跑完_不卡running_對照表復原(conn, trap, monkeypatch):
    _seed(conn, "10.99.91.1", "M-1", api="Z-STO", host="demo-m1")

    def _boom(c):
        raise RuntimeError("模擬：建表時出現沒預料到的例外")
    monkeypatch.setattr(oe, "device_biz_map", _boom)
    by, _seen = _run(conn, "10.99.91.1", ok=False)
    st = conn.execute("SELECT status FROM collect_dispatch_run ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert st != "running", st
    assert cd._ASSET_INDEX.get() is None and oe._DEVICE_BIZ.get() is None, "位址對照表、設備對照表都要復原"
    assert by["10.99.91.1"].get("not_onboardable_kind") != "storage", "建不出來＝當作沒有設備類業務系統（不擋）"


def test_F3b_有給位址只看那個位址_不看同格其他位址():
    tok = oe._DEVICE_BIZ.set({"10.99.92.2": ("storage", ("儲存設備",))})
    try:
        asset = {"ip": "10.99.92.1, 10.99.92.2", "os": None}
        assert oe._device_biz_for(asset, "10.99.92.1") is None, "同一格另一個位址是儲存，不可牽連這個位址"
        assert oe._device_biz_for(asset, "10.99.92.2") == ("storage", ("儲存設備",))
        assert oe._device_biz_for(asset, None) == ("storage", ("儲存設備",)), "沒給位址才看整格"
    finally:
        oe._DEVICE_BIZ.reset(tok)


def test_F3c_名稱判不出_大類虛擬化平台_業務系統儲存_判VMware不歸儲存():
    asset = {"os": "", "hostname": "host01", "device_model": "VMware ESXi", "ip": "10.99.92.5"}
    tok = oe._DEVICE_BIZ.set({"10.99.92.5": ("storage", ("儲存設備",))})
    try:
        assert oe.device_evidence(asset, "10.99.92.5")[0] == "storage", "前提：單看新證據會歸儲存"
        got = oe.judge_for_asset(None, asset, ip="10.99.92.5", esxi_names=frozenset(), device=True)
        assert got and got[0] == "esxi", got
    finally:
        oe._DEVICE_BIZ.reset(tok)
