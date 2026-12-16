"""新機上線按 A 第二批：工具包（上傳、設定檔白名單、加密存放、雙人控管、檢查碼）。全部假資料，不連任何主機。"""
import datetime as dt
import hashlib
import io
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import golive_run as gr  # noqa: E402
import golive_toolkit as gt  # noqa: E402

NOW = dt.datetime(2026, 12, 10, 19, 0, 0)
FAKE_PW = "R00t-Fake-Pw#9"        # 測試用假密碼（不是真實憑證）
SNMP = "fakeCommunity77"
CONF = (f"# 新機上線設定（假）\n"
        f"ROOT_PASSWD='{FAKE_PW}'\n"
        f'SNMP_COMMUNITY="{SNMP}"\n'
        f'DNS_SERVERS=( "10.99.0.1" "10.99.0.2" )\n'
        f"NTP_SERVERS=(\n  '10.99.0.3'  # 主\n  \"10.99.0.4\"\n)  # 結尾註解\n"
        f'SITE_NAME="lab-a"   # 註解\n'
        f"\n").encode("utf-8")
MENU = b"#!/bin/bash\necho menu\n"
MAIN = b"#!/bin/bash\necho main\n"


@pytest.fixture(scope="module")
def _template_db(tmp_path_factory):
    p = tmp_path_factory.mktemp("tpl") / "t.db"
    db.init_db(p)                                   # 建庫很慢：整個檔案只建一次，每個測試複製一份
    return p


@pytest.fixture()
def conn(tmp_path, monkeypatch, _template_db):
    import shutil
    p = tmp_path / "t.db"
    shutil.copyfile(_template_db, p)
    monkeypatch.setenv("ASSET_DB_PATH", str(p))
    monkeypatch.setattr(gt, "KEY_PATH", str(tmp_path / "cred.key"))
    monkeypatch.setattr(gt, "PUBLISHED_SHA256", dict(gt.PUBLISHED_SHA256))
    c = db.get_connection(p)
    yield c
    c.close()


def up(conn, kind, name, data, who="boss", publish=True):
    """上傳；啟用要的 SHA256 一律由測試自己從檔案內容算（＝發布方規格表的值），不拿上傳回應的（回應只有前 8 碼）。"""
    f = gt.upload(conn, kind, name, io.BytesIO(data), who, NOW)
    f["_sha"] = hashlib.sha256(data).hexdigest()
    if gt.KINDS[kind].get("published") and publish:
        gt.PUBLISHED_SHA256[name] = f["_sha"]          # 模擬「規格表隨 WEBIT 版本發布」已登記這一版（fixture 已換成可改的複本）
    return f


def act(conn, f, who="boss2", **kw):
    if gt.KINDS[f["kind"]]["need_sha"]:
        kw.setdefault("sha256", f["_sha"])
    if gt.KINDS[f["kind"]]["conf"]:
        kw.setdefault("confirm", True)
        kw.setdefault("base_id", gt.conf_diff(conn, f["id"])["base_id"])
    return gt.activate(conn, f["id"], who, now=NOW, **kw)


def full_kit(conn, test_conf=None):
    for kind, name, data in (("menu", "LINUX_init_menu_v1.4.8.sh", MENU), ("main", "golive_check_linux_v1.6.23.sh", MAIN),
                             ("conf_prod", "golive_site.conf", CONF), ("conf_test", "golive_site_uat.conf", test_conf or CONF)):
        act(conn, up(conn, kind, name, data))


def _all_db_text(conn) -> str:
    out = []
    for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        for row in conn.execute(f'SELECT * FROM "{t}"').fetchall():
            out.append(" ".join(str(v) for v in tuple(row)))
    return "\n".join(out)


# ---------------------------------------------------------------- 設定檔白名單
def test_合規設定檔解析出欄位與秘密():
    f = {x["name"]: x for x in gt.parse_conf(CONF)}
    assert f["ROOT_PASSWD"]["value"] == FAKE_PW and f["ROOT_PASSWD"]["secret"] is True
    assert f["SNMP_COMMUNITY"]["secret"] is True
    assert f["DNS_SERVERS"]["value"] == ["10.99.0.1", "10.99.0.2"] and f["DNS_SERVERS"]["array"] is True
    assert f["NTP_SERVERS"]["value"] == ["10.99.0.3", "10.99.0.4"]
    assert f["SITE_NAME"]["value"] == "lab-a" and f["SITE_NAME"]["secret"] is False


@pytest.mark.parametrize("bad", [
    'A="$(id)"', "A=\"`id`\"", 'A="${HOME}"', 'A="$B"', "A=plain", "A=", 'A="x"; rm -rf /', 'A="x" && id', 'A="x" || id',
    'A="x"$(id)', "A='x'\"y\"", 'A=""x', 'A="a\\"b"', 'export A="x"', "rm -rf /", "source /tmp/x", "cat <<EOF",
    'A=( "a" $(id) )', "A=( a )", 'A=( "a" ) ; id', 'A=( "a""b" )', 'A+="x"', 'PATH="/tmp"', 'LD_PRELOAD="/tmp/x.so"',
    'BASH_ENV="/tmp/x"', 'IFS=" "', 'A="x"#c', "declare -a A=()", 'A="x" \\', "eval 'id'", 'A[0]="x"',
    "A='$(id)'", "A='`id`'", "A='${HOME}'", "A=( 'ok' '$(id)' )",   # 檢核 13：單引號也擋
])
def test_設定檔夾帶指令一律拒收(bad):
    with pytest.raises(gt.ConfError):
        gt.parse_conf(f"# ok\nOK=\"1\"\n{bad}\n".encode())


def test_拒收訊息講第幾行_不回顯內容():
    with pytest.raises(gt.ConfError) as e:
        gt.parse_conf(f'OK="1"\n# c\nROOT_PASS={FAKE_PW}\n'.encode())
    assert e.value.line == 3 and "第 3 行" in e.value.message and FAKE_PW not in e.value.message


@pytest.mark.parametrize("data,why", [(b"", "空"), (b"\xef\xbb\xbfA=\"1\"\n", "BOM"), (b'A="1"\r\n', "CRLF"),
                                      (b'A="1"\nA="2"\n', "重複"), (b'A="\xff"\n', "UTF-8"), (b"# only\n", "沒有"),
                                      (b'A=( "x"\n', "沒有收尾"), (b'A="a\x01"\n', "控制")])
def test_設定檔格式問題(data, why):
    with pytest.raises(gt.ConfError) as e:
        gt.parse_conf(data)
    assert why in e.value.message


def test_秘密欄位判斷():
    for n in ("ROOT_PASSWD", "ROOT_PW", "SAT_PASS", "SNMP_COMMUNITY", "EDR_KEY", "API_TOKEN", "X_SECRET", "LDAP_PWD", "ROOTPW"):
        assert gt.is_secret(n), n
    for n in ("SITE_NAME", "DNS_SERVERS", "NTP", "HOSTNAME_PREFIX"):
        assert not gt.is_secret(n), n


# ---------------------------------------------------------------- 上傳與加密存放
def test_設定檔加密存放_資料庫與磁碟都看不到秘密(conn):
    f = up(conn, "conf_prod", "golive_site.conf", CONF)
    assert f["status"] == "pending" and f["field_count"] == 5 and f["secret_count"] == 2
    assert f["sha256"] is None and f["sha256_prefix"] == hashlib.sha256(CONF).hexdigest()[:8]     # 檢核二輪 5
    raw = b"".join(p.read_bytes() for p in gt.toolkit_root().iterdir())
    assert FAKE_PW.encode() not in raw and SNMP.encode() not in raw
    text = _all_db_text(conn)
    assert FAKE_PW not in text and SNMP not in text
    assert "lab-a" not in text                    # 非秘密值也不進資料庫（只存欄位名稱）


def test_不合規設定檔拒收_不留檔不留紀錄(conn):
    with pytest.raises(gt.ConfError):
        up(conn, "conf_prod", "golive_site.conf", b'A="$(id)"\n')
    assert conn.execute("SELECT COUNT(*) FROM golive_toolkit_file").fetchone()[0] == 0
    assert list(gt.toolkit_root().iterdir()) == []


def test_檔名與種類要對(conn):
    with pytest.raises(gt.ToolkitDenied) as e:
        up(conn, "menu", "evil;rm.sh", MENU)
    assert e.value.code == "bad_name"
    assert up(conn, "main", "../../golive_check_linux_v1.sh", MAIN)["filename"] == "golive_check_linux_v1.sh"   # 只留檔名
    with pytest.raises(gt.ToolkitDenied):
        up(conn, "main", "golive_check_linux_v1.sh;id", MAIN)
    with pytest.raises(gt.ToolkitDenied):
        up(conn, "nope", "x", b"x")
    with pytest.raises(gt.ToolkitDenied) as e:
        up(conn, "menu", "LINUX_init_menu_v1.4.8.sh", b"echo no shebang\n")
    assert e.value.code == "bad_script"


def test_大檔超過上限拒收_不留暫存(conn, monkeypatch):
    monkeypatch.setitem(gt.KINDS["edr"], "max", 3 * gt.CHUNK)
    with pytest.raises(gt.ToolkitDenied) as e:
        up(conn, "edr", "edr_install.sh", b"x" * (3 * gt.CHUNK + 1))
    assert e.value.code == "too_big"
    assert list(gt.toolkit_root().iterdir()) == []


def test_大檔分段加密_讀回一樣(conn):
    data = bytes(range(256)) * (gt.CHUNK // 256 * 2 + 7)          # 超過兩段
    f = up(conn, "edr", "edr_install.sh", data)
    e = gt.snapshot(conn).get("edr") or gt._entry(gt._row(conn, f["id"]))
    assert b"".join(gt.iter_plain(Path(e["path"]), True)) == data and gt.entry_ok(e)
    assert data[:4096] not in Path(e["path"]).read_bytes()


# ---------------------------------------------------------------- 雙人控管與檢查碼
def test_上傳的人不能自己啟用(conn):
    f = up(conn, "menu", "LINUX_init_menu_v1.4.8.sh", MENU, who="boss")
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.activate(conn, f["id"], "boss", sha256=f["_sha"], now=NOW)
    assert e.value.code == "same_person"
    assert gt._row(conn, f["id"])["status"] == "pending"


def test_腳本啟用要親手輸入正確SHA256(conn):
    f = up(conn, "menu", "LINUX_init_menu_v1.4.8.sh", MENU)
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.activate(conn, f["id"], "boss2", now=NOW)
    assert e.value.code == "need_sha"
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.activate(conn, f["id"], "boss2", sha256="0" * 64, now=NOW)
    assert e.value.code == "sha_mismatch"
    acts = [r["action"] for r in gr.list_audit(conn)]
    assert "toolkit_activate_denied" in acts
    r = gt.activate(conn, f["id"], "boss2", sha256=" " + f["_sha"].upper() + " ", now=NOW)
    assert r["status"] == "active" and r["activated_by"] == "boss2"


def test_設定檔啟用要看過差異_過時的差異不行(conn):
    f1 = up(conn, "conf_prod", "a.conf", CONF)
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.activate(conn, f1["id"], "boss2", now=NOW)
    assert e.value.code == "need_confirm"
    act(conn, f1)
    f2 = up(conn, "conf_prod", "b.conf", CONF.replace(FAKE_PW.encode(), b"Another-Pw1").replace(b"lab-a", b"lab-b"))
    f3 = up(conn, "conf_prod", "c.conf", CONF)
    d2 = gt.conf_diff(conn, f2["id"])
    act(conn, f3)                                   # 別人先啟用了另一份 → f2 看的差異過時
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.activate(conn, f2["id"], "boss2", confirm=True, base_id=d2["base_id"], now=NOW)
    assert e.value.code == "stale_diff"


def test_差異與欄位清單_秘密只標變了沒變(conn):
    act(conn, up(conn, "conf_prod", "a.conf", CONF))
    new = CONF.replace(FAKE_PW.encode(), b"Another-Pw1").replace(b"lab-a", b"lab-b")
    f2 = up(conn, "conf_prod", "b.conf", new)
    d = {r["name"]: r for r in gt.conf_diff(conn, f2["id"])["rows"]}
    assert d["ROOT_PASSWD"]["change"] == "改了" and d["ROOT_PASSWD"]["before"] == "有" and d["ROOT_PASSWD"]["after"] == "有"
    assert d["SNMP_COMMUNITY"]["change"] == "沒變"
    assert (d["SITE_NAME"]["before"], d["SITE_NAME"]["after"]) == ("lab-a", "lab-b")
    import json
    blob = json.dumps(gt.conf_diff(conn, f2["id"]), ensure_ascii=False) + json.dumps(gt.conf_fields(conn, f2["id"]),
                                                                                     ensure_ascii=False)
    assert FAKE_PW not in blob and "Another-Pw1" not in blob and SNMP not in blob
    fl = {x["name"]: x for x in gt.conf_fields(conn, f2["id"])}
    assert fl["ROOT_PASSWD"]["value"] == "有" and fl["DNS_SERVERS"]["value"] == "10.99.0.1, 10.99.0.2"


def test_磁碟上的檔被改過_不能啟用_也不能送出(conn):
    f = up(conn, "menu", "LINUX_init_menu_v1.4.8.sh", MENU)
    p = gt._path_of(gt._row(conn, f["id"])["stored"])
    p.write_bytes(b"#!/bin/bash\nevil\n")
    with pytest.raises(gt.ToolkitDenied) as e:
        act(conn, f)
    assert e.value.code == "checksum"
    full_kit(conn)
    snap = gt.snapshot(conn)
    Path(snap["conf_prod"]["path"]).write_bytes(Path(snap["conf_prod"]["path"]).read_bytes()[:-5] + b"xxxxx")
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.verify_for_job(conn, test_env=False, edr=False)
    assert e.value.code == "checksum"
    gt.verify_for_job(conn, test_env=True, edr=False)            # 測試那份沒被改 → 測試機照樣可以


def test_作廢待啟用_磁碟檔一併移除(conn):
    f = up(conn, "conf_prod", "a.conf", CONF)
    p = gt._path_of(gt._row(conn, f["id"])["stored"])
    assert p.is_file()
    r = gt.discard(conn, f["id"], "boss2", NOW)
    assert r["status"] == "discarded" and not p.exists()
    with pytest.raises(gt.ToolkitDenied):
        act(conn, f)


def test_備齊才算ready_啟用新版舊版退役(conn):
    assert gt.ready(conn) is False
    full_kit(conn)
    assert gt.ready(conn) is True
    old = gt.snapshot(conn)["menu"]["id"]
    f = up(conn, "menu", "LINUX_init_menu_v1.4.99.sh", MENU + b"#v9\n")
    act(conn, f)
    assert gt._row(conn, old)["status"] == "retired" and gt.snapshot(conn)["menu"]["id"] == f["id"]
    st = gt.state(conn)
    assert st["ready"] and any(h["id"] == old for h in st["history"])


# ---------------------------------------------------------------- 執行器模式
def test_切正式執行器_工具包沒備齊不行_留紀錄(conn):
    gr.set_config(conn, {"operators": ["sp1"]}, "boss", NOW)
    assert gr.executor_mode(conn) == "demo"
    with pytest.raises(gr.Denied) as e:
        gr.set_config(conn, {"executor_mode": "real"}, "boss", NOW)
    assert e.value.code == "toolkit_not_ready"
    full_kit(conn)
    gr.set_config(conn, {"executor_mode": "real"}, "boss", NOW)
    assert gr.executor_mode(conn) == "real" and gr.get_config(conn)["executor_mode"] == "real"
    assert any(a["action"] == "config_change" and a["detail"].get("key") == "executor_mode" for a in gr.list_audit(conn))
    with pytest.raises(gr.Denied):
        gr.set_config(conn, {"executor_mode": "fast"}, "boss", NOW)
    ex = gr.get_executor(conn)
    assert getattr(ex, "mode", "") == "real"


def test_單引號值_單獨的錢字號放行():
    f = {x["name"]: x for x in gt.parse_conf(b"ROOT_PASSWD='pa$$w0rd$'\n")}
    assert f["ROOT_PASSWD"]["value"] == "pa$$w0rd$"


def test_啟用設定檔_基準在交易內比對(conn, monkeypatch):
    """檢核 10：看差異之後、拿寫入鎖之前別人啟用了另一份 → 進交易重讀後要擋下（不可靜默覆蓋）。"""
    f1 = up(conn, "conf_prod", "a.conf", CONF)
    f2 = up(conn, "conf_prod", "b.conf", CONF.replace(b"lab-a", b"lab-b"))
    base = gt.conf_diff(conn, f2["id"])["base_id"]            # 0：還沒有啟用中的
    real_ts = gt._ts
    fired = {"n": 0}

    def sneaky(now=None):                                      # 所有檢查做完、拿寫入鎖之前那一刻，另一位管理員先啟用了 f1
        if not fired["n"]:
            fired["n"] = 1
            act(conn, f1, who="boss3")
        return real_ts(now)
    monkeypatch.setattr(gt, "_ts", sneaky)
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.activate(conn, f2["id"], "boss2", confirm=True, base_id=base, now=NOW)
    assert e.value.code == "stale_diff"
    assert gt.snapshot(conn)["conf_prod"]["id"] == f1["id"] and gt._row(conn, f2["id"])["status"] == "pending"


def test_串流寫入器_一段一段餵_宣告太大先拒(conn):
    """檢核 14：上傳不經 multipart 暫存檔；宣告大小超過上限在讀內容前就拒。"""
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.UploadWriter("conf_prod", "a.conf", declared=10 * gt.MB)
    assert e.value.code == "too_big"
    w = gt.UploadWriter("edr", "edr_install.sh", declared=None)
    data = b"z" * (gt.CHUNK + 123)
    for i in range(0, len(data), 7000):
        w.feed(data[i:i + 7000])
    r = w.finish(conn, "boss", NOW)
    assert r["size"] == len(data) and gt._row(conn, r["id"])["sha256"] == hashlib.sha256(data).hexdigest()
    e2 = gt._entry(gt._row(conn, r["id"]))
    assert b"".join(gt.iter_plain(Path(e2["path"]), True)) == data
    w2 = gt.UploadWriter("conf_prod", "b.conf")
    w2.feed(b'A="$(id)"\n')
    with pytest.raises(gt.ConfError):
        w2.finish(conn, "boss", NOW)
    assert not [p for p in gt.toolkit_root().iterdir() if p.name.startswith(".up_")]

def test_待啟用不給完整SHA256_上傳紀錄也只有前8碼(conn):
    """檢核二輪 5：啟用人只看得到前 8 碼，要拿發布方規格表的值輸入。"""
    f = up(conn, "menu", "LINUX_init_menu_v1.4.8.sh", MENU)
    full = hashlib.sha256(MENU).hexdigest()
    import json
    blob = json.dumps(gt.state(conn), ensure_ascii=False) + json.dumps(f["sha256"]) + \
        json.dumps(gr.list_audit(conn), ensure_ascii=False)
    assert full not in blob and full[:8] in blob
    r = act(conn, f)
    assert r["sha256"] == full                                    # 啟用後才顯示完整值


def test_設定檔被取代_刪密文_留檢查碼與欄位(conn):
    """檢核二輪 10。"""
    f1 = up(conn, "conf_prod", "a.conf", CONF)
    act(conn, f1)
    p1 = gt._path_of(gt._row(conn, f1["id"])["stored"])
    assert p1.is_file()
    act(conn, up(conn, "conf_prod", "b.conf", CONF.replace(b"lab-a", b"lab-b")))
    row = gt._row(conn, f1["id"])
    assert row["status"] == "retired" and row["stored"] is None and not p1.exists()
    assert row["sha256"] == f1["_sha"] and row["fields_json"] and row["retired_at"]
    assert any(a["action"] == "toolkit_activate" and a["detail"].get("replaced_file_removed") for a in gr.list_audit(conn))
    m1 = up(conn, "menu", "LINUX_init_menu_v1.4.8.sh", MENU)
    act(conn, m1)
    act(conn, up(conn, "menu", "LINUX_init_menu_v1.4.99.sh", MENU + b"#9\n"))
    assert gt._row(conn, m1["id"])["stored"]                       # 腳本（不含秘密）保留


def test_勾了EDR但沒有安裝檔_送出前就拒(conn):
    """檢核二輪 3：不可以偷偷改成不裝。"""
    full_kit(conn)
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.verify_for_job(conn, test_env=False, edr=True)
    assert e.value.code == "no_edr" and "EDR" in e.value.message
    gt.verify_for_job(conn, test_env=False, edr=False)