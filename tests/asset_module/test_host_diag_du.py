"""2.073.0 查占用（host_diag kind=du）：Linux du、Windows PowerShell；掛載點白名單、盤中要理由。全部假輸出、假 IP（10.99.x）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "backend"))

import host_diag as h  # noqa: E402


def test_Linux指令_低優先權_限時_不跨檔案系統_掛載點有加引號():
    c = h.linux_du_cmd("/var/log")
    assert "du -x -k --max-depth=2 -- /var/log" in c
    assert "nice -n 19" in c and "ionice -c3" in c and f"timeout -k 5 {h.DU_SEC}" in c and "@@BUSY" in c and "@@NOTIMEOUT" in c
    rest = c.replace("2>/dev/null", "").replace(">/dev/null", "").replace("2>&1", "").replace("l/n > ", "")
    assert "@@END" in c and " rm " not in c and ">" not in rest, "不寫任何檔（只導到 /dev/null）"
    assert "-- /data/app_01" in h.linux_du_cmd("/data/app_01")


@pytest.mark.parametrize("bad", ["/x;rm -rf /", "var", "/a/../etc", "/a/$(id)", "/a`id`", "/a'b", "/a\nb", ""])
def test_Linux掛載點_怪字元一律擋(bad):
    with pytest.raises(ValueError):
        h.linux_du_cmd(bad)


def test_Windows腳本_可選任一磁碟機_怪字元擋():
    s = h.win_du_ps("D:\\")
    assert "$root = 'D:\\'" in s and "PriorityClass = 'Idle'" in s and "ReparsePoint" in s
    assert "$lim = 30" in s or f"$lim = {h.DU_SEC}" in s
    assert "$root = 'E:\\'" in h.win_du_ps("E:")
    for bad in ["C:\\a';calc", "CC:\\", "C:\\..\\x", "\\\\srv\\share", "C:\\a$(x)"]:
        with pytest.raises(ValueError):
            h.win_du_ps(bad)


def test_Linux結果_依大小排_標優先看與留存注意():
    out = "@@DU\n500\t/var\n300\t/var/log\n150\t/var/log/audit\n100\t/var/cache\n40\t/var/tmp\n@@RC 0\n@@END"
    r = h.analyze_du(out, "/var", 1000)
    assert r["ok"] and r["total_kb"] == 500 and [x["path"] for x in r["rows"]] == ["/var/log", "/var/log/audit", "/var/cache", "/var/tmp"]
    log = r["rows"][0]
    assert log["first_look"] and log["depth"] == 1 and log["pct"] == 60.0
    audit = r["rows"][1]
    assert not audit["first_look"] and audit["keep"], "audit 標留存注意、不標優先看"
    assert r["flags"] == [] and "最大的是 /var/log" in r["verdict_text"]


def test_Windows結果_反斜線路徑_逾時標部分():
    out = "@@DU\n900\tD:\\\n600\tD:\\logs\n300\tD:\\logs\\app\n200\tD:\\backup\n@@RC 124\n@@END"
    r = h.analyze_du(out, "D:\\", None)
    assert r["ok"] and r["total_kb"] == 900
    assert r["rows"][0]["path"] == "D:\\logs" and r["rows"][0]["first_look"] and r["rows"][0]["depth"] == 1
    assert r["rows"][1]["depth"] == 2
    assert any("逾時" in f for f in r["flags"])
    assert r["rows"][2]["keep"], "backup 標留存注意"


def test_沒權限與讀不到():
    r = h.analyze_du("@@DU\n100\t/data\n50\t/data/a\n@@RC 1\n@@END", "/data")
    assert any("沒權限" in f for f in r["flags"])
    assert h.analyze_du("@@DU\n@@RC 124\n@@END", "/data")["ok"] is False


def test_主機忙或沒有timeout_不跑_照實講():
    r = h.analyze_du("@@BUSY 3.50 4\n@@END", "/data")
    assert r["ok"] is False and "主機正忙" in r["verdict_text"] and "3.50" in r["verdict_text"]
    r = h.analyze_du("@@NOTIMEOUT\n@@END", "/data")
    assert r["ok"] is False and "timeout" in r["verdict_text"]


def test_逾時沒有總量_不寫用了0GB_不給百分比():
    r = h.analyze_du("@@DU\n6291456\t/var/log\n3145728\t/var/log/app\n@@RC 124\n@@END", "/var")
    assert r["ok"] and r["total_kb"] is None and "用了 0 GB" not in r["verdict_text"] and "還沒算完" in r["verdict_text"]
    assert all(x["pct"] is None for x in r["rows"])


def test_根目錄直接放的大檔要列出來():
    gb = 1048576
    r = h.analyze_du(f"@@DU\n{10 * gb}\t/data\n{2 * gb}\t/data/app\n@@RC 0\n@@END", "/data")
    root = [x for x in r["rows"] if "根目錄直接放的檔案" in x["path"]]
    assert root and root[0]["kb"] == 8 * gb and r["rows"][0] is root[0]


def test_退出碼只認行首最後一行_Windows大小寫不影響():
    r = h.analyze_du("@@DU\n100\t/data\n50\t/data/@@RC 9\n@@RC 0\n@@END", "/data")
    assert r["flags"] == []
    w = h.analyze_du("@@DU\n900\tD:\\\n600\tD:\\Logs\n@@DENIED 2\n@@RC 0\n@@END", "d:\\")
    assert w["total_kb"] == 900 and any("沒權限" in f for f in w["flags"])


def test_路由先擋怪掛載點_查占用只給管理員(tmp_path):
    import db
    from fastapi import HTTPException
    from routers import system as rs
    p = tmp_path / "t.db"
    db.init_db(p)
    conn = db.get_connection(p)
    try:
        db.insert_hardware(conn, asset_serial="S1", hostname="lnx01", ip="10.99.7.8", os="Red Hat Enterprise Linux 8")
        conn.commit()
        with pytest.raises(HTTPException) as e:
            rs.host_diag_run(rs.HostDiagBody(ip="10.99.7.8", kind="du", mount="/a;b"), None, conn)
        assert e.value.status_code == 400
        with pytest.raises(HTTPException) as e:
            rs.host_diag_run(rs.HostDiagBody(ip="10.99.7.8", kind="du", mount="/"), {"username": "u", "role": "user"}, conn)
        assert e.value.status_code == 403
    finally:
        conn.close()
