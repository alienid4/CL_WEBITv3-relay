"""X26（W-U151-1）：帳號稽核的數字＝每台各取最後一次「成功收到帳號」的那一輪。

以前取「最近一輪有資料的」那一輪：納管完成後的自動收集只收一台也算一輪，
剛納管一台，稽核卡片就只剩那一台，稽核人員會以為其他主機都沒問題。
"""
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import account_inventory  # noqa: E402
import db  # noqa: E402
import monthly_report  # noqa: E402
import onboard_eligibility  # noqa: E402

_FRESH = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

# 有問題的樣子：多一個 UID 0 的非 root 帳號（A2，高風險不合規）
_PASSWD_ROOT = "root:x:0:0:root:/root:/bin/bash\n"
_PASSWD_DIRTY = _PASSWD_ROOT + "backdoor:x:0:0::/root:/bin/bash\n"
# 修好之後：只剩 root，且密碼狀態／sudo／金鑰都收得到 → 那一輪 0 筆發現
_SHADOW = ("ACCT root :: root LK 2026-12-01 0 90 7 -1 :: "
           "Last password change : Dec 01, 2026|Maximum number of days between password change : 90|\n")
_SUDOERS = "root ALL=(ALL) ALL\n"
_KEYS = "KEYS root 0\n"


@pytest.fixture(autouse=True)
def _no_vmware_lookup(monkeypatch):
    """指定單台收集會先做 VMware 判斷（含名稱反解）；測試主機沒有 DNS，固定當成不是。"""
    monkeypatch.setattr(onboard_eligibility, "vmware_connect_refusal", lambda *a, **k: None)


class Fleet:
    """n 台已納管 Linux 主機（10.99.0.101 起，序號 A-1…）。dirty＝有問題帳號；down＝連不上。"""

    def __init__(self, tmp, n):
        p = Path(tmp) / "t.db"
        db.init_db(p)
        self.conn = db.get_connection(p)
        self.ips = []
        for i in range(1, n + 1):
            ip = f"10.99.0.{100 + i}"
            db.insert_hardware(self.conn, asset_serial=f"A-{i}", hostname=f"app{i}", ip=ip,
                               collect_ok=1, collect_checked_at=_FRESH)
            self.conn.execute("INSERT INTO scan_history (ip, scan_ok, open_ports, scan_time) "
                              "VALUES (?,1,'22','2026-07-21 10:00:00')", (ip,))
            self.ips.append(ip)
        self.conn.commit()
        self.dirty = set(self.ips)
        self.down = set()

    def run(self, host, cmd):
        if host in self.down:
            raise OSError("Connection timed out")
        if "account-facts" in cmd:
            return ""
        if "passwd -S" in cmd:
            return _SHADOW
        if "KEYS" in cmd:
            return _KEYS
        if "sudo -n cat /etc/sudoers" in cmd:
            return _SUDOERS
        if cmd.startswith("cat /etc/passwd"):
            return _PASSWD_DIRTY if host in self.dirty else _PASSWD_ROOT
        return ""

    def collect(self, serial=None):
        trigger = "post_onboard" if serial else "schedule"
        return account_inventory.collect_accounts(
            self.conn, runner=self.run, only_serial=serial, trigger=trigger)

    def fails(self):
        """高風險不合規落在哪些位址（排序後）。"""
        return sorted(f["ip"] for f in account_inventory.latest_findings(self.conn)
                      if f["verdict"] == "fail" and f["severity"] == "high")

    def summary(self):
        return account_inventory.audit_summary(self.conn)


@pytest.fixture
def make():
    made = []
    with tempfile.TemporaryDirectory() as tmp:
        def _make(n):
            f = Fleet(tmp, n)
            made.append(f)
            return f
        try:
            yield _make
        finally:
            for f in made:
                f.conn.close()


def test_單台納管收集_不可以蓋掉其他主機(make):
    f = make(2)
    a, b = f.ips
    f.collect()
    assert f.fails() == [a, b]
    res = f.collect("A-1")                       # 納管完成後的自動收集：只收一台
    assert res["ok_count"] == 1, res
    assert f.fails() == [a, b]
    s = f.summary()
    assert s["fail_high"] == 2
    assert (s["covered_machines"], s["target_machines"]) == (2, 2)
    assert (s["host_count"], s["failed_count"]) == (2, 0)


def test_修好之後那一輪零筆發現_舊發現要消失(make):
    f = make(2)
    a, b = f.ips
    f.collect()
    f.dirty.discard(a)
    res = f.collect("A-1")
    assert res["findings"] == 0, res             # 前提：這一輪 A 真的一筆都沒有
    assert [x["ip"] for x in account_inventory.latest_findings(f.conn) if x["ip"] == a] == []
    assert f.fails() == [b]
    assert f.summary()["covered_machines"] == 2  # 乾淨也算涵蓋


def test_失敗的嘗試_不可以蓋掉上一次成功的結果(make):
    f = make(2)
    a, b = f.ips
    f.collect()
    f.down.add(b)
    f.collect()
    assert f.fails() == [a, b]
    s = f.summary()
    assert (s["covered_machines"], s["target_machines"]) == (2, 2)
    assert (s["host_count"], s["failed_count"]) == (2, 1)
    assert "timed out" in s["run_error"]
    f.collect("A-1")                             # 之後的單台輪不可以把「B 沒收到」蓋掉
    assert f.summary()["failed_count"] == 1
    f.down.discard(b)
    f.collect()
    assert (f.summary()["failed_count"], f.summary()["run_error"]) == (0, None)


def test_退役_排除_不在可收集清單的主機_不留在數字裡(make):
    f = make(4)
    a, b, c, d = f.ips
    f.collect()
    assert f.summary()["fail_high"] == 4
    f.conn.execute("UPDATE hardware SET asset_status = '報廢' WHERE ip = ?", (b,))
    f.conn.execute("UPDATE hardware SET collect_ok = 0 WHERE ip = ?", (d,))
    f.conn.commit()
    account_inventory.set_host_excluded(f.conn, "A-3", True)
    assert f.fails() == [a]
    s = f.summary()
    assert s["fail_high"] == 1
    assert (s["covered_machines"], s["target_machines"], s["host_count"]) == (1, 1, 1)


def test_排除後納回_收到之前不可以顯示成收過(make):
    f = make(2)
    a, b = f.ips
    f.collect()
    account_inventory.set_host_excluded(f.conn, "A-2", True)
    account_inventory.set_host_excluded(f.conn, "A-2", False)
    s = f.summary()
    assert (s["covered_machines"], s["target_machines"]) == (1, 2)


def test_卡片等於下鑽_月報同一份(make):
    f = make(3)
    f.collect()
    f.dirty.discard(f.ips[2])
    f.collect("A-3")
    s = f.summary()
    rows = account_inventory.latest_findings(f.conn)
    for sev in ("high", "medium"):
        assert s[f"fail_{sev}"] == len([x for x in account_inventory.latest_findings(f.conn, severity=sev)
                                        if x["verdict"] == "fail"])
    assert s["unknown"] == len([x for x in rows if x["verdict"] == "unknown"])
    data = {x["name"]: x for x in monthly_report.collect(f.conn)["sections"]}["帳號稽核 / 合規"]["data"]
    assert data["稽核結果分佈"].get("fail", 0) == s["fail_high"] + s["fail_medium"] + s["fail_low"]
    assert data["稽核結果分佈"].get("unknown", 0) == s["unknown"]
    assert (data["涵蓋主機數"], data["目標主機數"]) == (3, 3)
    assert len(data["未通過的發現（最多 300 筆）"]) == data["稽核結果分佈"].get("fail", 0)


# ---------- 升版前的舊資料（沒有逐台紀錄） ----------

def _run(conn, run_id, trigger, started, finished, hosts=2):
    conn.execute("INSERT INTO account_collect_runs (id, trigger, status, host_count, failed_count, "
                 "started_at, finished_at) VALUES (?,?,?,?,0,?,?)",
                 (run_id, trigger, "ok" if finished else "running", hosts, started, finished))


def _finding(conn, run_id, ip, serial, at, detail="UID=0（等同 root）", verdict="fail"):
    conn.execute("INSERT INTO account_finding (run_id, ip, asset_serial, username, rule_id, label, severity, "
                 "verdict, detail, created_at) VALUES (?,?,?,'backdoor','A2','x','high',?,?,?)",
                 (run_id, ip, serial, verdict, detail, at))


def _account(conn, ip, serial, last_seen):
    conn.execute("DELETE FROM host_account WHERE ip = ?", (ip,))
    conn.execute("INSERT INTO host_account (ip, asset_serial, username, uid, kind, first_seen, last_seen) "
                 "VALUES (?,?,'root',0,'default',?,?)", (ip, serial, last_seen, last_seen))


def _old_data(f):
    a, b = f.ips
    c = f.conn
    _run(c, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00")
    _finding(c, 1, a, "A-1", "2026-12-01 01:01:00")
    _finding(c, 1, b, "A-2", "2026-12-01 01:02:00", detail="取不到密碼狀態（需 root）", verdict="unknown")
    _account(c, a, "A-1", "2026-12-01 01:01:00")
    _account(c, b, "A-2", "2026-12-01 01:02:00")
    c.commit()


def test_舊資料_單台輪之後其他主機仍在(make):
    f = make(2)
    a, b = f.ips
    _old_data(f)
    _run(f.conn, 2, "post_onboard", "2026-12-02 09:00:00", "2026-12-02 09:01:00", hosts=1)
    _finding(f.conn, 2, a, "A-1", "2026-12-02 09:00:30")
    _account(f.conn, a, "A-1", "2026-12-02 09:00:30")
    f.conn.commit()
    got = {(x["ip"], x["run_id"]) for x in account_inventory.latest_findings(f.conn)}
    assert got == {(a, 2), (b, 1)}
    s = f.summary()
    assert (s["covered_machines"], s["target_machines"], s["failed_count"]) == (2, 2, 0)
    assert s["covered_from"] == "2026-12-01 01:02:00"
    assert s["covered_to"] == "2026-12-02 09:00:30"
    assert s["hosts_needing_root"] == 1


def test_舊資料_之後成功收到且零筆發現_舊發現要消失(make):
    f = make(2)
    a, b = f.ips
    _old_data(f)
    _run(f.conn, 2, "post_onboard", "2026-12-02 09:00:00", "2026-12-02 09:01:00", hosts=1)
    _account(f.conn, a, "A-1", "2026-12-02 09:00:30")     # 成功收到、沒有任何發現
    f.conn.commit()
    assert [x["ip"] for x in account_inventory.latest_findings(f.conn)] == [b]
    assert f.summary()["covered_machines"] == 2


def test_舊資料_中途被砍掉的輪_不可以當成修好了(make):
    f = make(2)
    a, b = f.ips
    _old_data(f)
    _run(f.conn, 2, "schedule", "2026-12-02 09:00:00", None)
    _account(f.conn, a, "A-1", "2026-12-02 09:00:30")     # 帳號寫進去了，發現還沒寫就中斷
    f.conn.commit()
    assert sorted(x["ip"] for x in account_inventory.latest_findings(f.conn)) == [a, b]


def test_舊資料_最近一次排程輪沒收到的主機_要算出來(make):
    f = make(2)
    a, b = f.ips
    _old_data(f)
    _run(f.conn, 2, "schedule", "2026-12-03 01:00:00", "2026-12-03 01:30:00")
    _finding(f.conn, 2, a, "A-1", "2026-12-03 01:01:00")
    _account(f.conn, a, "A-1", "2026-12-03 01:01:00")
    f.conn.commit()
    s = f.summary()
    assert (s["host_count"], s["failed_count"]) == (2, 1)
    assert sorted(x["ip"] for x in account_inventory.latest_findings(f.conn)) == [a, b]


def test_升版前的庫沒有逐台紀錄表_讀得出來(make):
    f = make(2)
    _old_data(f)
    f.conn.execute("DROP TABLE IF EXISTS account_collect_host")
    f.conn.commit()
    assert len(account_inventory.latest_findings(f.conn)) == 2
    assert f.summary()["covered_machines"] == 2


# ================================ 獨立審查第 1 輪（W-U151-3） ================================

import host_release  # noqa: E402
import lifecycle  # noqa: E402
import quiet_window  # noqa: E402
import verify_numbers as vn  # noqa: E402
import vip_view  # noqa: E402


def _add(f, serial, hostname, ip):
    db.insert_hardware(f.conn, asset_serial=serial, hostname=hostname, ip=ip, collect_ok=1, collect_checked_at=_FRESH)
    f.conn.commit()


def _ips(f):
    return sorted({x["ip"] for x in account_inventory.latest_findings(f.conn)})


def _reassign(f, ip):
    """A-1 換到別的位址，原位址登記給另一台新機器。"""
    f.conn.execute("UPDATE hardware SET ip = '10.99.0.250' WHERE asset_serial = 'A-1'")
    _add(f, "N-7", "newbox", ip)


# ---------- M1：位址換主人、登記退役 ----------

def test_位址換給另一台_舊機器的發現不算到新機器(make):
    f = make(2)
    a, b = f.ips
    f.collect()
    _reassign(f, a)
    assert _ips(f) == [b]
    s = f.summary()
    assert (s["covered_machines"], s["target_machines"], s["failed_count"]) == (1, 3, 0)
    f.down = {a, "10.99.0.250"}                  # 新機器從沒收成功
    f.collect()
    assert _ips(f) == [b]
    s = f.summary()
    assert (s["covered_machines"], s["host_count"], s["failed_count"]) == (1, 3, 2)


def test_舊資料_位址換給另一台_舊發現不算(make):
    f = make(2)
    a, b = f.ips
    _old_data(f)
    _reassign(f, a)
    assert _ips(f) == [b]
    assert f.summary()["covered_machines"] == 1


def _born(f, serial, at):
    """登記建立時間（測試要分得出「收集當時就有」跟「收集之後才出現」，同一秒建立分不出來）。"""
    f.conn.execute("UPDATE hardware SET created_at = ? WHERE asset_serial = ?", (at, serial))
    f.conn.commit()


def _retire(f, serial):
    f.conn.execute("UPDATE hardware SET asset_status = '報廢' WHERE asset_serial = ?", (serial,))
    f.conn.commit()


def _covered(f):
    s = f.summary()
    return (s["covered_machines"], s["target_machines"])


@pytest.mark.parametrize("legacy", [False, True])
def test_掛在退役登記_同名現役那台算收過(make, legacy):
    f = make(2)
    a, b = f.ips
    _add(f, "A-9", "app1", a)
    _born(f, "A-9", "2000-01-01 00:00:00")          # 收集當時現役那筆就在
    _old_data(f) if legacy else f.collect()
    _retire(f, "A-1")
    assert _ips(f) == [a, b]
    assert _covered(f) == (2, 2)


@pytest.mark.parametrize("legacy", [False, True])
def test_掛在退役登記_收集當時同位址已有現役登記_算現役那台(make, legacy):
    f = make(2)
    a, b = f.ips
    _add(f, "DYN-1", "newbox", a)
    _born(f, "DYN-1", "2000-01-01 00:00:00")
    _old_data(f) if legacy else f.collect()          # 兩筆都現役：代表是 CIA 正本 A-1
    _retire(f, "A-1")
    assert _ips(f) == [a, b]
    assert _covered(f) == (2, 2)


@pytest.mark.parametrize("legacy", [False, True])
def test_掛在退役登記_現役登記在收集之後才出現_當沒收過(make, legacy):
    f = make(2)
    a, b = f.ips
    _old_data(f) if legacy else f.collect()
    _retire(f, "A-1")
    _add(f, "A-9", "newbox", a)
    _born(f, "A-9", "2999-01-01 00:00:00")
    assert _ips(f) == [b]
    assert _covered(f) == (1, 2)


@pytest.mark.parametrize("legacy", [False, True])
def test_併號後舊序號不存在_結果保留(make, legacy):
    f = make(2)
    a, b = f.ips
    # 先是掃描空殼 DYN-1（沒有主機名），收過之後併到 CIA 正本 A-1
    f.conn.execute("DELETE FROM hardware WHERE asset_serial = 'A-1'")
    _add(f, "DYN-1", None, a)
    if legacy:
        _old_data(f)
        f.conn.execute("UPDATE account_finding SET asset_serial = 'DYN-1' WHERE ip = ?", (a,))
        f.conn.commit()
    else:
        f.collect()
    _add(f, "A-1", "app1", a)
    done, why = lifecycle.archive_merged(f.conn, "DYN-1", "A-1", None, "測試併號")
    f.conn.commit()
    assert done, why
    assert _ips(f) == [a, b]
    assert f.summary()["covered_machines"] == 2


@pytest.mark.parametrize("legacy", [False, True])
def test_改主機名_結果保留(make, legacy):
    f = make(2)
    a, b = f.ips
    _old_data(f) if legacy else f.collect()
    f.conn.execute("UPDATE hardware SET hostname = 'renamed1' WHERE asset_serial = 'A-1'")
    f.conn.commit()
    assert _ips(f) == [a, b]


@pytest.mark.parametrize("legacy", [False, True])
def test_舊紀錄沒有序號_結果保留(make, legacy):
    f = make(2)
    a, b = f.ips
    if legacy:
        _old_data(f)
        f.conn.execute("UPDATE host_account SET asset_serial = NULL")
    else:
        f.collect()
        f.conn.execute("UPDATE account_collect_host SET asset_serial = NULL")
    f.conn.execute("UPDATE account_finding SET asset_serial = NULL")
    f.conn.commit()
    assert _ips(f) == [a, b]


# ---------- M2：沒試過／略過／納回／暫停，不是「收不到資料」 ----------

def test_從沒試過也沒成功過的主機_不算收不到(make):
    f = make(2)
    a, b = f.ips
    _old_data(f)
    _run(f.conn, 2, "schedule", "2026-12-03 01:00:00", "2026-12-03 01:30:00")
    _finding(f.conn, 2, a, "A-1", "2026-12-03 01:01:00")
    _account(f.conn, a, "A-1", "2026-12-03 01:01:00")
    _add(f, "C-1", "app3", "10.99.0.103")
    s = f.summary()
    assert (s["target_machines"], s["host_count"], s["failed_count"]) == (3, 2, 1)


def test_平台不支援被略過_不算收不到(make, monkeypatch):
    f = make(3)
    skip = f.ips[2]
    monkeypatch.setattr(account_inventory, "_platform_for",
                        lambda conn, ip, serial=None: "network" if ip == skip else "linux")
    res = f.collect()
    assert [x["ip"] for x in res["skipped"]] == [skip]
    s = f.summary()
    assert (s["target_machines"], s["host_count"], s["failed_count"]) == (3, 2, 0)


def test_排除後納回還沒收_不算收不到(make):
    f = make(2)
    f.collect()
    account_inventory.set_host_excluded(f.conn, "A-2", True)
    account_inventory.set_host_excluded(f.conn, "A-2", False)
    s = f.summary()
    assert (s["target_machines"], s["host_count"], s["failed_count"]) == (2, 1, 0)


def test_盤中暫停沒輪到_不算收不到(make, monkeypatch):
    f = make(3)
    seen = []
    monkeypatch.setattr(quiet_window, "checkpoint", lambda conn, job, *a, **k: not seen.append(job) and len(seen) <= 1)
    res = f.collect()
    assert res["not_tried"] == 2, res
    s = f.summary()
    assert (s["target_machines"], s["host_count"], s["failed_count"]) == (3, 1, 0)


def test_舊資料_被暫停中斷的整批輪_不可拿來推導沒收到(make):
    f = make(2)
    a, b = f.ips
    _old_data(f)
    _run(f.conn, 2, "schedule", "2026-12-03 01:00:00", "2026-12-03 01:30:00")
    _finding(f.conn, 2, a, "A-1", "2026-12-03 01:01:00")
    _account(f.conn, a, "A-1", "2026-12-03 01:01:00")
    quiet_window._ensure_log(f.conn)
    f.conn.execute("INSERT INTO quiet_window_log (day, entry, kind, first_at, last_at, count, detail) VALUES "
                   "('2026-12-03','scan_post_accounts','deferred','2026-12-03 01:05:00','2026-12-03 01:05:00',1,'t')")
    f.conn.commit()
    assert f.summary()["failed_count"] == 0


# ---------- M6：釋放重複序號前後，數字一致 ----------

def _release(conn, serial):
    for key, members in vip_view.duplicate_candidate_groups(conn):
        if serial in [m["asset_serial"] for m in members]:
            p = host_release.preview(conn, key, [serial])
            assert not p["blocked"], p["blockers"]
            return host_release.release(conn, key, [serial], actor="t", confirm="釋放", fingerprint=p["fingerprint"])
    raise AssertionError("不是重複登記")


def _numbers(f):
    s = f.summary()
    return (_ips(f), s["fail_high"], s["fail_medium"], s["unknown"], s["covered_machines"], s["target_machines"])


def test_釋放重複序號_已修好的舊發現不可復活(make):
    f = make(1)
    a = f.ips[0]
    f.collect()
    _add(f, "DYN-1", "app1", a)
    f.dirty.clear()
    f.collect("DYN-1")
    before = _numbers(f)
    assert before[0] == []
    _release(f.conn, "DYN-1")
    assert _numbers(f) == before


def test_釋放重複序號_那個序號收到的發現不可以跟著消失(make):
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "app1", a)
    f.collect("DYN-1")
    before = _numbers(f)
    assert before[0] == [a]
    r = _release(f.conn, "DYN-1")
    assert _numbers(f) == before
    host_release.restore(f.conn, r["audit_ids"][0], actor="t")
    assert _numbers(f) == before


@pytest.mark.parametrize("clean", [True, False])
def test_舊資料_釋放重複序號_前後一致(make, clean):
    f = make(1)
    a = f.ips[0]
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00", hosts=1)
    _finding(f.conn, 1, a, "A-1", "2026-12-01 01:01:00")
    _account(f.conn, a, "A-1", "2026-12-01 01:01:00")
    _add(f, "DYN-1", "app1", a)
    _run(f.conn, 2, "post_onboard", "2026-12-02 09:00:00", "2026-12-02 09:01:00", hosts=1)
    if not clean:
        _finding(f.conn, 2, a, "DYN-1", "2026-12-02 09:00:30")
    _account(f.conn, a, "DYN-1", "2026-12-02 09:00:30")
    f.conn.commit()
    before = _numbers(f)
    assert before[0] == ([] if clean else [a])
    r = _release(f.conn, "DYN-1")
    assert _numbers(f) == before
    host_release.restore(f.conn, r["audit_ids"][0], actor="t")
    assert _numbers(f) == before


# ---------- M3：verify_numbers 要抓得到原本那個錯，且合法情況不可誤紅 ----------

def _verify(conn) -> int:
    before = vn.FAILS
    vn.check_account_latest_per_host(conn)
    got, vn.FAILS = vn.FAILS - before, before
    return got


def _latest_round_only(conn, severity=None, rule_id=None):
    """原本那個錯：只取最近一輪有資料的。"""
    rid = conn.execute("SELECT id FROM account_collect_runs WHERE status IN ('ok','partial') "
                       "ORDER BY id DESC LIMIT 1").fetchone()[0]
    return [dict(r) for r in conn.execute("SELECT * FROM account_finding WHERE run_id = ?", (rid,))
            if (not severity or r["severity"] == severity) and (not rule_id or r["rule_id"] == rule_id)]


@pytest.mark.parametrize("dirty_hosts", [1, 3])
def test_守門_改回只取最近一輪要紅(make, monkeypatch, dirty_hosts):
    f = make(3)
    f.dirty = set(f.ips[:dirty_hosts])
    f.collect()
    f.collect("A-3")
    assert _verify(f.conn) == 0
    monkeypatch.setattr(account_inventory, "latest_findings", _latest_round_only)
    assert _verify(f.conn) > 0


def test_守門_發現掛在別台登記要紅(make, monkeypatch):
    f = make(2)
    a = f.ips[0]
    f.collect()
    _reassign(f, a)
    assert _verify(f.conn) == 0
    stale = [dict(r) for r in f.conn.execute("SELECT * FROM account_finding")]
    monkeypatch.setattr(account_inventory, "latest_findings",
                        lambda conn, severity=None, rule_id=None: [x for x in stale
                                                                   if not severity or x["severity"] == severity])
    assert _verify(f.conn) > 0


def test_守門_合法情況不可誤紅(make):
    f = make(5)
    a, b, c, d, e = f.ips
    f.collect()
    f.conn.execute("UPDATE hardware SET asset_status = '報廢' WHERE ip = ?", (b,))
    f.conn.execute("UPDATE hardware SET collect_ok = 0 WHERE ip = ?", (c,))
    f.conn.commit()
    account_inventory.set_host_excluded(f.conn, "A-4", True)
    f.down.add(e)
    f.dirty.discard(a)
    f.collect()
    assert _verify(f.conn) == 0


@pytest.mark.parametrize("drop_table", [False, True])
def test_守門_舊資料與舊庫不可誤紅(make, drop_table):
    f = make(3)
    a, b, c = f.ips
    _old_data_first_two = _old_data
    f.ips = [a, b]
    _old_data_first_two(f)
    _run(f.conn, 2, "post_onboard", "2026-12-02 09:00:00", "2026-12-02 09:01:00", hosts=1)
    _account(f.conn, a, "A-1", "2026-12-02 09:00:30")          # a 之後收到且乾淨
    if drop_table:
        f.conn.execute("DROP TABLE IF EXISTS account_collect_host")
    f.conn.commit()
    assert _verify(f.conn) == 0


# ---------- 低風險 ①：Windows 的逐台紀錄 ----------

def test_Windows成功與失敗都記逐台紀錄(make, monkeypatch):
    f = make(2)
    a, b = f.ips
    monkeypatch.setattr(account_inventory, "_platform_for", lambda conn, ip, serial=None: "windows")

    def fake(conn, ip, serial, failed):
        if ip == b:
            failed.append({"asset_serial": serial, "ip": ip, "error": "WinRM 連不上"})
            return None
        return {"accounts": [], "errors": []}

    monkeypatch.setattr(account_inventory, "_collect_windows_accounts", fake)
    account_inventory.collect_accounts(f.conn, trigger="schedule")
    rows = [tuple(r) for r in f.conn.execute("SELECT ip, ok, error FROM account_collect_host ORDER BY ip")]
    assert rows == [(a, 1, None), (b, 0, "WinRM 連不上")]
    s = f.summary()
    assert (s["covered_machines"], s["failed_count"]) == (1, 1)


# ================================ 獨立審查第 2 輪（W-U151-5） ================================

import _app_shared  # noqa: E402
import orphan_report  # noqa: E402


def _last_serial(f, ip):
    return f.conn.execute("SELECT asset_serial FROM account_collect_host WHERE ip = ? ORDER BY id DESC LIMIT 1",
                          (ip,)).fetchone()[0]


def test_掛在退役登記_那筆已改到別的位址_不算這裡的(make):
    f = make(2)
    a, b = f.ips
    _add(f, "DYN-1", "newbox", a)
    _born(f, "DYN-1", "2000-01-01 00:00:00")
    f.collect()
    f.conn.execute("UPDATE hardware SET asset_status = '報廢', ip = '10.99.0.250' WHERE asset_serial = 'A-1'")
    f.conn.commit()
    assert _ips(f) == [b]
    assert _covered(f) == (1, 2)
    assert _verify(f.conn) == 0


# ---------- H1a：同位址有現役登記，收集一定用現役那筆 ----------

@pytest.mark.parametrize("newname", ["app1", "newbox"])
def test_收集挑同位址代表_現役優先於退役(make, newname):
    f = make(2)
    a, b = f.ips
    f.collect()
    _retire(f, "A-1")
    _add(f, "DYN-1", newname, a)
    for _ in range(2):
        f.collect()
    assert _last_serial(f, a) == "DYN-1"
    assert _covered(f) == (2, 2)
    assert a in f.fails()
    assert _verify(f.conn) == 0
    f.dirty.discard(a)                               # 之後修好：要看得到是修好的
    f.collect()
    assert f.fails() == [b]


def test_從退役那筆按收集_結果記在現役那筆(make):
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "newbox", a)
    _retire(f, "A-1")
    res = f.collect("A-1")
    assert res["ok_count"] == 1, res
    assert _last_serial(f, a) == "DYN-1"
    assert _covered(f) == (1, 1)


def test_只有退役登記的位址_收集行為不變(make):
    f = make(1)
    a = f.ips[0]
    _retire(f, "A-1")
    assert [t["asset_serial"] for t in account_inventory._targets(f.conn)] == ["A-1"]


# ---------- H1c：核對要抓得到「收成功卻沒算到」 ----------

def _退役共用位址(f, legacy):
    a = f.ips[0]
    _add(f, "DYN-1", "newbox", a)
    _born(f, "DYN-1", "2000-01-01 00:00:00")
    if legacy:
        _old_data(f)
    else:
        f.collect()
    _retire(f, "A-1")


@pytest.mark.parametrize("legacy", [False, True])
def test_守門_收集成功卻沒算到要紅(make, monkeypatch, capsys, legacy):
    f = make(2)
    _退役共用位址(f, legacy)
    assert _verify(f.conn) == 0

    def strict(conn, rows):                          # 上一版（96392944）的錯：掛在退役登記的一律不算
        serials = {(r["asset_serial"], r["ip"]) for r in rows}
        return lambda serial, ip, at=None: not serial or (serial, ip) in serials

    monkeypatch.setattr(account_inventory, "_owner_check", strict)
    capsys.readouterr()
    assert _verify(f.conn) > 0
    bad = [ln for ln in capsys.readouterr().out.splitlines() if "收集成功卻沒算到" in ln]
    assert bad and "App=1" in bad[0], bad


@pytest.mark.parametrize("legacy", [False, True])
def test_守門_位址換人與停收不可誤紅(make, legacy):
    f = make(3)
    a, b, c = f.ips
    if legacy:
        f.ips = [a, b]
        _old_data(f)
        f.ips = [a, b, c]
    else:
        f.collect()
    _retire(f, "A-1")                                # a：退役後才登記別台（換人）
    _add(f, "N-7", "newbox", a)
    _born(f, "N-7", "2999-01-01 00:00:00")
    f.conn.execute("UPDATE hardware SET collect_ok = 0 WHERE asset_serial = 'A-2'")   # b：原登記停收、同位址另一筆
    _add(f, "N-8", "otherbox", b)
    assert _verify(f.conn) == 0


@pytest.mark.parametrize("legacy", [False, True])
def test_守門_核對的重算跟程式犯同一個錯_仍然要紅(make, monkeypatch, capsys, legacy):
    """第 2 版就是這樣漏掉的：核對的重算照抄「掛在退役登記＝不算」，跟程式一起錯，兩邊一致就全綠。"""
    f = make(2)
    _退役共用位址(f, legacy)

    def strict(conn, rows):
        serials = {(r["asset_serial"], r["ip"]) for r in rows}
        return lambda serial, ip, at=None: not serial or (serial, ip) in serials

    real = vn._x26_expected

    def expected(conn, pop_rows):
        _want, _covered, _owner, when = real(conn, pop_rows)
        live = {(r["asset_serial"], r["ip"]) for r in pop_rows}
        want = {}
        for ip in {r["ip"] for r in pop_rows}:
            last = conn.execute("SELECT run_id, asset_serial FROM account_finding WHERE ip = ? "
                                "ORDER BY run_id DESC LIMIT 1", (ip,)).fetchone()
            if last and (last["asset_serial"], ip) in live:
                n = conn.execute("SELECT COUNT(*) FROM account_finding WHERE ip = ? AND run_id = ?",
                                 (ip, last["run_id"])).fetchone()[0]
                want[ip] = (last["run_id"], n)
        return want, set(want), lambda serial, ip, at=None: not serial or (serial, ip) in live, when

    monkeypatch.setattr(account_inventory, "_owner_check", strict)
    monkeypatch.setattr(vn, "_x26_expected", expected)
    capsys.readouterr()
    assert _verify(f.conn) > 0
    bad = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("❌")]
    assert bad and all("收集成功卻沒算到" in ln for ln in bad), bad


# ---------- N1：任一帳號的最後收到時間落在跑完的輪次裡，就是「之後收到過」 ----------

def _acc(f, ip, serial, name, at):
    f.conn.execute("INSERT INTO host_account (ip, asset_serial, username, uid, kind, first_seen, last_seen) "
                   "VALUES (?,?,?,0,'default',?,?)", (ip, serial, name, at, at))
    f.conn.commit()


def _三輪舊資料(f, second_serial):
    """第 1 輪有發現 → 第 2 輪跑完且乾淨 → 第 3 輪中途被砍（期間又少了一個帳號）。"""
    a = f.ips[0]
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00", hosts=1)
    _finding(f.conn, 1, a, "A-1", "2026-12-01 01:01:00")
    _run(f.conn, 2, "schedule", "2026-12-02 01:00:00", "2026-12-02 01:10:00", hosts=1)
    _run(f.conn, 3, "schedule", "2026-12-03 01:00:00", None, hosts=1)
    _acc(f, a, "A-1", "backdoor", "2026-12-01 01:01:00")
    _acc(f, a, second_serial, "tmpuser", "2026-12-02 01:01:00")   # 第 3 輪前就消失
    _acc(f, a, "A-1", "root", "2026-12-03 01:01:00")


def test_舊資料_中斷輪期間有帳號消失_已修好的不可復活(make):
    f = make(1)
    _三輪舊資料(f, "A-1")
    assert _ips(f) == []
    assert _covered(f) == (1, 1)
    assert _verify(f.conn) == 0


def test_舊資料_中斷輪之後釋放重複序號_已修好的不可復活(make):
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "app1", a)
    _三輪舊資料(f, "DYN-1")
    assert _ips(f) == []
    _release(f.conn, "DYN-1")                        # 乾淨那輪的證據只在 DYN-1 的帳號列上
    assert _ips(f) == []
    assert _covered(f) == (1, 1)


# ---------- N2：釋放或併號後，發現仍顯示現在佔用那個位址的主機名與序號 ----------

def _names(f):
    return {(x["hostname"], x["asset_serial"]) for x in account_inventory.latest_findings(f.conn)}


def test_釋放後的發現_顯示現在那筆登記的主機名(make):
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "app1", a)
    f.collect("DYN-1")
    _release(f.conn, "DYN-1")
    assert _names(f) == {("app1", "A-1")}
    assert _verify(f.conn) == 0


def test_併號後的發現與合規表_顯示現在那筆登記的主機名(make):
    f = make(1)
    a = f.ips[0]
    f.conn.execute("DELETE FROM hardware WHERE asset_serial = 'A-1'")
    _add(f, "DYN-1", None, a)
    f.collect()
    _add(f, "A-1", "app1", a)
    done, why = lifecycle.archive_merged(f.conn, "DYN-1", "A-1", None, "測試併號")
    f.conn.commit()
    assert done, why
    assert _names(f) == {("app1", "A-1")}
    f.conn.execute("UPDATE host_account SET asset_serial = 'DYN-1' WHERE ip = ?", (a,))   # 帳號列沒搬走的情況
    f.conn.commit()
    assert {x["hostname"] for x in account_inventory.list_accounts(f.conn)} == {"app1"}


# ---------- 追加：孤兒清單認得釋放紀錄 ----------

def _orphans(f):
    return orphan_report.serial_orphans(f.conn)["tables"].get("account_finding")


def test_釋放後保留的發現_不報查無去處_真的沒去處的仍要報(make, tmp_path):
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "app1", a)
    f.collect("DYN-1")
    n = f.conn.execute("SELECT COUNT(*) FROM account_finding WHERE asset_serial = 'DYN-1'").fetchone()[0]
    assert n > 0
    r = _release(f.conn, "DYN-1")
    got = _orphans(f)
    assert (got["released_rows"], got["no_trace_rows"], got["relinkable_rows"]) == (n, 0, 0), got
    _finding(f.conn, 99, a, "ZZ-404", "2026-12-01 01:00:00")
    f.conn.commit()
    got = _orphans(f)
    assert (got["released_rows"], got["no_trace_rows"], got["rows"]) == (n, 1, n + 1), got
    rep = orphan_report.all_orphans(f.conn)
    assert rep["serial_orphans"]["released_rows"] == n
    out = orphan_report.write_csv(rep, tmp_path)[0].read_text(encoding="utf-8-sig").splitlines()
    assert "釋放保留筆數" in out[0]
    host_release.restore(f.conn, r["audit_ids"][0], actor="t")
    got = _orphans(f)
    assert (got["released_rows"], got["no_trace_rows"]) == (0, 1), got


# ---------- 低風險：突變 G、H、K ----------

@pytest.mark.parametrize("restored", [None, "2026-12-02 00:00:00"])
def test_還原過的釋放紀錄_不可以當接手(make, restored):
    f = make(1)
    a = f.ips[0]
    f.collect()
    for t in ("account_collect_host", "account_finding", "host_account"):
        f.conn.execute(f"UPDATE {t} SET asset_serial = 'X-OLD' WHERE ip = ?", (a,))
    _app_shared._ensure_merge_audit(f.conn)
    f.conn.execute("INSERT INTO merge_audit (merged_at, released_serial, kept_serials, restored_at) "
                   "VALUES ('2026-12-01 00:00:00','X-OLD','A-1',?)", (restored,))
    f.conn.commit()
    assert _covered(f) == ((1, 1) if restored is None else (0, 1))
    got = _orphans(f)                                # 還原過的紀錄也不算去處
    assert got["no_trace_rows"] == (0 if restored is None else got["rows"])


def test_別台留下的失敗紀錄_不算現在這台沒收到(make):
    f = make(1)
    a = f.ips[0]
    f.collect()
    _run(f.conn, 50, "schedule", "2999-01-01 00:00:00", "2999-01-01 00:10:00", hosts=1)
    f.conn.execute("INSERT INTO account_collect_host (run_id, ip, asset_serial, ok, needs_root, error, collected_at) "
                   "VALUES (50,?,'ZZ-404',0,0,'x','2999-01-01 00:01:00')", (a,))
    f.conn.commit()
    s = f.summary()
    assert (s["failed_count"], s["covered_machines"]) == (0, 1)


def test_有逐台紀錄的輪_不拿來推導舊資料沒收到(make):
    f = make(2)
    a, b = f.ips
    _old_data(f)
    _run(f.conn, 2, "schedule", "2026-12-03 01:00:00", "2026-12-03 01:30:00", hosts=1)
    f.conn.execute("INSERT INTO account_collect_host (run_id, ip, asset_serial, ok, needs_root, collected_at) "
                   "VALUES (2,?,'A-2',1,0,'2026-12-03 01:01:00')", (b,))
    f.conn.commit()
    assert f.summary()["failed_count"] == 0


# ================================ 第 3 次複核（W-U151-6） ================================

import routers.accounts as accounts_router  # noqa: E402


@pytest.fixture
def hostname_mode():
    """切到主機名口徑（Q79），測完還原成舊口徑（口徑是行程層級的狀態）。"""
    import machine_identity

    def _set(conn):
        db.set_setting(conn, "machine_key_mode", "hostname")
        machine_identity.refresh(conn)

    yield _set
    machine_identity._STATE.update({"mode": machine_identity.MODE_LEGACY, "pending": frozenset(), "host_fix": {}})


def _lines(conn, capsys):
    capsys.readouterr()
    n = _verify(conn)
    return n, [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("❌")]


def _ok_flags(f):
    s = f.summary()
    return (s["host_count"], s["failed_count"])


# ---------- A：釋放前凍結不可把別台的最後收到時間寫成被釋放序號 ----------

def _釋放序號在別台位址留過帳號(f):
    """DYN-1（跟 A-1 重複登記）以前在 b 位址收過帳號；b 現在是 A-2，之後收到且乾淨。"""
    a, b = f.ips
    _add(f, "DYN-1", "app1", a)
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00")
    _run(f.conn, 2, "schedule", "2026-12-02 01:00:00", "2026-12-02 01:10:00")
    _acc(f, a, "A-1", "root", "2026-12-02 01:01:00")
    _acc(f, b, "DYN-1", "olduser", "2026-12-01 01:01:00")
    _acc(f, b, "A-2", "root", "2026-12-02 01:02:00")


def test_釋放重複序號_別台的收到時間不可寫成被釋放序號(make):
    f = make(2)
    a, b = f.ips
    _釋放序號在別台位址留過帳號(f)
    before = (_numbers(f), _ok_flags(f))
    assert _covered(f) == (2, 2)
    _release(f.conn, "DYN-1")
    wrong = f.conn.execute("SELECT COUNT(*) FROM account_collect_host WHERE ip = ? AND asset_serial = 'DYN-1'",
                           (b,)).fetchone()[0]
    assert wrong == 0
    assert (_numbers(f), _ok_flags(f)) == before
    assert _verify(f.conn) == 0


def test_釋放重複序號_凍結寫入的序號是那一列帳號實際的序號(make):
    """被釋放序號自己的帳號列就是最新那一列：記的是它自己，時間也是那一列的。"""
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "app1", a)
    _三輪舊資料(f, "DYN-1")
    _release(f.conn, "DYN-1")
    rows = [tuple(r) for r in f.conn.execute("SELECT asset_serial, collected_at, ok FROM account_collect_host")]
    assert rows == [("DYN-1", "2026-12-02 01:01:00", 1)]


def test_釋放重複序號_最新帳號列是別台的_不另外記一列_收不到照舊(make):
    """最新那一列是別台的，釋放不會刪它；硬記一列會讓「最近一次完整批沒收到」在釋放後消失。"""
    f = make(2)
    a, b = f.ips
    _釋放序號在別台位址留過帳號(f)
    _run(f.conn, 3, "schedule", "2026-12-03 01:00:00", "2026-12-03 01:10:00")     # b 這輪沒收到
    _acc(f, a, "A-1", "daemon2", "2026-12-03 01:01:00")
    before = (_numbers(f), _ok_flags(f))
    assert _ok_flags(f) == (2, 1)
    _release(f.conn, "DYN-1")
    assert f.conn.execute("SELECT COUNT(*) FROM account_collect_host WHERE ip = ?", (b,)).fetchone()[0] == 0
    assert (_numbers(f), _ok_flags(f)) == before


def test_舊資料_發現沒有時間_釋放前後一致(make):
    """發現沒有時間＝判不出「之後收到且乾淨」，讀端照舊用那批發現；凍結不可以另外記一列乾淨結果。"""
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "app1", a)
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00", hosts=1)
    _finding(f.conn, 1, a, "A-1", None)
    _run(f.conn, 2, "schedule", "2026-12-02 01:00:00", "2026-12-02 01:10:00", hosts=1)
    _acc(f, a, "DYN-1", "root", "2026-12-02 01:01:00")
    before = _numbers(f)
    assert before[0] == [a]
    _release(f.conn, "DYN-1")
    assert _numbers(f) == before


# ---------- B：歸屬先判、再取最新一筆 ----------

def _host_row(f, run_id, ip, serial, ok, at, error=None):
    _run(f.conn, run_id, "post_onboard", at, at, hosts=1)
    f.conn.execute("INSERT INTO account_collect_host (run_id, ip, asset_serial, ok, needs_root, error, collected_at) "
                   "VALUES (?,?,?,?,0,?,?)", (run_id, ip, serial, ok, error, at))
    f.conn.commit()


def test_較新的別台成功紀錄_不可以蓋掉本台舊成功(make):
    f = make(2)
    a, b = f.ips
    f.collect()
    _host_row(f, 50, a, "ZZ-404", 1, "2999-01-01 00:00:00")
    assert _ips(f) == [a, b]
    assert _covered(f) == (2, 2)
    assert _ok_flags(f) == (2, 0)
    assert _verify(f.conn) == 0


def test_較新的別台紀錄_不可以蓋掉本台最近一次沒收到(make):
    f = make(2)
    a, b = f.ips
    f.collect()
    f.down.add(a)
    f.collect()
    _host_row(f, 50, a, "ZZ-404", 1, "2999-01-01 00:00:00")
    assert _ok_flags(f) == (2, 1)
    assert _ips(f) == [a, b]
    assert _verify(f.conn) == 0


def test_只有別台的紀錄_不退回用舊資料推導(make):
    f = make(2)
    a, b = f.ips
    _old_data(f)
    _host_row(f, 50, a, "ZZ-404", 1, "2999-01-01 00:00:00")
    assert _ips(f) == [b]
    assert _covered(f) == (1, 2)
    assert _verify(f.conn) == 0


@pytest.mark.parametrize("other", ["OLD-9", "0-OLD"])          # 字典序在本台前、後各一
def test_舊資料_同一輪兩個序號的發現_任一是本台就算(make, other):
    f = make(1)
    a = f.ips[0]
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00", hosts=1)
    _finding(f.conn, 1, a, "A-1", "2026-12-01 01:01:00")
    _finding(f.conn, 1, a, other, "2026-12-01 01:01:01")
    _acc(f, a, "A-1", "backdoor", "2026-12-01 01:01:00")
    assert _ips(f) == [a]
    assert _covered(f) == (1, 1)
    assert _verify(f.conn) == 0


@pytest.mark.parametrize("first,second", [("A-1", "OLD-9"), ("OLD-9", "A-1"), ("A-1", "0-OLD"), ("0-OLD", "A-1")])
def test_舊資料_同一時間兩個序號的帳號列_任一是本台就算(make, first, second):
    f = make(1)
    a = f.ips[0]
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00", hosts=1)
    _acc(f, a, first, "root", "2026-12-01 01:01:00")
    _acc(f, a, second, "other", "2026-12-01 01:01:00")
    assert _covered(f) == (1, 1)
    assert _verify(f.conn) == 0


# ---------- C：退役登記的結果，要「同位址」且「現役那筆收集之前就建立」，同主機名也一樣 ----------

@pytest.mark.parametrize("legacy", [False, True])
def test_同名重建_收集之後才建立的新機_拿不到舊機發現(make, legacy):
    f = make(2)
    a, b = f.ips
    _old_data(f) if legacy else f.collect()
    _retire(f, "A-1")
    _add(f, "A-9", "app1", a)
    _born(f, "A-9", "2999-01-01 00:00:00")
    assert _ips(f) == [b]
    assert _covered(f) == (1, 2)
    assert _verify(f.conn) == 0


@pytest.mark.parametrize("legacy", [False, True])
def test_主機名口徑_退役登記換了位址_不算給同名新機(make, hostname_mode, legacy):
    f = make(2)
    a, b = f.ips
    _add(f, "A-9", "app1", a)
    _born(f, "A-9", "2000-01-01 00:00:00")
    _old_data(f) if legacy else f.collect()
    f.conn.execute("UPDATE hardware SET asset_status = '報廢', ip = '10.99.0.250' WHERE asset_serial = 'A-1'")
    f.conn.commit()
    hostname_mode(f.conn)
    assert _ips(f) == [b]
    assert _covered(f) == (1, 2)
    assert _verify(f.conn) == 0


# ---------- D：第⑥條不可誤紅；之後有失敗不可整台跳過 ----------

def test_守門_成功之後又失敗_仍要抓得到收成功卻沒算到(make, monkeypatch, capsys):
    f = make(2)
    a = f.ips[0]
    _退役共用位址(f, False)
    _host_row(f, 50, a, "A-1", 0, "2999-01-01 00:00:00", error="x")
    assert _verify(f.conn) == 0
    monkeypatch.setattr(account_inventory, "_owner_check",
                        lambda conn, rows: (lambda serial, ip, at=None: not serial or serial in
                                            {r["asset_serial"] for r in rows}))
    _n, bad = _lines(f.conn, capsys)
    assert any("收集成功卻沒算到" in ln and "App=1" in ln for ln in bad), bad


def test_守門_中斷輪留下別序號的帳號列_不誤紅(make, capsys):
    f = make(1)
    a = f.ips[0]
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00", hosts=1)
    _run(f.conn, 2, "schedule", "2026-12-02 01:00:00", None, hosts=1)
    _acc(f, a, "A-1", "root", "2026-12-01 01:01:00")
    _acc(f, a, "X-OLD", "tmpuser", "2026-12-02 01:01:00")
    n, bad = _lines(f.conn, capsys)
    assert n == 0, bad


def test_守門_發現沒有時間的退役共用位址_不誤紅(make, capsys):
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "newbox", a)
    _born(f, "DYN-1", "2000-01-01 00:00:00")
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00", hosts=1)
    _finding(f.conn, 1, a, "A-1", None)
    _acc(f, a, "A-1", "root", "2026-12-01 01:01:00")
    _retire(f, "A-1")
    n, bad = _lines(f.conn, capsys)
    assert n == 0, bad


def test_守門_同位址兩筆其一IP帶空白_不誤紅(make, capsys):
    f = make(1)
    a = f.ips[0]
    f.conn.execute("UPDATE hardware SET ip = ? WHERE asset_serial = 'A-1'", (a + " ",))   # A-1 仍是代表（CIA 優先）
    _add(f, "DYN-1", "app1", a)
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00", hosts=1)
    _finding(f.conn, 1, a, "DYN-1", "2026-12-01 01:01:00")
    _acc(f, a, "DYN-1", "backdoor", "2026-12-01 01:01:00")
    n, bad = _lines(f.conn, capsys)
    assert n == 0, bad


def test_守門_帳號列沒有最後收到時間_核對跟程式一樣不算涵蓋(make, capsys):
    f = make(1)
    a = f.ips[0]
    f.conn.execute("INSERT INTO host_account (ip, asset_serial, username, uid, kind) VALUES (?,'A-1','root',0,'default')",
                   (a,))
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00", hosts=1)
    _finding(f.conn, 1, "10.99.0.200", "Z-1", "2026-12-01 01:01:00")   # 讓 has_data 成立
    f.conn.execute("UPDATE account_finding SET ip = '10.99.0.200'")
    _add(f, "Z-1", "zed", "10.99.0.200")
    f.conn.commit()
    assert _covered(f) == (1, 2)
    n, bad = _lines(f.conn, capsys)
    assert n == 0, bad


# ---------- E：沒有帳號列的位址，OS 分頁退回看 hardware.os ----------

def _findings_tab(conn, os_bucket):
    return accounts_router.account_findings_endpoint(severity=None, rule_id=None, os_bucket=os_bucket,
                                                     session=None, conn=conn)


@pytest.mark.parametrize("os_text,bucket", [("Red Hat Enterprise Linux 8.6", "linux"), (None, "unknown")])
def test_釋放後沒有帳號列_OS分頁看登記的OS(make, os_text, bucket):
    f = make(1)
    a = f.ips[0]
    f.conn.execute("UPDATE hardware SET os = ? WHERE asset_serial = 'A-1'", (os_text,))
    _add(f, "DYN-1", "app1", a)
    f.collect("DYN-1")
    _release(f.conn, "DYN-1")
    assert f.conn.execute("SELECT COUNT(*) FROM host_account").fetchone()[0] == 0     # 前提
    total = f.summary()["fail_high"]
    assert total == 1
    s = account_inventory.audit_summary(f.conn, bucket)
    assert (s["fail_high"], s["covered_machines"], s["target_machines"]) == (1, 1, 1)
    tab = _findings_tab(f.conn, bucket)
    assert {x["ip"] for x in tab["items"]} == {a} and all(x["os_bucket"] == bucket for x in tab["items"])
    for other in set(account_inventory.OS_BUCKETS) - {bucket}:
        assert _findings_tab(f.conn, other)["items"] == []
    before = vn.FAILS
    vn.check_account_os_split(f.conn)
    got, vn.FAILS = vn.FAILS - before, before
    assert got == 0


# ---------- F：沒有退役列不掃全機隊；指定已排除的序號照舊不收 ----------

def test_沒有退役列_挑收集目標不掃全機隊(make, monkeypatch):
    f = make(2)

    def boom(conn):
        raise AssertionError("沒有退役登記不需要掃全機隊")

    monkeypatch.setattr(account_inventory, "_collectable_rows", boom)
    assert [t["asset_serial"] for t in account_inventory._targets(f.conn)] == ["A-1", "A-2"]
    assert [t["asset_serial"] for t in account_inventory._targets(f.conn, "A-2")] == ["A-2"]


def test_指定已排除的退役序號_不改收同位址現役(make):
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "newbox", a)
    _retire(f, "A-1")
    account_inventory.set_host_excluded(f.conn, "A-1", True)
    res = f.collect("A-1")
    assert (res["candidates"], res["ok_count"]) == (0, 0), res
    assert f.conn.execute("SELECT COUNT(*) FROM account_collect_host").fetchone()[0] == 0


@pytest.mark.parametrize("refused_serial", ["A-1", "DYN-1"])
def test_從退役那筆按收集_兩筆任一被VMware判斷擋下都不連(make, monkeypatch, refused_serial):
    """天條：換成同位址現役那筆之後，仍要過 VMware 判斷。"""
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "newbox", a)
    _retire(f, "A-1")
    monkeypatch.setattr(onboard_eligibility, "vmware_connect_refusal",
                        lambda conn, serial, **k: {"reason": "是 VMware"} if serial == refused_serial else None)
    monkeypatch.setattr(onboard_eligibility, "refusal_entry", lambda r, ref: {"asset_serial": r["asset_serial"]})
    res = f.collect("A-1")
    assert res["ok_count"] == 0, res
    assert [x["asset_serial"] for x in res["skipped"]][:1] == [refused_serial]


# ================================ 第 5 次複核（W-X26-6）：釋放前凍結改看「釋放後歸屬」 ================================

def _release_many(conn, serials):
    for key, members in vip_view.duplicate_candidate_groups(conn):
        if set(serials) <= {m["asset_serial"] for m in members}:
            p = host_release.preview(conn, key, list(serials))
            assert not p["blocked"], p["blockers"]
            return host_release.release(conn, key, list(serials), actor="t", confirm="釋放",
                                        fingerprint=p["fingerprint"])
    raise AssertionError("不是同一組重複登記")


def _records(f, ip):
    return [tuple(r) for r in f.conn.execute("SELECT asset_serial, ok FROM account_collect_host WHERE ip = ?", (ip,))]


@pytest.mark.parametrize("by_hostname", [False, True])
def test_釋放重複序號_舊位址現在是別台且只在中斷輪出現過_別台涵蓋不消失(make, hostname_mode, by_hostname):
    """DYN-1（跟 A-1 重複）以前在 b 收過；b 現在是 A-2（別台），只在中斷輪寫進帳號、沒有任何發現。"""
    f = make(2)
    a, b = f.ips
    _add(f, "DYN-1", "app1", a)
    if by_hostname:
        hostname_mode(f.conn)
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00")
    _run(f.conn, 2, "schedule", "2026-12-02 01:00:00", None)
    _acc(f, a, "A-1", "root", "2026-12-01 01:01:00")
    _acc(f, b, "DYN-1", "olduser", "2026-12-01 01:02:00")
    _acc(f, b, "A-2", "root", "2026-12-02 01:02:00")
    before = (_numbers(f), _ok_flags(f))
    assert _covered(f) == (2, 2)
    _release(f.conn, "DYN-1")
    assert _covered(f) == (2, 2)                  # b 那台不可整台消失
    assert _records(f, b) == []
    assert (_numbers(f), _ok_flags(f)) == before
    assert _verify(f.conn) == 0


@pytest.mark.parametrize("had_findings", [True, False])
def test_釋放重複序號_換過位址但舊位址仍是同一台_舊發現不復活也不掉涵蓋(make, hostname_mode, had_findings):
    """防退步：DYN-1 在 a 收過之後登記位址改走，a 仍是保留的 A-1（同一台）——那個位址唯一的收過證據在
    DYN-1 的帳號列上，釋放刪掉之前要記下來。"""
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "app1", a)
    hostname_mode(f.conn)
    if had_findings:                              # 第 1 輪有發現、第 2 輪跑完且乾淨
        _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00", hosts=1)
        _finding(f.conn, 1, a, "DYN-1", "2026-12-01 01:01:00")
    _run(f.conn, 2, "schedule", "2026-12-02 01:00:00", "2026-12-02 01:10:00", hosts=1)
    _acc(f, a, "DYN-1", "root", "2026-12-02 01:01:00")
    f.conn.execute("UPDATE hardware SET ip = '10.99.0.250' WHERE asset_serial = 'DYN-1'")
    f.conn.commit()
    before = (_numbers(f), _ok_flags(f))
    assert before == (([], 0, 0, 0, 1, 1), (1, 0))
    _release(f.conn, "DYN-1")
    assert (_numbers(f), _ok_flags(f)) == before   # 舊發現不復活、「沒收到」不加一、涵蓋不掉
    assert _records(f, a) == [("DYN-1", 1)]
    assert _verify(f.conn) == 0


@pytest.mark.parametrize("occupant", ["空置", "退役登記", "被釋放那筆自己"])
def test_釋放重複序號_舊位址釋放後沒有可收集的同一台_不寫收集紀錄(make, hostname_mode, occupant):
    """DYN-1 在 c 收過帳號；釋放之後 c 上沒有任何可收集的登記認得它——不寫紀錄。"""
    f = make(1)
    a = f.ips[0]
    c = "10.99.0.201"
    if occupant == "被釋放那筆自己":
        _add(f, "DYN-1", "app1", c)
        hostname_mode(f.conn)
    else:
        _add(f, "DYN-1", "app1", a)
        if occupant == "退役登記":
            _add(f, "R-1", "oldbox", c)
            _retire(f, "R-1")
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00")
    _acc(f, a, "A-1", "root", "2026-12-01 01:01:00")
    _acc(f, c, "DYN-1", "olduser", "2026-12-01 01:02:00")
    _release(f.conn, "DYN-1")
    assert _records(f, c) == []


def test_一次釋放多筆_舊位址靠的是同批要釋放的登記_不寫收集紀錄(make, hostname_mode):
    """DYN-1 在 c 收過；c 上只登記著同批要釋放的 DYN-2——這批釋放完 c 就空了。"""
    f = make(1)
    a = f.ips[0]
    c = "10.99.0.201"
    _add(f, "DYN-1", "app1", a)
    _add(f, "DYN-2", "app1", c)
    hostname_mode(f.conn)
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00")
    _acc(f, a, "A-1", "root", "2026-12-01 01:01:00")
    _acc(f, c, "DYN-1", "olduser", "2026-12-01 01:02:00")
    _release_many(f.conn, ["DYN-1", "DYN-2"])
    assert _records(f, c) == []


def test_歸屬判定_要釋放的序號當作已不在清冊_照接手的序號判(make):
    """釋放還沒刪完時問「釋放完之後算不算」：不可以拿那個序號自己還在的登記來認，要跟刪完之後一樣照接手者判。"""
    f = make(1)
    a = f.ips[0]
    b = "10.99.0.201"
    _add(f, "DYN-1", "oldname", b)
    host_release._ensure_audit(f.conn)
    f.conn.execute("INSERT INTO merge_audit (merged_at, actor, released_serial, kept_serials, snapshot) "
                   "VALUES ('2026-12-01 00:00:00', 't', 'DYN-1', 'A-1', '{}')")
    f.conn.commit()
    rows = account_inventory._collectable_rows(f.conn)
    now = account_inventory._owner_check(f.conn, rows)
    assert (now("DYN-1", a), now("DYN-1", b)) == (False, True)
    after = account_inventory._owner_check(f.conn, rows, {"DYN-1"})
    assert (after("DYN-1", a), after("DYN-1", b)) == (True, False)


# ================================ W-U187-A：排除主機的範圍 ================================

def _seed(f, ip, serial):
    """直接寫三張表各一列（位址原樣寫入，含前後空白）。"""
    _account(f.conn, ip, serial, "2026-12-01 01:01:00")
    _finding(f.conn, 1, ip, serial, "2026-12-01 01:01:00")
    f.conn.execute("INSERT INTO account_collect_host (run_id, ip, asset_serial, ok, needs_root, collected_at) "
                   "VALUES (1,?,?,1,0,'2026-12-01 01:01:00')", (ip, serial))
    f.conn.commit()


def _table_counts(f, ip):
    """三張表在這個位址（去前後空白後比）的列數。"""
    return tuple(sum(1 for (x,) in f.conn.execute(f"SELECT ip FROM {t}") if x.strip() == ip)
                 for t in ("host_account", "account_finding", "account_collect_host"))


def _audit_numbers(f):
    return {k: v for k, v in f.summary().items() if k != "excluded"}   # 排除名單本來就會變


def _serials(f, only=None):
    return [t["asset_serial"] for t in account_inventory._targets(f.conn, only)]


def _exclude(f, serial, excluded=True):
    return account_inventory.set_host_excluded(f.conn, serial, excluded)


@pytest.mark.parametrize("victim,other", [("A-1", "DYN-1"), ("DYN-1", "A-1")])   # A-1＝代表登記
def test_同位址兩筆現役_排除其中一筆_資料與數字不變(make, victim, other):
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "app1", a)
    f.collect()
    counts, numbers = _table_counts(f, a), _audit_numbers(f)
    assert all(counts) and numbers["fail_high"] == 1
    r = _exclude(f, victim)
    assert (r["cleared"], r["still_audited_by"]) == (False, [other])
    assert r["excluded"] == [victim]
    assert _table_counts(f, a) == counts
    assert _audit_numbers(f) == numbers
    assert _serials(f) == [other]


@pytest.mark.parametrize("victim,other", [("A-1", "DYN-1"), ("DYN-1", "A-1")])
def test_同位址兩台不同主機名_排除其中一筆_資料不刪(make, victim, other):
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "newbox", a)
    f.collect()
    counts = _table_counts(f, a)
    assert all(counts)
    r = _exclude(f, victim)
    assert (r["cleared"], r["still_audited_by"]) == (False, [other])
    assert _table_counts(f, a) == counts
    assert _serials(f) == [other]


def test_同位址兩筆現役都排除_第二次才清(make):
    f = make(2)
    a, b = f.ips
    _add(f, "DYN-1", "app1", a)
    f.collect()
    kept_b = _table_counts(f, b)
    assert _exclude(f, "A-1")["cleared"] is False
    assert all(_table_counts(f, a))
    r = _exclude(f, "DYN-1")
    assert (r["cleared"], r["still_audited_by"]) == (True, [])
    assert _table_counts(f, a) == (0, 0, 0)
    assert _table_counts(f, b) == kept_b


def test_位址只有一筆現役_排除照舊清_納回不清(make):
    f = make(2)
    a, b = f.ips
    f.collect()
    r = _exclude(f, "A-1")
    assert (r["cleared"], r["still_audited_by"]) == (True, [])
    assert _table_counts(f, a) == (0, 0, 0)
    before = _table_counts(f, b)
    assert all(before)
    r = _exclude(f, "A-1", False)
    assert (r["excluded"], r["cleared"], r["still_audited_by"]) == ([], False, [])
    assert _table_counts(f, b) == before


@pytest.mark.parametrize("first,second", [("A-1", "DYN-1"), ("DYN-1", "A-1")])
def test_位址值前後帶空白也算同位址(make, first, second):
    f = make(1)
    a = f.ips[0]
    f.conn.execute("UPDATE hardware SET ip = ? WHERE asset_serial = 'A-1'", (" " + a + " ",))
    _add(f, "DYN-1", "app1", a)
    _run(f.conn, 1, "schedule", "2026-12-01 01:00:00", "2026-12-01 01:10:00", hosts=1)
    _seed(f, " " + a + " ", "A-1")
    r = _exclude(f, first)
    assert (r["cleared"], r["still_audited_by"]) == (False, [second])
    assert _table_counts(f, a) == (1, 1, 1)
    r = _exclude(f, second)
    assert r["cleared"] is True
    assert _table_counts(f, a) == (0, 0, 0)          # 存的位址帶不帶空白都要清到


@pytest.mark.parametrize("oldname", ["app1", "oldbox"])
def test_排除現役後_不改收同位址的退役登記(make, oldname):
    f = make(1)
    a = f.ips[0]
    _add(f, "R-1", oldname, a)
    _retire(f, "R-1")
    _exclude(f, "A-1")
    assert _serials(f) == []
    assert _serials(f, "R-1") == []
    assert _serials(f, "A-1") == []
    res = f.collect("R-1")
    assert (res["candidates"], res["ok_count"]) == (0, 0), res
    assert [x["asset_serial"] for x in res["skipped"]] == ["R-1"], res
    assert "已排除" in res["skipped"][0]["reason"]
    assert _table_counts(f, a) == (0, 0, 0)
    _exclude(f, "A-1", False)
    assert _serials(f) == ["A-1"]
    assert _serials(f, "R-1") == ["A-1"]


def test_排除別台_只有退役登記的位址照舊收(make):
    f = make(2)
    _retire(f, "A-1")
    _exclude(f, "A-2")
    assert _serials(f) == ["A-1"]
    assert _serials(f, "A-1") == ["A-1"]


def test_被排除的是退役登記_同位址另一筆退役照舊收(make):
    f = make(1)
    a = f.ips[0]
    _add(f, "R-2", "oldbox", a)
    _retire(f, "A-1")
    _retire(f, "R-2")
    _exclude(f, "A-1")
    assert _serials(f) == ["R-2"]
    assert _serials(f, "R-2") == ["R-2"]


def test_現役一筆排除一筆未排除加退役_收未排除的現役(make):
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-1", "app1", a)
    _add(f, "R-1", "app1", a)
    _retire(f, "R-1")
    _exclude(f, "A-1")
    assert _serials(f) == ["DYN-1"]
    assert _serials(f, "R-1") == ["DYN-1"]


@pytest.mark.parametrize("oldname", ["app1", "oldbox"])
def test_被排除的現役登記試連沒過_退役登記一樣不收(make, oldname):
    """試連是逐序號寫 collect_ok：排除之後現役那筆變 0、退役那筆還是 1。"""
    f = make(1)
    a = f.ips[0]
    _add(f, "R-1", oldname, a)
    _retire(f, "R-1")
    _exclude(f, "A-1")
    f.conn.execute("UPDATE hardware SET collect_ok = 0 WHERE asset_serial = 'A-1'")
    f.conn.commit()
    assert _serials(f) == []
    refused = []
    assert account_inventory._targets(f.conn, "R-1", refused) == []
    assert [x["asset_serial"] for x in refused] == ["R-1"] and "已排除" in refused[0]["reason"]
    res = f.collect("R-1")
    assert (res["candidates"], res["ok_count"]) == (0, 0), res
    assert _table_counts(f, a) == (0, 0, 0)


def test_批次混合_只拿掉排除位址的退役_別台照收且不寫原因(make):
    f = make(2)
    a, b = f.ips
    _add(f, "R-1", "app1", a)
    _retire(f, "R-1")
    _exclude(f, "A-1")
    refused = []
    assert [t["asset_serial"] for t in account_inventory._targets(f.conn, None, refused)] == ["A-2"]
    assert refused == []
    res = f.collect()
    assert (res["candidates"], res["ok_count"], res["skipped"]) == (1, 1, []), res


def _兩筆退役在不同位址(f, hostname_mode):
    """R-1、R-2 同一台，位址甲（現役 A-1 被排除）與位址乙。"""
    a, b = f.ips[0], "10.99.0.201"
    _add(f, "R-1", "oldbox", a)
    _add(f, "R-2", "oldbox", b)
    _retire(f, "R-1")
    _retire(f, "R-2")
    hostname_mode(f.conn)
    _exclude(f, "A-1")
    return a, b


def test_指定的那筆沒被拿掉_不寫不改收原因(make, hostname_mode):
    f = make(1)
    _兩筆退役在不同位址(f, hostname_mode)
    refused = []
    assert [t["asset_serial"] for t in account_inventory._targets(f.conn, "R-2", refused)] == ["R-2"]
    assert refused == []
    res = f.collect("R-2")
    assert (res["candidates"], res["ok_count"], res["skipped"]) == (1, 1, []), res


def test_指定的那筆被拿掉_同台另一位址照收_仍要寫原因(make, hostname_mode):
    f = make(1)
    _兩筆退役在不同位址(f, hostname_mode)
    refused = []
    assert [t["asset_serial"] for t in account_inventory._targets(f.conn, "R-1", refused)] == ["R-2"]
    assert [x["asset_serial"] for x in refused] == ["R-1"]


@pytest.mark.parametrize("why", ["excluded", "not_collectable"])
def test_指定的那筆自己收不了_同台另一位址退役被拿掉_收0台仍要寫原因(make, hostname_mode, why):
    """U187 後續一：指定 R-2（本身排除或不可收集），R-1 又因 A-1 排除被拿掉：不可以三個清單全空。"""
    f = make(1)
    _兩筆退役在不同位址(f, hostname_mode)
    if why == "excluded":
        _exclude(f, "R-2")
    else:
        f.conn.execute("UPDATE hardware SET collect_ok = 0 WHERE asset_serial = 'R-2'")
        f.conn.commit()
    refused = []
    assert account_inventory._targets(f.conn, "R-2", refused) == []
    assert [x["asset_serial"] for x in refused] == ["R-2"] and "已排除" in refused[0]["reason"]
    res = f.collect("R-2")
    assert (res["candidates"], res["ok_count"]) == (0, 0), res
    assert [x["asset_serial"] for x in res["skipped"]] == ["R-2"], res
    batch = []
    account_inventory._targets(f.conn, None, batch)
    assert batch == []                                      # 批次仍不寫


def test_同位址三筆現役_排除一筆_列出另外兩筆(make):
    f = make(1)
    a = f.ips[0]
    _add(f, "DYN-2", "app1", a)
    _add(f, "DYN-1", "app1", a)
    r = _exclude(f, "DYN-1")
    assert (r["cleared"], r["still_audited_by"]) == (False, ["A-1", "DYN-2"])
    r = _exclude(f, "A-1")
    assert (r["cleared"], r["still_audited_by"]) == (False, ["DYN-2"])


def test_同位址另一筆是VMware_整個位址不可收_照舊清(make):
    """VMware 判定是按位址：同位址任一筆有 VMware 跡象，整個位址都不在可收集清單。"""
    f = make(1)
    a = f.ips[0]
    f.collect()
    db.insert_hardware(f.conn, asset_serial="V-1", hostname="esx1", ip=a, os="VMware ESXi 7.0",
                       collect_ok=1, collect_checked_at=_FRESH)
    f.conn.commit()
    r = _exclude(f, "A-1")
    assert (r["cleared"], r["still_audited_by"]) == (True, [])
    assert _table_counts(f, a) == (0, 0, 0)
    assert _serials(f) == []


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_排除沒有位址的登記_不清任何資料(make, blank):
    f = make(1)
    a = f.ips[0]
    f.collect()
    db.insert_hardware(f.conn, asset_serial="N-1", hostname="noip", ip=blank, collect_ok=1)
    _account(f.conn, "", "Z-9", "2026-12-01 01:01:00")           # 位址空白的舊列也不可被清
    f.conn.commit()
    before = (_table_counts(f, a), _table_counts(f, ""))
    assert all(before[0]) and before[1][0] == 1
    r = _exclude(f, "N-1")
    assert (r["cleared"], r["still_audited_by"]) == (False, [])
    assert (_table_counts(f, a), _table_counts(f, "")) == before


def test_排除不存在的序號_不清任何資料(make):
    f = make(1)
    a = f.ips[0]
    f.collect()
    before = _table_counts(f, a)
    r = _exclude(f, "NOPE")
    assert (r["cleared"], r["still_audited_by"]) == (False, [])
    assert _table_counts(f, a) == before


def test_被排除的現役位址帶空白_退役登記一樣不收(make):
    f = make(1)
    a = f.ips[0]
    f.conn.execute("UPDATE hardware SET ip = ? WHERE asset_serial = 'A-1'", (a + " ",))
    _add(f, "R-1", "oldbox", a)
    _retire(f, "R-1")
    _exclude(f, "A-1")
    assert _serials(f) == []
    assert _serials(f, "R-1") == []
