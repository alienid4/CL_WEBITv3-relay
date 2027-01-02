"""W-FIX-U136e：讀取時疊成「已納管」的列，後來被重判成 VMware（不可納管／esxi）時，要同時清掉疊上的標記
（overlay_at、overlay_from），表頭 merged["overlaid"] 也要跟著只算「還帶疊上標記的列」。

起因（第五次獨立審查）：_overlay_onboarded 先把列疊成已納管並計 overlaid；之後的 VMware 重判迴圈把其中一部分改成
不可納管，卻沒清標記也沒減計數——同一列既標「已疊成已納管」又是「不可納管」，表頭多算，verify_numbers 的兩條不變式
（疊上的列 status 一定是已收集、疊上的列數＝表頭 overlaid）會紅。
只改「清單怎麼顯示與計數」；會登入的關卡（audit_vmware_map 等）不動。全部假資料、假位址 10.99.x、不連線。
"""
import socket
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import db  # noqa: E402

IP_A = "10.99.190.10"   # 納管成功 → 之後 VMware 拒絕：重判 ESXi
IP_B = "10.99.190.11"   # VMware 拒絕 → 之後納管成功：D2 豁免，照主線顯示已納管
RHEL = "Red Hat Enterprise Linux 8.6"


def _no_net(*a, **k):
    raise socket.gaierror(socket.EAI_NONAME, "test: no network")


def _at(m):
    return (datetime.now() + timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture
def conn(monkeypatch, tmp_path):
    for name in ("getaddrinfo", "gethostbyaddr", "gethostbyname", "gethostbyname_ex", "create_connection"):
        monkeypatch.setattr(socket, name, _no_net)
    monkeypatch.setattr(socket.socket, "connect", lambda self, *a, **k: (_ for _ in ()).throw(OSError("no connect")))
    import manage_state
    import onboard_eligibility as oe
    import quiet_window
    import root_key
    monkeypatch.setattr(manage_state, "probe_uname", lambda *a, **k: None)
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    monkeypatch.setattr(oe, "resolver_health", lambda conn: ("ok", "vc.example"))
    monkeypatch.setattr(quiet_window, "checkpoint", lambda *a, **k: True)
    monkeypatch.setattr(root_key, "deploy_enabled", lambda *a, **k: True)
    p = tmp_path / "e.db"
    db.init_db(p)
    c = db.get_connection(p)
    import auto_onboard as ao
    import collect_log
    c.executescript(collect_log.TABLE_SQL)
    ao.save_segment(c, "10.99.190.")
    for n, ip in (("A", IP_A), ("B", IP_B)):
        db.insert_hardware(c, asset_serial="E" + n, hostname="lx-e" + n.lower(), ip=ip, os=RHEL, collect_ok=0,
                           asset_status="使用中", environment="測試")
        c.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) "
                  "VALUES (datetime('now','localtime'), ?, 1, '22')", (ip,))
    c.commit()
    yield c
    c.close()


def _aud(c, ip, *, ok, stage, msg, when):
    c.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, stage, message, "
              "output, created_at) VALUES (?, 'linux', 'admin', 'manual', 't', ?, ?, ?, '', ?)",
              (ip, ok, stage, msg, when))
    c.commit()


def _collect_ok(c, ip, when):
    c.execute("UPDATE hardware SET collect_ok = 1, collect_checked_at = ? WHERE ip = ?", (when, ip))
    c.commit()


def _dispatch(c):
    import collect_dispatch as cd
    cd.run_dispatch(c, f"{IP_A},{IP_B}", prober=lambda i: [22], ttl_prober=lambda i: None, gap_seconds=0,
                    ssh_prober=lambda i, *a, **k: (False, "Permission denied (publickey)"),
                    winrm_runner=lambda *a, **k: None)


def _scene(c, *, a=True, b=True):
    """A：納管成功 → VMware 拒絕（重判）。B：VMware 拒絕 → 納管成功（豁免）。"""
    import onboard_engine as eng
    _dispatch(c)
    if a:
        _aud(c, IP_A, ok=1, stage="execute", msg="納管成功", when=_at(60))
        _collect_ok(c, IP_A, _at(60))
        _aud(c, IP_A, ok=0, stage="refused", msg=eng.ESXI_REFUSED_MESSAGE, when=_at(61))
    if b:
        _aud(c, IP_B, ok=0, stage="refused", msg=eng.ESXI_REFUSED_MESSAGE, when=_at(60))
        _aud(c, IP_B, ok=1, stage="execute", msg="納管成功", when=_at(61))
        _collect_ok(c, IP_B, _at(61))


def _rows(c):
    import collect_dispatch as cd
    lr = cd.latest_run(c)
    return lr, {x["ip"]: x for x in lr["results"]}


def _invariants(lr):
    """照 verify_numbers.py 納管頁那兩條不變式的條件（第 1283～1287 行）。"""
    import collect_dispatch as cd
    ov = [r for r in lr["results"] if r.get("overlay_at")]
    ok1 = all(r["overlay_at"] > (r.get("collected_at") or "") and r["status"] == cd.STATUS_COLLECTED for r in ov)
    ok2 = len(ov) == (lr.get("merged") or {}).get("overlaid", 0)
    return ok1, ok2


def test_rejudged_row_loses_overlay_marks(conn):
    import collect_dispatch as cd
    _scene(conn, b=False)
    lr, rows = _rows(conn)
    a = rows[IP_A]
    assert a["status"] == cd.STATUS_NOT_ONBOARDABLE and a["not_onboardable_kind"] == "esxi", a
    assert "overlay_at" not in a and "overlay_from" not in a, a
    assert lr["merged"]["overlaid"] == 0 == sum(1 for r in lr["results"] if r.get("overlay_at"))


def test_exempt_row_keeps_overlay_marks(conn):
    import collect_dispatch as cd
    _scene(conn, a=False)
    lr, rows = _rows(conn)
    b = rows[IP_B]
    assert b["status"] == cd.STATUS_COLLECTED and b.get("overlay_at") and b.get("overlay_from"), b
    assert lr["merged"]["overlaid"] == 1 == sum(1 for r in lr["results"] if r.get("overlay_at"))


def test_mixed_batch_counts_and_invariants(conn):
    import collect_dispatch as cd
    _scene(conn)
    lr, rows = _rows(conn)
    assert rows[IP_A]["status"] == cd.STATUS_NOT_ONBOARDABLE and not rows[IP_A].get("overlay_at")
    assert rows[IP_B]["status"] == cd.STATUS_COLLECTED and rows[IP_B].get("overlay_at")
    assert lr["merged"]["overlaid"] == 1
    assert _invariants(lr) == (True, True)
    assert lr["by_tab"].get(cd.TAB_ESXI) == 1 and lr["by_tab"].get(cd.TAB_SSH) == 1, lr["by_tab"]
