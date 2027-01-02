"""E7／E8（2026-12-15，SOP v1.14 E7、E8 已決定（可推翻））。

E7 納管改前備份：上層 /var/backups/webit3 與時間目錄都 root 專屬 0700、備份檔 0600、uid:gid 0:0（含 /etc/shadow、
/etc/security/passwd），建好讀回確認（Linux `LC_ALL=C ls -lnd`、AIX `ls -ed` 看 ACL 第 11 碼），確認不過就停
（還沒動帳號與設定）；納管成功、改後確認通過之後才清超過 180 天的舊時間目錄——永遠留最早一份與最近 3 份、
時鐘不合理不清、只刪前綴底下名稱是時間格式的目錄。還原腳本照原屬主、原權限設回去；原檔是符號連結就還原連結本身。

E8「佈 root 收集金鑰」總開關（屬 U44，使用者評估中）：預設開＝維持現狀（只有「沒設定」當開，讀設定失敗往上丟＝
fail-closed）；管理員在設定頁開、關都要填理由並確認、留稽核（含來源 IP）。關著時不產 root 金鑰那段；沒有可用 sudo
的 Linux（sudo＋/etc/sudoers.d＋includedir）與所有 AIX「無可用 sudo，本波不納管，另案處理」（在任何異動、連紀錄檔
之前就停），階段是 blocked_policy（政策暫緩，可重試）；既有已佈的主機不動。

2026-12-15 第二輪：Antigravity 檢核 14 點＋裁判第 6 點（AIX ACL），每點至少一條測試（標「檢核 #n」）。

本模組驗開關本身，所以關掉 conftest 把開關釘成開的那個 fixture。例子 IP 一律 10.99.x。
"""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import onboard_bundle  # noqa: E402
import onboard_engine as o  # noqa: E402
import precheck_service as ps  # noqa: E402
import root_key  # noqa: E402

REAL_ROOT_KEY_GATE = True

PUB = "ssh-ed25519 AAAADEMO collector"
RPUB = "ssh-rsa AAAAROOTDEMO"
CIP = "10.99.0.1"
_BASH = shutil.which("bash")


def _lin(on: bool) -> str:
    return o.build_script("linux", PUB, CIP, root_pubkey=RPUB, extra_ips=[], root_key_enabled=on)


def _aix(on: bool) -> str:
    return o.build_script("aix", PUB, CIP, root_pubkey=RPUB, extra_ips=[], root_key_enabled=on)


# ======================= E8：總開關 =======================

def test_總開關_只有沒設定才是開_值看不懂或讀不到就丟_檢核1(tmp_path, monkeypatch):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    try:
        assert root_key.deploy_enabled(c) is True        # 沒設定＝開（維持現狀，U44 評估中）
        root_key.set_deploy_enabled(c, False)
        c.commit()
        assert root_key.deploy_enabled(c) is False
        root_key.set_deploy_enabled(c, True)
        c.commit()
        assert root_key.deploy_enabled(c) is True
        db.set_setting(c, root_key.DEPLOY_SETTING, "maybe")
        with pytest.raises(root_key.DeploySettingError):  # 值看不懂：不猜
            root_key.deploy_enabled(c)
    finally:
        c.close()

    def boom(*a, **k):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(db, "get_connection", boom)
    with pytest.raises(RuntimeError):                     # 讀不到：往上丟，不悄悄恢復佈 root 金鑰
        root_key.deploy_enabled()


def test_onboard_讀不到總開關_不連線不納管_講原因_檢核1(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(root_key, "deploy_enabled", boom)
    called, probed = [], []
    res = o.onboard("10.99.0.9", "linux", "root", "Fake#Pw-1", CIP, pubkey=PUB,
                    executor=lambda **k: called.append(k),
                    probe_runner=lambda *a, **k: probed.append(1) or "Linux\n0\n")
    assert res.ok is False and called == [] and probed == []
    assert "讀不到 root 收集金鑰總開關" in res.message and "database is locked" in res.message


def test_沒設定時產出的腳本照舊佈root金鑰_明確關掉才不佈(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSET_DB_PATH", str(tmp_path / "t.db"))
    db.init_db()
    t = o.build_script("linux", PUB, CIP, root_pubkey=RPUB, extra_ips=[])      # 沒傳 root_key_enabled＝讀總開關
    assert "佈署受限的 root 收集金鑰" in t and o.NO_SUDO_BLOCKED_MARK not in t
    c = db.get_connection()
    try:
        root_key.set_deploy_enabled(c, False)
        c.commit()
    finally:
        c.close()
    t = o.build_script("linux", PUB, CIP, root_pubkey=RPUB, extra_ips=[])
    assert "佈署受限的 root 收集金鑰" not in t and o.NO_SUDO_BLOCKED_MARK in t


def test_打包只讀一次總開關_兩段同一個值_檢核15(monkeypatch):
    n = []
    monkeypatch.setattr(root_key, "deploy_enabled", lambda *a, **k: n.append(1) or False)
    t = onboard_bundle.build_bundle(PUB, CIP, root_pubkey=RPUB, extra_ips=[])
    assert len(n) == 1                                    # Linux 與 AIX 兩段共用一次讀取
    assert "佈署受限的 root 收集金鑰" not in t and RPUB not in t and root_key.SSHD_BEGIN not in t
    assert t.count(o.NO_SUDO_BLOCKED_MARK) == 2 and root_key.DISABLED_REASON in t
    n.clear()
    onboard_bundle.build_bundle(PUB, CIP, root_pubkey=RPUB, extra_ips=[], root_key_enabled=True)
    assert n == []                                        # 呼叫端給了值就不再讀


@pytest.mark.parametrize("plat", ["linux", "aix"])
def test_關著時_擋關在紀錄檔與任何異動之前_檢核10(plat):
    t = _lin(False) if plat == "linux" else _aix(False)
    i = t.index(o.NO_SUDO_BLOCKED_MARK)
    stop = t.index(f"exit {o.NO_SUDO_BLOCKED_EXIT}", i)
    assert stop < t.index('WLOG="') < t.index('BK="$BK_ROOT/')    # 連主機紀錄檔都還沒建
    create = 'useradd -m -u "$UID_STD"' if plat == "linux" else 'mkuser id="$UID_STD"'
    assert stop < t.index(create) and root_key.NO_SUDO_BLOCK_MSG in t
    block = t[t.rindex("\n", 0, i):stop]
    assert "say " not in block and "printf '%s\\n' \"[!] " in block   # 不走 say（say 會寫紀錄檔）
    assert root_key.ROOT_KEY_OLD_MARK in t and "chmod 600 \"$RAK\"" not in t


@pytest.mark.parametrize("plat", ["linux", "aix"])
def test_開著時_照舊佈root金鑰_沒有無sudo停下(plat):
    t = _lin(True) if plat == "linux" else _aix(True)
    assert "佈署受限的 root 收集金鑰" in t and o.NO_SUDO_BLOCKED_MARK not in t


def test_AIX關著時一律停_不看有沒有sudo_檢核3():
    a = o._no_sudo_block_sh("aix")
    assert "sudo >" not in a and "whence" not in a and "\nif " not in a    # 無條件
    assert a.strip().endswith(f"exit {o.NO_SUDO_BLOCKED_EXIT}")
    aix = o.decide_after_probe("aix", {"os": "aix", "uid": 0, "has_sudo": True}, "root", root_key_enabled=False)
    assert aix["ok"] is False and aix["code"] == o.DECIDE_NO_SUDO and aix["stage"] == o.POLICY_BLOCKED_STAGE
    assert "AIX" in aix["message"]
    assert o.decide_after_probe("aix", {"os": "aix", "uid": 0, "has_sudo": True}, "root", root_key_enabled=True)["ok"]


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_AIX擋關_實跑就停():
    stub = "sudo() { :; }\n" + o._no_sudo_block_sh("aix") + "echo 往下走\n"
    r = subprocess.run([_BASH, "-c", stub], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == o.NO_SUDO_BLOCKED_EXIT and "往下走" not in r.stdout and o.NO_SUDO_BLOCKED_MARK in r.stdout


def test_Linux可用sudo_要有sudoers_d而且sudoers有includedir_檢核11():
    lx = o._no_sudo_block_sh("linux")
    assert o.SUDO_USABLE_LINUX_SH in lx and "includedir" in lx and "[ -d /etc/sudoers.d ]" in lx
    assert o.SUDOERS_INCLUDEDIR_RE in o.PROBE_COMMAND and "SUDOINC_UNREADABLE" in o.PROBE_COMMAND
    p = o.parse_probe("Linux\n0\nHASSUDO\nSUDOINC_NO\nOSREL_ID=rhel\n")
    assert p["has_sudo"] is True and p["sudo_usable"] is False and p["uid"] == 0
    assert o.parse_probe("Linux\n0\nHASSUDO\nSUDOINC_YES\n")["sudo_usable"] is True
    assert o.parse_probe("Linux\n1000\nHASSUDO\nSUDOINC_UNREADABLE\n")["sudo_usable"] is None
    probe = {"os": "linux", "uid": 0, "has_sudo": True, "sudo_usable": False}
    d = o.decide_after_probe("linux", probe, "root", root_key_enabled=False)
    assert d["code"] == o.DECIDE_NO_SUDO and "includedir" in d["message"]
    # 讀不到 /etc/sudoers（非 root 登入）：交給腳本那道關（以 root 讀得到），不在這裡猜
    assert o.decide_after_probe("linux", {**probe, "sudo_usable": None}, "u1", root_key_enabled=False)["ok"] is True
    assert o.decide_after_probe("linux", {**probe, "sudo_usable": True}, "root", root_key_enabled=False)["ok"] is True
    assert o.decide_after_probe("linux", probe, "root", root_key_enabled=True)["ok"] is True
    # 開著時白名單那段照舊（不改行為），sudoers 沒 include 只警告
    assert "沒有 includedir 指到 /etc/sudoers.d——佈進去的唯讀白名單可能不生效" in _lin(True)


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
@pytest.mark.parametrize("has_sudo,has_dir,inc,rc", [
    (False, True, "#includedir /etc/sudoers.d", 7), (True, False, "#includedir /etc/sudoers.d", 7),
    (True, True, "# no include here", 7), (True, True, "#includedir /etc/sudoers.d", 0),
    (True, True, "@includedir /etc/sudoers.d/", 0)])
def test_Linux擋關_實跑(tmp_path, has_sudo, has_dir, inc, rc):
    d = tmp_path / "sudoers.d"
    if has_dir:
        d.mkdir()
    f = tmp_path / "sudoers"
    f.write_text(f"root ALL=(ALL) ALL\n{inc}\n", encoding="utf-8")
    pd, pf = str(d).replace("\\", "/"), str(f).replace("\\", "/")
    frag = (o._no_sudo_block_sh("linux").replace("[ -d /etc/sudoers.d ]", f"[ -d {pd} ]")
            .replace("' /etc/sudoers 2>", f"' {pf} 2>"))
    assert pf in frag
    stub = ("sudo() { :; }\n" if has_sudo else "command() { return 1; }\n") + frag + "echo 往下走\n"
    r = subprocess.run([_BASH, "-c", stub], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == rc, r.stdout + r.stderr
    if rc:
        assert o.NO_SUDO_BLOCKED_MARK in r.stdout and root_key.NO_SUDO_BLOCK_MSG in r.stdout and "往下走" not in r.stdout
    else:
        assert "往下走" in r.stdout


def test_預檢_關著時沒有可用sudo顯示不會納管_階段是政策暫緩(monkeypatch):
    monkeypatch.setattr(root_key, "deploy_enabled", lambda *a, **k: False)
    v = ps.verdict({"os": "linux", "uid": 0, "has_sudo": False}, platform="linux", username="root", collector_ip=CIP)
    assert v["verdict"] == ps.V_NO and root_key.NO_SUDO_BLOCK_MSG in v["reason"]
    assert v["would"]["stage"] == o.POLICY_BLOCKED_STAGE
    v = ps.verdict({"os": "linux", "uid": 0, "has_sudo": True, "sudo_usable": False}, platform="linux",
                   username="root", collector_ip=CIP)
    assert v["verdict"] == ps.V_NO and v["sudo_usable"] is False


def test_onboard_關著時沒有sudo_不跑執行器_回政策暫緩(monkeypatch):
    monkeypatch.setattr(root_key, "deploy_enabled", lambda *a, **k: False)
    called = []
    res = o.onboard("10.99.0.9", "linux", "root", "Fake#Pw-1", CIP, pubkey=PUB,
                    executor=lambda **k: called.append(k),
                    probe_runner=lambda *a, **k: ('Linux\n0\nNOSUDO\nSUDOINC_NO\nOSREL_ID=rhel\n'
                                                   'OSREL_PRETTY_NAME="Red Hat Enterprise Linux 9.2"\n'))
    assert res.ok is False and called == []
    assert res.stage == o.POLICY_BLOCKED_STAGE and root_key.NO_SUDO_BLOCK_MSG in res.message


def test_腳本停下的輸出_分類成政策暫緩_不是平台不支援_檢核14():
    import onboard_failures as of

    st, msg = o.classify_failure(f"[!] {o.NO_SUDO_BLOCKED_MARK} {root_key.NO_SUDO_BLOCK_MSG}（…）\n")
    assert st == o.POLICY_BLOCKED_STAGE != o.PLATFORM_REFUSED_STAGE and root_key.NO_SUDO_BLOCK_MSG in msg
    assert of.short_reason(o.POLICY_BLOCKED_STAGE, msg) == of.SHORT_POLICY_BLOCKED != of.SHORT_PLATFORM_BLOCKED
    st, msg = o.classify_failure(f"[!] {o.BACKUP_PERM_FAIL_MARK} 備份目錄讀回確認沒過：x\n")
    assert st == "execute" and "0700" in msg


def test_排程_政策暫緩的主機_開關打開就重試_還關著七天內不重探_檢核14(tmp_path):
    import auto_onboard as ao

    src = Path(ao.__file__).read_text(encoding="utf-8")
    i = src.index("onboard_engine.POLICY_BLOCKED_STAGE and not _policy_recheck_due(")
    assert i > src.index("onboard_engine.PLATFORM_REFUSED_STAGE:")       # 跟平台不支援分開判
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    try:
        assert ao._policy_recheck_due(c, False) is True                   # 沒設定＝開 → 重試
        root_key.set_deploy_enabled(c, False)
        c.commit()
        assert ao._policy_recheck_due(c, False) is False                  # 關著、上次在 7 天內 → 不重探
        assert ao._policy_recheck_due(c, True) is True                    # 關著、上次超過 7 天 → 重探（可能補好 sudo）
        db.set_setting(c, root_key.DEPLOY_SETTING, "?")
        assert ao._policy_recheck_due(c, True) is False                   # 讀不懂開關 → 不試（fail-closed）
    finally:
        c.close()


def test_外層腳本_結果碼7講本波不納管():
    b = onboard_bundle.build_bundle(PUB, CIP, extra_ips=[], root_key_enabled=False)
    assert f"  {o.NO_SUDO_BLOCKED_EXIT}) echo \"{onboard_bundle.RESULT_STOP}：{root_key.NO_SUDO_BLOCK_MSG}" in b


# ---------- 設定頁 API：管理員才能改、兩個方向都要理由、留稽核（含來源 IP） ----------

@pytest.fixture
def api(tmp_path, monkeypatch):
    import api as app_mod
    import auth
    from fastapi.testclient import TestClient
    p = tmp_path / "t.db"
    monkeypatch.setenv("ASSET_DB_PATH", str(p))
    db.init_db()
    c = db.get_connection()

    def _ov():
        cn = db.get_connection(p)
        try:
            yield cn
        finally:
            cn.close()
    app_mod.app.dependency_overrides[app_mod.get_db] = _ov
    for name, role in (("admin", "admin"), ("alice", "user")):
        db.create_user(c, name, auth.hash_password("test-password-123"))
        c.execute("UPDATE users SET role = ? WHERE username = ?", (role, name))
    c.commit()

    def client(name):
        cl = TestClient(app_mod.app, raise_server_exceptions=False)
        assert cl.post("/api/auth/login", json={"username": name, "password": "test-password-123"}).status_code == 200
        tok = cl.cookies.get("session_token")
        if tok:
            cl.headers["X-CSRF-Token"] = auth.csrf_token_for(tok)
        return cl
    yield c, client
    app_mod.app.dependency_overrides.clear()
    c.close()


def test_API_預設開_只有管理員能改_開關都要理由_沒變不重寫_稽核有IP_檢核12_13(api):
    c, client = api
    admin, alice = client("admin"), client("alice")
    j = alice.get("/api/onboard/root-key-policy").json()
    assert j["enabled"] is True and j["default"] is True
    assert alice.put("/api/onboard/root-key-policy", json={"enabled": False, "reason": "x"}).status_code == 403
    assert admin.put("/api/onboard/root-key-policy", json={"enabled": False}).status_code == 400      # 關掉要理由
    assert admin.put("/api/onboard/root-key-policy", json={"enabled": False, "reason": "  "}).status_code == 400
    assert root_key.deploy_enabled(c) is True
    r = admin.put("/api/onboard/root-key-policy", json={"enabled": False, "reason": "CHG-0001"},
                  headers={"X-Forwarded-For": "10.99.7.7"})
    assert r.status_code == 200 and r.json()["enabled"] is False and r.json()["changed"] is True
    assert root_key.deploy_enabled(c) is False
    r = admin.put("/api/onboard/root-key-policy", json={"enabled": False, "reason": "CHG-0002"})   # 沒變
    assert r.status_code == 200 and r.json()["changed"] is False
    r = admin.put("/api/onboard/root-key-policy", json={"enabled": True})                          # 重新開啟也要理由
    assert r.status_code == 400 and "重新開啟" in r.json()["detail"]
    r = admin.put("/api/onboard/root-key-policy", json={"enabled": True, "reason": "CHG-0003"})
    assert r.status_code == 200 and r.json()["enabled"] is True
    rows = c.execute("SELECT action, ip FROM activity_log WHERE action LIKE 'root 收集金鑰佈署%' ORDER BY id").fetchall()
    assert [x[0] for x in rows] == ["root 收集金鑰佈署：開啟→關閉（理由：CHG-0001）",
                                    "root 收集金鑰佈署：關閉→開啟（理由：CHG-0003）"]           # 沒變那次不留重複稽核
    assert rows[0][1] == "10.99.7.7" and rows[1][1]                                                  # 來源 IP 有記


def test_API_舊值在交易裡直接讀表不吞錯_檢核13():
    import routers.onboard as ro

    src = Path(ro.__file__).read_text(encoding="utf-8")
    fn = src[src.index("def onboard_root_key_policy_put("):src.index('@router.post("/api/auto-onboard/segments")')]
    assert fn.index('conn.execute("BEGIN IMMEDIATE")') < fn.index("root_key.parse_deploy_value(db.get_setting(")
    assert "deploy_enabled(conn)" not in fn[:fn.index("BEGIN IMMEDIATE")]
    assert "ip=activity.client_ip(request)" in fn and "ip=None" not in fn


def test_設定卡_切換前確認框_開關都要理由_不是點勾選就送_檢核12():
    vue = (ROOT / "APP" / "asset-module" / "frontend" / "components" / "v2" / "RootKeyPolicy.vue").read_text(encoding="utf-8")
    assert "confirm(" in vue and "@change" not in vue and 'type="checkbox"' not in vue
    assert vue.index("if (!reason)") < vue.index("confirm(msg)") < vue.index("method: 'PUT'")


def test_預覽_總開關只讀一次_腳本與回應同一個值_檢核15():
    import routers.onboard as ro

    src = Path(ro.__file__).read_text(encoding="utf-8")
    fn = src[src.index('    script, sha, bundle_sha, err = "", "", "", None'):src.index('@router.post("/api/onboard/revoke"')]
    assert fn.count("deploy_enabled(") == 1 and "bundle_for(conn, root_key_enabled=rk_on)" in fn
    assert '"deploy_root_key": (body.deploy_root_key and rk_on)' in fn


# ======================= E7：備份目錄 =======================

@pytest.mark.parametrize("plat", ["linux", "aix"])
def test_備份目錄_root專屬_數字0比對_讀回確認在動帳號之前_檢核8(plat):
    t = _lin(True) if plat == "linux" else _aix(True)
    for s in ('chown 0:0 "$1" && chmod 700 "$1"', 'chown 0:0 "$1" && chmod "$2" "$1"', "LC_ALL=C ls -lnd",
              '= "0:0"', "umask 077", "webit3_dir_ok", o.BACKUP_PERM_FAIL_MARK, 'webit3_secure_dir "$BK"'):
        assert s in t, s
    bk_part = t[t.index("E7 備份函式"):t.index("UID_STD=")]
    assert "chown root " not in bk_part                                  # 不靠名字，一律 0:0
    create = 'useradd -m -u "$UID_STD"' if plat == "linux" else 'mkuser id="$UID_STD"'
    verify = t.index("\nwebit3_bk_verify\n")
    assert verify < t.index(create) and t.index('umask "$WEBIT3_UMASK0"') > verify
    sens = 'webit3_secure_file "$BK/$(basename "$_f").orig" 600' if plat == "linux" else 'webit3_secure_file "$_o" 600'
    assert sens in t
    assert "cp -p '$BK/$2' '$1'" not in t and "chown ${_a% *} '$1' && chmod ${_a#* } '$1'" in t


def test_權限字串_Linux用lnd_AIX用ed看ACL第11碼_裁判6():
    lx, ax = o._backup_lib_sh("linux"), o._backup_lib_sh("aix")
    assert 'LC_ALL=C ls -lnd "$1"' in lx and "ls -ed" not in lx and '"$2."' in lx
    assert 'LC_ALL=C ls -ed "$1"' in ax and '"${2}-"' in ax
    assert 'chmod 700 "$1"' in ax and 'chmod "$2" "$1"' in ax                     # 八進位（AIX 數字模式會停用 AIXC ACL）
    for sh in (lx, ax):
        assert 'then :; else WEBIT3_BK_BAD="chown 0:0／chmod' in sh              # 回傳碼有檢查


def test_清特殊位元_chmod700之後再清suid_sgid_sticky_檢核7():
    sh = o._backup_lib_sh("linux")
    fn = sh[sh.index("webit3_secure_dir() {"):sh.index("webit3_secure_file() {")]
    assert fn.index('chmod 700 "$1"') < fn.index('chmod u-s,g-s,o-t "$1"') < fn.index('webit3_dir_ok "$1"')


def test_IFS重設_上層不可是連結或他人可寫_清理不拼字串_檢核9():
    for t in (_lin(True), _aix(True)):
        assert t.index("unset IFS") < t.index("for ")
    sh = o._backup_lib_sh("linux")
    assert "[ -h /var/backups ]" in sh and "d????[!w]??[!w]*" in sh and "0:*)" in sh
    cl = o._backup_cleanup_sh()
    assert "_old=" not in cl and "$_old" not in cl and cl.count('for _d in "$BK_ROOT"/*; do') == 2


def test_還原用的原權限看連結指到的檔_連結本身另外還原_檢核2():
    lib = o._backup_lib_sh("aix")
    assert "LC_ALL=C ls -lnLd" in lib                                   # IBM AIX 7.3 ls：-L 可覆寫 -l 的 -N 預設
    one = o._backup_one_sh()
    assert "ln -s '$_lt' '$1'" in one and "webit3_is_link" in one


# ---------- 實跑（bash；chown 換成假的、ls 換成照規則回的假輸出，/var/backups 換到暫存區） ----------

_FAKE_LS = r'''ls() {   # 假 ls：-e 旗標（AIX）多一碼；FAKE_BAD 那個路徑回 FAKE_MODE／FAKE_OWN
  _e=0; _t=""
  for _a in "$@"; do case "$_a" in -*e*) _e=1 ;; -*) : ;; *) _t="$_a" ;; esac; done
  _own="0 0"
  if [ -d "$_t" ]; then _m=drwx------; else case "$_t" in */restore.sh|*/restore.ksh) _m=-rwx------ ;; *) _m=-rw------- ;; esac; fi
  [ "$_e" = 1 ] && _m="${_m}-"
  if [ -n "${FAKE_BAD:-}" ] && [ "$_t" = "$FAKE_BAD" ]; then _m="${FAKE_MODE:-$_m}"; _own="${FAKE_OWN:-$_own}"; fi
  echo "$_m 2 $_own 0 Jan 1 00:00 $_t"
}
chown() { :; }
mkdir() { case "$1" in -m) shift 2 ;; esac; command mkdir "$@"; }   # Windows Git Bash 的 mkdir -m 改不了權限
'''


def _prep_run(tmp_path, plat="linux", env=None, tail=""):
    import os

    vb = tmp_path / "vb"
    vbs = str(vb).replace("\\", "/")
    frag = o._backup_prep_sh(plat).replace("/var/backups", vbs)
    stub = f"""set -eu
{_FAKE_LS}
{frag}
R="$BK/restore.sh"; echo x > "$R"; echo y > "$BK/sudoers.orig"
webit3_bk_verify
echo "BK=$BK"
{tail}
"""
    r = subprocess.run([_BASH, "-c", stub], capture_output=True, text=True, encoding="utf-8",
                       env={**os.environ, **(env or {})})
    return r, vb


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
@pytest.mark.parametrize("plat", ["linux", "aix"])
def test_備份段實跑_全部對就過(tmp_path, plat):
    r, vb = _prep_run(tmp_path, plat)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "BK=" in r.stdout and (vb / "webit3").is_dir()


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
@pytest.mark.parametrize("plat,who,mode,own", [
    ("linux", "webit3", "drwx------+", None),          # Linux ACL（+）＝失敗
    ("aix", "webit3", "drwx------+", None),            # AIX 第 11 碼 +（擴充 ACL）＝失敗（裁判 #6）
    ("aix", "webit3", "drwx------", None),             # AIX 讀不到第 11 碼也不算過
    ("linux", "webit3", None, "0 5"),                  # 群組不是 0（檢核 #8）
    ("linux", "webit3", None, "1000 0"),               # 屬主不是 0
    ("linux", "", "drwxrwxrwx", None),                 # 上層 /var/backups 他人可寫（檢核 #9）
    ("linux", "", "drwxrwxr-x", None),                 # 上層群組可寫
    ("linux", "", None, "1000 0"),                     # 上層不是 root
])
def test_備份段實跑_讀回不對就停在異動前(tmp_path, plat, who, mode, own):
    vb = str(tmp_path / "vb").replace("\\", "/")
    env = {"FAKE_BAD": f"{vb}/{who}" if who else vb}
    if mode:
        env["FAKE_MODE"] = mode
    if own:
        env["FAKE_OWN"] = own
    r, _ = _prep_run(tmp_path, plat, env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert o.BACKUP_PERM_FAIL_MARK in r.stdout and "BK=" not in r.stdout


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
@pytest.mark.parametrize("plat,mode,ok", [("linux", "-rw-------.", True), ("linux", "-rw-------+", False),
                                          ("aix", "-rw--------", True), ("aix", "-rw-------+", False),
                                          ("linux", "-rw-r--r--", False)])
def test_備份檔讀回_SELinux點算過_ACL加號算失敗_裁判6(tmp_path, plat, mode, ok):
    tail = (f'FAKE_BAD="$BK/sudoers.orig"; FAKE_MODE="{mode}"; '
            'if webit3_bk_check; then echo CHECK_OK; else echo "CHECK_BAD $WEBIT3_BK_BAD"; fi')
    r, _ = _prep_run(tmp_path, plat, {}, tail)
    assert r.returncode == 0, r.stdout + r.stderr
    assert ("CHECK_OK" in r.stdout) is ok, r.stdout


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
@pytest.mark.parametrize("line,want", [("-rw-r----- 1 0 42 9 Jan 1 00:00 f", "0:42 0640"),
                                       ("-r--r----- 1 0 0 9 Jan 1 00:00 f", "0:0 0440"),
                                       ("-rwsr-x--- 1 0 0 9 Jan 1 00:00 f", "0:0 4750"),
                                       ("-rw-------. 1 50100 50100 9 Jan 1 00:00 f", "50100:50100 0600")])
def test_還原用的原權限換算(line, want):
    sh = o._backup_lib_sh("linux")
    fn = sh[sh.index("webit3_attr() {"):]
    stub = f"ls() {{ echo '{line}'; }}\n{fn}\nwebit3_attr f\n"
    r = subprocess.run([_BASH, "-c", stub], capture_output=True, text=True, encoding="utf-8")
    assert r.stdout.strip() == want, r.stdout + r.stderr


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_原檔是符號連結_還原先建回連結再寫內容_權限用指到的檔_檢核2(tmp_path):
    bk = tmp_path / "bk"
    bk.mkdir()
    src = tmp_path / "sshd_config"
    src.write_text("Port 22\n", encoding="utf-8")
    p = str(src).replace("\\", "/")
    b = str(bk).replace("\\", "/")
    lib = o._backup_lib_sh("linux")
    stub = f"""set -eu
BK='{b}'; R='{b}/restore.sh'; : > "$R"
webit3_is_link() {{ [ "$1" = '{p}' ]; }}
ls() {{ case "$*" in *-lnLd*) echo "-rw------- 1 0 0 8 Jan 1 00:00 $2" ;; *) echo "lrwxrwxrwx 1 root root 20 Jan 1 00:00 {p} -> /etc/ssh/real_sshd_config" ;; esac; }}
{lib[lib.index("webit3_attr() {"):]}
webit3_secure_file() {{ return 0; }}
{o._backup_one_sh()}
backup_one '{p}' sshd_config.orig
cat "$R"
"""
    r = subprocess.run([_BASH, "-c", stub], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    line = r.stdout.strip().splitlines()[-1]
    assert line == (f"rm -f '{p}' && ln -s '/etc/ssh/real_sshd_config' '{p}' && cp '{b}/sshd_config.orig' '{p}' "
                    f"&& chown 0:0 '{p}' && chmod 0600 '{p}'"), line
    assert "0777" not in r.stdout


# ---------- 清舊備份：納管成功之後才清、留基線與最近 3 份、時鐘不合理不清（檢核 #4） ----------

def test_清理在改後確認通過之後_完成之前_檢核4():
    for t in (_lin(True), _aix(True)):
        c = t.index("webit3_cleanup_old || ")
        assert t.index("改後確認通過") < c < t.index('"完成。')
        assert t.index("\nwebit3_bk_verify\n") < c and "rm -rf" not in t[:t.index("改後確認通過")]
    sh = o._backup_cleanup_sh()
    rm_lines = [ln for ln in sh.splitlines() if "rm -rf" in ln]
    assert len(rm_lines) == 1
    pre = sh[:sh.index(rm_lines[0])]
    guard = (f'case "$_d" in {o.BACKUP_ROOT}/[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]_[0-9]*) '
             ': ;; *) continue ;; esac')
    assert guard in pre
    assert pre.rindex('>> "$BK/cleaned_old_backups.txt"') > pre.rindex(guard)          # 先記再刪


def _clean_run(tmp_path, names, *, files=(), date_stub=""):
    import datetime as _dt

    root = tmp_path / "webit3"
    root.mkdir()
    for n in names:
        (root / n).mkdir()
        (root / n / "restore.sh").write_text("x")
    for n in files:
        (root / n).write_text("不是目錄")
    bk_name = _dt.date.today().strftime("%Y%m%d") + "_120000_999"
    (root / bk_name).mkdir()
    outside = tmp_path / "20200101_101010_77"
    outside.mkdir()
    rp = str(root).replace("\\", "/")
    frag = o._backup_cleanup_sh().replace(o.BACKUP_ROOT, rp)
    stub = f"""set -eu
BK_ROOT='{rp}'; BK='{rp}/{bk_name}'
{date_stub}
{frag}
echo 結束
"""
    r = subprocess.run([_BASH, "-c", stub], capture_output=True, text=True, encoding="utf-8")
    return r, root, bk_name, outside


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_清理_留最早基線與最近3份_只刪中間超過180天的(tmp_path):
    old = ["20200101_101010_11", "20200201_000000_legacy_55", "20200301_000000_12", "20200401_000000_13",
           "20200501_000000_14"]
    odd = ["20200101_101010_abc", "20200101_101010_", "notes", "2020_0101_1"]
    r, root, bk, outside = _clean_run(tmp_path, old + odd,
                                      files=["20200102_101010_9", "account-facts.webit3-revoke-20200101"])
    assert r.returncode == 0 and "結束" in r.stdout, r.stdout + r.stderr
    # 合格的依時間排：0101(基線) 0201 0301 0401 0501 今天 → 最近 3 份＝0401 0501 今天；刪 0201、0301
    gone = {"20200201_000000_legacy_55", "20200301_000000_12"}
    for n in old + odd + [bk]:
        assert (root / n).exists() is (n not in gone), n
    assert (root / "20200102_101010_9").exists() and (root / "account-facts.webit3-revoke-20200101").exists()
    assert outside.exists()
    listed = {ln.rsplit("/", 1)[-1] for ln in (root / bk / "cleaned_old_backups.txt").read_text(encoding="utf-8").split()}
    assert listed == gone and "已清掉 2 份" in r.stdout


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_清理_只有基線與最近3份時一份都不刪(tmp_path):
    names = ["20200101_101010_11", "20200201_000000_12", "20200301_000000_13"]
    r, root, _bk, _ = _clean_run(tmp_path, names)
    assert r.returncode == 0, r.stderr
    assert all((root / n).exists() for n in names) and "沒有要清的舊備份" in r.stdout


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
@pytest.mark.parametrize("date_stub,why", [
    ("date() { echo 20200615; }", "主機時鐘看起來不對"),                                        # 年份 < 2025
    ('date() { case "$*" in *-d*) echo 29991231 ;; *) echo 20261215 ;; esac; }', "不早於今天"),   # CUT 不合理
])
def test_清理_時鐘不合理就整個不清(tmp_path, date_stub, why):
    names = [f"2020{m:02d}01_000000_{m}" for m in range(1, 8)]
    r, root, _bk, _ = _clean_run(tmp_path, names, date_stub=date_stub)
    assert r.returncode == 0, r.stderr
    assert why in r.stdout and all((root / n).exists() for n in names)


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_清理_有比今天還晚的備份_時鐘倒退_不清(tmp_path):
    names = [f"2020{m:02d}01_000000_{m}" for m in range(1, 8)] + ["99991231_000000_1"]
    r, root, _bk, _ = _clean_run(tmp_path, names)
    assert r.returncode == 0, r.stderr
    assert "時鐘可能倒退" in r.stdout and all((root / n).exists() for n in names)


# ---------- 其他碰到 /var/backups/webit3 的路徑（檢核 #5） ----------

def test_舊帳號換新_撤銷_改後狀態_都走同一套讀回確認_檢核5():
    frag = o.legacy_migration_sh()
    for s in ("umask 077", 'webit3_bk_prepare_root && mkdir "$BKL" && webit3_secure_dir "$BKL"',
              'webit3_secure_file "$BKL/legacy_${OLD}_sudoers" 600', 'webit3_secure_file "$RL" 700',
              'webit3_dir_ok "$BKL"'):
        assert s in frag, s
    assert "install -d -m 700 -o root /var/backups/webit3" not in frag
    pb = o.build_linux_playbook(PUB, CIP)
    seg = pb[pb.index("舊收集帳號換新（驗過"):]
    assert seg.index("webit3_bk_prepare_root() {") < seg.index("for OLD in")           # 劇本那條路也有函式
    assert not any(x in seg for x in ("{%", "{#"))
    rv = o.build_linux_revoke_script(PUB)
    i = rv.index("webit3_bk_prepare_root && cp -p")
    assert rv.rindex("umask 077", 0, i) > rv.index("webit3_bk_prepare_root() {")
    assert 'webit3_secure_file "$RVB" 600' in rv
    assert rv.index('rm -f "', i) < rv.index("  else", i)                               # 備份確認過才刪
    assert "install -d -m 700 -o root /var/backups/webit3" not in rv
    for t in (_lin(True), _aix(True)):
        a = t.index('webit3_state > "$BK/state_after.txt"')
        assert t.rindex("umask 077", 0, a) > t.index("state_before.txt")
        assert 'webit3_secure_file "$BK/state_after.txt" 600' in t[a:]
        assert t.index("webit3_bk_check || VF=", a) < t.index('if [ -n "$VF" ]', a)
