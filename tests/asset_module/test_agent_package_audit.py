"""W-ONB1b S4／S8：換發代理金鑰要留下是哪個位址的紀錄；覆蓋率不變式要算進「非運作中」的已納管。假資料。"""
import tempfile

from test_collect_dispatch import _client
from test_onboarded_u229 import _conn, _hw

import activity
import db
import v2_hosts
import v2_onboard
import verify_numbers as vn


def _issued(conn):
    return [r["path"] for r in conn.execute("SELECT path FROM activity_log WHERE path LIKE '%換發代理金鑰%'")]


def test_換發金鑰的紀錄寫明位址與資產_不含金鑰(tmp_path):
    client, path = _client(tmp_path)
    r = client.post("/api/collect/agent-package", json={"ip": "10.99.1.20"})
    assert r.status_code == 200, r.text
    conn = db.get_connection(path)
    rows = _issued(conn)
    assert len(rows) == 1 and "10.99.1.20" in rows[0] and "AUTO-10.99.1.20" in rows[0]
    everything = str([dict(x) for x in conn.execute("SELECT * FROM activity_log")])
    assert r.json()["files"]["agent_key"] not in everything
    conn.close()


def test_紀錄寫不進去就不換發(tmp_path, monkeypatch):
    client, path = _client(tmp_path)
    assert client.post("/api/collect/agent-package", json={"ip": "10.99.1.20"}).status_code == 200
    conn = db.get_connection(path)
    before = dict(conn.execute("SELECT key_hash, created_at FROM host_api_key").fetchone())

    def boom(*a, **k):
        raise RuntimeError("寫不進去")

    monkeypatch.setattr(activity, "log", boom)
    r = client.post("/api/collect/agent-package", json={"ip": "10.99.1.20"})
    assert r.status_code == 500 and "agent_key" not in r.text
    assert dict(conn.execute("SELECT key_hash, created_at FROM host_api_key").fetchone()) == before
    conn.close()


def test_覆蓋率不變式把非運作中的已納管算進去(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        try:
            _hw(conn, "A1", "h1", "10.99.1.1", "Red Hat Enterprise Linux 9")
            _hw(conn, "A2", "h2", "10.99.1.2", "Red Hat Enterprise Linux 9")
            conn.commit()
            real = v2_hosts.machines

            def one_stale(c, *a, **k):          # 一台已納管但偵測狀態不是運作中
                return [{**m, "status": {"key": "stale", "label": "逾期未偵測"}} if m["serial"] == "A2" else dict(m)
                        for m in real(c, *a, **k)]

            monkeypatch.setattr(v2_hosts, "machines", one_stale)
            pg = v2_onboard.progress(conn)
            assert (pg["server"]["onboarded"], len(v2_hosts.listing(conn, "onboarded")["rows"])) == (1, 2)
            before, fails = len(vn.RESULTS), vn.FAILS
            vn.check_v2_batch3(conn)
            row = next(r for r in vn.RESULTS[before:] if "不算進目標" in r["name"])
            vn.FAILS = fails
            assert row["ok"] is True, row
        finally:
            conn.close()


def test_已登記的主機_紀錄裡位址跟資產序號都要有(tmp_path):
    client, path = _client(tmp_path)
    conn = db.get_connection(path)
    db.insert_hardware(conn, asset_serial="A9", ip="10.99.1.30", hostname="h9", os="Red Hat Enterprise Linux 9")
    conn.commit()
    assert client.post("/api/collect/agent-package", json={"ip": "10.99.1.30"}).status_code == 200
    rows = _issued(conn)
    assert len(rows) == 1 and "10.99.1.30" in rows[0] and "A9" in rows[0]
    conn.close()
