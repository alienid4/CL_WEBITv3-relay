"""U106：還沒納管的主機，收集時完全不可以被收集帳號連線（含判平台時的 uname 實問）。

起因：_do_ssh 先判平台（collect_platform_of 第 3 步會真的 ssh <收集帳號>@主機 uname -s），
之後才做「沒納管不試」的守門——22 開、沒填作業系統、還沒納管的主機每收集一次就被試登入一次。
這裡把所有會連到目標主機的入口換成「一呼叫就記下來」的替身，逐情境確認呼叫次數。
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
import ssh_mux  # noqa: E402

REAL_SSH_GATE = True  # 驗的就是守門本身，不要被 conftest 打開

LOCAL = "10.99.50.1"


@pytest.fixture
def trap(monkeypatch):
    """所有會連到目標主機的入口：probe_uname、probe_collect、ssh_mux.run、subprocess 的 ssh。"""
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

    monkeypatch.setattr(manage_state, "probe_uname", _uname)
    monkeypatch.setattr(manage_state, "probe_collect", _collect)
    monkeypatch.setattr(ssh_mux, "run", _mux)
    monkeypatch.setattr(subprocess, "run", _sub)
    monkeypatch.setattr(manage_state, "local_ips", lambda: {"127.0.0.1", "localhost", LOCAL})
    monkeypatch.setattr(manage_state, "_local_runner", lambda timeout=10: (lambda ip, cmd: "collector"))
    return calls


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _seed(conn, ip, serial, collect_ok=None, host=None):
    # 作業系統欄不填（os 空白）、沒有其他同台登記、沒有 WinRM 紀錄
    db.insert_hardware(conn, asset_serial=serial, ip=ip, collect_ok=collect_ok, hostname=host or ("h" + serial),
                       environment="正式", asset_status="使用中")
    if collect_ok == 1:
        conn.execute("UPDATE hardware SET collect_checked_at='2026-12-01 00:00:00' WHERE asset_serial=?", (serial,))
    conn.commit()


def _run(conn, ip):
    # 不給 ssh_prober：走正式的 probe_collect 那條路（已換成替身）
    out = cd.run_dispatch(conn, ip, prober=lambda _ip: [22], ttl_prober=lambda _ip: None, gap_seconds=0)
    return out["results"][0]


def test_U106_未納管_22開_沒填作業系統_零連線(conn, trap):
    _seed(conn, "10.99.40.1", "A-1")
    r = _run(conn, "10.99.40.1")
    assert trap == []
    assert r["status"] == cd.STATUS_NEEDS_CREDENTIAL
    assert "還沒納管" in r["message"] and "未用" in r["message"]


def test_U106_沒登記的位址_零連線(conn, trap):
    r = _run(conn, "10.99.40.2")
    assert trap == []
    assert r["status"] == cd.STATUS_NEEDS_CREDENTIAL


def test_U106_同位址多台歸屬不明_零連線(conn, trap):
    _seed(conn, "10.99.40.3", "A-3", host="app31")
    _seed(conn, "10.99.40.3", "B-3", host="app32")
    r = _run(conn, "10.99.40.3")
    assert trap == []
    assert r["status"] == cd.STATUS_NEEDS_CREDENTIAL and "多台不同主機" in r["message"]


def test_U106_已納管_照舊實問平台並試登入(conn, trap):
    _seed(conn, "10.99.40.4", "A-4", collect_ok=1)
    r = _run(conn, "10.99.40.4")
    assert ("probe_uname", "10.99.40.4") in trap
    assert ("probe_collect", "10.99.40.4") in trap
    assert r["status"] == cd.STATUS_COLLECTED


def test_U106_收集器本機_不走SSH(conn, trap):
    _seed(conn, LOCAL, "L-1")
    r = _run(conn, LOCAL)
    assert trap == []
    assert r["status"] == cd.STATUS_COLLECTED and "收集器本機" in r["message"]


def test_U106_判平台不實問時_落到埠號推測(conn, trap):
    _seed(conn, "10.99.40.5", "A-5")
    got = manage_state.collect_platform_explain(conn, "10.99.40.5", None, asset_serial="A-5", allow_probe=False)
    assert trap == [] and got["basis"] == manage_state.BASIS_GUESS
    got = manage_state.collect_platform_explain(conn, "10.99.40.5", None, asset_serial="A-5")
    assert trap == [("probe_uname", "10.99.40.5")] and got["basis"] == manage_state.BASIS_UNAME
