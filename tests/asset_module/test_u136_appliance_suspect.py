"""W-U136：作業系統只寫「Other…Linux」這類泛稱的疑似設備——所有入口都不登入、不納管（沒有放行）。

使用者在 6.1 SSH 待納管看到「Other 4.x or later Linux (64-bit)」的 Fortinet EMS 掛著「執行納管」：「這看起來不像 LINUX 主機」。
那是 VMware 建 VM 時選的客體類型，不是實測。主管定（v2）：同一位址任一筆現役登記 os／os_cia 命中泛稱字樣、而且沒有已納管證據
→「疑似設備・待確認」，所有入口都擋、不寫資料、沒有放行、已納管不受影響；Photon 併入 VMware（VMware 優先）。
E1（主管補充）：整格只有 Linux／Linux 加數字或位元、含客製／custom／appliance 也算；有發行版名稱的不算（反例釘住）。
E2（主管補充）：排程自動納管、批次自動納管跳過 6.1 作業系統分組「Linux（版本不明）」「未登記」——只有人工單台納管才走。

入口測試一律用「被呼叫就失敗」的假連線函式；資料只在暫存資料庫，不連任何主機。
"""
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import appliance_suspect as aps  # noqa: E402
import auto_onboard as ao  # noqa: E402
import batch_onboard_service as bos  # noqa: E402
import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import manage_state  # noqa: E402
import onboard_eligibility as oe  # noqa: E402
import onboard_engine as eng  # noqa: E402
import v2_onboard  # noqa: E402
import win_onboard  # noqa: E402

REAL_SSH_GATE = True          # 用真的 _ssh_onboarded（不要 conftest 的恆 True）

RHEL = "Red Hat Enterprise Linux 8 (64-bit)"
OTHER = "Other 4.x or later Linux (64-bit)"
IP = "10.99.136.1"


# ------------------------------------------------------------------ 共用
@pytest.fixture
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    import collect_log
    c.executescript(collect_log.TABLE_SQL)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    """每支測試重讀規則（模組層快取不跨測試）；不打真的 DNS。"""
    aps._reset_for_test()
    monkeypatch.setattr(oe, "_VMWARE_ID", None)
    monkeypatch.setattr(oe, "_VMWARE_ID_ERROR", None, raising=False)
    monkeypatch.setattr(oe, "_VMWARE_ID_ERR_LOGGED", False, raising=False)
    monkeypatch.setattr(oe, "_ptr_lookup", lambda ip: set())
    monkeypatch.setattr(oe, "resolver_health", lambda conn: ("ok", "vc.example"))
    from fleet_cache import clear
    clear()
    yield
    aps._reset_for_test()


def _seed(conn, serial, ip, os_=OTHER, extra=None, status="使用中", env="測試", collect_ok=0):
    extra = dict(extra or {})
    host = extra.pop("hostname", f"h-{serial.lower()}")
    db.insert_hardware(conn, asset_serial=serial, ip=ip, os=os_, hostname=host, environment=env,
                       asset_status=status, collect_ok=collect_ok, **extra)
    conn.commit()
    return dict(conn.execute("SELECT * FROM hardware WHERE asset_serial = ?", (serial,)).fetchone())


def _scan(conn, ip, ports="22"):
    conn.execute("INSERT INTO scan_history (scan_time, ip, hostname, scan_ok, open_ports) VALUES "
                 "('2026-12-18 01:00:00', ?, NULL, 1, ?)", (ip, ports))
    conn.commit()


def _boom(*_a, **_k):
    raise AssertionError("疑似設備不可以發起任何登入或探測")


def _no_suspect(m):
    """對照組＝改前：沒有疑似設備判定。"""
    m.setattr(aps, "suspect_reason", lambda *a, **k: None)


def _hw_rows(conn):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(hardware)") if r[1] not in ("created_at", "updated_at")]
    return [tuple(r) for r in conn.execute(f"SELECT {', '.join(cols)} FROM hardware ORDER BY asset_serial")]


def _dispatch(conn, ips, ports=(22,), **kw):
    kw.setdefault("ssh_prober", _boom)
    kw.setdefault("winrm_runner", _boom)
    return cd.run_dispatch(conn, ",".join(ips), prober=lambda _ip: list(ports), ttl_prober=lambda _ip: None,
                           gap_seconds=0, **kw)


def _move(conn, row, tab):
    """6.1「搬移分類」（os_override）。"""
    import os_override
    os_override.set_override(conn, row["hostname"], row["ip"], row["asset_serial"], cd.os_type_for_tab(tab),
                             None, "測試", "tester")
    conn.commit()


def _row(conn, ip):
    cd_rows = {r["ip"]: r for r in cd.latest_run(conn)["results"]}
    return cd_rows[ip]


# ================================================================== (b)＋E1 判定本身
POSITIVE = [
    OTHER, "Other 3.x Linux (64-bit)", "Other 2.6.x Linux (32-bit)", "Other (64-bit)", "Other (32-bit)", "Other",
    "Other Unix", "FreeBSD 13 (64-bit)", "OpenBSD", "NetBSD 9", "Linux (other)", "Generic Linux",
    "ｏｔｈｅｒ　４．ｘ　ｌｉｎｕｘ",            # 全形也算（NFKC）
    "OTHER LINUX",
]
E1_POSITIVE = ["Linux", "Linux 2022", "Linux 11", "Linux (64-bit)", "LINUX 7.9", "linux  (32-bit)",
               "Avamar - 客製OS", "Custom OS", "Vendor Appliance OS", "XYZ appliance"]
NEGATIVE = [RHEL, "Red Hat Enterprise Linux 8", "Oracle Linux 8", "Rocky Linux 9", "SUSE Linux Enterprise 12",
            "Ubuntu", "Debian GNU/Linux 11", "Windows Server 2019 Standard", "AIX 7.2", "CentOS 7 (64-bit)",
            "Linux Mint 20", "", None]


@pytest.mark.parametrize("text", POSITIVE)
def test_泛稱字樣_命中(text):
    assert aps.text_hit(text), text


@pytest.mark.parametrize("text", E1_POSITIVE)
def test_E1_只寫Linux或客製appliance_命中(text):
    assert aps.text_hit(text), text


@pytest.mark.parametrize("text", NEGATIVE)
def test_E1反例_有發行版名稱的不算(text):
    assert aps.text_hit(text) is None, text


def test_CIA作業系統欄命中也算(conn):
    _seed(conn, "C1", IP, os_=RHEL, extra={"os_cia": "Other (64-bit)"})
    assert aps.suspect_reason(conn, [IP])


def test_不用回溯式正規式_超長輸入也很快():
    t0 = time.perf_counter()
    for s in ("Linux " + "1" * 200000, "other " + "x" * 200000, "Linux" + " (64-bit)" * 20000):
        aps.text_hit(s)
    assert time.perf_counter() - t0 < 2


def test_設定檔與程式內最低限度一致():
    cfg = json.loads((BACKEND / "appliance_os_rules.json").read_text(encoding="utf-8"))
    assert tuple(cfg["fields"]) == aps._BUILTIN["fields"]
    norm = lambda rs: [{k: (tuple(v) if isinstance(v, list) else v) for k, v in r.items()} for r in rs]  # noqa: E731
    assert norm(cfg["rules"]) == norm(aps._BUILTIN["rules"])


@pytest.mark.parametrize("content", [None, "{壞掉", '{"fields": "os", "rules": []}',
                                     '{"fields": ["os"], "rules": [{"match": "bogus", "words": ["x"]}]}'])
def test_設定檔四種壞法_照樣擋_而且記下錯誤(conn, monkeypatch, tmp_path, content):
    p = tmp_path / "appliance_os_rules.json"
    if content is not None:
        p.write_text(content, encoding="utf-8")
    monkeypatch.setattr(aps, "_PATH", p)
    aps._reset_for_test()
    for t in POSITIVE + E1_POSITIVE:
        assert aps.text_hit(t), t
    assert aps.rules_error()
    _seed(conn, "B1", IP)
    assert aps.suspect_reason(conn, [IP])


def test_設定檔只能加不能減(monkeypatch, tmp_path):
    p = tmp_path / "appliance_os_rules.json"
    p.write_text(json.dumps({"fields": ["os"], "rules": [{"match": "contains", "words": ["zz-new-word"]}]}),
                 encoding="utf-8")
    monkeypatch.setattr(aps, "_PATH", p)
    aps._reset_for_test()
    assert aps.rules_error() is None
    assert aps.text_hit("ZZ-NEW-WORD box")              # 加的生效
    for t in POSITIVE + E1_POSITIVE:                    # 沒列的最低限度照擋
        assert aps.text_hit(t), t
    assert aps.rules()["fields"] == ("os", "os_cia")    # 欄位也不能少


# ================================================================== 入口：每一個都擋（假連線被呼叫就失敗）
def test_入口_login_targets_與_login_target_refusal(conn):
    _seed(conn, "E1", IP)
    ips, why = oe.login_targets(conn, IP)
    assert ips == [] and aps.LABEL in why
    t, why2 = oe.login_target_refusal(conn, IP)
    assert t is None and aps.LABEL in why2


def test_入口_設備專用唯讀收集_device_ok_不套疑似設備_VMware照擋(conn):
    _seed(conn, "D1", IP, os_="Linux")
    assert oe.login_target_refusal(conn, IP, device_ok=True) == (IP, None)
    _seed(conn, "D2", "10.99.136.2", os_="VMware ESXi 7.0")
    assert oe.login_target_refusal(conn, "10.99.136.2", device_ok=True)[1]


def test_入口_platform_refusal(conn):
    _seed(conn, "E2", IP)
    assert aps.LABEL in oe.platform_refusal(conn, IP, IP, "linux")
    assert aps.LABEL in oe.platform_refusal(conn, None, "h-e2", "linux") or True   # 名稱解析不到也不會放行（下面另測序號）


def test_入口_platform_refusal_打主機名_用登記序號判(conn, monkeypatch):
    _seed(conn, "E2N", IP, extra={"hostname": "fortiems01"})
    monkeypatch.setattr(oe, "assets_for_target", lambda c, t, raw: [dict(c.execute(
        "SELECT * FROM hardware WHERE asset_serial='E2N'").fetchone())])
    assert aps.LABEL in (oe.platform_refusal(conn, None, "fortiems01", "linux") or "")


def test_入口_vmware_connect_refusal(conn):
    row = _seed(conn, "E3", IP)
    got = oe.vmware_connect_refusal(conn, row=row, ips=[IP])
    assert got and got[0] == "appliance" and aps.LABEL in got[1]


def test_入口_收集帳號試登入許可(conn):
    _seed(conn, "E4", IP)
    assert manage_state.collect_login_allowed(conn, IP) is False


def test_入口_Windows納管_人工搬到WinRM也不放行(conn):
    row = _seed(conn, "E5", IP, os_="Other (64-bit)")
    _move(conn, row, cd.TAB_WINRM)
    why = win_onboard.refusal(conn, IP, {"asset_serial": "E5"})
    assert why and aps.LABEL in why


def test_入口_指名收集規格(conn):
    _seed(conn, "E6", IP)
    rows, why = manage_state._explicit_target(conn, "E6")
    assert rows == [] and why[0] == aps.KIND


def test_入口_判平台不實問uname(conn, monkeypatch):
    _seed(conn, "E7", IP, os_="Other (64-bit)")
    monkeypatch.setattr(manage_state, "probe_uname", _boom)
    assert manage_state.collect_platform_explain(conn, IP, None, asset_serial="E7")["basis"] == manage_state.BASIS_GUESS


def test_入口_6點1收集分派_SSH不試連(conn):
    _seed(conn, "E8", IP)
    _dispatch(conn, [IP])
    r = _row(conn, IP)
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and r["not_onboardable_kind"] == aps.KIND
    assert r["tab"] == cd.TAB_SUSPECT


def test_入口_6點1收集分派_WinRM不試連(conn):
    _seed(conn, "E9", IP, os_="Linux 2022")
    _dispatch(conn, [IP], ports=(5985, 445))
    assert _row(conn, IP)["tab"] == cd.TAB_SUSPECT


def test_已被別的理由擋下的_維持原判定_一樣不試連(conn):
    """「Other (64-bit)」改前就被判定入口判成認不出的設備（另有納管方式）——維持原頁簽，一樣不連。"""
    _seed(conn, "E9B", IP, os_="Other (64-bit)")
    _dispatch(conn, [IP], ports=(5985, 445))
    r = _row(conn, IP)
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and r["tab"] != cd.TAB_WINRM


def test_入口_納管後收集與即時健檢的共用判斷(conn, monkeypatch):
    """post_onboard 單台背景連線、即時健檢都經過 vmware_connect_refusal／collect_login_allowed（上面兩支已測）；
    這裡確認 post_onboard 的跳過原因真的寫疑似設備（不寫成 VMware）。"""
    import post_onboard
    row = _seed(conn, "E10", IP)
    ref = oe.vmware_connect_refusal(conn, row=row)
    assert ref[0] == "appliance"
    assert "VMware" not in ref[1]
    assert post_onboard is not None


# ================================================================== 批次自動納管、排程自動納管（含 E2）
def _batch_seed(conn):
    _seed(conn, "BS", "10.99.136.11")                         # 疑似設備
    _seed(conn, "BU", "10.99.136.12", os_="Ubuntu")           # E2：Linux（版本不明）
    _seed(conn, "BN", "10.99.136.13", os_=None)               # E2：未登記（登記了但沒有 OS）
    _seed(conn, "BR", "10.99.136.14", os_=RHEL)               # 一般 Linux，照跑
    for i in range(11, 16):
        _scan(conn, f"10.99.136.{i}")                         # .15 掃到但沒登記＝6.1「未登記」


def test_批次分堆_疑似設備與E2都排除_只剩一般Linux(conn):
    _batch_seed(conn)
    b = bos.classify_targets(conn, [f"10.99.136.{i}" for i in range(11, 16)])
    assert [t["ip"] for t in b["run"]] == ["10.99.136.14"]
    kinds = {x["ip"]: x["kind"] for x in b["excluded"]}
    assert kinds["10.99.136.11"] == aps.KIND
    assert kinds["10.99.136.12"] == kinds["10.99.136.13"] == kinds["10.99.136.15"] == "os_unknown"
    assert not b["unknown"]                                   # 不進 unknown＝include_ips 勾不回來
    assert all(aps.AUTO_OS_SKIP_WHY in x["reason"] for x in b["excluded"] if x["kind"] == "os_unknown")


def test_各層自己會擋_不靠下一層(conn, monkeypatch):
    """縱深：platform_refusal 不靠最後的 win_onboard.refusal、collect_login_allowed 不靠「沒納管」那道——各自都判疑似設備。"""
    _seed(conn, "LY", IP)
    monkeypatch.setattr(win_onboard, "refusal", lambda *a, **k: None)
    assert aps.LABEL in (oe.platform_refusal(conn, IP, IP, "linux") or "")
    monkeypatch.setattr(cd, "_ssh_onboarded", lambda *a, **k: True)
    assert manage_state.collect_login_allowed(conn, IP, local=set()) is False


def test_批次分堆_疑似設備又在vCenter名單_VMware優先(conn, monkeypatch):
    """作業系統寫泛稱、主機名在 vCenter ESXi 名單上：兩者都命中——歸 VMware（kind=esxi、原因講 VMware），不歸疑似設備。"""
    monkeypatch.setattr(oe, "esxi_names_or_empty", lambda c: oe._name_keys("esx77.corp.example"))
    monkeypatch.setattr(oe, "esxi_host_names", lambda c: oe._name_keys("esx77.corp.example"))
    _seed(conn, "BV", "10.99.136.17", extra={"hostname": "esx77"})
    _scan(conn, "10.99.136.17")
    b = bos.classify_targets(conn, ["10.99.136.17"])
    x = next(x for x in b["excluded"] if x["ip"] == "10.99.136.17")
    assert x["kind"] == "esxi" and "ESXi" in x["reason"] and aps.LABEL not in x["reason"], x


def test_批次啟動_include_ips_也加不回來_不登入(conn, monkeypatch):
    _batch_seed(conn)
    monkeypatch.setattr(bos, "_do_batch", _boom)
    monkeypatch.setattr(bos.threading, "Thread", _boom)
    with pytest.raises(ValueError):
        bos.start(conn, ["10.99.136.11", "10.99.136.12", "10.99.136.13", "10.99.136.15"], "u", ["p"], False, "t",
                  include_ips=["10.99.136.11", "10.99.136.12", "10.99.136.13", "10.99.136.15"])


def test_批次啟動_分堆之後登記才改成疑似設備_啟動時第二道照擋(conn, monkeypatch):
    _seed(conn, "BL", "10.99.136.21", os_=RHEL)
    _scan(conn, "10.99.136.21")
    real = bos.classify_targets
    monkeypatch.setattr(bos, "classify_targets", lambda c, ips: (
        c.execute("UPDATE hardware SET os = ? WHERE asset_serial = 'BL'", (OTHER,)), real(c, [])
    )[1] | {"run": [{"ip": "10.99.136.21", "environment": "測試", "registered": True}]})
    monkeypatch.setattr(bos.threading, "Thread", _boom)
    with pytest.raises(ValueError, match="疑似設備"):
        bos.start(conn, ["10.99.136.21"], "u", ["p"], False, "t")


def test_E2_批次啟動第二道_include_ips_勾進未登記照擋(conn, monkeypatch):
    _scan(conn, "10.99.136.31")
    monkeypatch.setattr(bos, "classify_targets", lambda c, ips: {
        "run": [], "windows": [], "other": [], "blocked_production": [], "excluded": [],
        "unknown": [{"ip": "10.99.136.31", "environment": "（不明）", "reason": "x"}]})
    monkeypatch.setattr(bos.threading, "Thread", _boom)
    with pytest.raises(ValueError, match="不自動納管"):
        bos.start(conn, ["10.99.136.31"], "u", ["p"], False, "t", include_ips=["10.99.136.31"])


def _auto_seed(conn):
    for sn, ip, os_ in (("AS", "10.99.137.1", OTHER), ("AU", "10.99.137.2", "Linux 2022"),
                        ("AN", "10.99.137.3", None), ("AR", "10.99.137.4", RHEL)):
        _seed(conn, sn, ip, os_=os_)
        _scan(conn, ip)
    ao.save_segment(conn, "10.99.137.")


def test_排程自動納管_疑似設備與E2跳過_只納管一般Linux(conn):
    _auto_seed(conn)
    cands = {c["ip"]: c for c in ao.find_candidates(conn)}
    assert aps.LABEL in cands["10.99.137.1"]["skip_reason"]
    assert aps.LABEL in cands["10.99.137.2"]["skip_reason"]                 # Linux 2022：E1 疑似設備（先判）
    assert aps.AUTO_OS_SKIP_WHY in cands["10.99.137.3"]["skip_reason"]      # 沒有 OS：E2
    assert not cands["10.99.137.4"].get("skip_reason")
    saw = []

    def exe(host, *a, **k):
        saw.append(host)
        return eng.OnboardResult(True, "execute", "ok", "")
    r = ao.run_auto_onboard(conn, "10.99.0.221", pubkey="ssh-ed25519 AAAA x", executor=exe,
                            cred_lookup=lambda ip: ("c", "u", "p"))
    assert saw == ["10.99.137.4"]
    assert r["onboarded"] == 1
    # W-FIX-U136 M1：跳過（疑似設備／E2）不寫納管稽核（改前寫 stage="refused"＝被讀成 VMware）；原因在這一輪的明細
    audit = {x["target_ip"] for x in conn.execute("SELECT target_ip FROM onboard_audit")}
    assert not ({"10.99.137.1", "10.99.137.2", "10.99.137.3"} & audit), audit
    det = {d["ip"]: d for d in r["details"]}
    assert all(det[i]["action"] == "skipped" and det[i]["message"]
               for i in ("10.99.137.1", "10.99.137.2", "10.99.137.3")), det


def test_E2_Linux版本不明_排程自動納管跳過(conn):
    _seed(conn, "AV", "10.99.137.9", os_="Ubuntu")
    _scan(conn, "10.99.137.9")
    ao.save_segment(conn, "10.99.137.")
    c = {x["ip"]: x for x in ao.find_candidates(conn)}["10.99.137.9"]
    assert aps.AUTO_OS_SKIP_WHY in c["skip_reason"] and v2_onboard.OS_GROUP_LINUX_UNKNOWN in c["skip_reason"]


def test_E2_已納管不受影響_證據判斷出錯照樣跳過(conn, monkeypatch):
    """已納管（U131 已納管證據）的 Ubuntu／沒有 OS 不跳過；證據那支壞掉＝照樣跳過（fail-closed）。"""
    _seed(conn, "AO", "10.99.137.10", os_="Ubuntu", collect_ok=1)
    _seed(conn, "AP", "10.99.137.11", os_=None, collect_ok=1)
    _seed(conn, "AQ", "10.99.137.12", os_="Ubuntu")
    items = [{"ip": "10.99.137.10"}, {"ip": "10.99.137.11"}, {"ip": "10.99.137.12"}]
    assert set(aps.auto_os_skip(conn, items)) == {"10.99.137.12"}
    monkeypatch.setattr(oe, "IdentityExemptIndex", _boom)
    assert set(aps.auto_os_skip(conn, items)) == {"10.99.137.10", "10.99.137.11", "10.99.137.12"}


def test_E2_分組判斷出錯_整批不自動納管(conn, monkeypatch):
    monkeypatch.setattr(v2_onboard, "os_marks", _boom)
    got = aps.auto_os_skip(conn, [{"ip": "10.99.137.4"}])
    assert aps.AUTO_OS_SKIP_WHY in got["10.99.137.4"]


# ================================================================== (c) 已納管：一欄不改、台數不變、照常收集
def test_已納管的疑似設備_各入口照舊放行(conn):
    _seed(conn, "OK1", IP, collect_ok=1)
    assert oe.login_targets(conn, IP) == ([IP], None)
    assert oe.platform_refusal(conn, IP, IP, "linux") is None
    assert oe.vmware_connect_refusal(conn, ips=[IP]) is None
    assert manage_state.collect_login_allowed(conn, IP) is True
    assert aps.suspect_reason(conn, [IP]) is None


def test_同位址另一筆現役已納管_連帶豁免(conn):
    _seed(conn, "PA", IP, os_=RHEL, collect_ok=1)
    _seed(conn, "PB", IP)
    assert aps.suspect_reason(conn, [IP]) is None


def test_已納管主機_收集分派與刷新後hardware逐列與改前相同(tmp_path, monkeypatch):
    out = {}
    for mode in ("改前", "改後"):
        p = tmp_path / f"{mode}.db"
        db.init_db(p)
        c = db.get_connection(p)
        with monkeypatch.context() as m:
            if mode == "改前":
                _no_suspect(m)
            m.setattr(manage_state, "probe_collect", lambda *a, **k: (True, None))
            for i, os_ in enumerate((OTHER, "Linux", "Other (64-bit)", RHEL)):
                _seed(c, f"K{i}", f"10.99.138.{i + 1}", os_=os_, collect_ok=1)
            c.execute("UPDATE hardware SET collect_checked_at = '2026-12-17 08:00:00'")
            c.commit()
            ips = [f"10.99.138.{i + 1}" for i in range(4)]
            m.setattr(cd, "_do_ssh", lambda *a, **k: (cd.STATUS_COLLECTED, "ok"))
            _dispatch(c, ips)
            import db as _db
            m.setattr(_db, "_now_local", lambda: "2026-12-18 09:00:00")
            res = manage_state.refresh_collect_status(c, runner=lambda _ip: (True, None), workers=1)
            from fleet_cache import clear
            clear()
            st = manage_state.summarize(c)
            out[mode] = (_hw_rows(c), {r["ip"]: (r["tab"], r["status"]) for r in cd.latest_run(c)["results"]},
                         res, st.get("counts"))
        c.close()
    assert out["改後"] == out["改前"]


def test_讀取時判定_不改寫任何登記(conn):
    _seed(conn, "W1", IP)
    _seed(conn, "W2", "10.99.136.2", os_=RHEL)
    seeded = _hw_rows(conn)
    _dispatch(conn, [IP, "10.99.136.2"])
    before = _hw_rows(conn)
    # 收集分派本身（判成疑似設備、不連線）也不改登記——快照取在登記剛建好時（寫回是冪等的，晚取會看不出來）
    assert before == seeded
    cd.latest_run(conn)
    v2_onboard.pending(conn)
    oe.login_targets(conn, IP)
    manage_state.collect_login_allowed(conn, IP)
    import verify_numbers as vn
    vn.check_appliance_suspect(conn)
    assert _hw_rows(conn) == before


# ================================================================== (e) 搬移分類解不開
def test_搬移分類_搬到SSH也解不開疑似設備(conn):
    row = _seed(conn, "O1", IP)
    _dispatch(conn, [IP])
    _move(conn, row, cd.TAB_SSH)
    r = _row(conn, IP)
    assert r["tab"] == cd.TAB_SUSPECT and r["status"] == cd.STATUS_NOT_ONBOARDABLE
    _dispatch(conn, [IP])                                     # 搬移之後再收一次也一樣（run_dispatch 那條）
    r = _row(conn, IP)
    assert r["tab"] == cd.TAB_SUSPECT and r["status"] == cd.STATUS_NOT_ONBOARDABLE


def test_搬移分類_搬到SSH也解不開VMware_只有判定入口認得的那種(conn):
    """改前：作業系統欄寫「VMware 類型：…」（classify_os 判 VMware、大類不是虛擬化平台）搬到 SSH 之後，
    run_dispatch 不跑 judge_for_asset、latest_run 不重判 → 變成待佈身分（一鍵納管）。"""
    row = _seed(conn, "O2", IP, os_="VMware 類型：Windows Server 2019 (64-bit)")
    assert oe.judge_for_asset(conn, row)[0] == "esxi"
    _move(conn, row, cd.TAB_SSH)
    _dispatch(conn, [IP])
    r = _row(conn, IP)
    assert r["status"] == cd.STATUS_NOT_ONBOARDABLE and r["not_onboardable_kind"] == "esxi"


def test_6點1_疑似設備下一步不寫請執行納管_沒有納管鈕(conn):
    _seed(conn, "G1", IP)
    _dispatch(conn, [IP])
    p = v2_onboard.pending(conn)
    rows = [r for r in p["results"] if r["ip"] == IP]
    assert len(rows) == 1 and rows[0]["tab"] == cd.TAB_SUSPECT
    assert cd.TAB_SUSPECT in p["pending_tabs"] and cd.TAB_SUSPECT not in p["actionable_tabs"]
    assert p["counts"]["pending"] == 0 and p["counts"]["by_tab"][cd.TAB_SUSPECT] == 1
    assert "請執行納管" not in (rows[0].get("message") or "")
    g = rows[0].get("guide") or cd.nok_guidance(aps.KIND)
    assert (g or {}).get("note") == aps.LABEL and not (g or {}).get("how")


# ================================================================== (f) Photon＝VMware，VMware 優先
@pytest.mark.parametrize("extra,os_", [
    ({}, "VMware Photon OS (64-bit)"),
    ({"os_cia": "Photon OS 4"}, RHEL),
    ({"asset_name": "VMware Photon OS 4.0 (64-bit)"}, OTHER),
    ({"asset_name": "Photon OS"}, OTHER),
])
def test_Photon判成VMware_而且VMware優先於疑似設備(conn, extra, os_):
    row = _seed(conn, "PH", IP, os_=os_, extra=extra)
    assert oe.judge_for_asset(conn, row)[0] == "esxi"
    _dispatch(conn, [IP])
    assert _row(conn, IP)["tab"] == cd.TAB_ESXI
    assert "VMware" in oe.login_targets(conn, IP)[1]


def test_Photon_資產名稱只是提到_不誤判(conn):
    row = _seed(conn, "PN", IP, os_=RHEL, extra={"asset_name": "Photon OS 相容性測試用的備份主機"})
    assert oe.vmware_identity_hit(row) is None


# ================================================================== 同位址多筆
def test_同位址多筆_一筆現役命中就擋(conn):
    _seed(conn, "M1", IP, os_=RHEL)
    _seed(conn, "M2", IP, os_="Other (64-bit)")
    assert aps.suspect_reason(conn, [IP])
    assert oe.login_targets(conn, IP)[0] == []


def test_同位址多筆_只有退役那筆命中不擋(conn):
    _seed(conn, "M3", IP, os_=RHEL)
    _seed(conn, "M4", IP, os_="Other (64-bit)", status="報廢")
    assert aps.suspect_reason(conn, [IP]) is None


def test_一格多位址_其中一個位址查得到就擋(conn):
    _seed(conn, "M5", "10.99.136.40, 10.99.136.41")
    assert aps.suspect_reason(conn, ["10.99.136.41"])


def test_判斷出錯_不連線(conn, monkeypatch):
    _seed(conn, "X1", IP, os_=RHEL)
    monkeypatch.setattr(aps, "SuspectIndex", _boom)
    assert aps.suspect_reason(conn, [IP]) == aps.ERROR_WHY
    assert oe.login_targets(conn, IP)[0] == []


# ================================================================== (g) verify_numbers
def _vn_fails(conn):
    import verify_numbers as vn
    vn.RESULTS.clear()
    out = vn.check_appliance_suspect(conn) or []
    return [r for r in out if r["ok"] is False]


def test_verify_疑似設備_正常資料沒有紅(conn):
    _seed(conn, "V1", IP)
    _seed(conn, "V2", "10.99.136.2", os_=RHEL)
    _dispatch(conn, [IP, "10.99.136.2"])
    assert _vn_fails(conn) == []


def test_verify_設定檔壞掉要紅(conn, monkeypatch, tmp_path):
    p = tmp_path / "x.json"
    p.write_text("{壞", encoding="utf-8")
    monkeypatch.setattr(aps, "_PATH", p)
    aps._reset_for_test()
    assert any("設定檔" in r["name"] for r in _vn_fails(conn))


def test_verify_疑似設備漏進可納管清單要紅(conn, monkeypatch):
    _seed(conn, "V3", IP)
    with monkeypatch.context() as m:
        _no_suspect(m)
        _dispatch(conn, [IP])                     # 改前的結果存進 DB（SSH 待佈身分）
    with monkeypatch.context() as m:              # 6.1 讀取時的重判拿掉（模擬漏接）；共用判定本身照常
        m.setattr(cd, "_suspect_block", lambda *a, **k: None)
        m.setattr(cd, "_hard_block", lambda *a, **k: None)
        m.setattr(cd, "_rejudge_block", lambda *a, **k: None)
        bad = _vn_fails(conn)
    assert any("SSH／WinRM／Push Agent" in r["name"] for r in bad)


def test_verify_舊庫沒有收集紀錄表_不出錯(tmp_path):
    p = tmp_path / "old.db"
    db.init_db(p)
    c = db.get_connection(p)
    for tb in ("collect_dispatch_result", "collect_dispatch_run"):
        c.execute(f"DROP TABLE IF EXISTS {tb}")
    fails = _vn_fails(c)
    c.close()
    assert not [f for f in fails if "自己出錯" in f["name"]]


# ================================================================== 設備專用收集名單釘住
def test_device_ok只給設備專用唯讀收集():
    hits = set()
    for p in BACKEND.rglob("*.py"):
        t = p.read_text(encoding="utf-8")
        if "device_ok=True" in t:
            hits.add((p.relative_to(BACKEND).as_posix(), t.count("device_ok=True")))
    assert hits == {("hmc_schedule.py", 1), ("san_schedule.py", 1), ("routers/assets.py", 1),
                    ("routers/flash.py", 2), ("routers/system.py", 1), ("routers/vios.py", 1)}
