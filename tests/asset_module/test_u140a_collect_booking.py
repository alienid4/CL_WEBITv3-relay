"""U140 W-U140-A：收集記帳要照實（X03 空規格不得記成功、X04 整輪失敗不得標成功）。

守的線：
1. 規格收集必要欄位全空 → 不記成功、**不覆蓋舊資料**（`spec_json` 一定有東西，不可當證據）。
2. 帳號／服務／軟體三張 run 表：全成功＝ok；有成功有失敗＝partial 並寫得出「成功 x／共 y」；
   一台都沒成功＝failed。**不設比例門檻**（247 台失敗 246 台也是 partial，不是 ok）。
3. 讀 run 表的人不可再各寫一份 `status = 'ok'`，一律走 collect_outcome（單一出口）。
"""
import re
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import account_inventory  # noqa: E402
import collect_outcome  # noqa: E402
import db  # noqa: E402
import host_spec_collector as hsc  # noqa: E402
import manage_state  # noqa: E402
import service_inventory  # noqa: E402
import software_inventory  # noqa: E402
from datetime import datetime  # noqa: E402

_FRESH = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

PASSWD = "root:x:0:0:root:/root:/bin/bash\nalice:x:1000:1000:Alice:/home/alice:/bin/bash\n"
SS = """State  Recv-Q Send-Q Local Address:Port  Peer Address:Port Process
LISTEN 0      128          0.0.0.0:22         0.0.0.0:*     users:((\"sshd\",pid=1,fd=3))
LISTEN 0      511          0.0.0.0:80         0.0.0.0:*     users:((\"nginx\",pid=2,fd=6))
"""
RPM = "SRC=rpm\nPKG\topenssl\t3.0.7\tx86_64\t1700000000\tVendor\nPKG\tbash\t5.1\tx86_64\t1700000000\tVendor\n"
LSCPU = "Architecture: x86_64\nCPU(s): 4\nSocket(s): 1\nModel name: Intel(R) Xeon(R) Gold 6130\n"
MEMINFO = "MemTotal:       32865432 kB\n"


def _conn(tmp, n):
    """n 台已納管主機：IP 203.0.113.101…，序號 A-1…。回 (conn, [ip…])。"""
    p = Path(tmp) / "t.db"
    db.init_db(p)
    conn = db.get_connection(p)
    ips = []
    for i in range(1, n + 1):
        ip = f"203.0.113.{100 + i}"
        db.insert_hardware(conn, asset_serial=f"A-{i}", hostname=f"app{i}", ip=ip,
                           collect_ok=1, collect_checked_at=_FRESH)
        conn.execute("INSERT INTO scan_history (ip, scan_ok, open_ports, scan_time) "
                     "VALUES (?,1,'22','2026-07-21 10:00:00')", (ip,))
        ips.append(ip)
    conn.commit()
    return conn, ips


# ---------- 每種收集：好的那台給資料、壞的那台丟錯誤 ----------

def _acct_runner(good: set):
    def run(host, cmd):
        if host not in good:
            raise OSError("Connection timed out")
        if cmd.startswith("cat /etc/passwd"):
            return PASSWD
        if cmd.startswith("cat /etc/group"):
            return "wheel:x:10:alice\n"
        return ""
    return run


def _svc_runner(good: set):
    def run(host, cmd):
        if host not in good:
            raise OSError("Connection timed out")
        return "" if "systemctl" in cmd else SS
    return run


def _sw_runner(good: set):
    def run(host, cmd):
        return RPM if host in good else ""        # 壞的：指令沒跑起來，空輸出
    return run


KINDS = {
    "account": (account_inventory.collect_accounts, _acct_runner, "account_collect_runs"),
    "service": (service_inventory.collect_services, _svc_runner, "service_collect_runs"),
    "software": (software_inventory.collect_software, _sw_runner, "software_collect_runs"),
}


# ---------- 1. 單一出口本身 ----------

def test_整輪狀態_不設比例門檻():
    j = collect_outcome.judge_run
    assert j(3, 0) == "ok"
    assert j(1, 246) == "partial"          # 247 台失敗 246 台：舊程式標 ok
    assert j(246, 1) == "partial"          # 反過來也一樣，沒有「夠多成功就算成功」的門檻
    assert j(0, 5) == "failed"


def test_一台都沒試到是沒收到_不是成功():
    """審查 高2：成功 0、失敗 0 的輪不可記 ok（會被當成『最近一輪有資料』把稽核洗成 0）。"""
    j = collect_outcome.judge_run
    assert j(0, 0) == "empty"
    assert j(0, 0, not_tried=5) == "empty"        # 排了 5 台但一台都沒試到
    assert collect_outcome.RUN_LABEL["empty"] == "沒收到"
    assert "empty" not in collect_outcome.RUN_DATA_STATUSES
    assert not collect_outcome.run_has_data("empty")


def test_有沒試到的台_最多只收到一半():
    """審查 高1：盤中靜默窗中途停止，沒試到的台不能被忽略。"""
    j = collect_outcome.judge_run
    assert j(2, 0, not_tried=8) == "partial"
    assert j(2, 1, not_tried=7) == "partial"
    assert j(0, 3, not_tried=5) == "failed"       # 試過的都失敗：仍是失敗
    assert j(3, 0, not_tried=0) == "ok"


def test_摘要寫得出成功幾共幾():
    assert collect_outcome.run_summary(1, 246) == "成功 1／共 247"
    assert collect_outcome.run_summary(2, 1, 3, "略過") == "成功 2／共 3（另 3 台略過）"
    assert collect_outcome.run_summary(2, 0, not_tried=8) == "成功 2／共 2，另 8 台沒收到（盤中暫停）"
    t = collect_outcome.run_status_text("partial", 1, 246)
    assert "只收到一半" in t and "成功 1／共 247" in t and "246 台沒收到" in t
    assert collect_outcome.run_status_text("failed", 0, 5).startswith("失敗：成功 0／共 5")
    assert collect_outcome.run_status_text("ok", 3, 0) == "成功"


def test_run_view_舊紀錄ok卻有失敗_顯示推導成只收到一半且標籤與摘要一致():
    """審查 中5：不改寫歷史，顯示時推導。221 複本 run 1018（帳號，沒有 ok_count）與軟體 run 966（有 ok_count）。"""
    acc = collect_outcome.run_view({"status": "ok", "host_count": 247, "ok_count": None, "failed_count": 246})
    assert acc["status"] == "ok", "原始欄位原樣保留，不改寫"
    assert acc["status_effective"] == "partial" and acc["status_label"] == "只收到一半（舊紀錄）"
    assert "246 台沒收到" in acc["summary"] and not acc["summary"].startswith("只收到一半"), "狀態詞只出現在標籤，不在摘要重複"
    sw = collect_outcome.run_view({"status": "ok", "host_count": 247, "ok_count": 1, "failed_count": 246})
    assert sw["status_effective"] == "partial" and sw["status_label"] == "只收到一半（舊紀錄）"
    assert "成功 1／共 247" in sw["summary"] and sw["status_label"] != "成功"
    assert collect_outcome.run_view({"status": "ok", "host_count": 3, "ok_count": 3, "failed_count": 0})["status_label"] == "成功"


def test_run_view新紀錄_沒有ok_count不亂推_目標台數對不上要補說明():
    v = collect_outcome.run_view({"status": "ok", "host_count": 3, "ok_count": None, "failed_count": 0})
    assert v["summary"] is None and v["status_label"] == "成功"      # 沒記 ok_count 且沒失敗：不編 x／y
    v2 = collect_outcome.run_view({"status": "partial", "host_count": 5, "ok_count": 1, "failed_count": 1})
    assert v2["status_label"] == "只收到一半" and "成功 1／共 2" in v2["summary"]
    assert "目標 5 台，另 3 台略過或沒收到" in v2["summary"]          # 審查 中6
    v3 = collect_outcome.run_view({"status": "ok", "host_count": 247, "ok_count": 244, "failed_count": 0})
    assert "目標 247 台，另 3 台略過或沒收到" in v3["summary"]
    v4 = collect_outcome.run_view({"status": "empty", "host_count": 0, "ok_count": 0, "failed_count": 0})
    assert v4["status_effective"] == "empty" and v4["status_label"] == "沒收到"
    assert collect_outcome.run_view(None) is None


def test_有資料的狀態_成功與只收到一半都算_失敗與沒收到不算():
    assert collect_outcome.run_has_data("ok") and collect_outcome.run_has_data("partial")
    assert not collect_outcome.run_has_data("failed") and not collect_outcome.run_has_data("running")
    assert not collect_outcome.run_has_data("empty")
    assert not collect_outcome.run_has_data(None)


# ---------- 2. 三張 run 表：全成功／部分／全失敗 ----------

@pytest.mark.parametrize("kind", ["account", "service", "software"])
def test_全部成功_記成功(kind):
    fn, mk, table = KINDS[kind]
    with tempfile.TemporaryDirectory() as tmp:
        conn, ips = _conn(tmp, 3)
        try:
            r = fn(conn, runner=mk(set(ips)))
            assert r["status"] == "ok" and r["ok_count"] == 3
            row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (r["run_id"],)).fetchone()
            assert row["status"] == "ok" and row["ok_count"] == 3 and row["failed_count"] == 0
        finally:
            conn.close()


@pytest.mark.parametrize("kind", ["account", "service", "software"])
def test_有成功有失敗_記只收到一半並寫成功x共y(kind):
    fn, mk, table = KINDS[kind]
    with tempfile.TemporaryDirectory() as tmp:
        conn, ips = _conn(tmp, 5)
        try:
            r = fn(conn, runner=mk({ips[0]}))                    # 5 台只 1 台成功（4 台失敗）
            assert r["status"] == "partial", r
            assert r["summary"] == "成功 1／共 5"
            row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (r["run_id"],)).fetchone()
            assert row["status"] == "partial" and row["ok_count"] == 1 and row["failed_count"] == 4
            v = collect_outcome.run_view(row)
            assert v["status_label"] == "只收到一半" and "成功 1／共 5" in v["summary"]
            assert row["error"], "缺哪一部分的原因要留著"
        finally:
            conn.close()


@pytest.mark.parametrize("kind", ["account", "service", "software"])
def test_一台都沒成功_記失敗(kind):
    fn, mk, table = KINDS[kind]
    with tempfile.TemporaryDirectory() as tmp:
        conn, ips = _conn(tmp, 3)
        try:
            r = fn(conn, runner=mk(set()))
            assert r["status"] == "failed", r
            row = conn.execute(f"SELECT status, ok_count, failed_count FROM {table} WHERE id = ?",
                               (r["run_id"],)).fetchone()
            assert (row["status"], row["ok_count"], row["failed_count"]) == ("failed", 0, 3)
        finally:
            conn.close()


def test_整輪失敗只剩一台成功_重播247台失敗246台的縮小版():
    """舊語意：failed and not per_host 才算失敗 → 只要 1 台成功就整輪 ok。新語意不看比例。"""
    with tempfile.TemporaryDirectory() as tmp:
        conn, ips = _conn(tmp, 25)
        try:
            r = service_inventory.collect_services(conn, runner=_svc_runner({ips[0]}))
            assert (r["status"], r["ok_count"], len(r["failed"])) == ("partial", 1, 24)
            assert r["summary"] == "成功 1／共 25"
        finally:
            conn.close()


# ---------- 3. 讀 run 表的人：partial 有資料、failed 沒有 ----------

_PW_FAIL = ("root:x:0:0:root:/root:/bin/bash\nalice:x:1000:1000:Alice:/home/alice:/bin/bash\n"
            "bob:x:0:0:bob:/home/bob:/bin/bash\n")       # 多一個 uid=0 的 bob，保證有稽核發現


def _acct_runner_findings(good: set):
    def run(host, cmd):
        if host not in good:
            raise OSError("Connection timed out")
        if cmd.startswith("cat /etc/passwd"):
            return _PW_FAIL
        return ""
    return run


def _findings_in(conn, run_id):
    return conn.execute("SELECT COUNT(*) FROM account_finding WHERE run_id = ?", (run_id,)).fetchone()[0]


def test_讀端每台取最後一次成功的那一輪_失敗與沒收到不取():
    """審查 中4＋X26：行為斷言——只收到一半那輪成功的台取該輪，沒收到的台保留上一次成功；
    整輪失敗、一台都沒試到都不可改變數字。"""
    with tempfile.TemporaryDirectory() as tmp:
        conn, ips = _conn(tmp, 3)
        try:
            ok = account_inventory.collect_accounts(conn, runner=_acct_runner_findings(set(ips)))      # 3 台全成功
            n_ok = _findings_in(conn, ok["run_id"])
            part = account_inventory.collect_accounts(conn, runner=_acct_runner_findings({ips[0]}))    # 只 1 台成功
            n_part = _findings_in(conn, part["run_id"])
            assert (ok["status"], part["status"]) == ("ok", "partial")
            assert n_part > 0 and n_ok > n_part, "前提：完整輪的發現比只收到一半那輪多，突變才看得出差別"
            want = {(ips[0], part["run_id"]), (ips[1], ok["run_id"]), (ips[2], ok["run_id"])}
            fs = account_inventory.latest_findings(conn)
            assert {(f["ip"], f["run_id"]) for f in fs} == want and len(fs) == n_ok   # 三台各 n_ok/3 筆
            assert account_inventory.audit_summary(conn)["run"]["id"] == part["run_id"]
            assert account_inventory.audit_summary(conn)["run"]["status_label"] == "只收到一半"

            fail = account_inventory.collect_accounts(conn, runner=_acct_runner_findings(set()))        # 全失敗
            assert fail["status"] == "failed"
            fs = account_inventory.latest_findings(conn)
            assert {(f["ip"], f["run_id"]) for f in fs} == want and len(fs) == n_ok, "失敗那輪不取"

            # 審查 高2：一台都沒試到的輪（單台指定但不可收）不可把稽核洗成 0
            db.insert_hardware(conn, asset_serial="Z-9", hostname="nocollect", ip="203.0.113.250", collect_ok=0)
            conn.commit()
            empty = account_inventory.collect_accounts(conn, runner=_acct_runner_findings(set(ips)),
                                                       only_serial="Z-9", trigger="post_onboard")
            assert empty["status"] == "empty", empty
            row = conn.execute("SELECT status, host_count, ok_count FROM account_collect_runs WHERE id=?",
                               (empty["run_id"],)).fetchone()
            assert (row["status"], row["host_count"], row["ok_count"]) == ("empty", 0, 0)
            fs = account_inventory.latest_findings(conn)
            assert {(f["ip"], f["run_id"]) for f in fs} == want and len(fs) == n_ok, "沒收到那輪不取、發現不歸零"
            s = account_inventory.audit_summary(conn)
            assert s["run"]["id"] == part["run_id"] and s["has_data"] is not False
        finally:
            conn.close()


def test_舊的零目標輪_即使記成ok也不算有資料():
    """舊程式把『一台都沒試』記成 ok（host_count=0）；讀端不可把它當最近一輪。"""
    with tempfile.TemporaryDirectory() as tmp:
        conn, ips = _conn(tmp, 2)
        try:
            ok = account_inventory.collect_accounts(conn, runner=_acct_runner_findings(set(ips)))
            conn.execute("INSERT INTO account_collect_runs (trigger, status, host_count, failed_count, started_at) "
                         "VALUES ('post_onboard','ok',0,0,'2099-01-01 00:00:00')")
            conn.commit()
            assert account_inventory.audit_summary(conn)["run"]["id"] == ok["run_id"]
            assert {f["run_id"] for f in account_inventory.latest_findings(conn)} == {ok["run_id"]}
        finally:
            conn.close()


def test_月報帳號段跟帳號頁走同一個出口():
    """X26 起月報不自己挑輪次：直接用帳號頁那份（每台各取最後一次成功），不可再自己查 run 表或發現表。"""
    src = (BACKEND / "monthly_report.py").read_text(encoding="utf-8")
    assert "account_inventory.latest_findings(conn)" in src
    assert "account_collect_runs" not in src and "FROM account_finding" not in src


# ---------- 3b. 盤中靜默窗中途停止：沒試到的台不可被記成成功（審查 高1）----------

def _cp_allow_first(n):
    state = {"n": 0}

    def cp(conn, entry, require_context=True):
        state["n"] += 1
        return state["n"] <= n
    return cp


@pytest.mark.parametrize("kind", ["account", "service", "software"])
def test_靜默窗中途停止_不記成功_寫出另N台沒收到(kind, monkeypatch):
    import quiet_window

    fn, mk, table = KINDS[kind]
    with tempfile.TemporaryDirectory() as tmp:
        conn, ips = _conn(tmp, 10)
        try:
            monkeypatch.setattr(quiet_window, "checkpoint", _cp_allow_first(2))      # 前 2 台放行、第 3 台起進窗
            r = fn(conn, runner=mk(set(ips)))
            assert r["status"] == "partial", r
            assert r["not_tried"] == 8 and r["ok_count"] == 2
            u = "個位址" if kind == "account" else "台"       # 帳號收集的目標是不重複位址（同一個 IP 只收一次）
            assert r["summary"] == f"成功 2／共 2，另 8 {u}沒收到（盤中暫停）"
            row = conn.execute(f"SELECT status, host_count, ok_count, failed_count FROM {table} WHERE id=?",
                               (r["run_id"],)).fetchone()
            assert (row["status"], row["host_count"], row["ok_count"], row["failed_count"]) == ("partial", 10, 2, 0)
            v = collect_outcome.run_view(conn.execute(f"SELECT * FROM {table} WHERE id=?", (r["run_id"],)).fetchone(), unit=u)
            assert f"目標 10 {u}，另 8 {u}略過或沒收到" in v["summary"], "重開頁面也看得到，不只在收集當下"
        finally:
            conn.close()


def test_靜默窗一台都沒試到_記沒收到(monkeypatch):
    import quiet_window

    with tempfile.TemporaryDirectory() as tmp:
        conn, ips = _conn(tmp, 4)
        try:
            monkeypatch.setattr(quiet_window, "checkpoint", _cp_allow_first(0))
            r = service_inventory.collect_services(conn, runner=_svc_runner(set(ips)))
            assert r["status"] == "empty" and r["not_tried"] == 4
        finally:
            conn.close()


# ---------- 4. 規格收集：必要欄位全空不記成功、不覆蓋舊資料 ----------

def _spec_runner_for(good_ips: set):
    def make(ip, *a, **k):
        def run(host, cmd):
            if host in good_ips:
                if "lscpu" in cmd:
                    return LSCPU
                if "meminfo" in cmd:
                    return MEMINFO
            return ""
        return run
    return make


def test_全空輸出時_spec_json仍有內容_但不算收到():
    """這就是 X03 的成因：spec_json 一定有東西，被當成證據。"""
    res = hsc.collect(lambda h, c: "", "203.0.113.101", "linux")
    assert res["spec_json"], "前提：全空輸出時 spec_json 仍有說明文字（raid_hw_detail 等）"
    assert hsc._any_spec(res) is False
    assert collect_outcome.spec_has_required(res) is False
    good = hsc.collect(lambda h, c: LSCPU if "lscpu" in c else (MEMINFO if "meminfo" in c else ""),
                       "203.0.113.101", "linux")
    assert hsc._any_spec(good) is True


def test_AIX全空也不算收到():
    res = hsc.collect(lambda h, c: "", "203.0.113.101", "aix")
    assert hsc._any_spec(res) is False


def test_空規格不記成功也不覆蓋舊值(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        conn, ips = _conn(tmp, 3)
        try:
            # 第 2、3 台已經有舊規格
            for i in (2, 3):
                conn.execute(
                    "INSERT INTO host_spec (asset_serial, ip, platform, cpu, cores, mem_mb, collected_at) "
                    "VALUES (?,?,?,?,?,?,'2026-12-01 10:00:00')",
                    (f"A-{i}", ips[i - 1], "linux", "OLD CPU", "8", 16384))
            conn.commit()
            monkeypatch.setattr(manage_state, "_runner_for", _spec_runner_for({ips[0], ips[1]}))   # 第 3 台輸出全空
            r = hsc.run_collection(conn, trigger="manual")
            assert (r["total"], r["ok"], r["failed"]) == (3, 2, 1)
            assert r["status"] == "partial" and r["summary"].startswith("成功 2／共 3")
            bad = conn.execute("SELECT cpu, cores, mem_mb, collected_at FROM host_spec WHERE asset_serial='A-3'").fetchone()
            assert (bad["cpu"], bad["cores"], bad["mem_mb"], bad["collected_at"]) == (
                "OLD CPU", "8", 16384, "2026-12-01 10:00:00"), "整台失敗不可蓋掉舊規格"
            assert "一個硬體欄位都沒收到" in r["fail_detail"][0]["error"]
            good = conn.execute("SELECT cpu, mem_mb FROM host_spec WHERE asset_serial='A-2'").fetchone()
            assert good["cpu"].startswith("Intel") and good["mem_mb"] == round(32865432 / 1024)
            # 新的一台（沒有舊列）全空：不產生空殼
            conn.execute("DELETE FROM host_spec WHERE asset_serial='A-3'")
            conn.commit()
            hsc.run_collection(conn, trigger="manual")
            assert conn.execute("SELECT COUNT(*) FROM host_spec WHERE asset_serial='A-3'").fetchone()[0] == 0
        finally:
            conn.close()


def test_規格收集靜默窗中途停止_不記成功(monkeypatch):
    import quiet_window

    with tempfile.TemporaryDirectory() as tmp:
        conn, ips = _conn(tmp, 6)
        try:
            monkeypatch.setattr(manage_state, "_runner_for", _spec_runner_for(set(ips)))
            monkeypatch.setattr(quiet_window, "checkpoint", _cp_allow_first(2))
            r = hsc.run_collection(conn, trigger="schedule")
            assert (r["ok"], r["failed"], r["not_tried"]) == (2, 0, 4)
            assert r["status"] == "partial" and r["summary"] == "成功 2／共 2，另 4 台沒收到（盤中暫停）"
        finally:
            conn.close()


# ---------- 5. 守門：不准再有第二份「這輪成功嗎」的判斷 ----------

_OLD_RULE = re.compile(r'status\s*=\s*"failed"\s+if\s+failed\s+and\s+not\s+per_host\s+else\s+"ok"')
#: 讀 *_collect_runs 卻自己比對 status 的各種寫法：= 'ok'、== 'ok'、IN ('ok')、in ("ok",)、f-string 拼接、LIKE 'ok'
_RUN_TABLE = re.compile(r"(account|service|software)_collect_runs")
_STATUS_OK = re.compile(r"""status\s*(=|==|IN|in|LIKE|like|is)\s*\(?\s*['"]ok['"](?!\s*,\s*['"]partial)""", re.I)
_FINDINGS_FILES = ("account_inventory.py", "monthly_report.py")


def _raw_ok_reads(src: str) -> list[str]:
    """回傳『同一段 SQL 裡出現 collect_runs 與 status ok 比對』的片段（UPDATE ... SET status = ? 不算）。"""
    hits = []
    for m in _RUN_TABLE.finditer(src):
        chunk = src[m.start(): m.start() + 260]
        for line in chunk.split("\n")[:4]:
            if _STATUS_OK.search(line) and "SET" not in line.upper().split("STATUS")[0][-8:]:
                hits.append(line.strip()[:120])
    return hits


def test_守門自己的偵測器抓得到各種寫法():
    for bad in ("SELECT id FROM account_collect_runs WHERE status = 'ok' ORDER BY id",
                "SELECT id FROM account_collect_runs WHERE status IN ('ok') ORDER BY id",
                'SELECT * FROM service_collect_runs WHERE status in ("ok",) LIMIT 1',
                "SELECT 1 FROM software_collect_runs WHERE status=='ok'",
                "SELECT id FROM account_collect_runs\n WHERE status LIKE 'ok'"):
        assert _raw_ok_reads(bad), bad
    for good in ("UPDATE account_collect_runs SET status = ?, host_count = ? WHERE id = ?",
                 "SELECT id FROM account_collect_runs WHERE {collect_outcome.RUN_DATA_SQL}",
                 "SELECT id FROM account_collect_runs WHERE status IN ('ok','partial') AND host_count>0"):
        assert not _raw_ok_reads(good), good


def test_守門_後端不得再寫舊的整輪判斷或直接比對status_ok():
    bad = []
    for f in sorted(BACKEND.glob("*.py")) + sorted((BACKEND / "routers").glob("*.py")):
        if f.name == "collect_outcome.py":
            continue
        src = f.read_text(encoding="utf-8", errors="ignore")
        if _OLD_RULE.search(src):
            bad.append(f"{f.name}: 舊的『有一台成功整輪就 ok』判斷")
        for h in _raw_ok_reads(src):
            bad.append(f"{f.name}: 直接比對 collect_runs 的 status ok（要用 collect_outcome.RUN_DATA_SQL）：{h}")
    assert not bad, bad


def test_守門_三個盤點的狀態都走judge_run():
    for name in ("account_inventory", "service_inventory", "software_inventory"):
        src = (BACKEND / f"{name}.py").read_text(encoding="utf-8")
        assert re.search(r"collect_outcome\.judge_run\(len\(per_host\), len\(failed\), not_tried\)", src), name


# ---------- 6. 欄位遷移：舊 DB 補 ok_count、舊列不改寫 ----------

def test_舊資料庫補ok_count_舊列留空():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "old.db"
        db.init_db(p)
        c = db.get_connection(p)
        try:
            # 把兩張表做成「舊版形狀」（沒有 ok_count），模擬 221 上線前的資料庫
            for t in ("account_collect_runs", "service_collect_runs"):
                c.execute(f"DROP TABLE {t}")
                c.execute(f"CREATE TABLE {t} (id INTEGER PRIMARY KEY AUTOINCREMENT, status TEXT, "
                          "host_count INTEGER, failed_count INTEGER)")
                c.execute(f"INSERT INTO {t} (status, host_count, failed_count) VALUES ('ok', 247, 246)")
            c.commit()
            db._migrate(c)
            for t in ("account_collect_runs", "service_collect_runs"):
                cols = {r[1] for r in c.execute(f"PRAGMA table_info({t})")}
                assert "ok_count" in cols
                row = c.execute(f"SELECT status, ok_count FROM {t}").fetchone()
                assert row["status"] == "ok" and row["ok_count"] is None, "歷史列不改寫、不亂推"
            db._migrate(c)       # 再跑一次不爆（冪等）
        finally:
            c.close()


def test_U152_帳號收集這條路的說明文字單位是個位址_不出現台沒收到():
    """帳號收集目標是不重複位址；7.2 同一行前面寫「嘗試 N 個位址」，後面不可以又寫「台沒收到」。服務／軟體維持「台」。"""
    row = {"status": "ok", "host_count": 247, "ok_count": 1, "failed_count": 246}
    acc = collect_outcome.run_view(row, unit="個位址")
    assert "246 個位址沒收到" in acc["summary"] and "台" not in acc["summary"], acc["summary"]
    assert collect_outcome.run_view(row)["summary"].count("台沒收到") == 1          # 預設單位不變（服務、軟體）
    assert "台" not in collect_outcome.run_view({"status": "ok", "host_count": 5, "ok_count": None, "failed_count": 3},
                                               unit="個位址")["summary"]
    assert "台" not in collect_outcome.run_summary(2, 0, 1, "略過", 8, unit="個位址")
    # 端到端：7.2 讀到的 audit_summary.run（AccountOps 那一行直接用它）
    with tempfile.TemporaryDirectory() as tmp:
        conn, ips = _conn(tmp, 2)
        try:
            account_inventory.collect_accounts(conn, runner=_acct_runner_findings(set(ips)))
            conn.execute("UPDATE account_collect_runs SET status='partial', ok_count=1, failed_count=1, host_count=2")
            conn.commit()
            run = account_inventory.audit_summary(conn)["run"]
            assert run["summary"] == "成功 1／共 2，1 個位址沒收到" and "台" not in run["summary"], run["summary"]
        finally:
            conn.close()
