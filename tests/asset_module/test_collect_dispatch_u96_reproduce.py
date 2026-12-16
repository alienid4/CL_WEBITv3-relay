"""W-U96a (g)：方案判定表裡兩個「先重現再修」（Antigravity 1b、2b）。

1b `_ssh_onboarded`：只看「歷史上有沒有納管成功」→ IP 之後被取消納管、或那個 IP 的登記已經全部退役
   （位址回收），仍會拿收集帳號去試 SSH 登入，在對方主機留登入失敗紀錄。
2b `_known_asset`：registered_ips 會把「一格多個 IP」拆開，_known_asset 卻用整格精確比對——
   拆出來的 IP 被當成沒登記（VMware／設備的登記判定就吃不到）；同一個 IP 有退役與現役兩筆時拿到退役那筆。

這支模組要驗閘門本身，所以不吃 conftest 的「預設打開 SSH 閘門」。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402

REAL_SSH_GATE = True


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _hw(conn, serial, ip, status="使用中", collect_ok=None, os=None):
    db.insert_hardware(conn, asset_serial=serial, ip=ip, hostname=f"h-{serial}", environment="測試",
                       asset_status=status, collect_ok=collect_ok, os=os)


def _audit(conn, ip, ok, trigger="manual"):
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, created_at) "
                 "VALUES (?, 'linux', ?, ?, datetime('now','localtime'))", (ip, trigger, ok))
    conn.commit()


def _onb(conn, ip):
    return cd._ssh_onboarded(conn, ip, cd._known_asset(conn, ip))


# ---------------------------------------------------------------- 1b
def test_1b_納管成功過_之後取消納管_不再自動試SSH(conn):
    _hw(conn, "A-1", "10.99.9.50")
    _audit(conn, "10.99.9.50", 1)
    assert _onb(conn, "10.99.9.50") is True
    _audit(conn, "10.99.9.50", 1, trigger="revoke")
    assert _onb(conn, "10.99.9.50") is False


def test_1b_IP登記已全部退役_位址回收_不再自動試SSH(conn):
    _hw(conn, "OLD-1", "10.99.9.51", status="報廢", collect_ok=1)
    _audit(conn, "10.99.9.51", 1)
    assert _onb(conn, "10.99.9.51") is False


def test_1b_退役那筆的collect_ok不算證據_現役那筆才算(conn):
    _hw(conn, "OLD-2", "10.99.9.52", status="報廢", collect_ok=1)
    _hw(conn, "NEW-2", "10.99.9.52", collect_ok=None)
    # 新那台從沒納管、也沒收過；舊那台的 collect_ok=1 不能讓新那台被拿去試登入
    import post_onboard
    assert post_onboard.never_ran(conn, "NEW-2", "10.99.9.52") is True
    assert _onb(conn, "10.99.9.52") is False


def test_1b_沒變的情況照舊_現役且納管成功_要試(conn):
    _hw(conn, "A-3", "10.99.9.53", collect_ok=1)
    assert _onb(conn, "10.99.9.53") is True
    _hw(conn, "A-4", "10.99.9.54")
    _audit(conn, "10.99.9.54", 1)
    assert _onb(conn, "10.99.9.54") is True
    # 完全沒登記、但納管成功過：U96-R1 P3 起不試（沒有登記就沒有可比對的對象，寧可少連）
    _audit(conn, "10.99.9.55", 1)
    assert cd._ssh_onboarded(conn, "10.99.9.55", None) is False
    # 取消納管之後又重新納管成功：最後一個動作是納管 → 照試
    _hw(conn, "A-6", "10.99.9.57")
    _audit(conn, "10.99.9.57", 1)
    _audit(conn, "10.99.9.57", 1, trigger="revoke")
    _audit(conn, "10.99.9.57", 1)
    assert _onb(conn, "10.99.9.57") is True


def test_1b_走完整流程_取消納管後22通_沒有登入嘗試(conn):
    _hw(conn, "A-5", "10.99.9.56")
    _audit(conn, "10.99.9.56", 1)
    _audit(conn, "10.99.9.56", 1, trigger="revoke")
    tried = []
    out = cd.run_dispatch(conn, "10.99.9.56", prober=lambda ip: [22], ttl_prober=lambda ip: None,
                          ssh_prober=lambda ip: tried.append(ip) or (True, None), gap_seconds=0)
    assert tried == []
    assert out["results"][0]["status"] == cd.STATUS_NEEDS_CREDENTIAL


# ---------------------------------------------------------------- 2b
def test_2b_一格多個IP_拆出來的IP認得到登記(conn):
    _hw(conn, "M-1", "10.99.9.21, 10.99.9.22", os="Red Hat Enterprise Linux 8")
    assert "10.99.9.22" in cd.registered_ips(conn)
    a = cd._known_asset(conn, "10.99.9.22")
    assert a is not None and a["asset_serial"] == "M-1"
    assert cd._known_assets(conn, ["10.99.9.22"])["10.99.9.22"]["asset_serial"] == "M-1"
    # 前綴相同的不可以誤認（10.99.9.2 不是 10.99.9.21／22）
    assert cd._known_asset(conn, "10.99.9.2") is None
    assert "10.99.9.2" not in cd._known_assets(conn, ["10.99.9.2"])


def test_2b_同一IP_退役與現役各一筆_拿現役那筆(conn):
    _hw(conn, "OLD-9", "10.99.9.60", status="報廢")
    _hw(conn, "NEW-9", "10.99.9.60")
    assert cd._known_asset(conn, "10.99.9.60")["asset_serial"] == "NEW-9"
    assert cd._known_assets(conn, ["10.99.9.60"])["10.99.9.60"]["asset_serial"] == "NEW-9"


def test_2b_只有退役那筆_照舊回那筆_不當成沒登記(conn):
    _hw(conn, "OLD-8", "10.99.9.61", status="報廢")
    assert cd._known_asset(conn, "10.99.9.61")["asset_serial"] == "OLD-8"


def test_2b_一格多IP_走完整流程_結果算已登記(conn):
    _hw(conn, "M-2", "10.99.9.70; 10.99.9.71", os="Red Hat Enterprise Linux 8")
    out = cd.run_dispatch(conn, "10.99.9.71", prober=lambda ip: None, ttl_prober=lambda ip: None,
                          gap_seconds=0)
    r = out["results"][0]
    assert r["registered"] and r["asset_serial"] == "M-2"
