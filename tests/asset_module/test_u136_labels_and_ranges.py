"""W-FIX-U136（3）標示、（5）版本範圍字樣。全部假資料、假位址 10.99.235.x、不連線。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import appliance_suspect as aps  # noqa: E402
import db  # noqa: E402
import onboard_eligibility as oe  # noqa: E402

REAL_SSH_GATE = True
OTHER = "Other 4.x or later Linux (64-bit)"
P = "10.99.235."


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "l.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    aps._reset_for_test()
    monkeypatch.setattr(oe, "_VMWARE_ID", None)
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    monkeypatch.setattr(oe, "resolver_health", lambda conn: ("ok", "vc.example"))
    from fleet_cache import clear
    clear()
    yield
    aps._reset_for_test()


def _seed(conn, serial, ip, os_, **extra):
    db.insert_hardware(conn, asset_serial=serial, ip=ip, os=os_, hostname=f"h-{serial.lower()}", environment="測試",
                       asset_status="使用中", collect_ok=extra.pop("collect_ok", 0), **extra)
    conn.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) "
                 "VALUES (datetime('now','localtime'), ?, 1, '22')", (ip,))
    conn.commit()


# ── （5）版本範圍 ──
@pytest.mark.parametrize("text,hit", [
    ("CentOS 4/5 or later (64-bit)", True),
    ("Red Hat Enterprise Linux 6 or later (64-bit)", True),
    ("CentOS 6/7 (64-bit)", True),
    ("Oracle Linux 7 or higher", True),
    ("Red Hat Enterprise Linux 8 (64-bit)", False),
    ("CentOS 7 (64-bit)", False),
    ("Linux x86/64", False),           # 斜線兩邊不是數字
    ("", False), (None, False),
])
def test_multi_version_text(text, hit):
    assert aps.multi_version(text) is hit


@pytest.mark.parametrize("os_", ["CentOS 4/5 or later (64-bit)", "Red Hat Enterprise Linux 6 or later (64-bit)",
                                 "CentOS 6/7 (64-bit)"])
def test_range_os_auto_skipped(conn, os_):
    ip = P + "1"
    _seed(conn, "R1", ip, os_)
    got = aps.auto_os_skip(conn, [{"ip": ip}])
    assert ip in got and aps.AUTO_OS_SKIP_WHY in got[ip] and "版本範圍" in got[ip], got


def test_single_version_not_skipped(conn):
    ip = P + "2"
    _seed(conn, "R2", ip, "Red Hat Enterprise Linux 8 (64-bit)")
    assert aps.auto_os_skip(conn, [{"ip": ip}]) == {}


def test_range_os_manual_single_not_blocked(conn):
    """人工單台不受影響：版本範圍字樣不讓登入前的共用關卡擋下。"""
    ip = P + "3"
    _seed(conn, "R3", ip, "Red Hat Enterprise Linux 6 or later (64-bit)")
    assert oe.platform_refusal(conn, ip, ip, "linux") is None
    assert oe.login_target_refusal(conn, ip)[1] is None


def test_range_os_batch_not_run(conn):
    import batch_onboard_service as bos
    ip = P + "4"
    _seed(conn, "R4", ip, "CentOS 4/5 or later (64-bit)")
    b = bos.classify_targets(conn, [ip])
    assert ip not in {x["ip"] for x in b["run"]}, b


# ── （3）標示 ──
def test_refusal_entry_appliance_has_own_flag():
    e = oe.refusal_entry({"ip": P + "9"}, ("appliance", "疑似設備・待確認：x"))
    assert e["vmware"] is False and e["vmware_unknown"] is False and e["suspect"] is True
    v = oe.refusal_entry({"ip": P + "9"}, ("vmware", "VMware"))
    assert v["vmware"] is True and v["vmware_unknown"] is False and v["suspect"] is False
    u = oe.refusal_entry({"ip": P + "9"}, ("unknown", "判斷出錯"))
    assert u["vmware"] is False and u["vmware_unknown"] is True and u["suspect"] is False


def test_golive_appliance_code():
    import golive_run as gr
    d = gr._vmware_denied(("appliance", "疑似設備・待確認：x"))
    assert d.code == gr.APPLIANCE_SUSPECT_CODE != gr.VMWARE_UNKNOWN_CODE
    assert gr._vmware_denied(("unknown", "x")).code == gr.VMWARE_UNKNOWN_CODE
    assert gr._vmware_denied(("vmware", "x")).code == "vmware"


def test_account_migration_appliance_state(conn, monkeypatch):
    import collect_account_migration as cam
    ip = P + "5"
    _seed(conn, "R5", ip, OTHER)
    called = []
    d = cam.probe_one(conn, "R5", ip, None, _probe=lambda *a, **k: called.append(a))
    assert d["state"] == cam.SUSPECT and not called, d
    assert "疑似設備" in cam._why(d) and "VMware" not in cam._why(d)


def test_suspect_dispatch_message_not_other_way(conn):
    """疑似設備的逐列訊息不寫「另有納管方式」（疑似設備沒有另一種納管方式）。"""
    import collect_dispatch as cd
    assert cd.nok_sentence("suspect") == cd.SUSPECT_SENTENCE and cd.NOT_ONBOARDABLE_TEXT not in cd.SUSPECT_SENTENCE
    assert cd.nok_sentence("esxi") == cd.NOT_ONBOARDABLE_SENTENCE


def test_win_onboard_suspect_message_not_other_way(conn):
    import collect_dispatch as cd
    import win_onboard
    ip = P + "6"
    _seed(conn, "R6", ip, OTHER)
    why = win_onboard.refusal(conn, ip, {"asset_serial": "R6"}, "linux")
    assert why and "疑似設備" in why and cd.NOT_ONBOARDABLE_TEXT not in why, why


def test_batch_auto_vue_no_other_way_wording():
    vue = (ROOT / "APP" / "asset-module" / "frontend" / "components" / "v2" / "BatchAuto.vue").read_text("utf-8")
    assert "另有納管方式" not in vue


def test_photon_batch_reason_says_vmware(conn):
    import batch_onboard_service as bos
    ip = P + "7"
    _seed(conn, "R7", ip, "VMware Photon OS (64-bit)")
    b = bos.classify_targets(conn, [ip])
    x = next((x for x in b["excluded"] if x["ip"] == ip), None)
    assert x, b
    assert x["kind"] == "esxi" and "VMware" in x["reason"], x
