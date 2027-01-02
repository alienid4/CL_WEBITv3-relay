"""W-FIX-U136 M2：數字核對（verify_numbers，部署 [2d/7] 在正式機真實資料上跑）整支**不可以連任何主機**；
6.1 待納管清單（v2_onboard.pending）與批次納管預覽／分類（batch_onboard_service.classify_targets）也不可以。

做法：先用假探測把假資料準備好（收集分派一輪），再把會連線的出口全部換成「被呼叫就記錄並丟例外」：
manage_state.probe_uname、ssh_mux.run、subprocess.run／Popen、socket.socket.connect、socket.create_connection。
名稱查詢（getaddrinfo 等）一律回查無（不記錄、不算連線，只是讓測試不碰真的解析器）。
假資料至少各一筆：OS 空白＋collect_ok=0＋onboard_audit ok=1（改前 verify 會對它實問 uname）、已納管、疑似設備、VMware。
全部用 10.99.x 假位址。
"""
import socket
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402

P = "10.99.231."
#: (尾碼, 序號, 主機名, 作業系統, collect_ok)
HOSTS = [
    (1, "NC1", "nc-blank", None, 0),                                   # OS 空白、沒收過、但有納管成功稽核
    (2, "NC2", "nc-managed", "Red Hat Enterprise Linux 8 (64-bit)", 1),  # 已納管
    (3, "NC3", "nc-suspect", "Other 4.x or later Linux (64-bit)", 0),  # 疑似設備
    (4, "NC4", "nc-esxi", "VMware ESXi 7.0", 0),                       # VMware
    (5, "NC5", "nc-ubuntu", "Ubuntu Linux (64-bit)", 0),               # E2 版本不明
    (6, "NC6", "nc-rhel", "Red Hat Enterprise Linux 8 (64-bit)", 0),   # 一般未納管
]


def _no_dns(*a, **k):
    raise socket.gaierror(socket.EAI_NONAME, "test: no dns")


def _build(path: Path):
    db.init_db(path)
    c = db.get_connection(path)
    import collect_log
    c.executescript(collect_log.TABLE_SQL)
    import auto_onboard as ao
    ao.save_segment(c, P)
    for n, sn, hn, os_, ok in HOSTS:
        db.insert_hardware(c, asset_serial=sn, hostname=hn, ip=P + str(n), os=os_, collect_ok=ok,
                           asset_status="使用中", environment="測試")
        c.execute("INSERT INTO scan_history (scan_time, ip, scan_ok, open_ports) "
                  "VALUES (datetime('now','localtime'), ?, 1, '22')", (P + str(n),))
    c.execute("INSERT INTO onboard_audit (target_ip, trigger, ok, stage, created_at) "
              "VALUES (?, 'manual', 1, 'verify', '2099-01-01 00:00:00')", (P + "1",))
    c.commit()
    import collect_dispatch as cd
    cd.run_dispatch(c, ",".join(P + str(n) for n, *_ in HOSTS), prober=lambda ip: [22], ttl_prober=lambda ip: None,
                    gap_seconds=0, ssh_prober=lambda ip, *a, **k: (False, "fake"), winrm_runner=lambda *a, **k: None)
    return c


@pytest.fixture
def trapped(tmp_path, monkeypatch):
    """回 (conn, calls)：準備完假資料之後，所有連線出口都換成記錄＋丟例外。"""
    for name in ("getaddrinfo", "gethostbyaddr", "gethostbyname", "gethostbyname_ex"):
        monkeypatch.setattr(socket, name, _no_dns)
    import onboard_eligibility as oe
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    dbp = tmp_path / "nc.db"
    conn = _build(dbp)
    monkeypatch.setenv("ASSET_DB_PATH", str(dbp))
    calls: list = []

    def trap(name):
        def _f(*a, **k):
            calls.append((name, repr(a[:2])[:120]))
            raise OSError(f"test: {name} 不准被呼叫")
        return _f

    def trap_local(name, is_local):
        """本機查自己位址的兩種寫法（不送封包、不碰任何主機）另外記，不算連線；其餘照記、照丟例外：
          · manage_state 的 `hostname -I`（本機指令，查本機位址）
          · onboard_engine／run_real_scan 的 UDP（SOCK_DGRAM）connect 8.8.8.8:80——UDP connect 只設路由、不送封包
        兩種都照樣丟例外（呼叫端本來就接得住），只是不計入「連線」。"""
        def _f(*a, **k):
            (local_calls if is_local(a, k) else calls).append((name, repr(a[:2])[:120]))
            raise OSError(f"test: {name} 不准被呼叫")
        return _f

    local_calls: list = []
    _hostname_i = lambda a, k: bool(a) and list(a[0]) == ["hostname", "-I"]  # noqa: E731
    _udp = lambda a, k: bool(a) and getattr(a[0], "type", None) == socket.SOCK_DGRAM  # noqa: E731

    import manage_state
    import ssh_mux
    monkeypatch.setattr(manage_state, "probe_uname", trap("probe_uname"))
    monkeypatch.setattr(ssh_mux, "run", trap("ssh_mux.run"))
    monkeypatch.setattr(subprocess, "run", trap_local("subprocess.run", _hostname_i))
    monkeypatch.setattr(subprocess, "Popen", trap("subprocess.Popen"))
    monkeypatch.setattr(socket.socket, "connect", trap_local("socket.connect", _udp))
    monkeypatch.setattr(socket, "create_connection", trap("socket.create_connection"))
    yield conn, calls
    conn.close()


def test_fixture_really_has_the_case_that_used_to_probe(trapped):
    """前提：OS 空白那台在「排程自動納管」眼中是可以實問的（collect_login_allowed＝True），
    不然這支測試測不到改前那條實問路徑。"""
    conn, _calls = trapped
    import manage_state
    assert manage_state.collect_login_allowed(conn, P + "1") is True


def test_verify_numbers_whole_run_never_connects(trapped):
    conn, calls = trapped
    import importlib
    vn = importlib.import_module("verify_numbers")
    importlib.reload(vn)
    vn.main()
    assert calls == [], f"verify_numbers 整支跑完不可以連任何主機，卻呼叫了：{calls[:10]}"
    assert vn.CHECKS > 100, "整支 verify_numbers 要真的跑過（不是一開始就出錯）"


def test_check_appliance_suspect_never_connects(trapped):
    conn, calls = trapped
    import verify_numbers as vn
    out = vn.check_appliance_suspect(conn)
    assert calls == [], calls
    assert out and not [r for r in out if "出錯" in str(r.get("name"))], out


def test_pending_list_never_connects(trapped):
    conn, calls = trapped
    import v2_onboard
    v2_onboard.pending(conn)
    assert calls == [], calls


def test_batch_preview_classify_never_connects(trapped):
    conn, calls = trapped
    import batch_onboard_service
    batch_onboard_service.classify_targets(conn, [P + str(n) for n, *_ in HOSTS] + [P + "0/24"])
    assert calls == [], calls


def test_find_candidates_without_probe_never_connects(trapped):
    """verify 用的「不實問」候選清單：同一份候選、平台不靠實問。"""
    conn, calls = trapped
    import auto_onboard
    cs = auto_onboard.find_candidates(conn, allow_probe=False)
    assert calls == [], calls
    assert P + "1" in {c["ip"] for c in cs}
