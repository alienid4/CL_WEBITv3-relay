"""W-U131-FIX3：字樣規則「整格是設備名稱」不回溯爆炸、超長欄位保守判定、豁免證據只認真的收到東西、
「寫著字樣但已納管」清單帶原因、verify 設定檔壞掉是 ❌、範圍索引綁定連線。合成資料位址一律 10.99.x。"""
import json
import random
import re
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import collect_log  # noqa: E402
import db  # noqa: E402
import onboard_eligibility as oe  # noqa: E402

REAL_SSH_GATE = True          # 用真的 _ssh_onboarded（不要 conftest 的恆 True）

WIN_OS = "Windows Server 2016 Standard"
LIN_OS = "Red Hat Enterprise Linux 8.10"
OLD = "2026-01-01 00:00:00"


@pytest.fixture
def conn(tmp_path):
    c = _mkdb(tmp_path / "t.db")
    yield c
    c.close()


def _mkdb(p):
    db.init_db(p)
    c = db.get_connection(p)
    c.executescript(collect_log.TABLE_SQL)
    return c


@pytest.fixture(autouse=True)
def _fresh_rules(monkeypatch):
    """每支測試重讀規則、錯誤原因與日誌旗標歸零（模組層狀態不跨測試）。"""
    monkeypatch.setattr(oe, "_VMWARE_ID", None)
    monkeypatch.setattr(oe, "_VMWARE_ID_ERR_LOGGED", False, raising=False)
    monkeypatch.setattr(oe, "_VMWARE_ID_ERROR", None, raising=False)
    monkeypatch.setattr(oe, "_ID_EXEMPT_ERR_LOGGED", False, raising=False)
    assert oe._ID_EXEMPT_SCOPE.get() is None          # 前一支測試沒有留下範圍
    yield
    assert oe._ID_EXEMPT_SCOPE.get() is None


def _seed(conn, serial, ip, os_=LIN_OS, extra=None, status="使用中", created=None):
    extra = dict(extra or {})
    host = extra.pop("hostname", f"h-{serial.lower()}")
    db.insert_hardware(conn, asset_serial=serial, ip=ip, os=os_, hostname=host, environment="測試",
                       asset_status=status, **extra)
    if created:
        conn.execute("UPDATE hardware SET created_at = ? WHERE asset_serial = ?", (created, serial))
    conn.commit()
    return _row(conn, serial)


def _row(conn, serial):
    return dict(conn.execute("SELECT * FROM hardware WHERE asset_serial = ?", (serial,)).fetchone())


# ====================== A：不回溯爆炸、行為不變、超長欄位保守判定 ======================

def _dn():
    rules = oe.vmware_identity_rules()
    return next(r for r in rules["rules"] if r["match"] == "device_name")


def _old_regex(word, dn):
    """dd5ec24a 的原正規式（只拿來對短字串比對，長字串會回溯爆炸）。"""
    alt = lambda xs: "|".join(re.escape(x) for x in sorted(set(xs), key=len, reverse=True))  # noqa: E731
    sep, ver = r"[\s\-_/]*", r"v?\d+(?:\.\d+)*(?:u\d+[a-z]?)?[a-z]?"
    return re.compile(rf"^(?:(?:{alt(dn['pre'])}){sep})*{re.escape(word)}(?:{sep}(?:{alt(dn['suf'])}|{ver}))*$")


def test_A_整格判定跟原正規式逐字相同_隨機短字串():
    dn = _dn()
    old = {w: _old_regex(w, dn) for w in dn["words"]}
    pieces = list(dn["pre"]) + list(dn["suf"]) + ["1", "7", "0", ".", "u", "v", "a", "z", "x", " ", "-", "_", "/",
                                                    "u2", "7.0", "8.0u2", "v7", "!", "的", "١", "　", "\t"]
    rnd = random.Random(20261218)
    pos = 0
    for _ in range(20000):
        w = rnd.choice(dn["words"])
        s = ("".join(rnd.choice(pieces) for _ in range(rnd.randint(0, 3))) + w
             + "".join(rnd.choice(pieces) for _ in range(rnd.randint(0, 6))))
        want = bool(old[w].match(s))
        pos += want
        assert oe._vmware_id_whole_name(s, w, dn["pre"], dn["suf"]) is want, (s, w)
    assert pos > 1000                                   # 正反兩邊都有足夠的樣本


@pytest.mark.parametrize("text,whole", [
    ("vcenter", True), ("vcenter server 7.0", True), ("vcenter8.0u2", True), ("舊 vcenter", True),
    ("vmware vcenter server appliance 8.0u2a", True), ("esxi 主機", True), ("vcenter-prd", False),
    ("vcenter 7.0.x", False), ("vcenter 報表", False), ("備援vcenter管理平台", True), ("vcenter v7", True),
    ("vcenter 7u", True), ("vcenter 7u23", True), ("vcenter 7u2ab", True), ("vcenter 7u2abc", False),
])
def test_A_整格判定_代表案例(text, whole):
    dn = _dn()
    assert oe._vmware_id_whole_name(text, "vcenter" if "vcenter" in text else "esxi", dn["pre"], dn["suf"]) is whole


#: 子行程裡計時（回溯爆炸時整個行程卡住、Python 的正規式不放 GIL，同一行程裡等不到；子行程逾時就判紅）
_CHILD = r"""
import json, sys, time
sys.path.insert(0, sys.argv[1])
import onboard_eligibility as oe
oe.vmware_identity_rules()
mode, text = json.loads(sys.stdin.read())
rules = oe.vmware_identity_rules()
dn = next(r for r in rules["rules"] if r["match"] == "device_name")
t0 = time.perf_counter()
if mode == "hit":
    r = oe.vmware_identity_hit({"asset_purpose": text})
    r = r and r[1]
else:
    r = oe._vmware_id_whole_name(text, "vcenter", dn["pre"], dn["suf"])
print(json.dumps([time.perf_counter() - t0, r]))
"""


def _timed(text, mode="hit", limit=30):
    import subprocess
    try:
        p = subprocess.run([sys.executable, "-c", _CHILD, str(BACKEND)], input=json.dumps([mode, text]),
                           capture_output=True, text=True, encoding="utf-8", timeout=limit)
    except subprocess.TimeoutExpired:
        pytest.fail(f"超過 {limit} 秒沒算完（回溯爆炸）：{text[:40]}…")
    assert p.returncode == 0, p.stderr[-2000:]
    dt, r = json.loads(p.stdout.strip().splitlines()[-1])
    return dt, r


LONG_CASES = {                                          # 鍵用英數（pytest -k 才選得到）
    "digits40": "vcenter" + "1" * 40 + "x!",                                    # vcenter＋40 位數字＋x!
    "mixed5000": ("vcenter " + ("1" * 480 + " -_/2.3u4 ") * 20)[:4999] + "!",  # 5000 字混合數字與分隔
    "prefix1000": "備援 " * 1000 + "vcenter!",                                   # 前綴重複 1000 次
    "suffix1000": "vcenter " + "管理平台" * 1000 + "!",                          # 後綴重複 1000 次
}


@pytest.mark.parametrize("name", list(LONG_CASES))
def test_A_最壞情況_0點1秒內_灰色照擋(name):
    dt, hit = _timed(LONG_CASES[name])                  # 讀設定檔、import 不算在時間裡
    assert dt < 0.1, f"{name} 花了 {dt:.3f} 秒"
    assert hit == "vcenter"                             # 灰色（不是整格設備名稱、也沒有提及字樣）一律擋
    t0 = time.perf_counter()                            # 同一行程裡再判一次（結果相同）
    assert oe.vmware_identity_hit({"asset_purpose": LONG_CASES[name]})[1] == "vcenter"
    assert time.perf_counter() - t0 < 0.5


@pytest.mark.parametrize("text", ["vcenter" + "1" * 240 + "x!", "vcenter " + "1." * 120 + "!",
                                  "vcenter" + " -_/" * 60 + "!", "vcenter " + "管理平台" * 60 + "!"],
                         ids=["digits240", "dots120", "seps60", "suffix60"])
def test_A_長度上限內的最壞情況也不慢(text):
    """長度保險之內（預設 256 字）一樣不可回溯爆炸——正規式改回去這支會紅。"""
    dt, whole = _timed(text, mode="whole")
    assert whole is False
    assert dt < 0.1, f"{text[:30]} 花了 {dt:.3f} 秒"


def test_A_超過長度上限_不判整格_有提及字樣不擋_沒有就擋(monkeypatch):
    rules = oe.vmware_identity_rules()
    calls = []
    real = oe._vmware_id_whole_name
    monkeypatch.setattr(oe, "_vmware_id_whole_name", lambda *a: calls.append(a[0]) or real(*a))
    long_mention = "這台負責收集 vcenter 報表，" + "說明" * rules["max_len"]
    long_gray = "vcenter " + "x" * rules["max_len"]
    assert oe.vmware_identity_hit({"asset_purpose": long_mention}) is None
    assert oe.vmware_identity_hit({"asset_name": long_gray})[1] == "vcenter"
    assert calls == []                                  # 超長的完全沒進整格判定
    assert oe.vmware_identity_hit({"asset_purpose": "vcenter server"})[1] == "vcenter"
    assert calls == ["vcenter server"]                  # 長度內照舊判整格


@pytest.mark.parametrize("cfg_len,want", [(1, "下限"), (100, 100), (10 ** 6, "上限")])
def test_A_長度門檻_設定檔可改_夾在寫死的下限與上限之間(monkeypatch, tmp_path, cfg_len, want):
    want = {"下限": oe._VMWARE_ID_MAX_LEN_FLOOR, "上限": oe._VMWARE_ID_MAX_LEN_CEIL}.get(want, want)
    cfg = json.loads((BACKEND / "vmware_identity_rules.json").read_text(encoding="utf-8"))
    cfg["device_name"]["max_len"] = cfg_len
    p = tmp_path / "vmware_identity_rules.json"
    p.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(oe, "_VMWARE_ID_PATH", p)
    assert oe.vmware_identity_rules()["max_len"] == want
    assert oe.vmware_identity_rules_error() is None


@pytest.mark.parametrize("bad", ["256", 0, -5, True, 1.5])
def test_A_長度門檻格式錯_當設定檔壞掉_用寫死的(monkeypatch, tmp_path, bad):
    cfg = json.loads((BACKEND / "vmware_identity_rules.json").read_text(encoding="utf-8"))
    cfg["device_name"]["max_len"] = bad
    p = tmp_path / "vmware_identity_rules.json"
    p.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(oe, "_VMWARE_ID_PATH", p)
    assert oe.vmware_identity_rules()["max_len"] == oe._VMWARE_ID_BUILTIN["device_name"]["max_len"]
    assert "max_len" in oe.vmware_identity_rules_error()


def test_A_長度門檻_設定檔與寫死的一致():
    cfg = json.loads((BACKEND / "vmware_identity_rules.json").read_text(encoding="utf-8"))
    assert cfg["device_name"]["max_len"] == oe._VMWARE_ID_BUILTIN["device_name"]["max_len"]
    assert oe._VMWARE_ID_MAX_LEN_FLOOR <= oe._VMWARE_ID_BUILTIN["device_name"]["max_len"] <= oe._VMWARE_ID_MAX_LEN_CEIL


# ====================== B：納管後收集紀錄只認真的收到東西 ======================

SKIPPED_ALL = {"results": [{"job": "facts", "ok": None, "skipped": True, "message": "VMware 設備不經 SSH 收集"},
                           {"job": "accounts", "ok": None, "skipped": True, "message": "VMware"}]}
FAILED = {"results": [{"job": "facts", "ok": False, "skipped": False, "message": "Permission denied"}]}
GOT = {"results": [{"job": "facts", "ok": True, "skipped": False, "message": ""},
                   {"job": "accounts", "ok": False, "skipped": False, "message": "x"}]}


def _blocked(conn, row):
    single = oe.judge_for_asset(conn, row)
    with oe.use_identity_exempt_scope(conn):            # 整表索引那條一樣
        scoped = oe.judge_for_asset(conn, row)
    assert (single is None) == (scoped is None)
    return single is not None and single[0] == "esxi"


@pytest.mark.parametrize("ok,extra", [(False, SKIPPED_ALL), (False, FAILED), (True, SKIPPED_ALL), (False, None)])
def test_B_從沒納管的vCenter_按了收集全部_沒收到東西_照樣被字樣擋(conn, ok, extra):
    row = _seed(conn, "VC1", "10.99.91.1", WIN_OS, {"asset_name": "vCenter"})
    assert _blocked(conn, row)
    collect_log.record(conn, "post_onboard", "VC1", ok, "手動收集全部：收到 無", actor="t", extra=extra)
    assert conn.execute("SELECT COUNT(*) FROM collect_attempt_log WHERE kind='post_onboard'").fetchone()[0] == 1
    assert _blocked(conn, row)
    assert not oe.identity_onboarded(conn, row)
    assert oe.vmware_targets(conn, ["10.99.91.1"], resolve=False)


@pytest.mark.parametrize("ok,extra", [(False, GOT), (True, None)])
def test_B_真的收到東西的納管後收集紀錄_才豁免(conn, ok, extra):
    row = _seed(conn, "VC2", "10.99.91.2", WIN_OS, {"asset_name": "vCenter"})
    collect_log.record(conn, "post_onboard", "VC2", False, "沒收到", actor="t", extra=FAILED)
    assert _blocked(conn, row)
    collect_log.record(conn, "post_onboard", "VC2", ok, "收到 主機資訊", actor="t", extra=extra)
    assert not _blocked(conn, row)
    assert oe.identity_onboarded(conn, row)


def test_B_豁免判斷跟SSH已納管證據2用同一個判斷(conn, monkeypatch):
    import collect_dispatch as cd
    row = _seed(conn, "VC3", "10.99.91.3", WIN_OS, {"asset_name": "vCenter"})
    collect_log.record(conn, "post_onboard", "VC3", True, "x", actor="t", extra=GOT)
    seen = []
    monkeypatch.setattr(cd, "_post_onboard_got_something", lambda r: seen.append(r) or False)
    assert not oe.identity_onboarded(conn, row)         # 換掉那支判斷，豁免跟著變
    assert seen


def test_B_整表索引查詢次數不隨納管後收集紀錄筆數成長(tmp_path):
    counts = []
    for n in (2, 40):
        c = _mkdb(tmp_path / f"q{n}.db")
        for i in range(n):
            _seed(c, f"Q{i}", f"10.99.92.{i + 1}", WIN_OS, {"asset_name": "vCenter"})
            collect_log.record(c, "post_onboard", f"Q{i}", i % 2 == 0, "x", actor="t",
                               extra=GOT if i % 3 == 0 else FAILED)
        k = [0]
        c.set_trace_callback(lambda _s: k.__setitem__(0, k[0] + 1))
        oe.IdentityExemptIndex(c)
        c.set_trace_callback(None)
        counts.append(k[0])
        c.close()
    assert counts[0] == counts[1], counts


# ====================== C：「寫著字樣但已納管」清單帶原因 ======================

def test_C_清單每筆標明靠哪種證據豁免_verify明細帶出(conn):
    import datetime as _dt
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _seed(conn, "S1", "10.99.93.1", LIN_OS, {"asset_name": "vCenter"})
    conn.execute("UPDATE hardware SET collect_ok = 1 WHERE asset_serial = 'S1'")
    _seed(conn, "I1", "10.99.93.2", LIN_OS, {"asset_name": "vCenter"}, created=OLD)
    conn.execute("INSERT INTO host_account (ip, asset_serial, username, last_seen) VALUES ('10.99.93.2','I1','a',?)",
                 (now,))
    _seed(conn, "OLDAP", "10.99.93.3", LIN_OS, created=OLD)            # 舊登記沒退役、已納管
    conn.execute("UPDATE hardware SET collect_ok = 1 WHERE asset_serial = 'OLDAP'")
    _seed(conn, "P1", "10.99.93.3", WIN_OS, {"asset_name": "vCenter"})  # 位址換成新設備
    _seed(conn, "U1", "10.99.93.9", WIN_OS, {"asset_name": "vCenter"})  # 沒納管：不在清單
    conn.commit()
    got = {r["asset_serial"]: r for r in oe.vmware_identity_onboarded(conn)}
    assert set(got) == {"S1", "I1", "P1"}
    assert (got["S1"]["exempt_by"], got["S1"]["exempt_label"], got["S1"]["exempt_peer"]) == \
        ("serial", "自己的序號證據", None)
    assert (got["I1"]["exempt_by"], got["I1"]["exempt_label"]) == ("ip", "位址證據")
    assert (got["P1"]["exempt_by"], got["P1"]["exempt_label"], got["P1"]["exempt_peer"], got["P1"]["exempt_peer_ip"]) \
        == ("peer", "同位址另一筆現役登記已納管", "OLDAP", "10.99.93.3")
    for r in got.values():                              # 原因跟 exempt 判斷一致
        assert oe.IdentityExemptIndex(conn).exempt(_row(conn, r["asset_serial"]))
    import verify_numbers
    w = next(r for r in verify_numbers.check_vmware_identity(conn) if "已納管" in r["name"])
    assert w["ok"] is None and "3 筆" in w["name"]
    assert "同位址另一筆現役登記已納管：OLDAP＠10.99.93.3" in w["detail"]
    assert "自己的序號證據 1 筆" in w["detail"] and "位址證據 1 筆" in w["detail"]


# ====================== D：守門 ======================

def test_D_設定檔壞掉_verify出的是紅叉不是警告(conn, monkeypatch, tmp_path):
    monkeypatch.setattr(oe, "_VMWARE_ID_PATH", tmp_path / "沒有這個檔.json")
    import verify_numbers
    res = verify_numbers.check_vmware_identity(conn)
    cfg = [r for r in res if "設定檔" in r["name"]]
    assert cfg and cfg[0]["ok"] is False                 # ❌（不是 None＝⚠）


def test_D_設定檔正常_verify設定檔那列是綠(conn):
    import verify_numbers
    cfg = [r for r in verify_numbers.check_vmware_identity(conn) if "設定檔" in r["name"]]
    assert cfg and cfg[0]["ok"] is True


def test_D_範圍索引綁定建立它的連線_換連線不沿用(tmp_path):
    a, b = _mkdb(tmp_path / "a.db"), _mkdb(tmp_path / "b.db")
    try:
        ra = _seed(a, "VC", "10.99.94.1", WIN_OS, {"asset_name": "vCenter"})
        a.execute("UPDATE hardware SET collect_ok = 1")
        a.commit()
        ra = _row(a, "VC")
        rb = _seed(b, "VC", "10.99.94.1", WIN_OS, {"asset_name": "vCenter"})      # 同序號同位址，b 庫沒納管
        with oe.use_identity_exempt_scope(a):
            assert oe.identity_onboarded(a, ra)                                     # 用 a 建好範圍索引
            assert not oe.identity_onboarded(b, rb)                                 # b 不可拿 a 的索引
            assert oe.judge_for_asset(b, rb)[0] == "esxi"
            with oe.use_identity_exempt_scope(b):                                   # 巢狀換連線：新的範圍
                assert oe._ID_EXEMPT_SCOPE.get().conn is b
                assert not oe.identity_onboarded(b, rb)
            assert oe._ID_EXEMPT_SCOPE.get().conn is a
        with oe.use_identity_exempt_scope(b):                                       # 反過來也一樣
            assert not oe.identity_onboarded(b, rb)
            assert oe.identity_onboarded(a, ra)
    finally:
        a.close()
        b.close()
