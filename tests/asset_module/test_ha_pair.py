"""G8 HA 對（2.108.0，U41 批 2）：登記規則、軟刪除＋稽核、改名認回、業務系統層「HA 接手」、API 權限。假資料庫（10.99.x）。"""
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import api  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import ha_pair as hp  # noqa: E402
import hmc_collector  # noqa: E402
import san_impact as si  # noqa: E402
import san_path  # noqa: E402
import system_stats  # noqa: E402
import test_san_path as tp  # noqa: E402

ROLE_AWARE_TESTS = True
PW = "s3cure-pass!"


@pytest.fixture(autouse=True)
def _固定今天(monkeypatch):
    monkeypatch.setattr(san_path, "_now", lambda: datetime(2026, 12, 11, 12, 0, 0))


# ---------------------------------------------------------------- 業務系統層判定（純資料）
def H(k, v, api="AP01", complete=True, now_down=(), disks=1):
    return {"machine_key": k, "hostname": k, "verdict": v, "api_ids": [api], "complete": complete, "now_down": list(now_down), "disks_total": disks}


def PAIR(a, b, ra="正式", rb="HA", api="AP01", problems=None):
    return {"api_id": api, "key_a": a, "key_b": b, "cur_a": a, "cur_b": b, "role_a": ra, "role_b": rb, "problems": problems or []}


def _sys(rows, pairs, api="AP01"):
    s = [{"api_id": api, "verdict": "不受影響", "hosts": []}]
    hp.apply_to_systems(s, rows, pairs)
    return s[0]


def test_中斷_HA對方不受影響_HA接手():
    s = _sys([H("a", "中斷"), H("b", "不受影響")], [PAIR("a", "b")])
    assert s["verdict"] == "HA 接手" and "b 接手" in s["ha_note"] and not s["ha_warn"] and s["down_hosts"] == 1


def test_中斷_HA對方降級_HA接手但對方已無備援():
    s = _sys([H("a", "中斷"), H("b", "降級")], [PAIR("a", "b")])
    assert s["verdict"] == "HA 接手" and "對方已無備援" in s["ha_note"] and s["ha_warn"]


def test_兩台都中斷_維持中斷():
    s = _sys([H("a", "中斷"), H("b", "中斷")], [PAIR("a", "b")])
    assert s["verdict"] == "中斷" and "無法確認對方狀態" in s["ha_note"] and s["down_hosts"] == 2


def test_HA對方資料不足_維持中斷():
    assert _sys([H("a", "中斷"), H("b", "資料不足")], [PAIR("a", "b")])["verdict"] == "中斷"


@pytest.mark.parametrize("o", [H("b", "不受影響", complete=False), H("b", "不受影響", disks=0), H("b", "不受影響", now_down=["hdisk3"])])
def test_對方沒收齊_沒SAN碟_現在就斷_都不算接手(o):
    """審查 1／檢核 3：對方要收齊、有 SAN 碟、現在沒有斷掉的碟，才算能接手。"""
    s = _sys([H("a", "中斷"), o], [PAIR("a", "b")])
    assert s["verdict"] == "中斷" and "無法確認對方狀態" in s["ha_note"]


def test_DR加HA_HA對方也倒_DR註記不被蓋掉():
    s = _sys([H("a", "中斷"), H("b", "中斷"), H("c", "不受影響")], [PAIR("a", "c", rb="DR"), PAIR("a", "b")])
    assert s["verdict"] == "中斷" and "需人工切換" in s["ha_note"] and "HA 對方 b" in s["ha_note"]


def test_備機中斷_正式機沒事_不說接手_標已無備援():
    s = _sys([H("a", "不受影響"), H("b", "中斷")], [PAIR("a", "b")])          # a 正式、b HA
    assert s["verdict"] == "HA 接手" and "備機" in s["ha_note"] and "已無備援" in s["ha_note"] and "接手" not in s["ha_note"] and s["ha_warn"]


def test_DR對_要人工切換_維持中斷():
    s = _sys([H("a", "中斷"), H("b", "不受影響")], [PAIR("a", "b", rb="DR")])
    assert s["verdict"] == "中斷" and "需人工切換" in s["ha_note"]


def test_同時有DR與HA_HA不受影響就算接手():
    s = _sys([H("a", "中斷"), H("b", "不受影響"), H("c", "不受影響")], [PAIR("a", "c", rb="DR"), PAIR("a", "b")])
    assert s["verdict"] == "HA 接手"


def test_沒填HA對_維持中斷_註未填():
    s = _sys([H("a", "中斷")], [])
    assert s["verdict"] == "中斷" and "HA 對未填" in s["ha_note"]


def test_登記有問題的對不採用_備註寫原因():
    s = _sys([H("a", "中斷"), H("b", "不受影響")], [PAIR("a", "b", problems=["b 已不是現役 AIX"])])
    assert s["verdict"] == "中斷" and "未採用" in s["ha_note"] and "已不是現役" in s["ha_note"]


def test_別的系統的HA對不算():
    s = _sys([H("a", "中斷"), H("b", "不受影響")], [PAIR("a", "b", api="AP99")])
    assert s["verdict"] == "中斷"


def test_系統層排序_HA接手比資料不足嚴重():
    s = _sys([H("a", "中斷"), H("b", "不受影響"), H("c", "資料不足")], [PAIR("a", "b")])
    assert s["verdict"] == "HA 接手"
    assert hp.SYS_RANK["中斷"] > hp.SYS_RANK["HA 接手"] > hp.SYS_RANK["資料不足"] > hp.SYS_RANK["降級"] > hp.SYS_RANK["不受影響"]


# ---------------------------------------------------------------- 登記規則（假資料庫）
@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "a.db"
    db.init_db(p)
    c = db.get_connection(p)
    hmc_collector.ensure_tables(c)
    yield c
    c.close()


def _hw(c, serial, host, ip, os="AIX 7.2", status="使用中", api="AP01"):
    c.execute("INSERT INTO hardware (asset_serial, hostname, ip, os, asset_status, api_id, availability) VALUES (?,?,?,?,?,?,3)",
              (serial, host, ip, os, status, api))


def K(host, ip, serial):
    return system_stats.machine_key(host, ip, serial)


def _two(c):
    _hw(c, "DEMO-AIX01", "aix01", "10.99.5.1")
    _hw(c, "DEMO-AIX02", "aix02", "10.99.5.2")
    c.commit()
    return K("aix01", "10.99.5.1", "DEMO-AIX01"), K("aix02", "10.99.5.2", "DEMO-AIX02")


def test_新增_排序後存_寫稽核(conn):
    a, b = _two(conn)
    r = hp.save(conn, {"api_id": "AP01", "key_a": b, "key_b": a, "role_a": "HA", "role_b": "正式"}, "adam", "10.99.0.9")
    row = hp.list_pairs(conn)[0]
    assert (row["key_a"], row["key_b"]) == tuple(sorted([a, b])) and row["serial_a"] and row["name_a"]
    assert {row["role_a"], row["role_b"]} == {"HA", "正式"} and r["id"] == row["id"]
    au = hp.audit_log(conn)
    assert au[0]["action"] == "新增" and au[0]["actor"] == "adam" and au[0]["after_json"]


@pytest.mark.parametrize("bad,msg", [
    ({"key_b": "SAME"}, "同一台"), ({"role_a": "正式", "role_b": "正式"}, "至少一台"), ({"role_a": "老大"}, "角色只能"),
    ({"api_id": "AP99"}, "不在業務系統"), ({"key_b": "nope"}, "不是現役 AIX"), ({"api_id": ""}, "請選業務系統"),
])
def test_拒收並講原因(conn, bad, msg):
    a, b = _two(conn)
    body = {"api_id": "AP01", "key_a": a, "key_b": b, "role_a": "正式", "role_b": "HA", **bad}
    if body.get("key_b") == "SAME":
        body["key_b"] = a
    with pytest.raises(hp.PairError, match=msg):
        hp.save(conn, body, "adam", None)
    assert hp.list_pairs(conn) == [] and hp.audit_log(conn) == []


def test_Linux主機不能登記(conn):
    a, _b = _two(conn)
    _hw(conn, "DEMO-LNX", "lnx01", "10.99.5.9", os="Red Hat Enterprise Linux 8")
    with pytest.raises(hp.PairError, match="不是現役 AIX"):
        hp.save(conn, {"api_id": "AP01", "key_a": a, "key_b": K("lnx01", "10.99.5.9", "DEMO-LNX"), "role_a": "正式", "role_b": "HA"}, "adam", None)


def test_同一對不能重複_AB順序顛倒也算同一對(conn):
    a, b = _two(conn)
    hp.save(conn, {"api_id": "AP01", "key_a": a, "key_b": b, "role_a": "正式", "role_b": "HA"}, "adam", None)
    with pytest.raises(hp.PairError, match="已經登記過"):
        hp.save(conn, {"api_id": "AP01", "key_a": b, "key_b": a, "role_a": "HA", "role_b": "正式"}, "adam", None)


def test_修改與刪除_軟刪除_稽核留改前全文_刪了可再登記(conn):
    a, b = _two(conn)
    pid = hp.save(conn, {"api_id": "AP01", "key_a": a, "key_b": b, "role_a": "正式", "role_b": "HA"}, "adam", None)["id"]
    hp.save(conn, {"api_id": "AP01", "key_a": a, "key_b": b, "role_a": "正式", "role_b": "DR", "note": "改 DR"}, "adam", None, pid)
    assert hp.list_pairs(conn)[0]["note"] == "改 DR"
    hp.close(conn, pid, "adam", None)
    assert hp.list_pairs(conn) == [] and len(hp.list_pairs(conn, include_closed=True)) == 1
    acts = [x["action"] for x in hp.audit_log(conn)]
    assert acts == ["刪除", "修改", "新增"]
    assert "改 DR" in hp.audit_log(conn)[0]["before_json"]
    with pytest.raises(hp.PairError, match="找不到"):
        hp.close(conn, pid, "adam", None)
    hp.save(conn, {"api_id": "AP01", "key_a": a, "key_b": b, "role_a": "正式", "role_b": "HA"}, "adam", None)
    assert len(hp.list_pairs(conn)) == 1


def test_主機改名_用序號認回(conn):
    a, b = _two(conn)
    hp.save(conn, {"api_id": "AP01", "key_a": a, "key_b": b, "role_a": "正式", "role_b": "HA"}, "adam", None)
    conn.execute("UPDATE hardware SET hostname = 'aix01-new' WHERE asset_serial = 'DEMO-AIX01'")
    conn.commit()
    p = hp.resolve(conn, hp.list_pairs(conn))[0]
    assert p["problems"] == [] and (p.get("drift_a") or p.get("drift_b"))
    assert K("aix01-new", "10.99.5.1", "DEMO-AIX01") in (p["cur_a"], p["cur_b"])


def test_主機退役或移出系統_列問題(conn):
    a, b = _two(conn)
    hp.save(conn, {"api_id": "AP01", "key_a": a, "key_b": b, "role_a": "正式", "role_b": "HA"}, "adam", None)
    conn.execute("UPDATE hardware SET asset_status = '報廢' WHERE asset_serial = 'DEMO-AIX02'")
    conn.commit()
    assert "已不是現役 AIX" in hp.resolve(conn, hp.list_pairs(conn))[0]["problems"][0]
    conn.execute("UPDATE hardware SET asset_status = '使用中', api_id = 'AP02' WHERE asset_serial = 'DEMO-AIX02'")
    conn.commit()
    assert "已不在業務系統 AP01" in hp.resolve(conn, hp.list_pairs(conn))[0]["problems"][0]


# ---------------------------------------------------------------- 接到 4.1 模擬（主機判定與 count 不動）
def test_主機名被新機器重用_序號不符列問題(conn):
    a, b = _two(conn)
    hp.save(conn, {"api_id": "AP01", "key_a": a, "key_b": b, "role_a": "正式", "role_b": "HA"}, "adam", None)
    conn.execute("DELETE FROM hardware WHERE asset_serial = 'DEMO-AIX02'")
    _hw(conn, "DEMO-NEW", "aix02", "10.99.5.2")
    conn.commit()
    p = hp.resolve(conn, hp.list_pairs(conn))[0]
    assert any("序號已不是登記時的" in x for x in p["problems"])


def test_沒有表時讀取不建表_唯讀連線也不出錯(tmp_path):
    import sqlite3
    p = tmp_path / "ro.db"
    db.init_db(p)
    ro = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    ro.row_factory = sqlite3.Row
    assert hp.list_pairs(ro) == [] and hp.audit_log(ro) == []
    assert ro.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'biz_ha_pair'").fetchone()[0] == 0
    ro.close()


def test_模擬_aix01中斷_aix02沒SAN碟_不算接手_主機台數不變(conn):
    tp._seed_host(conn)
    tp._seed_hmc_vios(conn)
    tp._seed_flash(conn)
    tp._seed_aix(conn)
    _hw(conn, tp.SER, "aix01", "10.99.5.1")
    _hw(conn, "DEMO-AIX02", "aix02", "10.99.5.2")
    conn.execute("INSERT INTO aix_path_collect (asset_serial, state, collected_at) VALUES ('DEMO-AIX02', 'ok', '2026-12-11 08:00:00')")
    conn.commit()
    before = si.simulate(si.inventory(conn), ["switch:10.99.6.1"])
    assert before["systems"][0]["verdict"] == "中斷"
    hp.save(conn, {"api_id": "AP01", "key_a": K("aix01", "10.99.5.1", tp.SER), "key_b": K("aix02", "10.99.5.2", "DEMO-AIX02"),
                   "role_a": "正式", "role_b": "HA"}, "adam", None)
    after = si.simulate(si.inventory(conn), ["switch:10.99.6.1"])
    assert after["count"] == before["count"] and after["count"]["中斷"] == 1
    s = after["systems"][0]
    # 檢核 3：aix02 沒有 SAN 碟，不能證明它接得住（不是假接手）
    assert s["verdict"] == "中斷" and "無法確認對方狀態" in s["ha_note"] and s["down_hosts"] == 1
    assert after["ha_problems"] == []
    assert [h["verdict"] for h in after["hosts"]] == [h["verdict"] for h in before["hosts"]]


# ---------------------------------------------------------------- API 權限
@pytest.fixture
def env(tmp_path):
    from fastapi.testclient import TestClient
    p = tmp_path / "t.db"
    db.init_db(p)

    def _get_db():
        c = db.get_connection(p)
        try:
            yield c
        finally:
            c.close()
    api.app.dependency_overrides[api.get_db] = _get_db
    c = db.get_connection(p)
    db.create_user(c, "adam", auth.hash_password(PW), role="admin")
    db.create_user(c, "uma", auth.hash_password(PW), role="user")
    keys = _two(c)
    c.close()

    def login(u):
        cl = TestClient(api.app)
        assert cl.post("/api/auth/login", json={"username": u, "password": PW}).status_code == 200
        return cl
    yield login, p, keys
    api.app.dependency_overrides.clear()


def _h(cl):
    tok = cl.cookies.get("csrf_token")
    return {"X-CSRF-Token": tok} if tok else {}


def test_API_一般帳號只能看_管理員可新增改刪_錯誤回400(env):
    login, p, (a, b) = env
    body = {"api_id": "AP01", "key_a": a, "key_b": b, "role_a": "正式", "role_b": "HA"}
    u = login("uma")
    g = u.get("/api/v2/ha-pairs").json()
    assert g["items"] == [] and g["can_edit"] is False and len(g["hosts"]) == 2
    assert u.post("/api/v2/ha-pairs", json=body, headers=_h(u)).status_code == 403
    assert u.get("/api/v2/ha-pairs/audit").status_code == 403
    m = login("adam")
    r = m.post("/api/v2/ha-pairs", json=body, headers=_h(m))
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assert m.post("/api/v2/ha-pairs", json=body, headers=_h(m)).status_code == 400
    assert m.put(f"/api/v2/ha-pairs/{pid}", json={**body, "role_b": "DR"}, headers=_h(m)).status_code == 200
    assert u.delete(f"/api/v2/ha-pairs/{pid}", headers=_h(u)).status_code == 403
    assert m.delete(f"/api/v2/ha-pairs/{pid}", headers=_h(m)).status_code == 200
    assert [x["action"] for x in m.get("/api/v2/ha-pairs/audit").json()["items"]] == ["刪除", "修改", "新增"]
    one = u.get("/api/v2/ha-pairs", params={"api_id": "AP01"}).json()
    assert one["items"] == []
