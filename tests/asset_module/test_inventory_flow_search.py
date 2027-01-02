"""W-U135b：7.x 盤點第一層（每台主機一列）頁首搜尋——主機名、位址、或底下有項目（帳號／軟體／服務名）符合的主機都要搜得到。
查的是那次盤點凍結的紀錄；不帶搜尋字時回傳與原本逐欄相同；機櫃盤點不變。全部假資料（IP 一律 10.99.x）。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import inventory_flow as inv  # noqa: E402

ORIG_UNIT_KEYS = {"key", "host", "name", "serial", "count", "collected_at"}   # 原本第一層每列的欄位


def _conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    return db.get_connection(p)


def _acct(conn, ip, user, uid=1001):
    conn.execute("INSERT INTO host_account (ip, asset_serial, username, uid, kind, is_sudoer, can_login, pw_status) "
                 "VALUES (?,?,?,?,?,?,?,?)", (ip, f"S-{ip}", user, uid, "human", 0, 1, "set"))


def _hw(conn, ip, hostname):
    conn.execute("INSERT INTO hardware (asset_serial, asset_status, hostname, ip) VALUES (?,?,?,?)", (f"S-{ip}", "active", hostname, ip))


def _seed(tmp_path):
    conn = _conn(tmp_path)
    _hw(conn, "10.99.1.1", "web01")
    _hw(conn, "10.99.1.2", "db01")
    _hw(conn, "10.99.1.3", "app01")
    for ip, users in (("10.99.1.1", ["alice", "bob", "root"]), ("10.99.1.2", ["oracle", "Alice_dba", "50%off"]),
                      ("10.99.1.3", ["svc", "sync_user"])):
        for u in users:
            _acct(conn, ip, u)
    conn.commit()
    return conn, inv.create_task(conn, "account", "tester")["id"]


def _hosts(res):
    return [r["host"] for r in res["rows"]]


def test_主機名符合(tmp_path):
    conn, tid = _seed(tmp_path)
    r = inv.result(conn, "account", tid, q="db01")
    assert _hosts(r) == ["10.99.1.2"]
    assert r["rows"][0]["match_count"] == 0 and r["rows"][0]["match_items"] == []


def test_位址符合(tmp_path):
    conn, tid = _seed(tmp_path)
    assert _hosts(inv.result(conn, "account", tid, q="10.99.1.3")) == ["10.99.1.3"]


def test_只有項目符合_帶符合數與名稱(tmp_path):
    conn, tid = _seed(tmp_path)
    r = inv.result(conn, "account", tid, q="bob")
    assert _hosts(r) == ["10.99.1.1"]          # 主機名、位址都不含 bob，只有底下的帳號
    assert r["rows"][0]["match_count"] == 1 and r["rows"][0]["match_items"] == ["bob"]
    assert r["rows"][0]["count"] == 3          # count 仍是這台全部項目數，不是符合數


def test_三者都不符合回空(tmp_path):
    conn, tid = _seed(tmp_path)
    r = inv.result(conn, "account", tid, q="zzz-none")
    assert r["rows"] == [] and r["total"] == 0 and r["level"] == "unit"


def test_大小寫不分_前後空白去掉(tmp_path):
    conn, tid = _seed(tmp_path)
    assert sorted(_hosts(inv.result(conn, "account", tid, q="  ALICE "))) == ["10.99.1.1", "10.99.1.2"]
    assert _hosts(inv.result(conn, "account", tid, q="WEB01")) == ["10.99.1.1"]


def test_特殊字元當一般字元_百分比與底線與反斜線(tmp_path):
    conn, tid = _seed(tmp_path)
    assert _hosts(inv.result(conn, "account", tid, q="%")) == ["10.99.1.2"]            # 只有 50%off 含 %，不是全部
    assert sorted(_hosts(inv.result(conn, "account", tid, q="_"))) == ["10.99.1.2", "10.99.1.3"]  # Alice_dba、sync_user；不是「任一字元」
    assert _hosts(inv.result(conn, "account", tid, q="e_d")) == ["10.99.1.2"]
    assert inv.result(conn, "account", tid, q="\\")["rows"] == []                       # 沒有反斜線的項目，不可變成萬用


def test_符合名稱最多列前幾個_符合數不重複計(tmp_path):
    conn = _conn(tmp_path)
    _hw(conn, "10.99.2.1", "h1")
    for n in range(5):
        conn.execute("INSERT INTO host_package (ip, asset_serial, name, version, arch, source) VALUES (?,?,?,?,?,?)",
                     ("10.99.2.1", "S-1", f"java{n}", "1", "x86_64", "ssh_rpm"))
    for v in ("1.0", "2.0"):      # 同一軟體並存兩個版本：項目名只算一個
        conn.execute("INSERT INTO host_package (ip, asset_serial, name, version, arch, source) VALUES (?,?,?,?,?,?)",
                     ("10.99.2.1", "S-1", "tomcat", v, "x86_64", "ssh_rpm"))
    conn.commit()
    tid = inv.create_task(conn, "software", "t")["id"]
    row = inv.result(conn, "software", tid, q="java")["rows"][0]
    assert row["match_count"] == 5 and len(row["match_items"]) == inv.MATCH_NAMES == 3
    assert inv.result(conn, "software", tid, q="tomcat")["rows"][0]["match_count"] == 2      # 並存兩個版本＝兩列，數字是列數（W-U135c）


def test_查的是凍結紀錄不是即時資料(tmp_path):
    conn, tid = _seed(tmp_path)
    conn.execute("UPDATE host_account SET username = 'changed' WHERE username = 'bob'")
    _acct(conn, "10.99.1.9", "newcomer")
    conn.commit()
    assert _hosts(inv.result(conn, "account", tid, q="bob")) == ["10.99.1.1"]
    assert inv.result(conn, "account", tid, q="changed")["rows"] == []
    assert inv.result(conn, "account", tid, q="newcomer")["rows"] == []


def test_不帶搜尋字時與原本逐欄相同(tmp_path):
    conn, tid = _seed(tmp_path)
    base = inv.result(conn, "account", tid)
    assert inv.result(conn, "account", tid, q=None) == base == inv.result(conn, "account", tid, q="") == inv.result(conn, "account", tid, q="   ")
    assert set(base) == {"level", "unit_label", "count_label", "rows", "total", "task"}
    assert base["level"] == "unit" and base["total"] == 8
    for r in base["rows"]:
        assert set(r) == ORIG_UNIT_KEYS           # 沒有多出 match_count／match_items
    assert [r["name"] for r in base["rows"]] == ["app01", "db01", "web01"]   # 排序照舊（依名稱）


def test_第二層與特權清單不受搜尋字影響(tmp_path):
    conn, tid = _seed(tmp_path)
    host = inv.result(conn, "account", tid, host="10.99.1.1")
    assert inv.result(conn, "account", tid, host="10.99.1.1", q="") == host == inv.result(conn, "account", tid, host="10.99.1.1", q="   ")
    assert [r["item"] for r in inv.result(conn, "account", tid, host="10.99.1.1", q="bob")["rows"]] == ["bob"]   # W-U135c：第二層帶 q 只回符合的列
    priv = inv.result(conn, "account", tid, host=inv.PRIV)
    assert inv.result(conn, "account", tid, host=inv.PRIV, q="nothing") == priv


def test_機櫃盤點不變_搜尋字不影響(tmp_path, monkeypatch):
    import rack_inventory
    det = {"title": "t", "baseline_at": "2026-12-18", "racks": [
        {"room": "R1", "rack": "A01", "book_count": 3, "done": 0, "counted_by": None, "counted_on": None, "diff_open": 0}]}
    monkeypatch.setattr(rack_inventory, "audit_detail", lambda conn, tid: det)
    conn = _conn(tmp_path)
    a = inv.result(conn, "rack", 1)
    assert inv.result(conn, "rack", 1, q="zzz") == a
    assert len(a["rows"]) == 1 and "match_count" not in a["rows"][0]


def test_帶搜尋字只發固定幾條_不逐台查詢(tmp_path):
    conn = _conn(tmp_path)
    for h in range(300):
        for n in range(10):
            _acct(conn, f"10.99.{h // 250}.{h % 250 + 1}", f"user{n}")
    conn.commit()
    tid = inv.create_task(conn, "account", "t")["id"]
    sqls: list[str] = []
    conn.set_trace_callback(sqls.append)
    r = inv.result(conn, "account", tid, q="user3")
    conn.set_trace_callback(None)
    assert len(r["rows"]) == 300 and all(x["match_count"] == 1 for x in r["rows"])
    base = []
    conn.set_trace_callback(base.append)
    inv.result(conn, "account", tid)
    conn.set_trace_callback(None)
    assert len(sqls) - len(base) == 1            # 只多一條比對用的 SQL，與台數無關


def test_API_路由有帶搜尋參數且仍要登入():
    src = (ROOT / "APP" / "asset-module" / "backend" / "routers" / "v2.py").read_text(encoding="utf-8")
    i = src.index('"/api/v2/inv/{kind}/tasks/{tid}/result"')
    block = src[i:i + 500]
    assert "q: str | None = None" in block and "require_auth" in block and "inventory_flow.result, conn, _kind(kind), tid, host, q" in block


# ===== W-U135c：第一層 match_count ＝ 帶同一個 q 點進第二層看到的列數 =====

def _seed_multi(tmp_path):
    conn = _conn(tmp_path)
    for ip, name in (("10.99.3.1", "h1"), ("10.99.3.2", "h2"), ("10.99.3.3", "h3")):
        _hw(conn, ip, name)
    for ip, nm, vers in (("10.99.3.1", "Tomcat", ("1.0", "2.0", "3.0")), ("10.99.3.1", "java", ("8",)), ("10.99.3.2", "tomcat", ("9.0",)),
                         ("10.99.3.2", "50%off", ("1",)), ("10.99.3.2", "a_b", ("1", "2")), ("10.99.3.3", "back\\slash", ("1",)),
                         ("10.99.3.3", "axb", ("1",)), ("10.99.3.3", "my tool", ("1", "2")), ("10.99.3.3", "tool my", ("1",))):
        for v in vers:
            conn.execute("INSERT INTO host_package (ip, asset_serial, name, version, arch, source) VALUES (?,?,?,?,?,?)", (ip, "S-" + ip, nm, v, "x86_64", "ssh_rpm"))
    conn.commit()
    return conn, inv.create_task(conn, "software", "t")["id"]


def test_第一層符合數等於點進去的列數(tmp_path):
    conn, tid = _seed_multi(tmp_path)
    for q in ("tomcat", "TOMCAT", "Tom", "java", "%", "_", "a_b", "\\", "my tool", " my tool ", "50%", "x", "zzz", "h1", "10.99.3.3"):
        first = inv.result(conn, "software", tid, q=q)
        for r in first["rows"]:
            second = inv.result(conn, "software", tid, host=r["host"], q=q)
            assert r["match_count"] == len(second["rows"]) == second["total"], (q, r["host"])
            assert set(r["match_items"]) <= {x["item"] for x in second["rows"]}


def test_同名多筆算列數_名稱去重複(tmp_path):
    conn, tid = _seed_multi(tmp_path)
    rows = {r["host"]: r for r in inv.result(conn, "software", tid, q="tomcat")["rows"]}
    assert rows["10.99.3.1"]["match_count"] == 3 and len(rows["10.99.3.1"]["match_items"]) == 1     # 三個版本三列，名稱只列一次
    assert rows["10.99.3.2"]["match_count"] == 1
    second = inv.result(conn, "software", tid, host="10.99.3.1", q="tomcat")["rows"]
    assert [r["item"].split("（")[0] for r in second] == ["Tomcat"] * 3


def test_第二層比對條件跟第一層一樣_整串子字串_跳脫(tmp_path):
    conn, tid = _seed_multi(tmp_path)
    items = lambda h, q: [r["item"].split("（")[0] for r in inv.result(conn, "software", tid, host=h, q=q)["rows"]]
    assert items("10.99.3.2", "%") == ["50%off"]
    assert items("10.99.3.2", "a_b") == ["a_b", "a_b"]            # 底線不是萬用字元：axb 不會被 a_b 帶出來
    assert items("10.99.3.3", "a_b") == []
    assert items("10.99.3.3", "\\") == ["back\\slash"]
    assert items("10.99.3.3", "my tool") == ["my tool", "my tool"]      # 含空白＝整串子字串，不是「每個字都要有」
    assert items("10.99.3.3", "tool my") == ["tool my"]
    assert items("10.99.3.1", "TOMCAT") == ["Tomcat"] * 3                # 不分大小寫


def test_第二層帶q不影響第一層主機名符合的主機(tmp_path):
    conn, tid = _seed_multi(tmp_path)
    r = [x for x in inv.result(conn, "software", tid, q="h1")["rows"]][0]
    assert r["match_count"] == 0 and inv.result(conn, "software", tid, host=r["host"], q="h1")["rows"] == []


def test_第二層帶q不多發每台一次查詢(tmp_path):
    conn, tid = _seed_multi(tmp_path)
    a, b = [], []
    conn.set_trace_callback(a.append)
    inv.result(conn, "software", tid, host="10.99.3.1")
    conn.set_trace_callback(b.append)
    inv.result(conn, "software", tid, host="10.99.3.1", q="tomcat")
    conn.set_trace_callback(None)
    assert len(b) - len(a) == 1                 # 帶 q 只多一條 SQL，不是每筆一條
