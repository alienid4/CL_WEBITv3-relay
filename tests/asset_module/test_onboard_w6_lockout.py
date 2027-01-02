"""W6（2.128.11 審查不可併的必修項）：防鎖死與後端擋下。全假連線、假位址 10.99.x、假密碼。"""
import pytest

import batch_onboard_service
import db
import onboard_eligibility
import onboard_engine
import onboard_failures
import onboard_pwguard
import onboard_scope

PW = "FAKE-PW-not-real-1"
PW2 = "FAKE-PW-not-real-2"
DENIED = (255, "Permission denied（帳號或密碼不對，或該帳號不允許 SSH 登入）\n")


@pytest.fixture()
def fake(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSET_DB_PATH", str(tmp_path / "asset.db"))
    monkeypatch.delenv("WEBIT3_WINDOWS_ONBOARD", raising=False)
    db.init_db()
    calls = []
    answer = {"v": DENIED}

    def _exec(host, username, password, command, **kw):
        calls.append((host, password))
        v = answer["v"]
        return v(host, password) if callable(v) else v

    monkeypatch.setattr(onboard_engine, "_ssh_exec", _exec)
    return calls, answer


def _asset(conn, sn, ip, os_text, os_cia=None):
    conn.execute("INSERT INTO hardware (asset_serial, hostname, ip, os, os_cia, asset_status) VALUES (?,?,?,?,?,?)",
                 (sn, sn.lower(), ip, os_text, os_cia, "使用中"))
    conn.commit()


def test_revoke_stops_when_probe_fails(fake, monkeypatch):
    calls, _ = fake
    ran = []
    monkeypatch.setattr(onboard_engine, "_ssh_executor", lambda **kw: ran.append(1))
    r = onboard_engine.revoke("10.99.60.1", "linux", "root", PW, pubkey="ssh-ed25519 AAAATEST x")
    assert not r.ok and "未取消納管" in r.message
    assert ran == [] and len(calls) == 1


def test_keyboard_interactive_counts_as_rejected(fake):
    calls, answer = fake
    answer["v"] = (255, "No supported authentication methods available（對方只接受：publickey, keyboard-interactive）\n")
    first = onboard_engine.probe_target("10.99.60.2", "root", PW)
    assert first["auth_rejected"] and "登入被拒" in first["error"]
    assert onboard_engine.probe_target("10.99.60.2", "root", PW)["error"].startswith(onboard_pwguard.BLOCKED_PREFIX)
    assert len(calls) == 1
    answer["v"] = (255, "No supported authentication methods available（對方只接受：publickey）\n")
    assert not onboard_engine.probe_target("10.99.60.3", "root", PW).get("auth_rejected")


@pytest.mark.parametrize("platform", ["linux", "aix", "windows"])
@pytest.mark.parametrize("os_text,cia", [("Ubuntu 22.04", None), ("N/A", "Ubuntu 22.04"), ("-", "SUSE 15"),
                                          ("Linux", "Oracle Linux 8")])
def test_special_refused_on_every_platform(fake, platform, os_text, cia):
    conn = db.get_connection()
    _asset(conn, "SN-1", "10.99.60.4", os_text, cia)
    why = onboard_eligibility.platform_refusal(conn, "10.99.60.4", "10.99.60.4", platform) or ""
    # OS 只寫「Linux」的另有「疑似設備」那道會先擋；重點是任何平台都不放行
    assert ("特殊系統" in why) or (os_text == "Linux" and "疑似設備" in why)
    assert "特殊系統" in onboard_scope.asset_refusal({"os": os_text, "os_cia": cia})
    conn.close()


@pytest.mark.parametrize("platform", ["linux", "aix", "windows"])
def test_registered_windows_refused_on_every_platform(fake, platform):
    conn = db.get_connection()
    _asset(conn, "SN-W", "10.99.60.5", "Windows Server 2019")
    assert "Windows" in (onboard_eligibility.platform_refusal(conn, "10.99.60.5", "10.99.60.5", platform) or "")
    assert "Windows" in (onboard_eligibility.platform_refusal(conn, "10.99.60.99", "10.99.60.99", "windows") or "")
    conn.close()


def test_tag_does_not_depend_on_address(fake):
    assert onboard_pwguard._tag("root", PW) == onboard_pwguard._tag("root", PW)
    onboard_engine.probe_target("10.99.60.6", "root", PW)
    onboard_engine.probe_target("10.99.60.7", "root", PW)
    conn = db.get_connection()
    assert len({r[0] for r in conn.execute("SELECT tag FROM onboard_pwguard")}) == 1
    conn.close()


def test_attempt_is_written_before_connecting(fake):
    calls, answer = fake
    seen = []

    def _look(host, password):
        conn = db.get_connection()
        seen.extend(r[0] for r in conn.execute("SELECT kind FROM onboard_pwguard WHERE ip = ?", (host,)))
        conn.close()
        return (255, "ssh: connect to host x port 22: Connection refused\n")

    answer["v"] = _look
    onboard_engine.probe_target("10.99.60.8", "root", PW)
    assert seen == ["pending"]
    conn = db.get_connection()
    assert conn.execute("SELECT COUNT(*) FROM onboard_pwguard").fetchone()[0] == 0   # 連不上不留
    conn.close()


def test_cannot_write_record_means_no_connect(fake, monkeypatch):
    calls, _ = fake
    monkeypatch.setattr(onboard_pwguard, "_mark_pending",
                        lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    assert onboard_engine.probe_target("10.99.60.9", "root", PW)["error"].startswith(onboard_pwguard.RETRY_PREFIX)
    assert calls == []


def test_batch_probe_stops_after_three_rejected(fake):
    calls, _ = fake
    targets = [{"ip": f"10.99.61.{i}"} for i in range(1, 11)]
    out = onboard_engine.batch_probe_credentials(targets, "root", [PW])
    assert len(calls) == 3
    assert sum("整批已停止" in r["error"] for r in out) == 7


def test_rejected_flag_survives_later_blocked_message(fake):
    onboard_engine.probe_target("10.99.62.1", "root", PW2)       # 第二組之後會被防鎖死擋下
    out = onboard_engine.batch_probe_credentials([{"ip": "10.99.62.1"}], "root", [PW, PW2])[0]
    assert out["error"].startswith(onboard_pwguard.BLOCKED_PREFIX) and out["auth_rejected"]
    row = onboard_engine.batch_auto_onboard([{"ip": "10.99.62.2"}], "root", [PW], "10.99.0.9",
                                            lambda p: "webit3scan")[0]
    assert row["auth_rejected"]


def test_scheduled_auto_onboard_stops_after_three_rejected(fake, monkeypatch):
    import socket
    import auto_onboard as ao
    import quiet_window
    import root_key
    calls, _ = fake
    for name in ("getaddrinfo", "gethostbyaddr", "gethostbyname", "gethostbyname_ex"):
        monkeypatch.setattr(socket, name, lambda *a, **k: (_ for _ in ()).throw(socket.gaierror(socket.EAI_NONAME, "t")))
    monkeypatch.setattr(onboard_eligibility, "_ptr_lookup", lambda ip: set())
    monkeypatch.setattr(onboard_eligibility, "resolver_health", lambda conn: ("ok", "vc.example"))
    monkeypatch.setattr(quiet_window, "checkpoint", lambda *a, **k: True)
    monkeypatch.setattr(root_key, "deploy_enabled", lambda *a, **k: True)
    conn = db.get_connection()
    ips = [f"10.99.63.{i}" for i in range(1, 7)]
    monkeypatch.setattr(ao, "find_candidates", lambda c: [{"ip": i, "platform": "linux"} for i in ips])

    def _ex(**kw):
        raise AssertionError("不該執行")

    real = onboard_engine.onboard
    monkeypatch.setattr(onboard_engine, "onboard", lambda **kw: real(**{**kw, "executor": None}))
    r = ao.run_auto_onboard(conn, "10.99.0.9", pubkey="ssh-ed25519 AAAATEST x", executor=_ex,
                            cred_lookup=lambda ip: ("c", "root", PW))
    assert len(calls) == 3
    assert sum("整批已停止" in d["message"] for d in r["details"]) == 3
    conn.close()


def test_auth_timeout_is_not_called_password_changed(fake):
    calls, answer = fake

    class AuthenticationException(Exception):
        pass

    answer["v"] = (255, onboard_engine._ssh_error_text("10.99.60.10", AuthenticationException("Authentication timeout.")))
    err = onboard_engine.probe_target("10.99.60.10", "root", PW)["error"]
    assert "認證逾時" in err and "登入被拒" not in err
    again = onboard_engine.probe_target("10.99.60.10", "root", PW)["error"]
    assert again.startswith(onboard_pwguard.TIMEOUT_PREFIX) and len(calls) == 1
    for msg in (err, again):
        assert onboard_failures.classify_reason("connect", msg) == onboard_failures.REASON_AUTH_TIMEOUT
        assert not batch_onboard_service._auth_rejected(msg)
    conn = db.get_connection()
    assert "認證逾時" in onboard_pwguard.locked_rows(conn)[0]["state"]
    conn.close()


def test_fail_count_only_counts_real_connections(fake):
    conn = db.get_connection()
    for msg, stage in (("登入被拒（帳號或密碼不對）", "connect"), ("密碼已改（待負責人），沒有連線：x", "connect"),
                       ("密碼已改（待負責人），沒有連線：x", "connect")):
        conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message, created_at) "
                     "VALUES ('10.99.60.11', 'linux', 'manual', 0, ?, ?, datetime('now','localtime'))", (stage, msg))
    conn.commit()
    assert onboard_failures.current_failures(conn)[0]["fail_count"] == 1
    conn.close()


def test_empty_key_file_says_why_and_what_to_do(fake):
    calls, _ = fake
    onboard_pwguard._key_path().write_bytes(b"")
    err = onboard_engine.probe_target("10.99.60.12", "root", PW)["error"]
    assert "onboard_pwguard.key" in err and "改名" in err and calls == []


# ---- W7（複審順修）----
def _rows(sql="SELECT COUNT(*) FROM onboard_pwguard"):
    conn = db.get_connection()
    try:
        return conn.execute(sql).fetchone()[0]
    finally:
        conn.close()


def test_success_leaves_no_fingerprint(fake):
    _, answer = fake
    answer["v"] = (0, "Linux\n")
    onboard_engine.probe_target("10.99.64.1", "root", PW)
    assert _rows() == 0


def test_old_table_without_kind_is_upgraded(fake):
    conn = db.get_connection()
    conn.execute("DROP TABLE IF EXISTS onboard_pwguard")
    conn.execute("CREATE TABLE onboard_pwguard (ip TEXT NOT NULL, username TEXT NOT NULL, tag TEXT NOT NULL, "
                 "first_failed_at TEXT NOT NULL, last_failed_at TEXT NOT NULL, released_at TEXT, released_by TEXT, "
                 "PRIMARY KEY (ip, username, tag))")
    conn.execute("INSERT INTO onboard_pwguard VALUES ('10.99.64.2','root','abcd','t1','t2',NULL,NULL)")
    conn.commit()
    assert onboard_pwguard.locked_rows(conn)[0]["state"] == onboard_pwguard.STATE_LOCKED
    conn.close()


def test_busy_database_is_not_called_password_changed(fake, monkeypatch):
    import sqlite3
    calls, _ = fake

    def _busy(*a):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(onboard_pwguard, "_mark_pending", _busy)
    err = onboard_engine.probe_target("10.99.64.3", "root", PW)["error"]
    assert err.startswith("沒有連線，稍後再試") and "密碼已改" not in err and calls == []
    assert onboard_failures.classify_reason("connect", err) == onboard_failures.REASON_OTHER
    assert not batch_onboard_service._auth_rejected(err)


def test_dispatch_fail_count_only_counts_real_connections(fake):
    import collect_dispatch
    conn = db.get_connection()
    for msg in ("登入被拒（帳號或密碼不對）", "密碼已改（待負責人），沒有連線：x", "沒有連線，稍後再試：x"):
        conn.execute("INSERT INTO onboard_audit (target_ip, platform, trigger, ok, stage, message, created_at) "
                     "VALUES ('10.99.64.4', 'linux', 'manual', 0, 'connect', ?, datetime('now','localtime'))", (msg,))
    conn.commit()
    assert collect_dispatch._last_onboard_failure(conn, "10.99.64.4")["fail_count"] == 1
    conn.close()
