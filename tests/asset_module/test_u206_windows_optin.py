"""U206④（審查必修 1）：同位址現役＋退役時改收現役那筆，「要不要登入、用哪個收集帳號」也跟著照現役那筆。

Windows 走 WinRM：要不要登入看挑到那筆登記的納管勾選（win_onboard.collect_block，本檔不替身化）；
WinRM 憑證是按位址挑的。收集帳號欄（hardware.collect_account）只有 SSH 那條用。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import credential_store  # noqa: E402
import db  # noqa: E402
import manage_state  # noqa: E402
import service_inventory  # noqa: E402
import software_inventory  # noqa: E402
import win_onboard  # noqa: E402
import winrm_collector  # noqa: E402

IP = "10.99.4.1"
KINDS = {"service": service_inventory.collect_services, "software": software_inventory.collect_software}
WIN_SERVICES = 'LISTEN 0 0 0.0.0.0:3389 *:* users:(("svchost"))\n'
WIN_SOFTWARE = "SRC=registry\r\nPKG\t7-Zip\t23.01\tx64\t20240115\tIgor Pavlov\r\n"
SSH_SS = 'LISTEN 0 128 0.0.0.0:22 0.0.0.0:* users:(("sshd",pid=1,fd=3))\n'
SSH_RPM = "SRC=rpm\nPKG\tbash\t5.1\tx86_64\t1700000000\tVendor\n"


@pytest.fixture()
def make(tmp_path):
    """make(登記清單, 開放埠)：每筆＝(序號, 資產狀態, 收集帳號[, 作業系統])，同一個位址、同一個主機名。"""
    made = []

    def _make(registrations, ports):
        p = tmp_path / f"t{len(made)}.db"
        db.init_db(p)
        conn = db.get_connection(p)
        made.append(conn)
        for serial, status, account, *os_name in registrations:
            db.insert_hardware(conn, asset_serial=serial, hostname="app1", ip=IP,
                               asset_status=status, collect_ok=1, os=os_name[0] if os_name else None)
            conn.execute("UPDATE hardware SET collect_account = ? WHERE asset_serial = ?", (account, serial))
        conn.execute("INSERT INTO scan_history (ip, scan_ok, open_ports, scan_time) "
                     "VALUES (?, 1, ?, '2026-07-21 10:00:00')", (IP, ports))
        conn.commit()
        return conn

    yield _make
    for c in made:
        c.close()


@pytest.fixture()
def winrm(monkeypatch):
    """記下有沒有取憑證、有沒有登入；不連任何主機。"""
    calls = []

    def pick(conn, ip, kind=None, use_pref=True):
        calls.append(("pick", ip))
        return "cred"

    def get(conn, name, key_path=None):
        calls.append(("get", name))
        return "u", "FAKE-TEST-PW-not-real"

    monkeypatch.setattr(credential_store, "pick_for_host", pick)
    monkeypatch.setattr(credential_store, "get_for_use", get)
    monkeypatch.setattr(credential_store, "audit_use", lambda *a, **k: None)
    monkeypatch.setattr(winrm_collector, "collect_services",
                        lambda ip, u, p, **k: calls.append(("login", ip)) or WIN_SERVICES)
    monkeypatch.setattr(winrm_collector, "collect_software",
                        lambda ip, u, p: calls.append(("login", ip)) or WIN_SOFTWARE)
    return calls


def _opt_in(conn, serial):
    key = win_onboard.key_for(conn, IP, {"hostname": "app1", "asset_serial": serial})
    conn.execute("INSERT INTO win_onboard_state (machine_key, ip, asset_serial, opted_in) VALUES (?,?,?,1)",
                 (key, IP, serial))
    conn.commit()


BOTH = [("A-OLD", "報廢", "acc-old"), ("Z-LIVE", "使用中", "acc-live")]


@pytest.mark.parametrize("kind", list(KINDS))
def test_Windows_現役已勾納管_會登入_結果掛現役(make, winrm, kind):
    conn = make(BOTH, "3389,445")
    _opt_in(conn, "Z-LIVE")
    r = KINDS[kind](conn)
    assert [h["asset_serial"] for h in r["hosts"]] == ["Z-LIVE"] and r["failed"] == []
    assert ("login", IP) in winrm


@pytest.mark.parametrize("kind", list(KINDS))
def test_Windows_現役未勾納管_擋下_不取憑證(make, winrm, kind):
    conn = make(BOTH, "3389,445")
    r = KINDS[kind](conn)
    assert [(f["asset_serial"], f["error"]) for f in r["failed"]] == [("Z-LIVE", win_onboard.NOT_OPTED_COLLECT)]
    assert r["hosts"] == [] and winrm == []


@pytest.mark.parametrize("kind", list(KINDS))
def test_Windows_只有退役登記_即使勾過也擋下_不取憑證(make, winrm, kind):
    conn = make([("A-OLD", "報廢", "acc-old")], "3389,445")
    _opt_in(conn, "A-OLD")
    r = KINDS[kind](conn)
    assert [(f["asset_serial"], f["error"]) for f in r["failed"]] == [("A-OLD", win_onboard.NOT_OPTED_COLLECT)]
    assert winrm == []


@pytest.fixture()
def ssh_accounts(monkeypatch):
    used = []

    def runner_for(ip, key_path, account=None):
        used.append(account)
        return lambda host, cmd: SSH_RPM if "rpm" in cmd else ("" if "systemctl" in cmd else SSH_SS)

    monkeypatch.setattr(manage_state, "_runner_for", runner_for)
    return used


@pytest.mark.parametrize("kind", list(KINDS))
def test_SSH_用現役那筆的收集帳號(make, ssh_accounts, kind):
    KINDS[kind](make(BOTH, "22"))
    assert ssh_accounts == ["acc-live"]


@pytest.mark.parametrize("kind", list(KINDS))
def test_SSH_只有退役登記_照舊用那筆的收集帳號(make, ssh_accounts, kind):
    KINDS[kind](make([("A-OLD", "報廢", "acc-old")], "22"))
    assert ssh_accounts == ["acc-old"]


@pytest.mark.parametrize("kind", list(KINDS))
def test_釘住現況_已知行為改變_只有退役那筆勾過納管_主機名相同_改後會登入(make, winrm, kind):
    """納管勾選記在「同一台」的身分鍵（主機名＋位址）上：改前挑退役那筆會擋下，改挑現役後放行。"""
    conn = make(BOTH, "3389,445")
    _opt_in(conn, "A-OLD")
    r = KINDS[kind](conn)
    assert [h["asset_serial"] for h in r["hosts"]] == ["Z-LIVE"] and r["failed"] == []
    assert ("login", IP) in winrm


@pytest.mark.parametrize("kind", list(KINDS))
def test_釘住現況_已知行為改變_退役是Windows現役是Linux_改後走SSH(make, winrm, ssh_accounts, kind):
    """改前挑退役那筆：判成 Windows、未納管而擋下。改挑現役後照現役的作業系統走 SSH。"""
    conn = make([("A-OLD", "報廢", "acc-old", "Windows Server 2019"),
                 ("Z-LIVE", "使用中", "acc-live", "Red Hat Enterprise Linux 8")], "22")
    r = KINDS[kind](conn)
    assert ssh_accounts == ["acc-live"] and winrm == []
    assert [h["asset_serial"] for h in r["hosts"]] == ["Z-LIVE"]
