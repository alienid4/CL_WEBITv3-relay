"""2.123.0 審查 F2：6.x 資料匯入「CIA 資產清冊」那頁的「另有非 CIA 來源 N 筆」點下去，看到的就是那 N 筆。

N＝routers.imports._cia_split_counts 的 non_cia_count（SQL：NOT from_cia_sql，整張 hardware、含退役）；
下鑽＝2.1 主機查詢的逐筆登記篩選 /api/v2/hosts?os_source=non_cia（v2_hosts.os_filtered_records，lifecycle.is_from_cia 取反）。
兩邊是同一份前綴（lifecycle.NON_CIA_PREFIXES）；這裡釘住筆數相同、序號集合相同、來源欄不會寫成 CIA。全部假資料。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import lifecycle  # noqa: E402
import v2_hosts  # noqa: E402
import verify_numbers as vn  # noqa: E402
from routers import imports as imports_router  # noqa: E402

ROWS = [
    ("S-1", "web01", "10.99.2.1", "使用中"),          # CIA
    ("S-2", "web02", "10.99.2.2", "停用"),            # CIA、退役
    ("DYN-1", "dyn01", "10.99.2.3", "使用中"),
    ("VC-1", "vc01", "10.99.2.4", "使用中"),
    ("AUTO-10.99.2.5", "", "10.99.2.5", "報廢"),       # 非 CIA、退役：也要在清單裡（N 含退役）
    ("ADOPT-1", "adopt01", "10.99.2.6", "使用中"),
    ("", "noserial", "10.99.2.7", "使用中"),           # 沒有資產序號：非 CIA
    ("dyn-2", "lower01", "10.99.2.8", "使用中"),       # 前綴分大小寫：小寫不算非 CIA（跟 GLOB／startswith 一致）
]


@pytest.fixture()
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    for s, h, ip, st in ROWS:
        c.execute("INSERT INTO hardware (asset_serial, hostname, ip, asset_status) VALUES (?,?,?,?)", (s, h, ip, st))
    c.commit()
    yield c
    c.close()


def _non_cia_serials():
    return {s for s, *_ in ROWS if not lifecycle.is_from_cia(s)}


def test_下鑽筆數等於畫面上的非CIA筆數(conn):
    n = imports_router._cia_split_counts(conn)["non_cia_count"]
    r = v2_hosts.listing(conn, "all", os_source="non_cia", size=0)
    assert n == r["filter_total"] == len(r["filter_rows"]) == 5
    assert {x["serial"] for x in r["filter_rows"]} == _non_cia_serials()


def test_來源欄不寫成CIA_退役也列出(conn):
    r = v2_hosts.listing(conn, "all", os_source="non_cia", size=0)
    by = {x["serial"]: x for x in r["filter_rows"]}
    assert all(x["source"] != "CIA" for x in by.values()), by
    assert by["AUTO-10.99.2.5"]["status"] == "報廢"
    assert r["filter"]["label"]


def test_分頁與全部匯出一致(conn):
    p1 = v2_hosts.listing(conn, "all", os_source="non_cia", page=1, size=2, sort="serial")
    p2 = v2_hosts.listing(conn, "all", os_source="non_cia", page=2, size=2, sort="serial")
    p3 = v2_hosts.listing(conn, "all", os_source="non_cia", page=3, size=2, sort="serial")
    allr = v2_hosts.listing(conn, "all", os_source="non_cia", size=0, sort="serial")
    assert p1["filter_total"] == 5
    got = [x["serial"] for x in p1["filter_rows"] + p2["filter_rows"] + p3["filter_rows"]]
    assert got == [x["serial"] for x in allr["filter_rows"]]


def test_verify_numbers_非CIA下鑽不變式(conn):
    vn.RESULTS.clear()
    vn.check_import_cia_count(conn)
    mine = [x for x in vn.RESULTS if "下鑽" in x["name"] and "非 CIA" in x["name"]]
    assert len(mine) == 1 and mine[0]["ok"], vn.RESULTS


def test_verify_numbers_清單少一筆會紅(conn, monkeypatch):
    real = v2_hosts.os_filtered_records

    def drop_one(c, os_source=None, os_class=None):
        return real(c, os_source, os_class)[1:]
    monkeypatch.setattr(v2_hosts, "os_filtered_records", drop_one)
    vn.RESULTS.clear()
    vn.check_import_cia_count(conn)
    mine = [x for x in vn.RESULTS if "下鑽" in x["name"] and "非 CIA" in x["name"]]
    assert len(mine) == 1 and not mine[0]["ok"]


def test_來源字樣_主機查詢與主機履歷給同一個字(conn):
    """2.123.0 複審 G2：v2_hosts.registrations（2.1 逐筆登記）與 v2_sections.s_sources（主機履歷「所有登記來源」）
    對同一筆登記要寫同一個來源字；兩處都呼叫 lifecycle.source_label，ADOPT- 與空序號不可寫成 CIA。"""
    import types

    import v2_sections

    hosts = {r["serial"]: r["source"] for r in v2_hosts.registrations(conn, include_retired=True)}
    rows = [dict(r) for r in conn.execute("SELECT * FROM hardware")]
    secs = {r["serial"]: r["source"] for r in v2_sections.s_sources(types.SimpleNamespace(rows=rows))["rows"]}
    assert set(hosts) == set(secs) == {s for s, *_ in ROWS}
    assert hosts == secs
    assert all(hosts[s] == lifecycle.source_label(s) for s in hosts)
    assert all((hosts[s] == "CIA") == lifecycle.is_from_cia(s) for s in hosts), hosts


def test_資料匯入頁的連結指向這份清單():
    src = (ROOT / "APP" / "asset-module" / "frontend" / "components" / "v2" / "Imports.vue").read_text(encoding="utf-8")
    assert "/v2/hosts?os_source=non_cia" in src
    assert 'data-test="auto-built" to="/v2/reconcile"' not in src
