"""W-U101P（2.120.0）：8.2 組態與上線檢核載入太慢——後端部分。

公司測試機 8.2「各作業系統：已納管有沒有結果」等超過 10 秒。查到的原因：coverage_gap 逐個作業系統大類呼叫
v2_onboard.drill，每次都重算納管進度（整機隊分組＋連線涵蓋率）再取一次整機隊——一個請求 3 次 progress、6 次 machines。
改成一次算好（rows_by_family）。這裡守的是「改快了、內容一字不變」：
1. rows_by_family 每個大類、每種清單，跟 drill 逐欄相同；機隊裡沒有的大類給空清單
2. coverage_gap 改前改後（用舊寫法當對照）逐欄相同
3. coverage_gap 只取一次整機隊（不再 6 次）
4. /api/config-audit 的 summary 用同一份 runs，內容跟自己重算的相同
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import config_audit as ca  # noqa: E402
import db  # noqa: E402
import v2_hosts  # noqa: E402
import v2_onboard  # noqa: E402
from test_config_audit import LINUX, WINDOWS  # noqa: E402


def _m(key, name, ip, serial, fam, status="online", onboarded=False):
    return {"key": key, "name": name, "ip": ip, "serial": serial, "type": "實體", "status_label": "運作中" if status == "online" else "未偵測到",
            "last_seen": "2026-12-10 10:00:00", "system": "SYS", "onboarded": onboarded,
            "badge": {"os_class": fam}, "status": {"key": status}}


FLEET = [
    _m("k1", "lnx01", "10.99.1.1", "A-1", "Linux", onboarded=True),
    _m("k2", "lnx02", "10.99.1.2", "A-2", "Linux", onboarded=False),
    _m("k3", "lnx03", "10.99.1.3", "A-3", "Linux", status="missing", onboarded=True),
    _m("k4", "win01", "10.99.2.1", "B-1", "Windows", onboarded=True),
    _m("k5", "sw01", "10.99.3.1", "C-1", "網路設備", onboarded=False),
    _m("k6", "x01", "10.99.4.1", "D-1", None, onboarded=False),
]


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    ca._ensure(c)
    monkeypatch.setattr(v2_onboard, "target_pct", lambda c: 80.0)
    import observed_deps
    monkeypatch.setattr(observed_deps, "coverage", lambda c: {"days": 7, "total": 0, "observed_count": 0, "pct": 0.0, "by_family": [],
                                                              "cumulative_days": 7, "month_end_crossed": False})
    yield c
    c.close()


def _fleet(monkeypatch, calls=None):
    def machines(conn, include_retired=False):
        if calls is not None:
            calls.append(1)
        return [dict(x, badge=dict(x["badge"]), status=dict(x["status"])) for x in FLEET]
    monkeypatch.setattr(v2_hosts, "machines", machines)


def test_rows_by_family_跟drill逐欄相同(conn, monkeypatch):
    _fleet(monkeypatch)
    fams = ("Linux", "Windows", "AIX", "網路設備", "未知")
    for kind in v2_onboard.DRILL_KINDS:
        got = v2_onboard.rows_by_family(conn, fams, kind)
        for f in fams:
            try:
                want = v2_onboard.drill(conn, f, kind)["rows"]
            except LookupError:          # 機隊裡沒有這個大類（AIX）：drill 丟錯，rows_by_family 給空清單
                want = []
            assert got[f] == want, (f, kind)
    assert v2_onboard.rows_by_family(conn, ("Linux",), "onboarded")["Linux"][0]["key"] == "k1"
    with pytest.raises(ValueError):
        v2_onboard.rows_by_family(conn, ("Linux",), "bogus")


def _old_coverage_gap(c):
    """改前的寫法（逐個大類呼叫 drill），當對照。"""
    out = []
    per = {}
    for r in ca.runs(c):
        fam = ca._FAM_OF.get(str(r.get("platform") or "").strip().lower())
        if not fam:
            continue
        d = per.setdefault(fam, {"s": set(), "n": set(), "i": set()})
        sn = str(r.get("asset_serial") or "").strip().upper()
        if sn:
            d["s"].add(sn)
        nm = ca._short(r.get("hostname"))
        if nm:
            d["n"].add(nm)
        ip = str(r.get("ip") or "").strip()
        if ip not in ca._BAD_IP:
            d["i"].add(ip)
    for fam in ("Linux", "Windows", "AIX"):
        try:
            rows = v2_onboard.drill(c, fam, "onboarded")["rows"]
        except LookupError:
            rows = []
        d = per.get(fam, {"s": set(), "n": set(), "i": set()})

        def hit(x):
            sn = str(x.get("serial") or "").strip().upper()
            nm = ca._short(x.get("name"))
            ip = str(x.get("ip") or "").strip()
            return (sn and sn in d["s"]) or (nm and nm in d["n"]) or (ip not in ca._BAD_IP and ip in d["i"])
        miss = [x for x in rows if not hit(x)]
        out.append({"family": fam, "onboarded": len(rows), "with_result": len(rows) - len(miss), "missing": len(miss),
                    "missing_rows": [{"key": x.get("key"), "name": x.get("name"), "ip": x.get("ip"), "serial": x.get("serial")} for x in miss]})
    return {"families": out}


def test_coverage_gap_改前改後逐欄相同(conn, monkeypatch):
    _fleet(monkeypatch)
    txt = LINUX.replace("EXSVR523-011T", "lnx01").replace("192.0.2.11", "10.99.1.1")
    ca.import_report(conn, txt.encode(), "l.txt", "t")
    ca.import_report(conn, WINDOWS.replace("EXSVR522-033", "other").replace("192.0.2.33", "10.99.9.9").encode("utf-8"), "w.txt", "t")
    new = ca.coverage_gap(conn)
    assert new == _old_coverage_gap(conn)
    g = {f["family"]: f for f in new["families"]}
    assert (g["Linux"]["onboarded"], g["Linux"]["with_result"], g["Linux"]["missing"]) == (2, 1, 1)
    assert (g["Windows"]["onboarded"], g["Windows"]["missing"]) == (1, 1)
    assert g["AIX"]["onboarded"] == 0


def test_coverage_gap_只取一次整機隊(conn, monkeypatch):
    calls: list = []
    _fleet(monkeypatch, calls)
    ca.coverage_gap(conn)
    assert len(calls) == 1          # 改前每個有機器的大類 2 次（progress 一次＋drill 一次）；沒機器的大類（這裡的 AIX）只 1 次
    calls.clear()
    _old_coverage_gap(conn)
    assert len(calls) == 5


def test_config_audit_清單的summary跟自己重算的相同(conn):
    ca.import_report(conn, LINUX.encode(), "l.txt", "t")
    ca.import_report(conn, WINDOWS.encode("utf-8"), "w.txt", "t")
    rs = ca.runs(conn)
    assert ca.summary(conn, rs) == ca.summary(conn)
    from routers import config_audit as r
    out = r.config_audit_list(session=None, conn=conn)
    assert out["items"] == rs and out["summary"] == ca.summary(conn)
