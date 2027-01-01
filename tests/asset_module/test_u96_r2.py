"""W-U96a-R2：複審退回七項（H1～H3、L-a～L-e）。方向一律是寧可少試、不可無聲。"""
import ipaddress
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch as cd  # noqa: E402
import db  # noqa: E402
import dispatch_weekly as dw  # noqa: E402
import quiet_window as qw  # noqa: E402

REAL_SSH_GATE = True  # 驗的是試登入閘門本身，不吃 conftest 的預設
SAT = datetime(2026, 10, 24, 22, 0)


def _save_auto(conn, **kw):
    """W-U96b R2：會重設基準的存檔要帶畫面試算看到的數字——測試用當下重算的數字代替畫面。"""
    envs = dw._envs(kw["auto_envs"]) if "auto_envs" in kw else dw.settings(conn)["auto_envs"]
    kw.setdefault("expected_count", dw.auto_range(conn, envs, kw.get("advice_managed"))["count"])
    return dw.save(conn, **kw)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    monkeypatch.setattr(dw, "_run_in_progress", lambda cn: False)
    yield c
    c.close()


def _hw(conn, sn, ip, created, status="使用中", ok=0, os_="Red Hat Enterprise Linux 8", env="測試", host=None):
    conn.execute("INSERT INTO hardware (asset_serial, ip, hostname, asset_status, created_at, collect_ok, os, "
                 "environment) VALUES (?,?,?,?,?,?,?,?)", (sn, ip, host or ("h" + sn), status, created, ok, os_, env))
    conn.commit()


def _audit(conn, ip, at, ok=1, trig="manual"):
    conn.execute("INSERT INTO onboard_audit (target_ip, platform, login_user, trigger, ok, created_at) "
                 "VALUES (?,?,?,?,?,?)", (ip, "linux", "root", trig, ok, at))
    conn.commit()


def _onb(conn, ip):
    return cd._ssh_onboarded(conn, ip, cd._known_asset(conn, ip))


def _run(conn, ip):
    tried = []
    out = cd.run_dispatch(conn, ip, prober=lambda _ip: [22], ttl_prober=lambda _ip: None,
                          ssh_prober=lambda h: tried.append(h) or (True, None), gap_seconds=0)
    return out["results"][0], tried


class Starter:
    def __init__(self, exc=None):
        self.calls, self.exc = [], exc

    def __call__(self, db_path, targets, **kw):
        self.calls.append((targets, kw))
        if self.exc:
            raise self.exc
        return {"started": True}


def _runs(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM collect_dispatch_run WHERE trigger='weekly' ORDER BY id")]


def _audits(conn):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM collect_attempt_log WHERE kind='dispatch_weekly_setting' ORDER BY id")]


# ---------------------------------------------------------------- H1 試登入證據
def test_H1a_舊機未退役_新機同位址_不試_顯示歸屬不明(conn):
    _hw(conn, "OLD", "10.99.5.5", "2025-01-01 00:00:00")
    _audit(conn, "10.99.5.5", "2025-06-01 00:00:00")
    _hw(conn, "NEW", "10.99.5.5", "2026-11-01 00:00:00")
    assert _onb(conn, "10.99.5.5") is False
    assert cd.multi_active_owner(conn, "10.99.5.5") == ["NEW", "OLD"]
    r, tried = _run(conn, "10.99.5.5")
    assert tried == [] and r["status"] == cd.STATUS_NEEDS_CREDENTIAL
    assert "多台不同主機" in r["message"] and "歸屬不明" in r["message"]


# ---- W-U96a-R3：同位址多筆現役登記改成先用 machine_key 歸併成「台」
def test_R3_同一台多筆登記_其中一筆有序號鍵證據_照試(conn):
    _hw(conn, "A", "10.99.5.6", "2025-01-01 00:00:00", ok=1, host="web01")
    _hw(conn, "B", "10.99.5.6", "2025-02-01 00:00:00", host="web01")       # 同一台掛另一個業務系統
    assert cd.multi_active_owner(conn, "10.99.5.6") == []
    assert _onb(conn, "10.99.5.6") is True
    r, tried = _run(conn, "10.99.5.6")
    assert tried == ["10.99.5.6"]


def test_R3_同一台多筆登記_只有位址鍵納管紀錄_位址從來只有這一台_照試(conn):
    _hw(conn, "A", "10.99.5.7", "2025-01-01 00:00:00", host="web02")
    _hw(conn, "B", "10.99.5.7", "2025-02-01 00:00:00", host="WEB02")       # 大小寫不同仍是同一台
    _hw(conn, "C", "10.99.5.7", "2024-01-01 00:00:00", status="報廢", host="web02")
    _audit(conn, "10.99.5.7", "2025-03-01 00:00:00")
    assert _onb(conn, "10.99.5.7") is True


def test_R3_同一台多筆登記_位址鍵紀錄早於這台最早一筆登記_不算(conn):
    _hw(conn, "A", "10.99.5.8", "2025-01-01 00:00:00", host="web03")
    _hw(conn, "B", "10.99.5.8", "2025-02-01 00:00:00", host="web03")
    _audit(conn, "10.99.5.8", "2024-12-01 00:00:00")
    assert _onb(conn, "10.99.5.8") is False


def test_R3_兩台不同主機_其中一筆有序號鍵證據_照試(conn):
    _hw(conn, "A", "10.99.5.9", "2025-01-01 00:00:00", ok=1, host="app01")
    _hw(conn, "B", "10.99.5.9", "2025-02-01 00:00:00", host="app02")
    assert cd.multi_active_owner(conn, "10.99.5.9") == ["A", "B"]
    assert _onb(conn, "10.99.5.9") is True


def test_R3_兩台不同主機_都只有位址鍵證據_不試_歸屬不明(conn):
    _hw(conn, "A", "10.99.5.10", "2025-01-01 00:00:00", host="app03")
    _hw(conn, "B", "10.99.5.10", "2025-02-01 00:00:00", host="app04")
    _audit(conn, "10.99.5.10", "2025-03-01 00:00:00")
    assert _onb(conn, "10.99.5.10") is False
    r, tried = _run(conn, "10.99.5.10")
    assert tried == [] and "多台不同主機" in r["message"]


def test_R3_兩台不同主機_一台是VMware_不試(conn):
    _hw(conn, "E", "10.99.5.11", "2025-01-01 00:00:00", os_="VMware ESXi, 7.0.3", host="esx01")
    _hw(conn, "L", "10.99.5.11", "2025-02-01 00:00:00", ok=1, host="lnx01")
    assert _onb(conn, "10.99.5.11") is False


def test_R3_同一台多筆登記_最後動作是取消納管_不試(conn):
    _hw(conn, "A", "10.99.5.12", "2025-01-01 00:00:00", ok=1, host="web04")
    _hw(conn, "B", "10.99.5.12", "2025-02-01 00:00:00", host="web04")
    _audit(conn, "10.99.5.12", "2025-03-01 00:00:00", trig="revoke")
    assert _onb(conn, "10.99.5.12") is False


def test_R3_同一台判不出_當多台_位址鍵證據不採(conn, monkeypatch):
    import system_stats

    _hw(conn, "A", "10.99.5.13", "2025-01-01 00:00:00", host="web05")
    _audit(conn, "10.99.5.13", "2025-03-01 00:00:00")
    assert _onb(conn, "10.99.5.13") is True
    monkeypatch.setattr(system_stats, "machine_key", lambda *a: (_ for _ in ()).throw(RuntimeError("口徑壞了")))
    assert _onb(conn, "10.99.5.13") is False
    assert cd.multi_active_owner(conn, "10.99.5.13") == ["A"]


def test_R3_對照表那條路跟直接查資料庫同一份結論(conn):
    _hw(conn, "A", "10.99.5.14", "2025-01-01 00:00:00", host="web06")
    _hw(conn, "B", "10.99.5.14", "2025-02-01 00:00:00", host="web06")
    _hw(conn, "C", "10.99.5.15", "2025-01-01 00:00:00", ok=1, host="app05")
    _hw(conn, "D", "10.99.5.15", "2025-01-01 00:00:00", host="app06")
    _audit(conn, "10.99.5.14", "2025-03-01 00:00:00")
    ips = ["10.99.5.14", "10.99.5.15"]
    direct = [(_onb(conn, ip), cd.multi_active_owner(conn, ip)) for ip in ips]
    with cd._use_asset_index(conn):
        via = [(_onb(conn, ip), cd.multi_active_owner(conn, ip)) for ip in ips]
    assert direct == via == [(True, []), (True, ["C", "D"])]


def test_H1b_既有資產改IP到回收位址_舊機納管紀錄不算(conn):
    _hw(conn, "S0", "10.99.6.6", "2024-01-01 00:00:00", status="報廢")
    _audit(conn, "10.99.6.6", "2025-06-01 00:00:00")
    _hw(conn, "S1", "10.99.6.6", "2023-01-01 00:00:00")      # 早就登記的資產，後來 IP 改成這個位址
    assert _onb(conn, "10.99.6.6") is False


def test_H1b_位址有退役登記時_序號為鍵的證據照算(conn):
    _hw(conn, "S0", "10.99.6.7", "2024-01-01 00:00:00", status="報廢")
    _hw(conn, "S1", "10.99.6.7", "2023-01-01 00:00:00", ok=1)
    assert _onb(conn, "10.99.6.7") is True


def test_H1_退役舊機加新登記_舊納管紀錄不算(conn):
    _hw(conn, "S0", "10.99.7.7", "2024-01-01 00:00:00", status="報廢")
    _audit(conn, "10.99.7.7", "2025-06-01 00:00:00")
    _hw(conn, "S2", "10.99.7.7", "2026-11-01 00:00:00")
    _audit(conn, "10.99.7.7", "2026-11-02 00:00:00")      # 新機的納管紀錄也不採用（位址曾有別的登記）
    assert _onb(conn, "10.99.7.7") is False


def test_H1_正向_單一登記正常納管_照試(conn):
    _hw(conn, "A", "10.99.8.8", "2026-01-01 00:00:00")
    _audit(conn, "10.99.8.8", "2026-02-01 00:00:00")
    assert _onb(conn, "10.99.8.8") is True
    r, tried = _run(conn, "10.99.8.8")
    assert tried == ["10.99.8.8"]


def test_H1_擋不到_舊機登記已被刪除只剩納管紀錄_照現有規則(conn):
    # 硬體表沒有「位址何時改的」，舊機登記也刪掉了：只剩時間比對（納管紀錄早於登記建立就不算）
    _audit(conn, "10.99.8.9", "2025-06-01 00:00:00")
    _hw(conn, "S1", "10.99.8.9", "2023-01-01 00:00:00")
    assert _onb(conn, "10.99.8.9") is True


# ---------------------------------------------------------------- H2 建議排除：cidr 空白退回起訖
def _seg(conn, cidr, raw, lo=None, hi=None, excluded=1):
    conn.execute("INSERT INTO network_segment (cidr, raw_cidr, net_start, net_end, category, environment, "
                 "scan_excluded) VALUES (?,?,?,?,?,?,?)",
                 (cidr, raw, lo, hi, "SERVER", "測試", excluded))
    conn.commit()


def _n(ip):
    return int(ipaddress.IPv4Address(ip))


def test_H2_cidr空白但有起訖_照樣排除(conn):
    _hw(conn, "A", "10.99.3.5", "2026-01-01 00:00:00")
    _hw(conn, "B", "10.99.1.5", "2026-01-01 00:00:00")
    _seg(conn, None, "10.99.3.0-10.99.3.255", _n("10.99.3.0"), _n("10.99.3.255"))
    ar = dw.auto_range(conn, [])
    assert ar["ips"] == ["10.99.1.5"] and ar["excluded_advice"] == 1
    assert ar["excluded_unparsed"]["count"] == 0


def test_H2_cidr和起訖都沒有_列進未解析清單(conn):
    _hw(conn, "A", "10.99.4.5", "2026-01-01 00:00:00")
    _seg(conn, None, "10.99.4.1~9 與 10.99.5.0 兩段")
    _seg(conn, None, "不是建議排除的段", excluded=0)
    ar = dw.auto_range(conn, [])
    assert ar["excluded_unparsed"]["count"] == 1
    assert ar["excluded_unparsed"]["items"] == ["建議排除：10.99.4.1~9 與 10.99.5.0 兩段"]
    s = dw.status(conn, preview_auto=True)
    assert s["auto"]["excluded_unparsed"]["count"] == 1


# ---------------------------------------------------------------- H3 節奏只驗有送且有變的
def test_H3_手動節奏後來調保守_只改來源或環境照樣存得了(conn):
    _hw(conn, "A", "10.99.1.1", "2026-01-01 00:00:00", env="正式")
    dw.save(conn, auto_batch_size=512)                 # 當時手動是 1024
    db.set_setting(conn, "dispatch_batch_size", "100")  # 手動後來調保守
    s = _save_auto(conn, source="auto", auto_envs="正式", auto_batch_size=512, auto_gap_seconds=120,
                auto_workers=16)                       # 畫面整包送、節奏值沒變
    assert s["source"] == "auto" and s["auto_batch_size"] == 512
    with pytest.raises(ValueError, match="一批台數不可大於"):
        dw.save(conn, auto_batch_size=600)
    st = Starter()
    dw.tick(conn, SAT, starter=st)
    assert st.calls[0][1]["batch_size"] == 100, "開跑時照樣夾到手動現行值"


# ---------------------------------------------------------------- L-a 無聲不跑
def test_La_開跑丟其他錯誤_留拒跑紀錄(conn):
    dw.save(conn, targets="10.99.9.0/30")
    assert dw.tick(conn, SAT, starter=Starter(KeyError("boom"))) is False
    runs = _runs(conn)
    assert len(runs) == 1 and "KeyError" in runs[0]["error"]
    assert "KeyError" in dw.status(conn)["last_refusal"]["reason"]


def test_La_算下一次時間出錯_也留紀錄(conn, monkeypatch):
    dw.save(conn, targets="10.99.9.0/30")
    real = dw.next_run
    monkeypatch.setattr(dw, "next_run", lambda c, now=None: (_ for _ in ()).throw(ValueError("壞掉的時間"))
                        if now is not None else real(c))
    st = Starter()
    assert dw.tick(conn, SAT, starter=st) is False and st.calls == []
    assert "壞掉的時間" in _runs(conn)[0]["error"]


def test_La_連拒跑紀錄都寫不進去_留後端日誌(conn, monkeypatch, caplog):
    dw.save(conn, targets="10.99.9.0/30")

    def bad(*a, **k):
        raise RuntimeError("資料庫唯讀")

    monkeypatch.setattr(dw, "_record_refusal", bad)
    with caplog.at_level(logging.ERROR, logger="webit3.dispatch_weekly"):
        assert dw.tick(conn, SAT, starter=Starter(KeyError("boom"))) is False
    msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("連拒跑紀錄都寫不進去" in m and "資料庫唯讀" in m for m in msgs)


# ---------------------------------------------------------------- L-b 盤中第二層擋下＝延後
def test_Lb_開跑當下盤中被擋_記延後交給補跑_不寫失敗紀錄(conn, monkeypatch):
    dw.save(conn, targets="10.99.9.0/30")
    marks = []
    monkeypatch.setattr(qw, "defer_if_quiet", lambda *a, **k: False)   # 第一層剛好在窗外放行
    monkeypatch.setattr(qw, "in_quiet_window", lambda c, now=None: True)  # 開跑那一刻進了窗
    monkeypatch.setattr(qw, "pending_mark", lambda c, e, d="": marks.append((e, d)))
    st = Starter(RuntimeError("現在是盤中靜默時段，未開始收集"))
    assert dw.tick(conn, SAT, starter=st) is False
    assert _runs(conn) == [], "延後不是失敗，不寫失敗的收集紀錄"
    ref = dw.status(conn)["last_refusal"]
    assert ref["reason"].startswith("延後") and "靜默時段結束後補跑" in ref["reason"]
    assert marks and marks[0][0] == "dispatch_weekly_tick"


def test_Lb_不是盤中的開跑失敗_寫這週開跑失敗(conn, monkeypatch):
    dw.save(conn, targets="10.99.9.0/30")
    monkeypatch.setattr(qw, "in_quiet_window", lambda c, now=None: False)
    assert dw.tick(conn, SAT, starter=Starter(RuntimeError("已經有一輪收集在跑了"))) is False
    runs = _runs(conn)
    assert len(runs) == 1 and runs[0]["error"].startswith("這週開跑失敗")


# ---------------------------------------------------------------- L-c 操作紀錄補欄位，不寫位址
def test_Lc_開關星期時間手動範圍都留紀錄_範圍只記項數(conn):
    before = dw.settings(conn)
    dw.save(conn, enabled=not before["enabled"], weekday=(before["weekday"] + 1) % 7, time="21:15",
            targets="10.99.9.0/24\n10.99.8.1", by="amy")
    a = _audits(conn)
    labels = [json.loads(x["detail_json"])["field"] for x in a]
    assert {"啟用", "星期", "時間", "手動範圍（項數，內容已變動）"} <= set(labels)
    rng = next(x for x in a if "手動範圍" in x["message"])
    assert rng["message"].endswith("0 → 2") and rng["actor"] == "amy"
    for x in a:
        assert "10.99" not in x["message"] and "10.99" not in (x["detail_json"] or "")
    dw.save(conn, targets="10.99.9.0/24\n10.99.8.1", by="amy")      # 沒變不記
    assert len(_audits(conn)) == len(a)


# ---------------------------------------------------------------- L-d 冒號項目分辨 IPv6 與寫錯
def test_Ld_含冒號但不是IPv6_算格式不對_不探測(conn):
    db.set_setting(conn, "dispatch_weekly_targets", "10.99.9.1\n2001:db8::1\n10.99.1.5:22")
    db.set_setting(conn, "dispatch_weekly_enabled", "1")
    s = dw.status(conn)
    assert (s["ipv6_skipped"], s["bad_skipped"], s["target_count"]) == (1, 1, 1)
    assert "1 項 IPv6" in s["ipv6_note"] and "1 項格式不對" in s["ipv6_note"]
    st = Starter()
    assert dw.tick(conn, SAT, starter=st)
    assert st.calls[0][0] == "10.99.9.1" and "格式不對 1 項" in st.calls[0][1]["targets_label"]


# ---------------------------------------------------------------- L-e 結果頁重判也看 VMware 歷史
def test_Le_舊批次結果列_位址曾登記VMware_重判成不納管(conn):
    _hw(conn, "E0", "10.99.8.20", "2024-01-01 00:00:00", status="報廢", os_="VMware ESXi, 7.0.3")
    _hw(conn, "L1", "10.99.8.20", "2026-01-01 00:00:00")
    run = conn.execute("INSERT INTO collect_dispatch_run (trigger, status, started_at, target_count) "
                       "VALUES ('manual','ok', datetime('now','localtime'), 1)").lastrowid
    conn.execute("INSERT INTO collect_dispatch_result (run_id, ip, alive, open_ports, route, status, "
                 "asset_serial, registered, message) VALUES (?,?,1,'22','ssh',?, 'L1', 1, '舊訊息')",
                 (run, "10.99.8.20", cd.STATUS_NEEDS_CREDENTIAL))
    conn.commit()
    row = next(r for r in cd.latest_run(conn)["results"] if r["ip"] == "10.99.8.20")
    assert row["status"] == cd.STATUS_NOT_ONBOARDABLE and "曾登記為 VMware 設備" in row["message"]


# ---------------------------------------------------------------- R3 L-1／L-3
def test_R3_L1_cidr有值但解析失敗_列進未解析清單_IPv6另外計數(conn):
    _hw(conn, "A", "10.99.1.5", "2026-01-01 00:00:00")
    _seg(conn, "10.99.300.0/24", "10.99.300.0/24")
    _seg(conn, "2001:db8::/64", "2001:db8::/64")
    ar = dw.auto_range(conn, [])
    assert ar["excluded_unparsed"]["count"] == 1
    assert ar["excluded_unparsed"]["items"] == ["建議排除：10.99.300.0/24"]
    assert ar["ipv6_segments_skipped"] == 1
    assert ar["ips"] == ["10.99.1.5"]


def test_R3_L3_補跑跑完_延後訊息清掉_其他原因照留(conn, monkeypatch):
    dw.save(conn, targets="10.99.9.0/30")
    dw._record_refusal(conn, SAT, "延後：開跑當下進入盤中靜默時段，會在靜默時段結束後補跑", 2, "manual",
                       run_row=False)
    monkeypatch.setattr(cd, "run_dispatch", lambda *a, **k: {"stopped_after": None})
    assert dw.run_catchup(conn)
    assert dw.status(conn)["last_refusal"] is None
    # W-U96b R4：拒跑結案改成「真的跑完」——補跑真的跑完，這一輪開跑前記的拒跑（不論原因）一律結案、搬到診斷層；
    # 沒跑完（盤中暫停／手動停止）照留
    dw._record_refusal(conn, SAT, "暴增：等人確認", 2, "manual", run_row=False)
    db.set_setting(conn, "dispatch_weekly_last_at", "")
    monkeypatch.setattr(cd, "run_dispatch", lambda *a, **k: {"stopped_after": 3})
    dw.run_catchup(conn)
    assert dw.status(conn)["last_refusal"]["reason"] == "暴增：等人確認", "沒跑完不可以結案"
    db.set_setting(conn, "dispatch_weekly_last_at", "")
    monkeypatch.setattr(cd, "run_dispatch", lambda *a, **k: {"stopped_after": None})
    assert dw.run_catchup(conn)
    s = dw.status(conn)
    assert s["last_refusal"] is None and s["last_refusal_resolved"]["reason"] == "暴增：等人確認"


# ---------------------------------------------------------------- W-U96a-R4：試登入證據收窄
def _post(conn, sn, ok=1, at="2026-06-01 00:00:00", results=None):
    """一筆「納管後收集紀錄」（collect_attempt_log kind=post_onboard，target＝序號）。
    results＝逐項結果（照 post_onboard 寫進 detail_json 的樣子）；None＝沒有 detail_json。"""
    import collect_log

    collect_log._ensure(conn)
    detail = None if results is None else json.dumps({"python": "3.11", "results": results}, ensure_ascii=False)
    conn.execute("INSERT INTO collect_attempt_log (at, kind, target, ok, message, detail_json) VALUES (?,?,?,?,?,?)",
                 (at, "post_onboard", sn, ok, "測試", detail))
    conn.commit()


# post_onboard 逐項結果的三種樣子：收到（ok true）、沒收到（ok false）、略過（SKIPPED＝None → ok null、skipped true）
_GOT = {"job": "facts", "label": "硬體", "ok": True, "skipped": False, "message": "ok"}
_MISS = {"job": "audit", "label": "組態檢核", "ok": False, "skipped": False, "message": "沒有檢核腳本"}
_SKIP = {"job": "sched", "label": "排程", "ok": None, "skipped": True, "message": "這個平台不做"}


def _hostname_mode(conn, monkeypatch):
    import machine_identity

    monkeypatch.setattr(machine_identity, "_STATE", dict(machine_identity._STATE))   # 測完還原全域口徑
    conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('machine_key_mode','hostname')")
    conn.commit()
    machine_identity.refresh(conn)
    assert machine_identity._STATE["mode"] == "hostname"


@pytest.mark.parametrize("ok", [1, 0])
def test_R4_多台不同主機_只有納管後收集紀錄_不試(conn, ok):
    _hw(conn, "A", "10.99.6.1", "2025-01-01 00:00:00", host="app11")
    _hw(conn, "B", "10.99.6.1", "2025-02-01 00:00:00", host="app12")
    _post(conn, "B", ok=ok)
    assert cd.multi_active_owner(conn, "10.99.6.1") == ["A", "B"]
    assert _onb(conn, "10.99.6.1") is False
    r, tried = _run(conn, "10.99.6.1")
    assert tried == [] and "多台不同主機" in r["message"]


def test_R4_多台不同主機_只把位址當次要的那筆收集正常_不試(conn):
    _hw(conn, "A", "10.99.6.2", "2025-01-01 00:00:00", host="app13")
    _hw(conn, "B", "10.99.6.9, 10.99.6.2", "2025-02-01 00:00:00", host="app14", ok=1)
    _hw(conn, "C", "10.99.6.2", "2025-03-01 00:00:00", host="app15")
    assert _onb(conn, "10.99.6.2") is False


def test_R4_一台_沒有逐項結果且ok0的納管後收集紀錄_不試(conn):
    _hw(conn, "A", "10.99.6.3", "2025-01-01 00:00:00", host="web11")
    _post(conn, "A", ok=0)                       # 沒有 detail_json（例：整輪失敗那種紀錄）→ 退回看 ok
    assert _onb(conn, "10.99.6.3") is False


# ---- W-U96a-R5：證據 2 看「真的有收到東西」，不看 ok 欄
def test_R5_一台_ok0但有一樣收到_照試(conn):
    _hw(conn, "A", "10.99.6.20", "2025-01-01 00:00:00", host="web20")
    _post(conn, "A", ok=0, results=[_GOT, _MISS, _SKIP])
    assert _onb(conn, "10.99.6.20") is True


def test_R5_一台_ok0且全部沒收到_不試(conn):
    _hw(conn, "A", "10.99.6.21", "2025-01-01 00:00:00", host="web21")
    _post(conn, "A", ok=0, results=[_MISS, dict(_MISS, job="facts")])
    assert _onb(conn, "10.99.6.21") is False


def test_R5_一台_ok1但全部略過_不試(conn):
    _hw(conn, "A", "10.99.6.22", "2025-01-01 00:00:00", host="web22")
    _post(conn, "A", ok=1, results=[_SKIP, dict(_SKIP, job="facts")])
    assert _onb(conn, "10.99.6.22") is False


@pytest.mark.parametrize("ok,want", [(1, True), (0, False)])
def test_R5_一台_沒有detail_json_退回看ok(conn, ok, want):
    _hw(conn, "A", "10.99.6.23", "2025-01-01 00:00:00", host="web23")
    _post(conn, "A", ok=ok)
    assert _onb(conn, "10.99.6.23") is want


@pytest.mark.parametrize("raw", ["不是 JSON", "[]", '{"python": "3.11"}'])
def test_R5_一台_detail_json解析不了或沒有results_退回看ok(conn, raw):
    import collect_log

    _hw(conn, "A", "10.99.6.24", "2025-01-01 00:00:00", host="web24")
    collect_log._ensure(conn)
    conn.execute("INSERT INTO collect_attempt_log (at, kind, target, ok, message, detail_json) VALUES (?,?,?,?,?,?)",
                 ("2026-06-01 00:00:00", "post_onboard", "A", 0, "測試", raw))
    conn.commit()
    assert _onb(conn, "10.99.6.24") is False
    conn.execute("UPDATE collect_attempt_log SET ok=1")
    conn.commit()
    assert _onb(conn, "10.99.6.24") is True


def test_R5_多台_ok0但有收到_不試(conn):
    _hw(conn, "A", "10.99.6.25", "2025-01-01 00:00:00", host="app25")
    _hw(conn, "B", "10.99.6.25", "2025-02-01 00:00:00", host="app26")
    _post(conn, "B", ok=0, results=[_GOT])
    _post(conn, "A", ok=1, results=[_GOT])
    assert _onb(conn, "10.99.6.25") is False


def test_R5_一台_取消納管之前的收到紀錄不算(conn):
    _hw(conn, "A", "10.99.6.26", "2025-01-01 00:00:00", host="web26")
    _post(conn, "A", ok=0, results=[_GOT], at="2025-05-01 00:00:00")
    _audit(conn, "10.99.6.26", "2025-06-01 00:00:00", trig="revoke")
    _audit(conn, "10.99.6.26", "2025-06-02 00:00:00", ok=0)     # 最後一筆不是取消納管
    assert _onb(conn, "10.99.6.26") is False
    _post(conn, "A", ok=0, results=[_GOT], at="2025-07-01 00:00:00")
    assert _onb(conn, "10.99.6.26") is True


def test_R4_一台_ok1的納管後收集紀錄_照試(conn):
    _hw(conn, "A", "10.99.6.4", "2025-01-01 00:00:00", host="web12")
    _post(conn, "A", ok=1)
    assert _onb(conn, "10.99.6.4") is True


@pytest.mark.parametrize("mode", ["legacy", "hostname"])
def test_R4_一台多筆_只有次要那筆收集正常_主要那筆沒證據_不試(conn, monkeypatch, mode):
    if mode == "hostname":
        _hostname_mode(conn, monkeypatch)
    _hw(conn, "A", "10.99.6.5", "2025-01-01 00:00:00", host="web13")
    _hw(conn, "B", "10.99.6.8, 10.99.6.5", "2025-01-01 00:00:00", host="web13", ok=1)
    assert _onb(conn, "10.99.6.5") is False
    _post(conn, "B", ok=1)                       # 次要那筆的納管後收集紀錄也不算
    assert _onb(conn, "10.99.6.5") is False
    if mode == "hostname":                       # 主機名口徑：同名＝同一台
        assert cd.multi_active_owner(conn, "10.99.6.5") == []
        _post(conn, "A", ok=1)                   # 主要那筆有納管後收集紀錄（ok=1）就照試
    else:                                        # 現行口徑：位址格不同＝兩台，只認主要那筆的證據 1
        assert cd.multi_active_owner(conn, "10.99.6.5") == ["A", "B"]
        _post(conn, "A", ok=1)
        assert _onb(conn, "10.99.6.5") is False
        conn.execute("UPDATE hardware SET collect_ok=1, collect_checked_at='2026-12-01 00:00:00' "
                     "WHERE asset_serial='A'")
        conn.commit()
    assert _onb(conn, "10.99.6.5") is True


@pytest.mark.parametrize("ip", ["0.0.0.0", "127.0.0.1", "127.1.2.3", "不是位址"])
def test_R4_佔位與迴路位址_即使收集正常也不試(conn, ip):
    _hw(conn, "A", ip, "2025-01-01 00:00:00", host="box1", ok=1)
    _post(conn, "A", ok=1)
    _audit(conn, ip, "2025-06-01 00:00:00")
    assert _onb(conn, ip) is False


def test_R4_補跑途中又被暫停_延後訊息不清(conn, monkeypatch):
    dw.save(conn, targets="10.99.9.0/30")
    why = "延後：開跑當下進入盤中靜默時段，會在靜默時段結束後補跑"
    dw._record_refusal(conn, SAT, why, 2, "manual", run_row=False)
    monkeypatch.setattr(cd, "run_dispatch", lambda *a, **k: {"stopped_after": 1})
    dw.run_catchup(conn)
    assert dw.status(conn)["last_refusal"]["reason"] == why
    db.set_setting(conn, "dispatch_weekly_last_at", "")
    run = qw.Run("dispatch_weekly_tick")
    run.paused = True
    monkeypatch.setattr(qw, "current", lambda: run)
    monkeypatch.setattr(cd, "run_dispatch", lambda *a, **k: {"stopped_after": None})
    dw.run_catchup(conn)
    assert dw.status(conn)["last_refusal"]["reason"] == why


# ---- W-U96a-R5b：逐項結果格式壞掉不丟例外、退回看 ok；補跑被盤中守門擋下不清延後
@pytest.mark.parametrize("raw", ["", "{壞掉", "123", '"字串"', "null", '{"results": "不是清單"}',
                                 '{"results": {"ok": true}}', '{"results": [1, "x"]}',
                                 '{"results": [{"ok": true, "skipped": false}, "不是物件"]}'])
@pytest.mark.parametrize("ok", [0, 1])
def test_R5b_逐項結果格式不對_不丟例外_退回看ok(conn, raw, ok):
    import collect_log

    _hw(conn, "A", "10.99.6.30", "2025-01-01 00:00:00", host="web30")
    collect_log._ensure(conn)
    conn.execute("INSERT INTO collect_attempt_log (at, kind, target, ok, message, detail_json) VALUES (?,?,?,?,?,?)",
                 ("2026-06-01 00:00:00", "post_onboard", "A", ok, "測試", raw))
    conn.commit()
    row = conn.execute("SELECT * FROM collect_attempt_log WHERE target='A'").fetchone()
    assert cd._post_onboard_got_something(row) is (ok == 1)
    assert _onb(conn, "10.99.6.30") is (ok == 1)


def test_R5b_補跑被盤中守門擋下_延後訊息不清(conn, monkeypatch):
    dw.save(conn, targets="10.99.9.0/30")
    why = "延後：開跑當下進入盤中靜默時段，會在靜默時段結束後補跑"
    dw._record_refusal(conn, SAT, why, 2, "manual", run_row=False)
    monkeypatch.setattr(cd, "run_dispatch", lambda *a, **k: {"refused": True, "quiet_window": True, "reason": "x"})
    dw.run_catchup(conn)
    assert dw.status(conn)["last_refusal"]["reason"] == why
