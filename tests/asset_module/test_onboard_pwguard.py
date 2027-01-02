"""防鎖死（2027-01-01）：同一台同一組密碼只試一次；不存密碼；換密碼或人工解除才可再試。全假連線，10.99.x。"""
import sqlite3

import pytest

import batch_onboard_service
import db
import onboard_engine
import onboard_failures
import onboard_pwguard

IP = "10.99.41.1"
PW = "FAKE-PW-not-real-1"


@pytest.fixture()
def fake_ssh(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSET_DB_PATH", str(tmp_path / "asset.db"))
    calls = []
    answer = {"v": (255, "Permission denied（帳號或密碼不對，或該帳號不允許 SSH 登入）\n")}

    def _exec(host, username, password, command, **kw):
        calls.append((host, username))
        return answer["v"]

    monkeypatch.setattr(onboard_engine, "_ssh_exec", _exec)
    return calls, answer


def _probe(pw=PW, ip=IP):
    return onboard_engine.probe_target(ip, "root", pw)


def test_same_password_second_time_does_not_connect(fake_ssh):
    calls, _ = fake_ssh
    assert "登入被拒" in _probe()["error"]
    again = _probe()["error"]
    assert again.startswith(onboard_pwguard.BLOCKED_PREFIX)
    assert len(calls) == 1
    # 別台、別組密碼照試
    _probe(ip="10.99.41.2")
    _probe(pw="FAKE-PW-not-real-2")
    assert len(calls) == 3


def test_network_failure_is_not_recorded(fake_ssh):
    calls, answer = fake_ssh
    answer["v"] = (255, "ssh: connect to host 10.99.41.1 port 22: Connection timed out\n")
    _probe()
    _probe()
    assert len(calls) == 2


def test_release_and_success_unlock(fake_ssh):
    calls, answer = fake_ssh
    _probe()
    conn = db.get_connection()
    assert [(r["ip"], r["tried"]) for r in onboard_pwguard.locked_rows(conn)] == [(IP, 1)]
    assert onboard_pwguard.release(conn, IP, "root", "admin") == 1
    assert onboard_pwguard.locked_rows(conn) == []
    _probe()                       # 解除後可再試一次
    assert len(calls) == 2
    answer["v"] = (0, "Linux\n0\n")
    _probe(pw="FAKE-PW-not-real-3")  # 別組密碼登入成功 → 自動解除
    assert onboard_pwguard.locked_rows(conn) == []
    conn.close()


def test_password_never_stored(fake_ssh, tmp_path):
    _probe()
    raw = sqlite3.connect(db.get_db_path())
    dump = "\n".join(raw.iterdump())
    raw.close()
    assert PW not in dump
    for f in tmp_path.iterdir():
        assert PW.encode() not in f.read_bytes()
    tag = sqlite3.connect(db.get_db_path()).execute("SELECT tag FROM onboard_pwguard").fetchone()[0]
    assert len(tag) == 2 * onboard_pwguard.TAG_BYTES


def test_blocked_message_classified_as_credential(fake_ssh):
    _probe()
    msg = "探測失敗，未執行納管：" + _probe()["error"]
    assert onboard_failures.category_of("connect", msg) == onboard_failures.CAT_CREDENTIAL


def test_batch_auth_rejected_rule():
    assert batch_onboard_service._auth_rejected("登入被拒——帳號或密碼不對")
    assert not batch_onboard_service._auth_rejected(onboard_pwguard.BLOCKED_PREFIX + "：…")
    assert not batch_onboard_service._auth_rejected("連不到這台的 22 埠（逾時）")


# ---- 非標準系統不連線、Windows 不嘗試、清單與匯出一致 ----
def test_os_scope():
    import onboard_scope as s

    for t in ("Red Hat Enterprise Linux 8.6", "RHEL 7", "CentOS 7.9", "Debian GNU/Linux 12", "Rocky Linux 9"):
        assert s.os_scope(t) == s.STANDARD, t
    for t in ("Red Hat Enterprise Linux CoreOS 4.14", "RHCOS", "VMware ESXi 7", "Ubuntu 22.04",
              "SUSE Linux Enterprise 15", "Oracle Linux 8", "AlmaLinux 9", "FireEye客製化系統(Linux)"):
        assert s.os_scope(t) == s.SPECIAL, t
    for t in ("", None, "Linux", "N/A"):
        assert s.os_scope(t) == s.UNKNOWN, t
    assert s.os_scope("Windows Server 2019") == s.WINDOWS
    assert s.os_scope("AIX 7.2") == s.AIX


def test_special_asset_is_refused_before_login():
    import onboard_scope as s

    assert s.asset_refusal({"os": "Ubuntu 22.04"}).startswith(s.SPECIAL_PREFIX)
    assert s.asset_refusal({"os": "", "os_cia": "Ubuntu 22.04"}).startswith(s.SPECIAL_PREFIX)
    assert s.asset_refusal({"os": "RHEL 8"}) is None and s.asset_refusal({"os": ""}) is None and s.asset_refusal(None) is None
    assert onboard_failures.category_of("refused", s.special_why("Ubuntu")) == onboard_failures.CAT_SPECIAL


def test_platform_allowlist_is_four_distros():
    assert onboard_engine.load_platform_rules()["allowed_ids"] == ["rhel", "centos", "rocky", "debian"]
