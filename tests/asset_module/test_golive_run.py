"""新機上線按 A（golive_run）：鎖定／解鎖、能不能按、排隊、紀錄。全部假資料、假 IP（10.99.x），不連任何主機。"""
import datetime as dt
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import golive_run as gr  # noqa: E402

NOW = dt.datetime(2026, 12, 5, 19, 0, 0)


@pytest.fixture()
def conn(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    monkeypatch.setenv("ASSET_DB_PATH", str(p))
    db.init_db(p)
    c = db.get_connection(p)
    c.execute("UPDATE feature_flags SET enabled = 1 WHERE module_key = 'golive_run'")
    gr.set_config(c, {"operators": ["sp1", "sp2"]}, "boss", NOW)
    yield c
    c.close()


def _host(conn, serial="N1", status="待上線", env="測試", os="Red Hat Enterprise Linux 9.4", ip="10.99.31.11"):
    conn.execute("INSERT INTO hardware (asset_serial, asset_status, environment, hostname, os, ip) VALUES (?,?,?,?,?,?)",
                 (serial, status, env, "newhost01", os, ip))
    conn.commit()
    return serial


def _exec(**res):
    seen = {}

    def run(job, secrets, progress):
        seen["job"], seen["pw"] = job, dict(secrets)
        progress("執行工具")
        return {"ok": True, "verdict": "pass", **res}
    run.seen = seen
    return run


def _go(conn, serial, mode="a", user="sp1", ex=None, **kw):
    kw.setdefault("now", NOW)
    kw.setdefault("market_hours", False)
    kw.setdefault("ticket", "CHG-1")
    jid = gr.submit(conn, serial, mode, user, **kw)
    return gr.run_job(conn, jid, ex or _exec(), {"password": "s3cret"}, now_fn=lambda: NOW)


# ---------------------------------------------------------------- 功能開關與環境判定
def test_功能開關預設關閉(tmp_path):
    p = tmp_path / "x.db"
    db.init_db(p)
    c = db.get_connection(p)
    assert gr.enabled(c) is False
    s = _host(c)
    with pytest.raises(gr.Denied) as e:
        gr.check_allowed(c, s, "check", "sp1", ticket="T", now=NOW, market_hours=False)
    assert e.value.code == "disabled"


def test_環境沒填或認不得當正式(conn):
    assert gr.is_test_env({"environment": "測試"}) is True
    assert gr.is_test_env({"environment": "正式"}) is False
    assert gr.is_test_env({"environment": ""}) is False
    assert gr.is_test_env({"environment": "不知道是什麼"}) is False


# ---------------------------------------------------------------- 鎖定四種原因
def test_待上線新機沒跑過工具_沒鎖(conn):
    st = gr.lock_state(conn, _host(conn))
    assert st["locked"] is False and st["code"] is None


def test_使用中主機一律先鎖(conn):
    st = gr.lock_state(conn, _host(conn, status="使用中"))
    assert (st["locked"], st["code"]) == (True, "in_use")


def test_手動標記交PAM_鎖_記誰何時_重複標不改(conn):
    s = _host(conn)
    st = gr.mark_pam(conn, s, "sp1", "已交", NOW)
    assert (st["code"], st["by"], st["at"]) == ("pam_marked", "sp1", "2026-12-05 19:00:00")
    st2 = gr.mark_pam(conn, s, "sp2", "", NOW + dt.timedelta(hours=1))
    assert st2["by"] == "sp1"
    assert [a["action"] for a in gr.list_audit(conn, s)].count("pam_mark") == 1


@pytest.mark.parametrize("state,code", [("changed_since", "pw_changed"), ("unknown", "pw_unknown"),
                                        ("亂七八糟", "pw_unknown"), (None, "pw_unknown")])
def test_工具回報密碼變過或判斷不出_鎖(conn, state, code):
    s = _host(conn)
    _go(conn, s, "check", ex=_exec(root_pw_state=state))
    st = gr.lock_state(conn, s)
    assert (st["locked"], st["code"]) == (True, code)


def test_工具回報是工具設定的_不鎖(conn):
    s = _host(conn)
    _go(conn, s, "a", ex=_exec(root_pw_state="set_by_golive"))
    assert gr.lock_state(conn, s)["locked"] is False


def test_示範結果不改鎖定狀態(conn):
    s = _host(conn)
    j = _go(conn, s, "a", ex=gr.demo_executor)
    assert j["simulated"] == 1 and j["status"] == "ok"
    assert gr.lock_state(conn, s)["tool_pw_state"] is None


def test_標記優先於工具狀態(conn):
    s = _host(conn)
    _go(conn, s, "check", ex=_exec(root_pw_state="changed_since"))
    gr.mark_pam(conn, s, "sp1", "", NOW)
    assert gr.lock_state(conn, s)["code"] == "pam_marked"


# ---------------------------------------------------------------- 能不能按
def test_鎖住時A被拒_只檢查可以(conn):
    s = _host(conn)
    gr.mark_pam(conn, s, "sp1", "", NOW)
    with pytest.raises(gr.Denied) as e:
        gr.submit(conn, s, "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert e.value.code == "locked"
    j = _go(conn, s, "check")
    assert j["status"] == "ok" and j["options"]["reboot"] is False and j["reboot"] == 0


def test_不在名單上_兩種都不行(conn):
    s = _host(conn)
    for mode in gr.MODES:
        with pytest.raises(gr.Denied) as e:
            gr.submit(conn, s, mode, "路人", ticket="CHG-1", now=NOW, market_hours=False)
        assert e.value.code == "not_operator"


def test_VMware設備與非Linux不行(conn):
    v = _host(conn, "V1", os="VMware ESXi 8.0")
    w = _host(conn, "W1", os="Windows Server 2022", ip="10.99.31.12")
    # W-B122-BE-R6：上線設定改走 vmware_connect_refusal——主機名跟 ESXi 那筆相同（同名＝同一台）也會被當 VMware 擋，
    # 這裡要測的是「非 Linux」，所以給 W1 自己的主機名
    conn.execute("UPDATE hardware SET hostname = 'winhost01' WHERE asset_serial = 'W1'")
    conn.commit()
    codes = []
    for s in (v, w):
        with pytest.raises(gr.Denied) as e:
            gr.submit(conn, s, "check", "sp1", ticket="T", now=NOW, market_hours=False)
        codes.append(e.value.code)
    assert codes == ["vmware", "not_linux"]


def test_正式環境按A一定要工單號_測試環境可用備註(conn):
    p = _host(conn, "P1", env="正式")
    with pytest.raises(gr.Denied) as e:
        gr.submit(conn, p, "a", "sp1", ticket="", note="只是測試", now=NOW, market_hours=False)
    assert e.value.code == "need_ticket"
    t = _host(conn, "T1", env="測試", ip="10.99.31.13")
    assert gr.submit(conn, t, "a", "sp1", ticket="", note="測試機演練", now=NOW, market_hours=False)
    t2 = _host(conn, "T2", env="測試", ip="10.99.31.14")
    with pytest.raises(gr.Denied):
        gr.submit(conn, t2, "a", "sp1", ticket="", note="", now=NOW, market_hours=False)


def test_盤中正式環境不能按A_只檢查與測試環境可以_可在設定關掉(conn):
    p = _host(conn, "P1", env="正式")
    with pytest.raises(gr.Denied) as e:
        gr.submit(conn, p, "a", "sp1", ticket="CHG-1", now=NOW, market_hours=True)
    assert e.value.code == "market_hours"
    assert gr.submit(conn, p, "check", "sp1", ticket="CHG-1", now=NOW, market_hours=True)
    t = _host(conn, "T1", env="測試", ip="10.99.31.13")
    assert gr.submit(conn, t, "a", "sp1", ticket="CHG-1", now=NOW, market_hours=True)
    p2 = _host(conn, "P2", env="正式", ip="10.99.31.15")
    gr.set_config(conn, {"block_market_hours": 0}, "boss", NOW)
    assert gr.submit(conn, p2, "a", "sp1", ticket="CHG-1", now=NOW, market_hours=True)


def test_同一台同時只能一個工作(conn):
    s = _host(conn)
    gr.submit(conn, s, "check", "sp1", ticket="T", now=NOW, market_hours=False)
    with pytest.raises(gr.Busy) as e:
        gr.submit(conn, s, "check", "sp2", ticket="T", now=NOW, market_hours=False)
    assert "sp1" in e.value.message


def test_連續登入失敗三次暫停三十分鐘(conn):
    s = _host(conn)
    bad = lambda job, sec, prog: {"ok": False, "error_kind": "login", "error": "密碼不對"}  # noqa: E731
    for _ in range(3):
        _go(conn, s, "check", ex=bad)
    with pytest.raises(gr.Denied) as e:
        gr.submit(conn, s, "check", "sp1", ticket="T", now=NOW + dt.timedelta(minutes=10), market_hours=False)
    assert e.value.code == "login_paused"
    assert gr.submit(conn, s, "check", "sp1", ticket="T", now=NOW + dt.timedelta(minutes=31), market_hours=False)


def test_按鈕狀態跟送出同一把尺(conn):
    s = _host(conn)
    b = gr.buttons(conn, s, "sp1", NOW, market_hours=False)
    assert b["a"]["ok"] and b["check"]["ok"]
    gr.mark_pam(conn, s, "sp1", "", NOW)
    b = gr.buttons(conn, s, "sp1", NOW, market_hours=False)
    assert (b["a"]["ok"], b["a"]["code"], b["check"]["ok"]) == (False, "locked", True)


# ---------------------------------------------------------------- 解鎖票
def test_解鎖票_單次_綁人_要工單與原因(conn):
    s = _host(conn)
    gr.mark_pam(conn, s, "sp1", "", NOW)
    with pytest.raises(gr.Denied):
        gr.grant_unlock(conn, s, "boss", "sp1", "", "標錯了要重跑", NOW)
    with pytest.raises(gr.Denied):
        gr.grant_unlock(conn, s, "boss", "sp1", "CHG-9", "", NOW)
    with pytest.raises(gr.Denied):
        gr.grant_unlock(conn, s, "boss", "路人", "CHG-9", "標錯了要重跑", NOW)
    gr.grant_unlock(conn, s, "boss", "sp1", "CHG-9", "標錯了要重跑", NOW)
    with pytest.raises(gr.Denied) as e:          # 票是給 sp1 的，sp2 不能用
        gr.submit(conn, s, "a", "sp2", ticket="CHG-9", now=NOW, market_hours=False)
    assert e.value.code == "locked"
    with pytest.raises(gr.Denied) as e:          # 票綁工單：工單號不同不能用（檢核 2）
        gr.submit(conn, s, "a", "sp1", ticket="CHG-OTHER", now=NOW, market_hours=False)
    assert e.value.code == "unlock_ticket"
    j = _go(conn, s, "a", user="sp1", ticket="CHG-9")
    assert j["status"] == "ok" and j["unlock_id"]
    assert gr.lock_state(conn, s)["code"] == "pam_marked"        # 解鎖票不改鎖定狀態
    with pytest.raises(gr.Denied) as e:          # 用過就沒了
        gr.submit(conn, s, "a", "sp1", ticket="CHG-9", now=NOW, market_hours=False)
    assert e.value.code == "locked"


def test_解鎖票兩小時過期_可撤銷_沒鎖不能開(conn):
    s = _host(conn)
    with pytest.raises(gr.Denied) as e:
        gr.grant_unlock(conn, s, "boss", "sp1", "CHG-9", "標錯了要重跑", NOW)
    assert e.value.code == "not_locked"
    gr.mark_pam(conn, s, "sp1", "", NOW)
    t = gr.grant_unlock(conn, s, "boss", "sp1", "CHG-9", "標錯了要重跑", NOW)
    assert t["expires_at"] == "2026-12-05 21:00:00"
    with pytest.raises(gr.Denied):
        gr.submit(conn, s, "a", "sp1", ticket="CHG-9", now=NOW + dt.timedelta(minutes=121), market_hours=False)
    t2 = gr.grant_unlock(conn, s, "boss", "sp1", "CHG-9", "標錯了要重跑", NOW)
    assert gr.revoke_unlock(conn, t2["id"], "boss", NOW) is True
    with pytest.raises(gr.Denied):
        gr.submit(conn, s, "a", "sp1", ticket="CHG-9", now=NOW, market_hours=False)
    acts = [a["action"] for a in gr.list_audit(conn, s)]
    assert acts.count("unlock_grant") == 2 and acts.count("unlock_revoke") == 1


# ---------------------------------------------------------------- 執行、密碼、報告、紀錄
def test_密碼只交給執行器_跑完清掉_資料庫找不到(conn, tmp_path):
    s = _host(conn)
    ex = _exec(root_pw_state="set_by_golive", reports={"../../etc/報告 1.html": b"<html>ok</html>"},
               tool_version="1.6.19", summary={"counts": {"pass": 40}})
    jid = gr.submit(conn, s, "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    secrets = {"password": "s3cret-ZZ"}
    j = gr.run_job(conn, jid, ex, secrets, now_fn=lambda: NOW)
    assert ex.seen["pw"] == {"password": "s3cret-ZZ"} and secrets == {}
    dump = "\n".join(conn.iterdump())
    assert "s3cret-ZZ" not in dump
    assert j["verdict"] == "pass" and j["tool_version"] == "1.6.19" and j["summary"]["counts"]["pass"] == 40
    (name, size), = j["reports"].items()
    assert "/" not in name and ".." not in name.replace(".html", "") and size == 15
    p = gr.report_path(conn, jid, name)
    assert p and p.read_bytes() == b"<html>ok</html>" and tmp_path in p.parents
    assert gr.report_path(conn, jid, "../t.db") is None


def test_執行器丟例外_記失敗_不卡在執行中(conn):
    s = _host(conn)

    def boom(job, sec, prog):
        raise RuntimeError("連不上")
    j = _go(conn, s, "check", ex=boom)
    assert (j["status"], j["error_kind"]) == ("failed", "tool") and "連不上" in j["error"]
    assert gr.submit(conn, s, "check", "sp1", ticket="T", now=NOW, market_hours=False)


def test_工具沒講結論_當無法判斷不當通過(conn):
    j = _go(conn, _host(conn), "check", ex=lambda job, sec, prog: {"ok": True})
    assert j["verdict"] == "unknown"


def test_重開機選項_A預設照設定_只檢查一律不重開(conn):
    a = _go(conn, _host(conn, "A1"), "a")
    assert a["reboot"] == 1
    b = _go(conn, _host(conn, "A2", ip="10.99.31.21"), "a", options={"reboot": False})
    assert b["reboot"] == 0
    c = _go(conn, _host(conn, "A3", ip="10.99.31.22"), "check", options={"reboot": True})
    assert c["reboot"] == 0


def test_排隊中可取消_服務重啟標中斷(conn):
    s = _host(conn)
    jid = gr.submit(conn, s, "check", "sp1", ticket="T", now=NOW, market_hours=False)
    assert gr.cancel(conn, jid, "sp1", NOW) is True
    assert gr.get_job(conn, jid)["status"] == "cancelled"
    jid2 = gr.submit(conn, s, "check", "sp1", ticket="T", now=NOW, market_hours=False)
    assert gr.recover_after_restart(conn, NOW) == 1
    assert gr.get_job(conn, jid2)["status"] == "interrupted"
    assert gr.cancel(conn, jid2, "sp1", NOW) is False


def test_執行紀錄有誰何時哪台哪張工單做什麼結果_可篩月份(conn):
    s = _host(conn)
    _go(conn, s, "a", ticket="CHG-77", src_ip="10.99.9.9")
    j, = gr.list_jobs(conn, month="2026-12")
    assert (j["by_user"], j["asset_serial"], j["ip"], j["ticket"], j["mode"], j["status"], j["queued_at"][:10], j["src_ip"]) == \
        ("sp1", s, "10.99.31.11", "CHG-77", "a", "ok", "2026-12-05", "10.99.9.9")
    assert gr.list_jobs(conn, month="2026-11") == []
    assert {"submit", "finish"} <= {a["action"] for a in gr.list_audit(conn, s, month="2026-12")}


def test_設定_範圍檢查_異動留紀錄(conn):
    with pytest.raises(gr.Denied):
        gr.set_config(conn, {"unlock_minutes": 9999}, "boss", NOW)
    with pytest.raises(gr.Denied):
        gr.set_config(conn, {"不存在": 1}, "boss", NOW)
    cfg = gr.set_config(conn, {"unlock_minutes": 60, "operators": ["sp1", "sp3"]}, "boss", NOW)
    assert cfg["unlock_minutes"] == 60 and cfg["operators"] == ["sp1", "sp3"]
    logs = gr.list_audit(conn)
    chg = next(a for a in logs if a["action"] == "config_change")
    assert chg["detail"] == {"key": "unlock_minutes", "before": 120, "after": 60} and chg["actor"] == "boss"
    ops = next(a for a in logs if a["action"] == "config_operators")
    assert ops["detail"] == {"added": ["sp3"], "removed": ["sp2"]}


# ---------------------------------------------------------------- 作業系統與版本
@pytest.mark.parametrize("text,fam,major", [
    ("Red Hat Enterprise Linux 9.4", "rhel", 9), ("RHEL 8.10", "rhel", 8), ("Rocky Linux release 9.3 (Blue Onyx)", "rhel", 9),
    ("Red Hat Enterprise Linux Server release 7.9 (Maipo)", "rhel", 7), ("Red Hat Enterprise Linux 10.0", "rhel", 10),
    ("Ubuntu 22.04.4 LTS", "ubuntu", 22), ("Debian GNU/Linux 12 (bookworm)", "debian", 12),
    ("SUSE Linux Enterprise Server 15 SP4", "sles", 15), ("Linux", None, None), ("", None, None),
])
def test_從登記的作業系統拆發行版與大版號(text, fam, major):
    i = gr.os_info(text)
    assert (i["family"], i["major"]) == (fam, major)


def test_作業系統只寫Linux_疑似設備_連只檢查也不連(conn):
    """W-U136：登記只寫「Linux」＝疑似設備・待確認——上線檢查也會連線，A 與只檢查都擋（原因寫疑似設備）。"""
    import appliance_suspect
    s = _host(conn, os="Linux")
    for mode in ("a", "check"):
        with pytest.raises(gr.Denied) as e:
            gr.submit(conn, s, mode, "sp1", ticket="CHG-1", now=NOW, market_hours=False)
        assert appliance_suspect.LABEL in e.value.message


@pytest.mark.parametrize("os_text", ["Red Hat Enterprise Linux Server release 7.9",
                                     "SUSE Linux Enterprise Server 15 SP4"])
def test_工具不支援或看不出版本_不能按A_可以只檢查(conn, os_text):
    s = _host(conn, os=os_text)
    with pytest.raises(gr.Denied) as e:
        gr.submit(conn, s, "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert e.value.code == "os_unsupported"
    assert gr.submit(conn, s, "check", "sp1", ticket="CHG-1", now=NOW, market_hours=False)


def test_支援版本清單可在設定改_留紀錄(conn):
    s = _host(conn, os="Red Hat Enterprise Linux Server release 7.9")
    gr.set_config(conn, {"supported_os": {"rhel": [7, 8, 9, 10]}}, "boss", NOW)
    assert gr.submit(conn, s, "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert any(a["detail"].get("key") == "supported_os" for a in gr.list_audit(conn) if a["action"] == "config_change")


@pytest.mark.parametrize("os_text", ["Red Hat Enterprise Linux 8.10", "Red Hat Enterprise Linux 9.4", "Red Hat Enterprise Linux 10.0"])
def test_RHEL_8_9_10_預設都可以按A(conn, os_text):
    assert gr.submit(conn, _host(conn, os=os_text), "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)


# ---------------------------------------------------------------- Antigravity 檢核 12-05 補的
def test_送出再取消_不能把登入失敗次數歸零(conn):
    s = _host(conn)
    bad = lambda job, sec, prog: {"ok": False, "error_kind": "login", "error": "denied"}  # noqa: E731
    for _ in range(2):
        _go(conn, s, "check", ex=bad)
    jid = gr.submit(conn, s, "check", "sp1", ticket="T", now=NOW, market_hours=False)
    gr.cancel(conn, jid, "sp1", NOW)
    _go(conn, s, "check", ex=bad)
    with pytest.raises(gr.Denied) as e:
        gr.submit(conn, s, "check", "sp1", ticket="T", now=NOW, market_hours=False)
    assert e.value.code == "login_paused"


def test_同一位址登記在使用中資產_不能按A(conn):
    s = _host(conn, "T1", env="測試")
    _host(conn, "P1", status="使用中", env="正式")            # 同一個位址 10.99.31.11
    with pytest.raises(gr.Denied) as e:
        gr.submit(conn, s, "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert e.value.code == "ip_shared"


@pytest.mark.parametrize("ip", ["127.0.0.1", "169.254.169.254", "-oProxyCommand=x", "10.99.1.1,10.99.1.2"])
def test_位址不是單一可連主機_不連(conn, ip):
    s = _host(conn, ip=ip)
    with pytest.raises(gr.Denied) as e:
        gr.submit(conn, s, "check", "sp1", ticket="T", now=NOW, market_hours=False)
    assert e.value.code == "bad_ip"


def test_真的跑完沒回報密碼狀態_當判斷不出_鎖(conn):
    s = _host(conn)
    _go(conn, s, "check", ex=_exec())
    assert gr.lock_state(conn, s)["code"] == "pw_unknown"


def test_用解鎖票跑A_不會把變過降回工具設定的(conn):
    s = _host(conn)
    _go(conn, s, "check", ex=_exec(root_pw_state="changed_since"))
    gr.grant_unlock(conn, s, "boss", "sp1", "CHG-9", "要重設密碼", NOW)
    _go(conn, s, "a", ticket="CHG-9", ex=_exec(root_pw_state="set_by_golive"))
    assert gr.lock_state(conn, s)["code"] == "pw_changed"


def test_標記交PAM_取消排隊中的A_作廢解鎖票(conn):
    s = _host(conn)
    jid = gr.submit(conn, s, "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    gr.mark_pam(conn, s, "sp2", "", NOW)
    assert gr.get_job(conn, jid)["status"] == "cancelled"
    gr.grant_unlock(conn, s, "boss", "sp1", "CHG-9", "標錯了要重跑", NOW)
    gr.mark_pam(conn, s, "sp2", "", NOW)                      # 已標過再標一次：票照樣作廢
    assert gr.lock_state(conn, s, "sp1", NOW)["unlock"] is None


def test_開始前被鎖住_不碰主機(conn):
    s = _host(conn)
    jid = gr.submit(conn, s, "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    conn.execute("INSERT INTO golive_run_lock (asset_serial, tool_pw_state) VALUES (?, 'unknown')", (s,))
    conn.commit()
    ex = _exec()
    j = gr.run_job(conn, jid, ex, {}, now_fn=lambda: NOW)
    assert j["status"] == "failed" and j["error_kind"] == "precheck" and "job" not in ex.seen


def test_錯誤訊息遮掉密碼(conn):
    s = _host(conn)
    jid = gr.submit(conn, s, "check", "sp1", ticket="T", now=NOW, market_hours=False)

    def boom(job, sec, prog):
        raise RuntimeError(f"ssh failed pw={sec['password']}")
    j = gr.run_job(conn, jid, boom, {"password": "Pw-xyz-987"}, now_fn=lambda: NOW)
    assert "Pw-xyz-987" not in (j["error"] or "") and "＊＊＊" in j["error"]


def test_報告檔名與大小有限制(conn, tmp_path, monkeypatch):
    monkeypatch.setattr(gr, "report_root", lambda: tmp_path / "r")
    monkeypatch.setattr(gr, "REPORT_MAX_FILE", 10)
    s = _host(conn)
    j = _go(conn, s, "check", ex=_exec(reports={"CON.txt": b"a", "../x.html": b"b", "big.bin": b"x" * 11}))
    assert set(j["reports"]) == {"_CON.txt", "x.html"}


def test_設定型別錯整份不寫(conn):
    before = gr.get_config(conn)
    for bad in ({"operators": "alice"}, {"unlock_minutes": True}, {"supported_os": {"rhel": "10"}},
                {"supported_os": {"windows": [10]}}, {"unlock_minutes": 60, "nope": 1}):
        with pytest.raises(gr.Denied):
            gr.set_config(conn, bad, "boss", NOW)
    assert gr.get_config(conn) == before


@pytest.mark.parametrize("text", ["Ubuntu (2024)", "Red Hat Enterprise Linux (64-bit)", "RHEL 100", "Debian 120"])
def test_版本號不會從年份架構或長數字截出來(text):
    info = gr.os_info(text)
    assert info["major"] not in (20, 64, 10, 12)


def test_同一位址另一筆待上線但已鎖或是正式環境_也不能按A(conn):
    s = _host(conn, "T1", env="測試")
    _host(conn, "T2", env="測試")
    gr.mark_pam(conn, "T2", "sp1", "", NOW)
    with pytest.raises(gr.Denied) as e:
        gr.submit(conn, s, "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)
    assert e.value.code == "ip_shared"
    s3 = _host(conn, "T3", env="測試", ip="10.99.31.40")
    _host(conn, "P3", env="正式", ip="10.99.31.40")
    with pytest.raises(gr.Denied):
        gr.submit(conn, s3, "a", "sp1", ticket="CHG-1", now=NOW, market_hours=False)


def test_已用掉的解鎖票撤銷回沒撤到(conn):
    s = _host(conn)
    gr.mark_pam(conn, s, "sp1", "", NOW)
    uid = gr.grant_unlock(conn, s, "boss", "sp1", "CHG-9", "標錯了要重跑", NOW)["id"]
    gr.submit(conn, s, "a", "sp1", ticket="CHG-9", now=NOW, market_hours=False)
    assert gr.revoke_unlock(conn, uid, "boss", NOW) is False
