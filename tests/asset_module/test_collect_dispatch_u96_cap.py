"""W-U96a (a)(b)：「開始收集」上限改算「實際要探的位址數」＋範圍簡寫／IPv6／輸入順序。

使用者 2026-12-16：「我們主機才幾千台，很多網段只有少數IP，你的想法有問題」——
以前勾「只掃已登記」也是先把網段展開（約 180 個 /24 ≈ 4.5 萬個位址）才驗 2 萬上限，實際只會探幾千個卻被擋。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402


@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    yield c
    c.close()


def _bulk(conn, ips, status="使用中", env="測試"):
    conn.executemany("INSERT INTO hardware (asset_serial, ip, hostname, asset_status, environment) VALUES (?,?,?,?,?)",
                     [(f"S-{ip}", ip, f"h-{ip}", status, env) for ip in ips])
    conn.commit()


def _ips(n, second=99):
    """n 個 10.<second>.x.y（每段 250 個，y 從 1 開始，不碰網路／廣播位址）。"""
    return [f"10.{second}.{i // 250}.{i % 250 + 1}" for i in range(n)]


# ---------------------------------------------------------------- (a) 交集後才驗上限
def test_a_180個24段_展開超過2萬_只掃已登記照樣收得了(conn):
    _bulk(conn, [f"10.99.{s}.10" for s in range(180)])
    ranges = "\n".join(f"10.99.{s}.0/24" for s in range(180))
    with pytest.raises(ValueError):
        cd.parse_targets(ranges)                 # 整片展開（沒勾只掃已登記）照舊擋：180×254＞2 萬
    text, label = cd.registered_targets(conn, ranges)
    assert len(text.split("\n")) == 180 and "180 個" in label


def test_a_剛好2萬照收_2萬零一擋下_訊息講實際要探幾個(conn):
    _bulk(conn, _ips(20000))
    text, _ = cd.registered_targets(conn, "10.99.0.0/16")
    assert len(text.split("\n")) == cd.HARD_MAX_TARGETS == 20000
    assert len(cd.parse_targets(text)) == 20000              # API 那邊再 parse 一次也過得了
    _bulk(conn, ["10.99.200.1"])
    with pytest.raises(ValueError) as e:
        cd.registered_targets(conn, "10.99.0.0/16")
    assert "20001" in str(e.value) and "上限" in str(e.value)


def test_a_多段合計後再驗_直接指定加已登記超過也擋(conn):
    _bulk(conn, _ips(19999))
    text, label = cd.registered_targets(conn, "10.99.0.0/17\n10.99.128.0/17\n10.99.255.1")
    assert len(text.split("\n")) == 20000 and "直接指定 1 個" in label
    with pytest.raises(ValueError) as e:
        cd.registered_targets(conn, "10.99.0.0/17\n10.99.128.0/17\n10.99.255.1\n10.99.255.2")
    assert "20001" in str(e.value)


def test_a_單段最寬16_15直接擋(conn):
    _bulk(conn, ["10.99.9.20"])
    assert cd.registered_targets(conn, "10.99.0.0/16")[0] == "10.99.9.20"
    with pytest.raises(ValueError) as e:
        cd.registered_targets(conn, "10.99.0.0/15")
    assert "/16" in str(e.value)
    with pytest.raises(ValueError):
        cd.registered_targets(conn, "10.0.0.0/8")


def test_a_空範圍_空白仍擋_篩空仍是提示(conn):
    _bulk(conn, ["10.99.9.20"])
    with pytest.raises(ValueError) as e:
        cd.registered_targets(conn, "   ")
    assert "空白不代表全部" in str(e.value)
    with pytest.raises(cd.NoRegisteredInRange):
        cd.registered_targets(conn, "10.99.7.0/24")


def test_a_沒勾只掃已登記_整片展開的上限照舊():
    assert len(cd.parse_targets("\n".join(_ips(20000)))) == 20000
    with pytest.raises(ValueError) as e:
        cd.parse_targets("\n".join(_ips(20001)))
    assert "20001" in str(e.value)
    with pytest.raises(ValueError):
        cd.parse_targets("10.0.0.0/16")


def test_a_只算可用主機位址_網路與廣播位址不算_31與32照算(conn):
    _bulk(conn, ["10.99.9.0", "10.99.9.255", "10.99.9.7", "10.99.8.254", "10.99.8.255"])
    text, _ = cd.registered_targets(conn, "10.99.9.0/24")
    assert text.split("\n") == ["10.99.9.7"]
    text, _ = cd.registered_targets(conn, "10.99.8.254/31")
    assert text.split("\n") == ["10.99.8.254", "10.99.8.255"]


def test_a_API_180段只掃已登記_不再被上限擋(tmp_path, monkeypatch):
    import api
    from fastapi.testclient import TestClient

    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    _bulk(c, [f"10.99.{s}.10" for s in range(180)])
    c.close()

    def _get_db():
        cc = db.get_connection(p)
        try:
            yield cc
        finally:
            cc.close()

    got = {}

    def fake_run(conn, targets, triggered_by=None, full=True, **kw):
        got.update(targets=targets, **kw)
        return {"run_id": 1, "total": 180, "collected": 0, "needs_action": 0, "not_onboardable": 0,
                "empty_addresses": 0, "by_status": {}, "by_route": {}, "results": []}

    monkeypatch.setattr(cd, "run_dispatch", fake_run)
    api.app.dependency_overrides[api.get_db] = _get_db
    api.app.dependency_overrides[api.require_auth] = lambda: {"username": "tester", "role": "admin"}
    try:
        client = TestClient(api.app, raise_server_exceptions=False)
        ranges = "\n".join(f"10.99.{s}.0/24" for s in range(180))
        r = client.post("/api/collect/dispatch", json={"targets": ranges, "registered_only": True})
        assert r.status_code == 200, r.text
        assert len(got["targets"].split("\n")) == 180
        r = client.post("/api/collect/dispatch", json={"targets": "10.99.0.0/15", "registered_only": True})
        assert r.status_code == 400 and "/16" in r.json()["detail"], r.text
    finally:
        api.app.dependency_overrides.pop(api.get_db, None)
        api.app.dependency_overrides.pop(api.require_auth, None)


# ---------------------------------------------------------------- (b) 範圍簡寫／IPv6／順序
def test_b_範圍簡寫結束值要0到255():
    assert len(cd.parse_targets("10.99.1.10-255")) == 246
    for bad in ("10.99.1.10-256", "10.99.1.10-300", "10.99.1.10-abc", "10.99.1.10-"):
        with pytest.raises(ValueError):
            cd.parse_targets(bad)


def test_b_IPv6一律明確拒絕(conn):
    for bad in ("2001:db8::1", "2001:db8::/120", "2001:db8::1-5", "10.99.1.1\n::1"):
        with pytest.raises(ValueError) as e:
            cd.parse_targets(bad)
        assert "不支援 IPv6" in str(e.value)
    _bulk(conn, ["10.99.9.20"])
    with pytest.raises(ValueError) as e:
        cd.registered_targets(conn, "10.99.9.0/24\n2001:db8::/120")
    assert "不支援 IPv6" in str(e.value)


def test_b_只掃已登記_結果照輸入順序_同段照IP排序(conn):
    _bulk(conn, ["10.99.9.30", "10.99.9.20", "10.99.5.7", "10.99.1.1"])
    text, _ = cd.registered_targets(conn, "10.99.9.0/24\n10.99.1.1\n10.99.5.0/24\n10.99.9.20")
    assert text.split("\n") == ["10.99.9.20", "10.99.9.30", "10.99.1.1", "10.99.5.7"], "重複的只算第一次出現"


def test_b_範圍簡寫在只掃已登記裡_照樣驗0到255(conn):
    _bulk(conn, ["10.99.8.5"])
    assert cd.registered_targets(conn, "10.99.8.1-9")[0] == "10.99.8.5"
    with pytest.raises(ValueError):
        cd.registered_targets(conn, "10.99.8.1-999")
