"""2.100.0 納管安全修正（G15 #4～#8＋U45 ② 單台納管＋U44 ③ 不佈 root 金鑰）。

守的東西：
  #4 人工指定憑證可以超出 scope（定案不變），但要標「超出憑證範圍（人工指定）」並寫稽核；排程自動納管不用範圍外的指定
  #5 憑證「測試」也查 scope：範圍外預設 400 不登入；管理員勾強制才測、寫稽核
  #6 不再把網段當子字串比 IP（10.99.18.16 不可命中 10.99.18.160）
  #7 多組命中時最精確的優先（完整 IP＞較長前綴＞較小的 CIDR＞寬網段），不是照名稱
  #8 存 scope／授權網段時驗格式
  U45 ② 6.1 新設備「4 納管」＋單台預覽（腳本全文、憑證範圍、天條擋）
  U44 ③ 納管可選「不佈 root 金鑰」：單台、批次、一鍵批次都能選；腳本照實跳過；結果與稽核寫明
範例 IP 一律 10.99.x。
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))
FE = ROOT / "APP" / "asset-module" / "frontend"

import api  # noqa: E402
import auth  # noqa: E402
import auto_onboard as ao  # noqa: E402
import credential_store as cs  # noqa: E402
import db  # noqa: E402
import manage_state  # noqa: E402
import onboard_engine as eng  # noqa: E402
import root_key  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

FAKE_PW = "FAKE-TEST-PW-not-real-2100"
LOGIN_PW = "s3cure-pass!"
PUB = "ssh-ed25519 AAAATESTKEY webit3 collector"
RPUB = "ssh-rsa AAAAROOTKEY"


def _conn(tmp):
    p = Path(tmp) / "t.db"
    db.init_db(p)
    return db.get_connection(p)


# ===== #6／#7：精確比對與「最精確的優先」=====
def test_6_完整IP不會命中別台_10_99_18_16_不是_160():
    assert cs.ip_pattern_match("10.99.18.16", "10.99.18.16")
    assert not cs.ip_pattern_match("10.99.18.16", "10.99.18.160")
    assert not ao.matches(["10.99.18.16"], "10.99.18.160")
    # 寫壞的 IP 欄（八進位寫法）也不可以靠子字串連帶命中
    assert not ao._bad_ip_in_scope(["10.99.18.16"], "010.99.18.160")
    assert ao._bad_ip_in_scope(["10.99.18."], "010.99.18.160")
    assert ao._bad_ip_in_scope(["10.99.18.16"], "010.099.018.016")
    assert not ao._bad_ip_in_scope(["10.99.18.16"], "fe80::1")


def test_6_候選_寫壞的IP只在真的落在網段裡才留拒絕原因():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        try:
            ao.save_segment(conn, "10.99.18.16")
            conn.execute("INSERT INTO hardware (asset_serial, ip) VALUES (?, ?)", ("B-160", "010.99.18.160"))
            conn.execute("INSERT INTO hardware (asset_serial, ip) VALUES (?, ?)", ("B-16", "010.99.18.16"))
            conn.commit()
            ips = {c["ip"] for c in ao.find_candidates(conn)}
            assert "010.99.18.16" in ips and "010.99.18.160" not in ips
        finally:
            conn.close()


def _creds(conn, key):
    cs.save(conn, "a-wide", "ssh", "u-wide", FAKE_PW, scope="10.99.", key_path=key)
    cs.save(conn, "b-prefix", "ssh", "u-prefix", FAKE_PW, scope="10.99.18.", key_path=key)
    cs.save(conn, "c-cidr28", "ssh", "u-cidr", FAKE_PW, scope="10.99.18.16/28", key_path=key)
    cs.save(conn, "d-generic", "ssh", "u-gen", FAKE_PW, key_path=key)
    cs.save(conn, "z-exact", "ssh", "u-exact", FAKE_PW, scope="10.99.18.16", key_path=key)


def test_7_多組命中_最精確的優先_不是照名稱():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        key = str(Path(tmp) / "k.key")
        try:
            _creds(conn, key)
            # 完整 IP（名稱排最後）仍贏過寬網段／前綴／CIDR
            assert cs.pick_for_host(conn, "10.99.18.16", kind="ssh") == "z-exact"
            # .17：完整 IP 不命中；/28（16～31）比三段前綴（/24）精確
            assert cs.pick_for_host(conn, "10.99.18.17", kind="ssh") == "c-cidr28"
            # .160：/28 與完整 IP 都不命中（不再被 10.99.18.16 字串前綴帶到）→ 三段前綴
            assert cs.pick_for_host(conn, "10.99.18.160", kind="ssh") == "b-prefix"
            assert cs.pick_for_host(conn, "10.99.7.5", kind="ssh") == "a-wide"
            assert cs.pick_for_host(conn, "10.98.1.1", kind="ssh") == "d-generic"     # 沒有命中 → 通用
            d = cs.pick_detail(conn, "10.99.18.16", kind="ssh")
            assert d == {"name": "z-exact", "source": "scope", "scope": "10.99.18.16", "in_scope": True}
            assert cs.scope_rank("10.99.18.16", "10.99.18.16") > cs.scope_rank("10.99.18.16/28", "10.99.18.16") \
                > cs.scope_rank("10.99.18.", "10.99.18.16") > cs.scope_rank("10.99.", "10.99.18.16")
            assert cs.scope_rank("10.99.18.16", "10.99.18.160") is None
        finally:
            conn.close()


# ===== #4：人工指定可超出範圍，但標示＋稽核；排程不用 =====
def test_4_人工指定超出範圍_仍可用_但標出來_排程自動選要過範圍():
    import credential_refs
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        key = str(Path(tmp) / "k.key")
        try:
            _creds(conn, key)
            cs.save(conn, "w-other", "winrm", "LAB\\svc", FAKE_PW, scope="10.98.", key_path=key)
            cs.set_pref(conn, "10.99.18.16", "winrm", "w-other", "alice")
            cs.set_pref(conn, "10.99.18.16", "ssh", "a-wide", "alice")          # 範圍內的指定
            cs.set_pref(conn, "10.99.18.160", "ssh", "z-exact", "alice")        # 範圍外的指定
            conn.commit()
            # 人工指定優先（定案），但 pick_detail 說得出它超出範圍
            assert cs.pick_for_host(conn, "10.99.18.16", kind="winrm") == "w-other"
            d = cs.pick_detail(conn, "10.99.18.16", kind="winrm")
            assert d["source"] == "pref" and d["in_scope"] is False
            assert cs.pick_detail(conn, "10.99.18.16", kind="ssh")["in_scope"] is True
            # 無人在場的排程：範圍外的指定不用，改走自動（過 scope 的最精確那組）
            look = ao._default_cred_lookup(conn, key)
            assert look("10.99.18.160")[0] == "b-prefix"
            assert look("10.99.18.16")[0] == "a-wide"                           # 範圍內的指定照用
            # 收集憑證頁「被引用」：超出範圍的標出來並計數
            rows = {c["name"]: c for c in credential_refs.list_with_usage(conn)}
            w = rows["w-other"]
            assert w["out_of_scope_count"] == 1
            assert any(cs.OUT_OF_SCOPE_MANUAL in r["label"] and r["out_of_scope"] for r in w["refs"])
            assert rows["a-wide"]["out_of_scope_count"] == 0
            assert not any(cs.OUT_OF_SCOPE_MANUAL in r["label"] for r in rows["a-wide"]["refs"])
        finally:
            conn.close()


# ===== #8：存檔驗格式 =====
@pytest.mark.parametrize("bad", ["10.99.18.256", "10.99.18.16.5", "10..18.", "10.0.0.0/8", "10.99.0.0/15",
                                 "10.", "10", "10.*", "abc def", "10.99.1.,10.99.2.", "10.99.1.$", "010.99.1.",
                                 "10.99.1.0/24*", "not/a-cidr", "10.99.1.!",
                                 # 檢核 #2：只有冒號、::ffff:、太寬的 IPv6、太短的主機名前綴
                                 "::", ":::", "::ffff:", "::ffff:10.99.1.5", "2001:", "2001:db8:", "ffff:10:1:",
                                 "a", "a*", "ab", "2001:db8::1:zz",
                                 # 檢核 #3：* 與 $ 不並存
                                 "10.99.*$", "10.99.1*$", "host*$", "10.99.1$5",
                                 # 檢核 #4：主機位元不是 0、遮罩不是 /16～/32 整數
                                 "10.99.1.5/16", "10.99.1.5/24", "10.99.1.0/255.255.255.0", "10.99.1.0/33",
                                 "10.99.1.0/016x",
                                 # 檢核 #6：全形／上標數字
                                 "１０.９９.1.5", "10.99.1.²", "10.99.1.0/２４"])
def test_8_不合法的範圍存不進去(bad):
    with pytest.raises(ValueError):
        cs.validate_scope(bad)


@pytest.mark.parametrize("ok", ["10.99.", "10.99.18.", "10.99.18", "10.99.18.16", "10.99.18.16$", "10.99.18.0/24",
                                "10.99.0.0/16", "10.99.1*", "dc01.corp.example", "esxi99-", "",
                                "2001:db8:10:", "2001:db8::1$", "10.99.1.5/32"])
def test_8_合法的範圍照存(ok):
    cs.validate_scope(ok)


def test_2_4_存檔回正規化值_CIDR標準寫法_主機名轉小寫():
    assert cs.validate_scope("10.99.0.0/16") == "10.99.0.0/16"
    assert cs.validate_scope("10.99.1.5/32") == "10.99.1.5/32"
    assert cs.validate_scope("DC01.Corp.Example") == "dc01.corp.example"
    assert cs.validate_scope("2001:DB8:10:") == "2001:db8:10:"
    with pytest.raises(ValueError, match="10.99.0.0/16"):          # 主機位元不是 0：告訴他要寫哪一個
        cs.validate_scope("10.99.1.5/16")


def test_6_全形與上標數字_丟ValueError不是別的例外_比對也不命中():
    for bad in ("１０.９９.1.5", "10.99.1.²", "10.99.²."):
        try:
            cs.validate_scope(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"{bad} 應該擋下")
    assert not cs.ip_pattern_match("１０.９９.1.5", "10.99.1.5")
    assert cs.scope_rank("１０.９９.1.5", "10.99.1.5") is None
    assert cs.canonical_ipv4_scope("１０.９９.1.") is None


def test_8_授權網段只收IPv4_主機名擋下():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        try:
            for bad in ("dc01.corp.example", "10.0.0.0/8", "10.99.18.300", "", "10."):
                with pytest.raises(ValueError):
                    ao.save_segment(conn, bad)
            ao.save_segment(conn, " 10.99.18.16 ")
            assert ao.authorized_prefixes(conn) == ["10.99.18.16"]
            # 憑證庫 save／update 也擋
            key = str(Path(tmp) / "k.key")
            with pytest.raises(ValueError):
                cs.save(conn, "x", "ssh", "u", FAKE_PW, scope="10.0.0.0/8", key_path=key)
            cs.save(conn, "x", "ssh", "u", FAKE_PW, scope="10.99.1.", key_path=key)
            with pytest.raises(ValueError):
                cs.update(conn, "x", "u", "999.1.1.1", None)
            assert conn.execute("SELECT scope FROM collect_credential WHERE name='x'").fetchone()[0] == "10.99.1."
        finally:
            conn.close()


def test_4_授權網段_同一段換個寫法不能存第二筆_存正規化值():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        try:
            ao.save_segment(conn, "10.99.1.")
            for same in ("10.99.1.0/24", "10.99.1"):
                with pytest.raises(ValueError, match="同一段"):
                    ao.save_segment(conn, same)
            with pytest.raises(ValueError, match="主機位元"):
                ao.save_segment(conn, "10.99.2.5/24")
            ao.save_segment(conn, "10.99.1.")                      # 同一筆原樣再存＝更新，不擋
            ao.save_segment(conn, "10.99.3.0/24")
            assert sorted(ao.authorized_prefixes(conn)) == ["10.99.1.", "10.99.3.0/24"]
            assert cs.canonical_ipv4_scope("10.99.1.") == cs.canonical_ipv4_scope("10.99.1.0/24") == "10.99.1.0/24"
            assert cs.canonical_ipv4_scope("10.99.1.5$") == cs.canonical_ipv4_scope("10.99.1.5") == "10.99.1.5/32"
            assert cs.canonical_ipv4_scope("10.99.1*") is None
        finally:
            conn.close()


# ===== API：共用設置（同 test_onboard_stored_credential）=====
def _setup(tmp, monkeypatch):
    kp = str(Path(tmp) / "k.key")
    monkeypatch.setattr(cs, "KEY_PATH_DEFAULT", kp)
    orig_get = cs.get_for_use
    monkeypatch.setattr(cs, "get_for_use", lambda conn, name, key_path=None: orig_get(conn, name, key_path=kp))
    db_path = Path(tmp) / "test.db"
    db.init_db(db_path)

    def _override():
        c = db.get_connection(db_path)
        try:
            yield c
        finally:
            c.close()

    api.app.dependency_overrides[api.get_db] = _override
    client = TestClient(api.app)
    conn = db.get_connection(db_path)
    try:
        db.create_user(conn, "admin", auth.hash_password(LOGIN_PW))
        db.insert_hardware(conn, asset_serial="A16", ip="10.99.18.16", hostname="host16", os="Red Hat Enterprise Linux 8")
        db.insert_hardware(conn, asset_serial="A160", ip="10.99.18.160", os="Red Hat Enterprise Linux 8")
        db.insert_hardware(conn, asset_serial="V1", ip="10.99.18.30", os="VMware ESXi 7.0")
        db.insert_hardware(conn, asset_serial="W1", ip="10.99.7.20", os="Windows Server 2019")
        cs.save(conn, "ssh-exact", "ssh", "svc-exact", FAKE_PW, scope="10.99.18.16", key_path=kp)
        cs.save(conn, "ssh-wide", "ssh", "svc-wide", FAKE_PW, scope="10.99.", key_path=kp)
        cs.save(conn, "win-far", "winrm", "LAB\\svc", FAKE_PW, scope="10.98.", key_path=kp)
        conn.commit()
    finally:
        conn.close()
    assert client.post("/api/auth/login", json={"username": "admin", "password": LOGIN_PW}).status_code == 200
    calls: list = []

    def fake_onboard(**kw):
        calls.append(kw)
        return eng.OnboardResult(True, "execute", "納管腳本執行完成", "")

    monkeypatch.setattr(eng, "resolve_collector_ip", lambda conn: "10.99.0.221")
    monkeypatch.setattr(eng, "onboard", fake_onboard)
    monkeypatch.setattr(manage_state, "refresh_collect_status", lambda conn, **kw: {})
    monkeypatch.setattr(manage_state, "collect_facts_into_assets", lambda conn, **kw: {"updated": 1})
    return client, db_path, calls


@pytest.fixture
def api_env(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        try:
            yield _setup(tmp, monkeypatch)
        finally:
            api.app.dependency_overrides.clear()


def test_8_API_存憑證與授權網段_寫錯回400(api_env):
    client, db_path, _ = api_env
    r = client.post("/api/credentials", json={"name": "n1", "kind": "ssh", "username": "u", "password": FAKE_PW,
                                              "scope": "10.0.0.0/8"})
    assert r.status_code == 400 and "/16" in r.json()["detail"]
    r = client.put("/api/credentials/ssh-wide", json={"username": "svc-wide", "scope": "10.99.18.999"})
    assert r.status_code == 400 and "255" in r.json()["detail"]
    r = client.post("/api/auto-onboard/segments", json={"prefix": "dc01.corp.example", "enabled": True, "note": None})
    assert r.status_code == 400 and "IPv4" in r.json()["detail"]
    assert client.post("/api/auto-onboard/segments", json={"prefix": "10.99.18.16", "enabled": True}).status_code == 200


# ===== #5：憑證測試查範圍 =====
def test_5_憑證測試_範圍外預設擋_勾強制才測_寫稽核(api_env, monkeypatch):
    import routers.onboard as ro
    import winrm_collector
    client, db_path, _ = api_env
    ro._CRED_TEST_LAST.clear(); ro._CRED_TEST_FAILS.clear()
    called = []
    monkeypatch.setattr(winrm_collector, "_run", lambda host, user, pw, script, timeout, **k: called.append(host) or "WIN1\nLAB\\svc\n")
    r = client.post("/api/credentials/win-far/test", json={"ip": "10.99.7.20"})
    assert r.status_code == 400 and "適用範圍" in r.json()["detail"] and called == []
    # 檢核 #11：拒測也佔限速名額——馬上再按一次是 429，不再寫稽核
    r = client.post("/api/credentials/win-far/test", json={"ip": "10.99.7.20"})
    assert r.status_code == 429 and called == []
    ro._CRED_TEST_LAST.clear()
    r = client.post("/api/credentials/win-far/test", json={"ip": "10.99.7.20", "force_out_of_scope": True})
    assert r.status_code == 200 and r.json()["ok"] is True and r.json()["out_of_scope"] is True and called == ["10.99.7.20"]
    conn = db.get_connection(db_path)
    try:
        msgs = [x[0] for x in conn.execute("SELECT message FROM credential_use_audit WHERE credential_name='win-far' ORDER BY id")]
        # 拒測沒有登入：不寫使用紀錄（不把這組染紅）；強制測試那筆帶操作者
        assert len(msgs) == 1 and "超出憑證範圍" in msgs[0] and "admin" in msgs[0]
        acts = [x[0] for x in conn.execute("SELECT action FROM activity_log WHERE path='/api/credentials/win-far' ORDER BY id")]
        assert len([a for a in acts if a.startswith("拒測")]) == 1                 # 被 429 擋掉的那次沒有留第二筆
        assert any("強制測試" in a for a in acts)
        assert FAKE_PW not in " ".join(msgs + acts)
    finally:
        conn.close()


# ===== U45 ②：單台預覽 =====
def _bundle():
    """假的 webit3_onboard.sh：跟真的一樣，第 2 行是旗標行（預設 =0）。"""
    return f"#!/bin/sh\n{root_key.flag_line(True)}\necho bundle\n"


def test_U45_預覽_排序最精確在前_範圍外不能用_腳本全文(api_env, monkeypatch):
    import onboard_bundle
    client, db_path, calls = api_env
    monkeypatch.setattr(onboard_bundle, "bundle_for", lambda conn, **_k: _bundle())
    r = client.post("/api/onboard/preview", json={"ip": "10.99.18.16", "platform": "linux"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert [c["name"] for c in j["credentials"]][:2] == ["ssh-exact", "ssh-wide"] and j["suggested"] == "ssh-exact"
    assert j["refusal"] is None and j["can_onboard"] is True and j["script"] == _bundle()
    assert j["sha256"] == j["bundle_sha256"] == onboard_bundle.sha256_of(_bundle()) and j["hostname"] == "host16"
    # .160：ssh-exact（10.99.18.16）不在範圍 → 排最後、不能用；挑了它 → can_onboard False
    j = client.post("/api/onboard/preview", json={"ip": "10.99.18.160", "platform": "linux", "credential": "ssh-exact"}).json()
    ex = [c for c in j["credentials"] if c["name"] == "ssh-exact"][0]
    assert ex["in_scope"] is False and j["credentials"][-1]["name"] == "ssh-exact"
    assert j["chosen"]["usable"] is False and j["can_onboard"] is False and j["suggested"] == "ssh-wide"
    # 不佈 root 金鑰：預覽的腳本就是真的會送的那份（腳本裡旗標那行改成 =1、shebang 還在第一行）；
    # sha256 對實際送出的內容算，跟原包不同（檢核 #7、#13）
    j = client.post("/api/onboard/preview", json={"ip": "10.99.18.16", "platform": "linux", "deploy_root_key": False}).json()
    assert j["script"] == root_key.apply_flag(_bundle(), False) and j["script"].startswith("#!/bin/sh\n")
    assert j["script"].splitlines()[1].startswith("WEBIT3_NO_ROOT_KEY=1; export WEBIT3_NO_ROOT_KEY")
    assert j["sha256"] == onboard_bundle.sha256_of(j["script"]) != j["bundle_sha256"]
    assert j["root_key_note"] == eng.ROOT_KEY_OPT_OUT_NOTE
    assert FAKE_PW not in r.text and calls == []                       # 預覽不登入


def test_U45_預覽與納管_ESXi天條照擋(api_env, monkeypatch):
    import onboard_bundle
    client, db_path, calls = api_env
    monkeypatch.setattr(onboard_bundle, "bundle_for", lambda conn, **_k: _bundle())
    j = client.post("/api/onboard/preview", json={"ip": "10.99.18.30", "platform": "linux"}).json()
    assert j["refusal"] and "VMware" in j["refusal"] and j["can_onboard"] is False
    r = client.post("/api/onboard", json={"ip": "10.99.18.30", "platform": "linux", "credential": "ssh-wide"})
    assert r.status_code == 400 and calls == []


def test_U45_單台納管_範圍外的SSH憑證仍拒絕_範圍內的照用(api_env):
    client, db_path, calls = api_env
    r = client.post("/api/onboard", json={"ip": "10.99.18.160", "platform": "linux", "credential": "ssh-exact"})
    assert r.status_code == 400 and "不含" in r.json()["detail"] and calls == []
    r = client.post("/api/onboard", json={"ip": "10.99.18.16", "platform": "linux", "credential": "ssh-exact"})
    assert r.status_code == 200 and calls[0]["username"] == "svc-exact"
    assert "deploy_root_key" not in calls[0]                            # 沒勾＝照舊（引擎預設會佈）


# ===== U44 ③：不佈 root 金鑰 =====
def test_U44_單台API_選不佈_往引擎傳_結果與稽核寫明(api_env):
    client, db_path, calls = api_env
    r = client.post("/api/onboard", json={"ip": "10.99.18.16", "platform": "aix", "credential": "ssh-exact",
                                          "deploy_root_key": False})
    assert r.status_code == 200, r.text
    assert calls[0]["deploy_root_key"] is False
    assert eng.ROOT_KEY_OPT_OUT_NOTE in r.json()["message"]
    conn = db.get_connection(db_path)
    try:
        a = conn.execute("SELECT message FROM onboard_audit WHERE target_ip='10.99.18.16' ORDER BY id DESC").fetchone()
        assert eng.ROOT_KEY_OPT_OUT_NOTE in a[0]
        u = conn.execute("SELECT message FROM credential_use_audit WHERE target_ip='10.99.18.16' ORDER BY id DESC").fetchone()
        assert eng.ROOT_KEY_OPT_OUT_NOTE in u[0]
    finally:
        conn.close()


class _Exec:
    def __init__(self, out="完成。\n[+] WEBIT3_ROOT_KEY_SET root 收集金鑰已佈\n"):
        self.scripts, self.out = [], out

    def __call__(self, **kw):
        self.scripts.append(kw["script"])
        return eng.OnboardResult(True, "execute", "納管腳本執行完成", self.out, root_key=root_key.ROOT_KEY_MARK in self.out)


def test_U44_引擎_旗標寫進腳本_預設原包原樣_不佈改那一行():
    # 預設：真的 bundle 已有 =0 那行 → 原樣送（跟下載的同一份、同 sha256）
    ex0 = _Exec()
    eng.onboard(host="10.99.18.16", platform="linux", username="root", password=FAKE_PW,
                collector_ip="10.99.0.221", pubkey=PUB, executor=ex0, script=_bundle())
    assert ex0.scripts[0] == _bundle()
    # 不佈（輸出照實說沒佈）：只改旗標那一行，shebang 留在第一行
    ex = _Exec(out="完成。\n[!] WEBIT3_ROOT_KEY_SKIPPED 沒有佈\n")
    r = eng.onboard(host="10.99.18.16", platform="aix", username="root", password=FAKE_PW,
                    collector_ip="10.99.0.221", pubkey=PUB, executor=ex, script=_bundle(), deploy_root_key=False)
    assert ex.scripts[0] == _bundle().replace("WEBIT3_NO_ROOT_KEY=0;", "WEBIT3_NO_ROOT_KEY=1;")
    assert ex.scripts[0].startswith("#!/bin/sh\nWEBIT3_NO_ROOT_KEY=1; export WEBIT3_NO_ROOT_KEY")
    assert r.ok and r.root_key is False and r.root_key_anomaly is False and eng.ROOT_KEY_OPT_OUT_NOTE in r.message
    ex2 = _Exec(out="完成。\n[!] WEBIT3_ROOT_KEY_OLD_PRESENT 已有\n")
    r2 = eng.onboard(host="10.99.18.16", platform="linux", username="root", password=FAKE_PW,
                     collector_ip="10.99.0.221", pubkey=PUB, executor=ex2, script="#!/bin/sh\n", deploy_root_key=False)
    assert "已有先前佈的 root 收集金鑰" in r2.message and r2.root_key_old is True
    # 檢核 #1(a)：沒有旗標行的腳本、要佈 → 也明寫 =0（插在 shebang 之後）
    ex3 = _Exec()
    r3 = eng.onboard(host="10.99.18.16", platform="linux", username="root", password=FAKE_PW,
                     collector_ip="10.99.0.221", pubkey=PUB, executor=ex3, script="#!/bin/sh\necho x\n")
    assert ex3.scripts[0] == f"#!/bin/sh\n{root_key.flag_line(True)}\necho x\n"
    assert r3.root_key is True and eng.ROOT_KEY_OPT_OUT_NOTE not in r3.message


def test_1b_選不佈_輸出卻說佈了_判異常告警_照實記():
    ex = _Exec()            # 輸出含 WEBIT3_ROOT_KEY_SET
    r = eng.onboard(host="10.99.18.16", platform="linux", username="root", password=FAKE_PW,
                    collector_ip="10.99.0.221", pubkey=PUB, executor=ex, script=_bundle(), deploy_root_key=False)
    assert r.root_key is True and r.root_key_anomaly is True and eng.ROOT_KEY_ANOMALY_NOTE in r.message
    # executor 沒設 root_key、只在 output 裡看得到也算
    class _E2(_Exec):
        def __call__(self, **kw):
            self.scripts.append(kw["script"])
            return eng.OnboardResult(True, "execute", "ok", "...\n[+] WEBIT3_ROOT_KEY_SET x\n")
    r2 = eng.onboard(host="10.99.18.16", platform="linux", username="root", password=FAKE_PW,
                     collector_ip="10.99.0.221", pubkey=PUB, executor=_E2(), script=_bundle(), deploy_root_key=False)
    assert r2.root_key_anomaly is True and r2.root_key is True


def test_1b_API_異常寫進稽核(api_env, monkeypatch):
    client, db_path, calls = api_env

    def fake(**kw):
        calls.append(kw)
        r = eng.OnboardResult(True, "execute", f"完成｜{eng.ROOT_KEY_OPT_OUT_NOTE}｜{eng.ROOT_KEY_ANOMALY_NOTE}", "",
                              root_key=True, root_key_anomaly=True)
        return r
    monkeypatch.setattr(eng, "onboard", fake)
    r = client.post("/api/onboard", json={"ip": "10.99.18.16", "platform": "linux", "credential": "ssh-exact",
                                          "deploy_root_key": False})
    assert r.status_code == 200, r.text
    conn = db.get_connection(db_path)
    try:
        u = conn.execute("SELECT message FROM credential_use_audit WHERE target_ip='10.99.18.16' ORDER BY id DESC").fetchone()
        assert eng.ROOT_KEY_ANOMALY_NOTE in u[0]
        msgs = [x[0] for x in conn.execute("SELECT message FROM onboard_audit WHERE target_ip='10.99.18.16'")]
        assert any(eng.ROOT_KEY_ANOMALY_NOTE in (m or "") for m in msgs), msgs
    finally:
        conn.close()


@pytest.mark.skipif(not shutil.which("bash"), reason="沒有 bash")
def test_1a_目標機先設好_NO_ROOT_KEY_1_腳本那行會蓋回0():
    import os
    script = root_key.apply_flag("#!/bin/sh\necho \"FLAG=$WEBIT3_NO_ROOT_KEY\"\n", True)
    env = dict(os.environ, WEBIT3_NO_ROOT_KEY="1")
    try:
        p = subprocess.run(["bash", "-s"], input=script.encode("utf-8"), capture_output=True, timeout=30, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        pytest.skip(f"bash 跑不起來：{exc}")
    out = (p.stdout or b"").decode("utf-8", "replace")
    if "FLAG=" not in out:
        pytest.skip(f"這台的 bash 不能跑（{out[:200]}）")
    assert "FLAG=0" in out


def test_13_旗標不擠掉shebang_已有旗標行只改那行():
    assert root_key.apply_flag("#!/bin/sh\necho a\n", False).splitlines()[:2] == ["#!/bin/sh", root_key.flag_line(False)]
    assert root_key.apply_flag("echo a\n", False).splitlines()[0] == root_key.flag_line(False)
    s = root_key.apply_flag(root_key.apply_flag("#!/bin/sh\necho a\n", False), True)
    assert s.count("WEBIT3_NO_ROOT_KEY=") == 1 and root_key.flag_line(True) in s
    # 真的 bundle：第 2 行起有旗標行、預設 =0；註解不再教人用環境變數前綴
    import onboard_bundle
    b = onboard_bundle.build_bundle(PUB, "10.99.0.221", "webit3sc", None, root_pubkey=RPUB, extra_ips=[])
    assert root_key.flag_line(True) in b and b.startswith("#!/bin/sh\n")
    assert root_key.apply_flag(b, True) == b
    src = (ROOT / "APP" / "asset-module" / "backend" / "root_key.py").read_text(encoding="utf-8")
    assert "`WEBIT3_NO_ROOT_KEY=1 sh webit3_onboard.sh`" not in src


def test_U44_腳本_root金鑰段看環境變數跳過_Linux與AIX都有():
    lin = eng.build_linux_script(PUB, "10.99.0.221", root_pubkey=RPUB, extra_ips=[])
    aix = eng.build_aix_script(PUB, "10.99.0.221", root_pubkey=RPUB, extra_ips=[])
    for s in (lin, aix):
        assert 'if [ "${WEBIT3_NO_ROOT_KEY:-0}" = "1" ]; then' in s
        assert root_key.OPT_OUT_REASON in s and root_key.ROOT_KEY_OLD_MARK in s
        # 跳過時連 sshd -T 都不跑
        assert '[ "${WEBIT3_NO_ROOT_KEY:-0}" != "1" ] && [ -n "$SSHD_BIN" ]' in s


@pytest.mark.skipif(not shutil.which("bash"), reason="沒有 bash")
def test_U44_腳本段實跑_選不佈就不動authorized_keys():
    """只跑 root 金鑰那一段：WEBIT3_NO_ROOT_KEY=1 時印「沒有佈」＋原因、不寫 authorized_keys。"""
    sec = root_key.bootstrap_sh(RPUB, ["10.99.0.221"])
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).as_posix()
        # 換掉 root 家目錄的來源：測試機不能碰真的 /etc/passwd 與 /root
        body = sec.replace("RHOME=\"$(awk -F: '$1==\"root\"{print $6}' /etc/passwd)\"", f'RHOME="{home}"')
        script = f'WEBIT3_NO_ROOT_KEY=1; export WEBIT3_NO_ROOT_KEY\nCOLLECTOR_IP=10.99.0.221\nCOLLECTOR_IPS=10.99.0.221\n{body}'
        try:
            # 餵 bytes：Windows 的 text 模式會把 \n 換成 \r\n，bash 會讀成語法錯
            p = subprocess.run(["bash", "-s"], input=script.encode("utf-8"), capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            pytest.skip(f"bash 跑不起來：{exc}")
        out = (p.stdout or b"").decode("utf-8", "replace") + (p.stderr or b"").decode("utf-8", "replace")
        if "ROOTKEY" not in out and root_key.ROOT_KEY_SKIP_MARK not in out:
            pytest.skip(f"這台的 bash 不能跑這段（{out[:200]}）")
        assert root_key.ROOT_KEY_SKIP_MARK in out and root_key.ROOT_KEY_MARK not in out
        assert "操作者指定" in out
        assert not (Path(tmp) / ".ssh" / "authorized_keys").exists()


def test_U44_批次服務_選不佈_每台都不佈_稽核與狀態寫明(monkeypatch):
    import batch_onboard_service as svc
    import post_onboard  # noqa: F401
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        conn = db.get_connection(p)
        conn.execute("INSERT INTO batch_onboard_run (triggered_by, target_count, unify, status, started_at, targets_json) "
                     "VALUES ('alice', 1, 0, 'running', '2026-12-10 10:00:00', ?)",
                     ('[{"ip": "10.99.18.16", "environment": "測試", "no_root_key": true}]',))
        conn.commit()
        run_id = conn.execute("SELECT MAX(id) FROM batch_onboard_run").fetchone()[0]
        conn.close()
        seen = {}

        def fake_batch(targets, **k):
            seen.update(k)
            return [{"ip": targets[0]["ip"], "login_ok": True, "password_index": 0, "platform": "linux",
                     "onboarded": True, "password_unified": False, "fail_stage": None, "fail_reason": None}]
        import onboard_bundle
        import onboard_eligibility
        monkeypatch.setattr(eng, "resolve_collector_ip", lambda conn: "10.99.0.9")
        monkeypatch.setattr(eng, "collector_pubkey", lambda: PUB)
        monkeypatch.setattr(eng, "resolve_account_comment", lambda conn: "test")
        monkeypatch.setattr(eng, "batch_auto_onboard", fake_batch)
        monkeypatch.setattr(onboard_bundle, "bundle_for", lambda conn, **_k: "#!/bin/sh\n")
        monkeypatch.setattr(onboard_eligibility, "login_targets", lambda conn, ip, **k: ([ip], None))
        monkeypatch.setattr(svc, "_post_onboard", lambda *a, **k: None)
        monkeypatch.setattr(svc, "_HOST_PAUSE_SEC", 0)
        monkeypatch.setattr(root_key, "record_after_onboard", lambda *a, **k: False)
        svc._do_batch(p, run_id, [{"ip": "10.99.18.16", "environment": "測試"}], "root", ["pw"], False,
                      deploy_root_key=False, triggered_by="alice")
        assert seen["deploy_root_key"] is False
        conn = db.get_connection(p)
        try:
            a = conn.execute("SELECT trigger, triggered_by, message FROM onboard_audit WHERE target_ip='10.99.18.16'").fetchone()
            assert a["trigger"] == "batch_auto" and a["triggered_by"] == "alice" and eng.ROOT_KEY_OPT_OUT_NOTE in a["message"]
            assert svc.status(conn)["run"]["no_root_key"] is True
        finally:
            conn.close()


# ===== 檢核 #5：預覽與納管共用同一套資產層判定；打主機名稱也找得到登記 =====
def _fake_dns(monkeypatch, table):
    import onboard_eligibility as _oe

    def _res(h):
        h = (h or "").strip().lower()
        if _oe.onboard_ipv4(h) == h:
            return {h}
        return set(table.get(h, set()))
    monkeypatch.setattr(_oe, "_resolve_ips", _res)
    monkeypatch.setattr(_oe, "_reverse_names", lambda ip: set())


def test_5_打主機名稱_退役與豁免照擋_預覽與納管一致(api_env, monkeypatch):
    import onboard_bundle
    import onboard_exempt
    client, db_path, calls = api_env
    monkeypatch.setattr(onboard_bundle, "bundle_for", lambda conn, **_k: _bundle())
    _fake_dns(monkeypatch, {"old01": {"10.99.18.51"}, "cust01": {"10.99.18.52"}, "cust01.lab.example": {"10.99.18.52"}})
    conn = db.get_connection(db_path)
    try:
        # 登記只有主機名稱、沒有 IP：只用 IP 找登記就找不到 → 會被當成新機放行
        db.insert_hardware(conn, asset_serial="OLD1", hostname="OLD01", os="Red Hat Enterprise Linux 8", asset_status="報廢")
        db.insert_hardware(conn, asset_serial="CUS1", hostname="cust01", os="Red Hat Enterprise Linux 8")
        onboard_exempt.add(conn, ["CUS1"], "客製化系統", None, "admin")
        conn.commit()
    finally:
        conn.close()
    for name, word in (("old01", "退役"), ("Cust01.lab.example", "非納管設備")):
        j = client.post("/api/onboard/preview", json={"ip": name, "platform": "linux"}).json()
        assert j["refusal"] and word in j["refusal"] and j["can_onboard"] is False, (name, j["refusal"])
        r = client.post("/api/onboard", json={"ip": name, "platform": "linux", "username": "root", "password": FAKE_PW})
        assert r.status_code == 400 and word in r.json()["detail"], r.text
    assert calls == []


def test_5_Linux與AIX走Linux版判定_不走Windows的WinRM放行(api_env, monkeypatch):
    import routers.onboard as ro
    import win_onboard
    client, db_path, calls = api_env
    seen = []
    orig = win_onboard.refusal
    # U95-R2：refusal 多了可選參數 ocpx（共用 OCP 索引），替身照樣收、照樣轉給正本
    monkeypatch.setattr(win_onboard, "refusal", lambda conn, ip, asset, platform="windows", **kw: seen.append(platform) or orig(conn, ip, asset, platform=platform, **kw))
    conn = db.get_connection(db_path)
    try:
        assert ro._platform_refusal(conn, "10.99.18.16", "10.99.18.16", "linux") is None
        assert ro._platform_refusal(conn, "10.99.18.16", "10.99.18.16", "aix") is None
        assert ro._platform_refusal(conn, "10.99.7.20", "10.99.7.20", "windows") is None
    finally:
        conn.close()
    assert seen == ["linux", "aix", "windows"]
    # 打字密碼（沒挑憑證）也過同一道：ESXi 一樣擋
    r = client.post("/api/onboard", json={"ip": "10.99.18.30", "platform": "linux", "username": "root", "password": FAKE_PW})
    assert r.status_code == 400 and calls == []


# ===== 檢核 #8：Windows 預覽只推 winrm、顯示既有綁定、目標不合格時 chosen 一律不可用 =====
def test_8_預覽_Windows只列winrm_顯示既有綁定_目標不合格chosen不可用(api_env, monkeypatch):
    import onboard_bundle
    client, db_path, calls = api_env
    monkeypatch.setattr(onboard_bundle, "bundle_for", lambda conn, **_k: _bundle())
    monkeypatch.setattr(eng, "collector_pubkey", lambda: PUB)
    monkeypatch.setattr(eng, "resolve_account_comment", lambda conn: "test")
    conn = db.get_connection(db_path)
    try:
        cs.set_pref(conn, "10.99.7.20", "winrm", "win-far", "admin")
        conn.commit()
    finally:
        conn.close()
    j = client.post("/api/onboard/preview", json={"ip": "10.99.7.20", "platform": "windows", "credential": "win-far"}).json()
    assert {c["name"] for c in j["credentials"]} == {"win-far"} and j["credential_kind"] == "winrm"
    assert j["pref"]["name"] == "win-far" and j["pref"]["in_scope"] is False and j["pref"]["note"] == cs.OUT_OF_SCOPE_MANUAL
    # 獨立審查 #3（推翻原本「Windows 挑憑證預覽可用」）：/api/onboard 對 Windows＋已設定憑證一律回 400，
    # 預覽回同一句、不可用；範圍資訊照帶（人工指定可以超出範圍那條在 Windows 納管 win_onboard，不在這支）
    import routers.onboard as ro
    assert j["chosen"]["usable"] is False and j["chosen"]["in_scope"] is False and j["chosen"]["reason"] == ro.CRED_LINUX_ONLY_ERROR
    # Windows 挑 SSH 憑證 → 同一句
    j = client.post("/api/onboard/preview", json={"ip": "10.99.7.20", "platform": "windows", "credential": "ssh-wide"}).json()
    assert j["chosen"]["usable"] is False and j["chosen"]["reason"] == ro.CRED_LINUX_ONLY_ERROR
    # 目標不合格（不是 IP、解析不到）：通用憑證也不可以標成可用
    conn = db.get_connection(db_path)
    try:
        cs.save(conn, "ssh-gen", "ssh", "svc-gen", FAKE_PW, key_path=cs.KEY_PATH_DEFAULT)
        conn.commit()
    finally:
        conn.close()
    _fake_dns(monkeypatch, {})
    j = client.post("/api/onboard/preview", json={"ip": "no-such-host01", "platform": "linux", "credential": "ssh-gen"}).json()
    assert j["refusal"] and j["chosen"]["in_scope"] is False and j["chosen"]["usable"] is False and j["can_onboard"] is False


# ===== 檢核 #9：懸空的綁定不算數 =====
def test_9_懸空綁定_憑證不存在或類型不符_改走範圍挑選():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        key = str(Path(tmp) / "k.key")
        try:
            _creds(conn, key)
            cs.save(conn, "w-other", "winrm", "LAB\\svc", FAKE_PW, scope="10.98.", key_path=key)
            cs.set_pref(conn, "10.99.18.16", "ssh", "gone", "alice")             # 憑證不存在
            cs.set_pref(conn, "10.99.18.17", "ssh", "w-other", "alice")          # 類型不符（winrm 綁在 ssh）
            conn.commit()
            for ip, want in (("10.99.18.16", "z-exact"), ("10.99.18.17", "c-cidr28")):
                d = cs.pick_detail(conn, ip, kind="ssh")
                assert d["source"] == "scope" and d["name"] == want, d
            assert ao._default_cred_lookup(conn, key)("10.99.18.16")[0] == "z-exact"
        finally:
            conn.close()


# ===== 檢核 #3／#10：計分 =====
def test_3_10_計分_只有完整IP與_32給33_主機名不封頂():
    assert cs.scope_rank("10.99.1.5/32", "10.99.1.5") == cs.scope_rank("10.99.1.5", "10.99.1.5") == 33
    assert cs.scope_rank("10.99.1.5$", "10.99.1.5") == 33
    assert cs.scope_rank("10.99.1*$", "10.99.1.5") is None                 # 舊資料有 *$：不給分
    long_fqdn = "webserver-prod-01.lab.example"
    assert cs.scope_rank(long_fqdn, long_fqdn + ".x") == len(long_fqdn) > 16
    assert cs.scope_rank(long_fqdn, long_fqdn + ".x") > cs.scope_rank("webserver-", long_fqdn + ".x")
    assert cs.scope_rank("2001:db8:10:", "2001:db8:10:1::5") == len("2001:db8:10:")


# ===== 檢核 #12：稽核缺口 =====
def test_12_用到範圍外的憑證_使用紀錄自動標出來():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        key = str(Path(tmp) / "k.key")
        try:
            cs.save(conn, "w-other", "winrm", "LAB\\svc", FAKE_PW, scope="10.98.", key_path=key)
            cs.audit_use(conn, "w-other", "10.99.7.20", True, "收集成功")
            cs.audit_use(conn, "w-other", "10.98.1.1", True, "收集成功")
            msgs = [x[0] for x in conn.execute("SELECT message FROM credential_use_audit ORDER BY id")]
            assert msgs[0].startswith(f"【{cs.OUT_OF_SCOPE_MANUAL}，範圍 10.98.】") and msgs[1] == "收集成功"
        finally:
            conn.close()


def test_12_排程退回範圍挑選_留操作稽核():
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        key = str(Path(tmp) / "k.key")
        try:
            _creds(conn, key)
            cs.set_pref(conn, "10.99.18.160", "ssh", "z-exact", "alice")
            conn.commit()
            assert ao._default_cred_lookup(conn, key)("10.99.18.160")[0] == "b-prefix"
            a = conn.execute("SELECT username, action FROM activity_log ORDER BY id DESC").fetchone()
            assert a["username"] == "(排程)" and "z-exact" in a["action"] and "b-prefix" in a["action"]
            assert cs.OUT_OF_SCOPE_MANUAL in a["action"]
            assert conn.execute("SELECT COUNT(*) FROM credential_use_audit").fetchone()[0] == 0   # 沒登入就不寫使用紀錄
        finally:
            conn.close()


def test_12_改適用範圍_稽核留舊值到新值(api_env):
    client, db_path, _ = api_env
    r = client.put("/api/credentials/ssh-wide", json={"username": "svc-wide", "scope": "10.99.18."})
    assert r.status_code == 200, r.text
    conn = db.get_connection(db_path)
    try:
        a = conn.execute("SELECT username, action FROM activity_log WHERE path='/api/credentials/ssh-wide' "
                         "AND action LIKE '編輯收集憑證%' ORDER BY id DESC").fetchone()
        assert a["username"] == "admin" and "10.99. → 10.99.18." in a["action"]
    finally:
        conn.close()


def test_12_Windows納管_沿用範圍外的既有綁定_回傳用布林標出(monkeypatch):
    import collect_dispatch as cd
    import win_onboard
    with tempfile.TemporaryDirectory() as tmp:
        conn = _conn(tmp)
        key = str(Path(tmp) / "k.key")
        try:
            cs.save(conn, "w-other", "winrm", "LAB\\svc", FAKE_PW, scope="10.98.", key_path=key)
            cs.set_pref(conn, "10.99.7.21", "winrm", "w-other", "alice")
            conn.commit()

            def fake_winrm(conn, ip, asset, runner, key_path, credential=None):
                cs.audit_use(conn, cs.pick_for_host(conn, ip, kind="winrm"), ip, False, "登入失敗")
                return cd.STATUS_FAILED, "登入失敗"
            monkeypatch.setattr(cd, "_do_winrm", fake_winrm)
            monkeypatch.setattr(win_onboard, "refusal", lambda conn, ip, asset, platform="windows", **kw: None)
            res = win_onboard.onboard_one(conn, "10.99.7.21", by="alice", cred_key_path=key)
            assert res["out_of_scope"] is True and res["message"].startswith(f"【{cs.OUT_OF_SCOPE_MANUAL}】")
            a = conn.execute("SELECT message FROM onboard_audit WHERE target_ip='10.99.7.21' ORDER BY id DESC").fetchone()
            assert cs.OUT_OF_SCOPE_MANUAL in a[0] and "w-other" in a[0]
            u = conn.execute("SELECT message FROM credential_use_audit WHERE target_ip='10.99.7.21'").fetchone()
            assert cs.OUT_OF_SCOPE_MANUAL in u[0]
        finally:
            conn.close()


# ===== 檢核 #14：批次單台失敗也寫稽核；稽核寫不進去不打斷整批 =====
def _batch_env(monkeypatch, rows_by_ip):
    import batch_onboard_service as svc
    import onboard_bundle
    import onboard_eligibility

    def fake_batch(targets, **k):
        return [rows_by_ip[targets[0]["ip"]]]
    monkeypatch.setattr(eng, "resolve_collector_ip", lambda conn: "10.99.0.9")
    monkeypatch.setattr(eng, "collector_pubkey", lambda: PUB)
    monkeypatch.setattr(eng, "resolve_account_comment", lambda conn: "test")
    monkeypatch.setattr(eng, "batch_auto_onboard", fake_batch)
    monkeypatch.setattr(onboard_bundle, "bundle_for", lambda conn, **_k: _bundle())
    monkeypatch.setattr(onboard_eligibility, "login_targets", lambda conn, ip, **k: ([ip], None))
    monkeypatch.setattr(svc, "_post_onboard", lambda *a, **k: None)
    monkeypatch.setattr(svc, "_HOST_PAUSE_SEC", 0)
    monkeypatch.setattr(root_key, "record_after_onboard", lambda *a, **k: False)
    return svc


def _run_row(p, n):
    conn = db.get_connection(p)
    conn.execute("INSERT INTO batch_onboard_run (triggered_by, target_count, unify, status, started_at, targets_json) "
                 "VALUES ('alice', ?, 0, 'running', '2026-12-10 10:00:00', '[]')", (n,))
    conn.commit()
    rid = conn.execute("SELECT MAX(id) FROM batch_onboard_run").fetchone()[0]
    conn.close()
    return rid


def test_14_批次選不佈_失敗的那台也寫稽核_ok0加原因(monkeypatch):
    rows = {"10.99.18.16": {"ip": "10.99.18.16", "login_ok": True, "password_index": 0, "platform": "linux",
                            "onboarded": True, "password_unified": False, "fail_stage": None, "fail_reason": None},
            "10.99.18.17": {"ip": "10.99.18.17", "login_ok": False, "password_index": None, "platform": None,
                            "onboarded": False, "password_unified": False, "fail_stage": "connect",
                            "fail_reason": "密碼都不對"}}
    svc = _batch_env(monkeypatch, rows)
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        rid = _run_row(p, 2)
        svc._do_batch(p, rid, [{"ip": "10.99.18.16"}, {"ip": "10.99.18.17"}], "root", ["pw"], False,
                      deploy_root_key=False, triggered_by="alice")
        conn = db.get_connection(p)
        try:
            a = {r["target_ip"]: r for r in conn.execute("SELECT target_ip, ok, stage, message FROM onboard_audit")}
            assert a["10.99.18.16"]["ok"] == 1 and eng.ROOT_KEY_OPT_OUT_NOTE in a["10.99.18.16"]["message"]
            assert a["10.99.18.17"]["ok"] == 0 and a["10.99.18.17"]["stage"] == "connect"
            assert "密碼都不對" in a["10.99.18.17"]["message"] and eng.ROOT_KEY_OPT_OUT_NOTE in a["10.99.18.17"]["message"]
        finally:
            conn.close()


def test_14_稽核寫不進去_不打斷整批(monkeypatch):
    rows = {ip: {"ip": ip, "login_ok": False, "password_index": None, "platform": None, "onboarded": False,
                 "password_unified": False, "fail_stage": "connect", "fail_reason": "連不到"}
            for ip in ("10.99.18.16", "10.99.18.17")}
    svc = _batch_env(monkeypatch, rows)
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        rid = _run_row(p, 2)
        conn = db.get_connection(p)
        conn.execute("DROP TABLE onboard_audit")          # 讓寫稽核一定丟例外
        conn.commit()
        conn.close()
        svc._do_batch(p, rid, [{"ip": "10.99.18.16"}, {"ip": "10.99.18.17"}], "root", ["pw"], False,
                      deploy_root_key=False, triggered_by="alice")
        conn = db.get_connection(p)
        try:
            got = [r[0] for r in conn.execute("SELECT ip FROM batch_onboard_result WHERE run_id = ? ORDER BY id", (rid,))]
            assert got == ["10.99.18.16", "10.99.18.17"]
        finally:
            conn.close()


# ===== 前端守門（原始碼）=====
def _src(p):
    return (FE / p).read_text(encoding="utf-8")


def test_前端_6_1新設備列有4納管_單台視窗先預覽再確認_三個入口都能選不佈root金鑰():
    v = _src("pages/v2/onboard.vue")
    assert "data-test=\"nd-onboard\"" in v and "4 納管" in v and "canNdOnboard" in v
    assert ":hostname=\"onboardHost?.hostname\"" in v
    m = _src("components/OnboardModal.vue")
    assert "'/api/onboard/preview'" in m and "deploy_root_key: false" in m and "data-test=\"no-root-key\"" in m
    assert "確認納管" in m and "can_onboard" in m
    b = _src("components/BatchOnboardModal.vue")
    assert "deploy_root_key: false" in b and "data-test=\"batch-no-root-key\"" in b
    a = _src("components/v2/BatchAuto.vue")
    assert "deploy_root_key: false" in a and "no_root_key" in a
    c = _src("components/v2/Credentials.vue")
    assert "force_out_of_scope: true" in c
