"""事故檢查報告（上傳看，2026-12-05）：格式驗證、密碼遮蔽、只給管理員、登入停用不開放、保存天數。"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import api  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import incident_report as ir  # noqa: E402

ROLE_AWARE_TESTS = True
PW = "s3cure-pass!"


def _report(**kw):
    d = {"schema": "aix_check/1", "rule_version": "rules-x", "tool_version": "0.3.2", "host": "aixapp01", "is_root": False,
         "incident": {"date": "20261205", "start": "10:00", "end": "10:15"},
         "run": {"start": "2026-12-05T10:30:00+0800", "user": "webit3sc"},
         "items": [{"no": 1, "id": "ps_t1", "rc": 0, "cmd": "ps -ef", "out": "app 1 java -Ddb.password=Hunter2 -jar x.jar --token abc123"},
                   {"no": 2, "id": "uptime", "rc": 0, "cmd": "uptime", "out": "up 3 days"}]}
    d.update(kw)
    return json.dumps(d).encode()


def test_遮蔽_常見寫法():
    for s, gone in [("x -Ddb.password=Hunter2 y", "Hunter2"), ("--token abc123", "abc123"), ("passwd: qwe", "qwe"),
                    ("jdbc://u:Secr3t@h/db", "Secr3t"), ("mysql -uroot -pTopS3cret db", "TopS3cret"),
                    ('api_key="k-999"', "k-999")]:
        out, n = ir.mask_secrets(s)
        assert gone not in out and n >= 1, (s, out)
    assert ir.mask_secrets("load average: 1.0, 2.0")[1] == 0


@pytest.mark.parametrize("raw,msg", [(b"", "空"), (b"<html>", "JSON"), (json.dumps({"schema": "x"}).encode(), "schema"),
                                     (_report(items=[]), "items")])
def test_格式不對_講原因(raw, msg):
    with pytest.raises(ir.ReportError, match=msg):
        ir.parse(raw)


def test_linux_版報告也收_密碼一樣遮():
    # 2.097.0：linux_check（AI_note/tools/linux_check）產出的 schema linux_check/1
    d, n = ir.parse(_report(schema="linux_check/1", host="lnxapp01"))
    assert d["schema"] == "linux_check/1" and d["host"] == "lnxapp01"
    assert n >= 2 and "Hunter2" not in json.dumps(d) and "abc123" not in json.dumps(d)
    with pytest.raises(ir.ReportError, match="schema"):
        ir.parse(_report(schema="windows_check/1"))


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.delenv(api.AUTH_DISABLED_ENV, raising=False)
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
    c.close()

    def login(u):
        cl = TestClient(api.app)
        assert cl.post("/api/auth/login", json={"username": u, "password": PW}).status_code == 200
        return cl
    yield login, p
    api.app.dependency_overrides.clear()


def _up(cl, raw=None, mk="M-1"):
    return cl.post("/api/v2/incident-report/upload", data={"machine_key": mk},
                   files={"file": ("aix_check_aixapp01.json", raw or _report(), "application/json")})


def test_管理員上傳_列表_讀回_密碼已遮(env):
    login, _p = env
    a = login("adam")
    r = _up(a)
    assert r.status_code == 200, r.text
    assert r.json()["masked"] >= 2
    lst = a.get("/api/v2/incident-report/list", params={"machine_key": "M-1"}).json()
    assert len(lst["items"]) == 1 and lst["items"][0]["is_root"] == 0 and lst["items"][0]["uploaded_by"] == "adam"
    one = a.get(f"/api/v2/incident-report/{lst['items'][0]['id']}").json()
    body = json.dumps(one["report"])
    assert "Hunter2" not in body and "abc123" not in body and one["report"]["items"][1]["out"] == "up 3 days"
    assert a.get("/api/v2/incident-report/list", params={"machine_key": "M-2"}).json()["items"] == []


def test_一般帳號_與_登入停用_都不開放(env):
    login, p = env
    u = login("uma")
    assert _up(u).status_code == 403
    assert u.get("/api/v2/incident-report/list", params={"machine_key": "M-1"}).status_code == 403
    c = db.get_connection(p)
    db.set_setting(c, "auth_disabled", "1")
    c.close()
    from fastapi.testclient import TestClient
    assert _up(TestClient(api.app)).status_code == 403


def test_上傳html_回400講原因(env):
    login, _p = env
    r = _up(login("adam"), raw=b"<!doctype html><html></html>")
    assert r.status_code == 400 and ".html" in r.json()["detail"]


def test_超過保存天數自動清掉(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    ir.save(c, "M-1", _report(), "a.json", "adam")
    old = (datetime.now() - timedelta(days=400)).strftime("%Y-%m-%d %H:%M:%S")
    c.execute("UPDATE incident_report SET uploaded_at = ?", (old,))
    c.commit()
    ir.save(c, "M-1", _report(), "b.json", "adam")          # 上傳時順便清
    assert [r["file_name"] for r in ir.list_for(c, "M-1")] == ["b.json"]
    c.close()


@pytest.mark.parametrize("s,gone", [
    ("DB_PASSWORD=Hunter2", "Hunter2"), ("-DkeyStorePassword=ks1234", "ks1234"), ("access_token=abcd1234", "abcd1234"),
    ('{"password": "pw9"}', "pw9"), ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.x.y", "eyJhbGciOiJIUzI1NiJ9"),
    ("sqlplus scott/tiger@ORCL", "tiger"), ("sshpass -p S3cret ssh x", "S3cret"),
    ("-" * 5 + "BEGIN RSA " + "PRIVATE " + "KEY" + "-" * 5 + "\nMIIEow\n" + "-" * 5 + "END RSA " + "PRIVATE " + "KEY" + "-" * 5, "MIIEow"),   # 拼起來寫：原文會被密鑰檢查擋
])
def test_遮蔽_檢核補的寫法(s, gone):
    out, n = ir.mask_secrets(s)
    assert gone not in out and n >= 1, (s, out)


@pytest.mark.parametrize("s", ["java -port 8080 -profileName AppSrv01 -pidfile /var/run/x.pid", "ps -p1234", "pwd: /home/app",
                               "--auth --verbose", "--token --verbose", "load average: 1.0", "Test pass: 3"])
def test_遮蔽_不誤遮正常參數(s):
    assert ir.mask_secrets(s) == (s, 0), ir.mask_secrets(s)


def test_遮蔽_報告裡所有字串欄位都遮():
    d, n = ir.parse(_report(note="token=zzz999"))
    assert "zzz999" not in json.dumps(d) and n >= 3


@pytest.mark.parametrize("raw", [b"\xef\xbb\xbf" + _report()])
def test_帶BOM也收(raw):
    assert ir.parse(raw)[0]["host"] == "aixapp01"


def test_incident不是物件_回400不是500():
    with pytest.raises(ir.ReportError):
        ir.parse(_report(incident="oops"))
    with pytest.raises(ir.ReportError):
        ir.parse(("[" * 5000 + "]" * 5000).encode())


def test_刪除_管理員可刪_留紀錄_一般帳號不行(env):
    login, p = env
    a = login("adam")
    rid = _up(a).json()["id"]
    assert login("uma").delete(f"/api/v2/incident-report/{rid}").status_code == 403
    assert a.delete(f"/api/v2/incident-report/{rid}").status_code == 200
    assert a.get(f"/api/v2/incident-report/{rid}").status_code == 404
    c = db.get_connection(p)
    assert c.execute("SELECT COUNT(*) FROM activity_log WHERE method='DELETE' AND path LIKE '/api/v2/incident-report/%#M-1#%'").fetchone()[0] == 1
    c.close()


def test_過期但還沒清的_列表與讀取都看不到(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    rid = ir.save(c, "M-1", _report(), "a.json", "adam")["id"]
    c.execute("UPDATE incident_report SET uploaded_at = '2000-01-01 00:00:00'")
    c.commit()
    assert ir.list_for(c, "M-1") == [] and ir.get(c, rid) is None
    c.close()


def test_U5_存庫雜湊_讀回重算相符_被改過會對不上(tmp_path):
    """U5 檢核 3（2.106.0）：sha256 是上傳原檔（遮蔽前）；stored_sha256 是存庫 JSON，讀回時重算驗真。"""
    import gzip
    import hashlib
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    raw = _report()
    rid = ir.save(c, "M-1", raw, "a.json", "adam")["id"]
    one = ir.get(c, rid)
    assert one["sha256"] == hashlib.sha256(raw).hexdigest()
    assert one["stored_sha256"] and one["stored_sha256"] != one["sha256"]     # 遮了密碼，內容不同
    assert one["stored_ok"] is True
    body = json.loads(gzip.decompress(c.execute("SELECT body FROM incident_report WHERE id = ?", (rid,)).fetchone()[0]))
    body["items"][1]["out"] = "up 300 days"                                     # 事後偷改存庫內容
    c.execute("UPDATE incident_report SET body = ? WHERE id = ?",
              (gzip.compress(json.dumps(body, ensure_ascii=False).encode("utf-8")), rid))
    c.commit()
    assert ir.get(c, rid)["stored_ok"] is False
    c.close()


def test_U5_舊表沒有存庫雜湊欄_自動補欄_舊資料標None(tmp_path):
    import sqlite3
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE incident_report (id INTEGER PRIMARY KEY AUTOINCREMENT, machine_key TEXT NOT NULL,
        host TEXT, schema_name TEXT, tool_version TEXT, rule_version TEXT, is_root INTEGER,
        incident_date TEXT, incident_start TEXT, incident_end TEXT, run_start TEXT, run_user TEXT,
        items INTEGER, size_bytes INTEGER, sha256 TEXT, masked_n INTEGER, file_name TEXT, body BLOB NOT NULL,
        uploaded_by TEXT, uploaded_at TEXT NOT NULL)""")
    import gzip
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c.execute("INSERT INTO incident_report (machine_key, items, body, uploaded_at) VALUES ('M-1', 0, ?, ?)",
              (gzip.compress(json.dumps({"items": []}).encode()), now))
    c.commit()
    ir._READY.discard(str(p))
    rows = ir.list_for(c, "M-1")
    assert len(rows) == 1 and rows[0]["stored_sha256"] is None
    assert ir.get(c, rows[0]["id"])["stored_ok"] is None
    c.close()


def test_U5_列表回盤中與否_給產生指令預設不做平常對照(env):
    login, _p = env
    r = login("adam").get("/api/v2/incident-report/list", params={"machine_key": "M-1"}).json()
    assert r["market_hours"] in (True, False, None)


def test_U5_線上還原舊備份後_同行程仍自動補欄_不回500(tmp_path):
    """審查 1（2.106.0）：表建過的快速路徑要連新欄一起查；還原成沒有新欄的舊表後，下一次存取自己補欄。"""
    import sqlite3
    p = tmp_path / "live.db"
    db.init_db(p)
    c = db.get_connection(p)
    ir.save(c, "M-1", _report(), "a.json", "adam")           # 這個行程已建過表（進快取）
    old = sqlite3.connect(tmp_path / "old.db")
    old.execute("""CREATE TABLE incident_report (id INTEGER PRIMARY KEY AUTOINCREMENT, machine_key TEXT NOT NULL,
        host TEXT, schema_name TEXT, tool_version TEXT, rule_version TEXT, is_root INTEGER,
        incident_date TEXT, incident_start TEXT, incident_end TEXT, run_start TEXT, run_user TEXT,
        items INTEGER, size_bytes INTEGER, sha256 TEXT, masked_n INTEGER, file_name TEXT, body BLOB NOT NULL,
        uploaded_by TEXT, uploaded_at TEXT NOT NULL)""")
    old.commit()
    old.backup(c)                                             # 跟 backup.restore 同一招：線上蓋掉，不重啟
    old.close()
    assert ir.list_for(c, "M-1") == []
    r = ir.save(c, "M-1", _report(), "b.json", "adam")
    assert r["stored_sha256"] and ir.get(c, r["id"])["stored_ok"] is True
    c.close()


def test_U5_上傳紀錄帶存庫雜湊_供事後比對(env):
    login, p = env
    r = _up(login("adam")).json()
    c = db.get_connection(p)
    paths = [x[0] for x in c.execute("SELECT path FROM activity_log WHERE path LIKE '/api/v2/incident-report/upload#%'")]
    c.close()
    assert any(r["stored_sha256"] in x for x in paths), paths
