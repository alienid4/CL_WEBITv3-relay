"""W-U126（2.123.0）：資料匯入 I1「CIA 資產清冊」目前筆數只算 CIA 登記的列。

起因：畫面寫 7638，頁首寫 CIA 上次匯入 4,117 筆，使用者以為重複匯入。7638 是整張 hardware
（匯出內容），其中有不是 CIA 清冊來的列。釘住：
1. cia_excel 另外回 cia_registered_count、non_cia_count，兩者相加＝row_count＝hardware 總列數。
2. 「是不是 CIA 來的」用全站同一把尺 lifecycle.is_from_cia（DYN-／VC-／AUTO-／ADOPT-／空序號都不是）；
   SQL 版與 Python 版對同一批序號逐列一致。
3. row_count 原意不變（匯出鈕靠它判斷有沒有東西可匯）。
4. 其他來源不多出這兩個欄位（欄位不存在，不是 null）。
5. 兩句 COUNT 出錯時整頁不 500，cia_excel 照舊回 row_count、不帶新欄位，其他來源照常。
6. verify_numbers 的不變式抓得到加總不合與分法錯。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import api  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import lifecycle  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ROLE_AWARE_TESTS = True
_PW = "s3cure-pass!"          # 測試用假密碼（不是真實憑證）

SERIALS = {
    "CIA": ["CIA-0001", "CIA-0002", "CIA-0003"],
    "CIA_RETIRED": ["CIA-0009"],           # 退役列仍是 CIA 登記的列
    "DYN": ["DYN-0001", "DYN-0002"],
    "VC": ["VC-0001"],
    "AUTO": ["AUTO-0001", "AUTO-0002", "AUTO-0003"],
    "ADOPT": ["ADOPT-0001", "ADOPT-0002"],  # 掃描頁「納入管理」暫用序號：不是 CIA 來的
    "EMPTY": [""],                          # 沒有序號：不是 CIA 來的
}
N_CIA = 4
N_NON = 2 + 1 + 3 + 2 + 1          # DYN + VC + AUTO + ADOPT + 空 = 9


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.delenv(api.AUTH_DISABLED_ENV, raising=False)
    path = tmp_path / "t.db"
    monkeypatch.setenv("ASSET_DB_PATH", str(path))
    db.init_db(path)
    conn = db.get_connection(path)
    db.create_user(conn, "admin", auth.hash_password(_PW), role="admin")
    for group, serials in SERIALS.items():
        for s in serials:
            status = "退役" if group == "CIA_RETIRED" else None
            conn.execute("INSERT INTO hardware (asset_serial, asset_status) VALUES (?, ?)", (s, status))
    conn.commit()
    conn.close()

    def _get_db():
        c = db.get_connection(path)
        try:
            yield c
        finally:
            c.close()

    api.app.dependency_overrides[api.get_db] = _get_db

    class E:
        def client(self):
            c = TestClient(api.app)
            r = c.post("/api/auth/login", json={"username": "admin", "password": _PW})
            assert r.status_code == 200, r.text
            return c

        def conn(self):
            return db.get_connection(path)

    yield E()
    api.app.dependency_overrides.pop(api.get_db, None)


def _sources(client):
    r = client.get("/api/import/sources")
    assert r.status_code == 200, r.text
    return r.json()["sources"]


def _cia(client):
    return next(s for s in _sources(client) if s["key"] == "cia_excel")


def test_三個數字與加總(env):
    s = _cia(env.client())
    assert s["cia_registered_count"] == N_CIA == 4
    assert s["non_cia_count"] == N_NON == 9
    assert s["row_count"] == 13                       # row_count 原意不變：整張 hardware
    assert s["cia_registered_count"] + s["non_cia_count"] == s["row_count"]
    assert "auto_built_count" not in s                # 舊欄位名不留


def test_ADOPT與空序號不算CIA登記(env):
    s = _cia(env.client())
    conn = env.conn()
    conn.execute("DELETE FROM hardware WHERE asset_serial NOT LIKE 'ADOPT-%' AND asset_serial <> ''")
    conn.commit()
    conn.close()
    s2 = _cia(env.client())
    assert s2["row_count"] == 3                       # 2 個 ADOPT- ＋ 1 個空序號
    assert s2["cia_registered_count"] == 0
    assert s2["non_cia_count"] == 3
    assert s["cia_registered_count"] == 4


def test_其他來源不多出這兩個欄位(env):
    others = [s for s in _sources(env.client()) if s["key"] != "cia_excel"]
    assert others, "來源清單不該只剩 cia_excel"
    for s in others:
        assert "cia_registered_count" not in s and "non_cia_count" not in s, s["key"]


def test_判定走全站前綴清單(env, monkeypatch):
    before = _cia(env.client())
    monkeypatch.setattr(lifecycle, "NON_CIA_PREFIXES", lifecycle.NON_CIA_PREFIXES + ("CIA-",))
    after = _cia(env.client())
    assert after["non_cia_count"] == before["non_cia_count"] + 4
    assert after["cia_registered_count"] == 0
    assert after["row_count"] == before["row_count"]


def test_空庫兩個數字都是零而不是缺欄位(env):
    c = env.conn()
    c.execute("DELETE FROM hardware")
    c.commit()
    c.close()
    s = _cia(env.client())
    assert (s["cia_registered_count"], s["non_cia_count"], s["row_count"]) == (0, 0, 0)


def test_SQL版與Python版逐列一致():
    from routers import imports as imp
    serials = ["CIA-1", "cia-1", " CIA-1", "DYN-1", "dyn-1", " DYN-1", "VC-1", "AUTO-1", "auto-1",
               "ADOPT-1", "adopt-1", "Adopt-1", " ADOPT-1", "", " ", "X", "ADOPT", "ADOPT-", None]
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, asset_serial TEXT)")
    for i, s in enumerate(serials):
        conn.execute("INSERT INTO t (id, asset_serial) VALUES (?, ?)", (i, s))
    sql_yes = {r[0] for r in conn.execute(f"SELECT id FROM t WHERE {imp.from_cia_sql()}")}
    py_yes = {i for i, s in enumerate(serials) if lifecycle.is_from_cia(s)}
    assert sql_yes == py_yes
    assert 0 in py_yes and 9 not in py_yes and 13 not in py_yes   # 真的有分出是與否，不是兩邊都空


def test_COUNT出錯時整頁不500_其他來源照常(env, monkeypatch, caplog):
    from routers import imports as imp
    ok = len(_sources(env.client()))
    monkeypatch.setattr(imp, "from_cia_sql", lambda col="asset_serial": "((( 壞掉的 SQL")
    with caplog.at_level("ERROR"):
        srcs = _sources(env.client())              # 200，不是 500
    s = next(x for x in srcs if x["key"] == "cia_excel")
    assert len(srcs) == ok
    assert s["row_count"] == 13
    assert "cia_registered_count" not in s and "non_cia_count" not in s
    assert any("CIA 登記" in r.getMessage() for r in caplog.records), "錯誤要寫進日誌，不可默默吞掉"
    assert any(x["key"] != "cia_excel" and "row_count" in x for x in srcs)


def _run_check(conn):
    import verify_numbers as vn
    vn.FAILS = 0
    vn.RESULTS.clear()
    vn.check_import_cia_count(conn)
    return vn


#: check_import_cia_count 的每一條不變式（用名稱斷言，不寫死條數：以後新增一條要在這裡登記）
#: （名稱用 INV_ 開頭，別跟上面測資筆數常數 N_CIA／N_NON 撞名）
INV_SUM = "CIA 登記列數＋非 CIA 列數＝row_count＝hardware 總列數"
INV_REG = "CIA 登記列數＝hardware 裡 is_from_cia 為是的列數"
INV_NON = "非 CIA 列數＝hardware 裡 is_from_cia 為否的列數"
INV_DRILL = "畫面上的非 CIA 筆數＝下鑽清單（2.1 主機查詢 os_source=non_cia）筆數"      # 2.123.0 審查 F2


def _failed(vn) -> set:
    return {r["name"] for r in vn.RESULTS if r["ok"] is False}


def test_verify_numbers_不變式綠(env):
    conn = env.conn()
    vn = _run_check(conn)
    conn.close()
    names = sorted(r["name"] for r in vn.RESULTS)
    assert names == sorted([INV_SUM, INV_REG, INV_NON, INV_DRILL])
    assert vn.FAILS == 0 and not _failed(vn), vn.RESULTS


def _broken_endpoint(monkeypatch, d_reg, d_non):
    from routers import imports as imp
    real = imp.list_import_sources

    def broken(session=None, conn=None):
        out = real(session=session, conn=conn)
        for s in out["sources"]:
            if s["key"] == "cia_excel":
                s["cia_registered_count"] += d_reg
                s["non_cia_count"] += d_non
        return out

    monkeypatch.setattr(imp, "list_import_sources", broken)


def test_verify_numbers_加總不合就紅(env, monkeypatch):
    _broken_endpoint(monkeypatch, 0, -1)            # 非 CIA 少算一筆：加總、非 CIA、下鑽三條紅；CIA 登記那條不受影響
    conn = env.conn()
    vn = _run_check(conn)
    conn.close()
    assert _failed(vn) == {INV_SUM, INV_NON, INV_DRILL}, vn.RESULTS
    assert vn.FAILS == len(_failed(vn))


def test_verify_numbers_加總對但分法錯也紅(env, monkeypatch):
    _broken_endpoint(monkeypatch, +1, -1)           # 把一筆非 CIA 算成 CIA 登記：加總仍對，但分法錯
    conn = env.conn()
    vn = _run_check(conn)
    conn.close()
    assert _failed(vn) == {INV_REG, INV_NON, INV_DRILL}, vn.RESULTS     # 加總那條照過；分法兩條＋下鑽（畫面數字≠清單）紅
    assert vn.FAILS == len(_failed(vn))
