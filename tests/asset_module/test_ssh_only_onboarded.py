"""2026-12-14 使用者：「22 有通也納管完畢，才能用 webit3scan 試著登入」。

整片網段收集時，還沒納管的主機沒有收集帳號，去試只會在對方主機留登入失敗紀錄。
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402

REAL_SSH_GATE = True  # 這個檔驗的就是閘門本身，不要被 conftest 打開
import db  # noqa: E402


def _conn(tmp):
    p = Path(tmp) / "t.db"
    db.init_db(p)
    return db.get_connection(p)


def _seed(conn, ip, serial, collect_ok):
    db.insert_hardware(conn, asset_serial=serial, ip=ip, collect_ok=collect_ok,
                       environment="正式", asset_status="使用中")


def _run(conn, ip):
    tried = []

    def ssh_prober(host):
        tried.append(host)
        return True, None

    out = cd.run_dispatch(conn, ip, prober=lambda _ip: [22], ssh_prober=ssh_prober)
    return out["results"][0], tried


def test_沒納管過的主機_22通也不試登入():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        _seed(conn, "10.0.0.1", "A-1", collect_ok=None)
        r, tried = _run(conn, "10.0.0.1")
        assert tried == []
        assert r["status"] == cd.STATUS_NEEDS_CREDENTIAL
        assert "還沒納管" in r["message"] and "未用" in r["message"]
        conn.close()


def test_試過失敗而且從沒納管成功的_也不再試():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        _seed(conn, "10.0.0.1", "A-1", collect_ok=0)
        r, tried = _run(conn, "10.0.0.1")
        assert tried == []
        conn.close()


def test_沒登記的IP_也不試登入():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        r, tried = _run(conn, "10.0.0.9")
        assert tried == []
        assert r["status"] == cd.STATUS_NEEDS_CREDENTIAL
        conn.close()


def test_已納管的主機_照常登入收集():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        _seed(conn, "10.0.0.1", "A-1", collect_ok=1)
        r, tried = _run(conn, "10.0.0.1")
        assert tried == ["10.0.0.1"]
        assert r["status"] == cd.STATUS_COLLECTED
        conn.close()


def test_納管過但帳號後來壞掉的_仍要試_才看得出壞了():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        _seed(conn, "10.0.0.1", "A-1", collect_ok=0)
        # W-U96a-R4：納管後收集紀錄要 ok=1 才算這台的證據（ok=0 不算，見 test_u96_r2 的 R4 測試）
        conn.execute("CREATE TABLE IF NOT EXISTS collect_attempt_log "
                     "(kind TEXT, target TEXT, ok INTEGER)")
        conn.execute("INSERT INTO collect_attempt_log (kind, target, ok) VALUES ('post_onboard', 'A-1', 1)")
        conn.commit()
        r, tried = _run(conn, "10.0.0.1")
        assert tried == ["10.0.0.1"]
        conn.close()


def test_有一筆納管成功紀錄的_照常試登入():
    # U96-R1 P3：納管紀錄沒有資產序號，只能比時間——要在現役那筆登記建立之後才算這台的證據
    # （以前寫死 2026-12-14，早於這筆登記的建立時間＝可能是同位址舊機的紀錄，現在不算）
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        _seed(conn, "10.0.0.1", "A-1", collect_ok=0)
        conn.execute(
            "INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, "
            "stage, message, created_at) VALUES ('10.0.0.1', 'linux', 'root', 'manual', 't', 1, "
            "'done', 'ok', datetime('now','localtime'))")
        conn.commit()
        r, tried = _run(conn, "10.0.0.1")
        assert tried == ["10.0.0.1"]
        conn.close()


def test_納管失敗的紀錄不算納管():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        conn.execute(
            "INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, triggered_by, ok, "
            "stage, message, created_at) VALUES ('10.0.0.1', 'linux', 'root', 'manual', 't', 0, "
            "'connect', 'denied', '2026-12-14 10:00:00')")
        conn.commit()
        r, tried = _run(conn, "10.0.0.1")
        assert tried == []
        conn.close()
