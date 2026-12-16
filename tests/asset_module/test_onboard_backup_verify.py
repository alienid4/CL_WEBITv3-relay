"""U63／U65／U66（2026-12-11）：納管腳本「改前備份或記錄狀態、改後確認」＋收集帳號固定 UID 50100。

使用者：「新增鐵規定 異動前要先備份或記錄狀態。變更後要確認」「沒有規定，用 50100，先判斷有衝突，就要警告，不然就是 50100」
「目前只納管兩台，改還來的及」（已建立的帳號在重新納管時改成 50100）。
靜態檢查三平台腳本的順序；Linux 的 UID 分支用假的系統指令實際跑一遍（同 test_reonboard_migrates_account 的做法）。
"""
import shutil
import subprocess

import pytest

import onboard_engine as o

PUB = "ssh-ed25519 AAAADEMO collector"
_BASH = shutil.which("bash")


def _linux():
    return o.build_script("linux", PUB, "10.99.0.1", root_pubkey="ssh-ed25519 AAAAROOT r")


def _aix():
    return o.build_script("aix", PUB, "10.99.0.1", root_pubkey="ssh-ed25519 AAAAROOT r")


def _win():
    return o.build_script("windows", PUB, "10.99.0.1")


# ---------- 靜態：順序 ----------

def test_Linux_建帳號前先備份帳號檔並記錄狀態():
    t = _linux()
    first_create = t.index('useradd -m -u "$UID_STD"')
    for f in ("/etc/passwd /etc/shadow /etc/group /etc/gshadow", 'webit3_state > "$BK/state_before.txt"'):
        assert t.index(f) < first_create, f
    # 帳號檔不放進還原腳本自動覆蓋
    assert "cp -p '$BK/passwd.orig'" not in t


def test_Linux_改後確認在最後_沒過就還原並非零結束():
    t = _linux()
    v = t.index('webit3_state > "$BK/state_after.txt"')
    assert v > t.index("佈署受限的 root 收集金鑰") and v < t.index("完成。本機部分")
    seg = t[v:t.index("完成。本機部分")]
    assert o.VERIFY_FAIL_MARK in seg and 'bash "$R"' in seg and "exit 1" in seg
    for item in ("passwd -S", "authorized_keys", "visudo -cf", '-t 2>/dev/null', "auth_other_user"):
        assert item in seg, item


def test_AIX_建帳號前先備份並記錄狀態_改後確認():
    t = _aix()
    mk = t.index('mkuser id="$UID_STD"')
    for f in ("/etc/security/user", "/etc/security/passwd", "state_before.txt"):
        assert t.index(f) < mk, f
    v = t.index("state_after.txt")
    seg = t[v:t.index("完成。本機部分")]
    assert o.VERIFY_FAIL_MARK in seg and "exit 1" in seg and "account_locked" in seg


def test_AIX_固定UID_被占就停():
    t = _aix()
    assert "mkuser id=\"$UID_STD\"" in t and f"UID_STD={o.SERVICE_UID}" in t
    i = t.index(o.UID_TAKEN_MARK)
    assert t.index("exit 6", i) < t.index("mkuser id=")


def test_Windows_建帳號前匯出本機帳號群組_改後確認():
    t = _win()
    nl = t.index("New-LocalUser")
    assert t.index("Export-Csv") < nl
    v = t.index("state_after")
    seg = t[v:]
    assert "Restore-Webit3" in seg
    fn = t[t.index("function Restore-Webit3"):]
    assert o.VERIFY_FAIL_MARK in fn and "exit 1" in fn


# ---------- 動態：Linux UID 分支 ----------

def _uid_frag() -> str:
    t = _linux()
    busy = t[t.index("webit3_busy() {"):t.index("webit3_state() {")]
    a = t.index('OCC_U="$(')
    b = t.index('echo "[*] 佈署收集公鑰"')
    return busy + t[a:b]


def _run(tmp_path, *, exists_uid=None, taken_by="", group_gid=None, busy=False):
    log = tmp_path / "calls.log"
    lp = str(log).replace("\\", "/")
    stub = f"""set -euo pipefail
ACCOUNT=webit3scan; UID_STD={o.SERVICE_UID}; COMMENT='WEBIT3 collector'; BK=/tmp/bk
EXISTS_UID='{exists_uid or ''}'; TAKEN='{taken_by}'; GGID='{group_gid or ''}'; BUSY='{1 if busy else ''}'
rec() {{ echo "$*" >> '{lp}'; }}
say() {{ echo "$*"; }}
getent() {{
  case "$1 $2" in
    "passwd $UID_STD") [ -n "$TAKEN" ] && echo "$TAKEN:x:$UID_STD:$UID_STD::/home/$TAKEN:/bin/bash" && return 0; return 2 ;;
    "group $UID_STD") [ -n "$TAKEN" ] && echo "$TAKEN:x:$UID_STD:" && return 0; return 2 ;;
    "passwd webit3scan") [ -n "$EXISTS_UID" ] && echo "webit3scan:x:$EXISTS_UID:$EXISTS_UID:WEBIT3 collector:/home/webit3scan:/bin/bash" && return 0; return 2 ;;
    "group webit3scan") [ -n "$GGID" ] && echo "webit3scan:x:$GGID:" && return 0; return 2 ;;
  esac; return 2; }}
id() {{ if [ "$1" = "-u" ]; then echo "$EXISTS_UID"; return 0; fi; [ -n "$EXISTS_UID" ]; }}
ps() {{ if [ -n "$BUSY" ]; then echo "webit3scan root"; else echo "root root"; fi; }}
useradd() {{ rec useradd "$@"; }}; usermod() {{ rec usermod "$@"; }}; groupadd() {{ rec groupadd "$@"; }}
groupmod() {{ rec groupmod "$@"; }}; passwd() {{ rec passwd "$@"; }}; find() {{ rec find "$@"; }}
chage() {{ return 0; }}; which() {{ return 1; }}
{_uid_frag()}
"""
    r = subprocess.run([_BASH, "-c", stub], capture_output=True, text=True, encoding="utf-8")
    calls = log.read_text(encoding="utf-8") if log.exists() else ""
    return r, calls


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_新建_50100沒人用_建成50100(tmp_path):
    r, calls = _run(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "groupadd -g 50100 webit3scan" in calls and "useradd -m -u 50100 -g webit3scan" in calls


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_新建_50100被占_警告並停不換號(tmp_path):
    r, calls = _run(tmp_path, taken_by="oracle")
    assert r.returncode == 6
    assert o.UID_TAKEN_MARK in r.stdout and "oracle" in r.stdout
    assert "useradd" not in calls and "groupadd" not in calls


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_已建立_UID不是50100_沒人占沒程序_改成50100(tmp_path):
    r, calls = _run(tmp_path, exists_uid=1008, group_gid=1008)
    assert r.returncode == 0, r.stderr
    assert "usermod -u 50100 webit3scan" in calls and "groupmod -g 50100 webit3scan" in calls
    assert "已由 1008 改成 50100" in r.stdout


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_已建立_有程序在跑_這次不改(tmp_path):
    r, calls = _run(tmp_path, exists_uid=1008, group_gid=1008, busy=True)
    assert r.returncode == 0, r.stderr
    assert "usermod -u" not in calls and "groupmod" not in calls and "有程序在跑" in r.stdout
    assert o.UID_KEPT_MARK in r.stdout


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_已建立_50100被別人占_警告維持原UID(tmp_path):
    r, calls = _run(tmp_path, exists_uid=1008, group_gid=1008, taken_by="oracle")
    assert r.returncode == 0, r.stderr
    assert "usermod -u" not in calls and "groupmod" not in calls and o.UID_KEPT_MARK in r.stdout


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_已建立_UID已是50100但群組不是_群組也要對齊(tmp_path):
    r, calls = _run(tmp_path, exists_uid=50100, group_gid=1008)
    assert r.returncode == 0, r.stderr
    assert "usermod -u" not in calls and "groupmod -g 50100 webit3scan" in calls


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_已建立_已是50100_不動(tmp_path):
    r, calls = _run(tmp_path, exists_uid=50100, group_gid=50100)
    assert r.returncode == 0, r.stderr
    assert "usermod -u" not in calls and "UID 已是 50100" in r.stdout


# ---------- 動態：AIX UID 分支（ksh 語法在 bash 下也跑得動的部分） ----------

def _aix_frag() -> str:
    t = _aix()
    who = t[t.index("webit3_who() {"):t.index("webit3_state() {")]   # 含 webit3_busy 與 OCC_U／OCC_G 的一次查詢
    a = t.index('if ! lsuser "$ACCOUNT" >/dev/null 2>&1; then\n  # U66')
    b = t.index('echo "[*] 確認帳號可登入')
    return who + t[a:b]


def _run_aix(tmp_path, *, exists_uid=None, taken_by="", busy=False, pgrp="staff", gid=None):
    log = tmp_path / "calls.log"
    lp = str(log).replace("\\", "/")
    stub = f"""set -e
ACCOUNT=webit3sc; UID_STD={o.SERVICE_UID}; COMMENT='WEBIT3 collector'; BK=/tmp/bk
EXISTS_UID='{exists_uid or ''}'; TAKEN='{taken_by}'; BUSY='{1 if busy else ''}'; PG='{pgrp}'; GID='{gid or ''}'
rec() {{ echo "$*" >> '{lp}'; }}
say() {{ echo "$*"; }}
perl() {{ [ -n "$TAKEN" ] && echo "$TAKEN"; return 0; }}
lsuser() {{
  if [ "$1" = "-R" ]; then shift 2; fi
  if [ "$1" = "-a" ] && [ "$2" = "id" ] && [ "$3" = "ALL" ]; then
    echo "root id=0"; [ -n "$TAKEN" ] && echo "$TAKEN id=$UID_STD"; [ -n "$EXISTS_UID" ] && echo "webit3sc id=$EXISTS_UID"; return 0; fi
  if [ "$1" = "-a" ] && [ "$2" = "id" ]; then echo "webit3sc id=$EXISTS_UID"; return 0; fi
  if [ "$1" = "-a" ] && [ "$2" = "home" ]; then echo "webit3sc home=/nonexistent/webit3sc"; return 0; fi
  if [ "$1" = "-a" ] && [ "$2" = "pgrp" ]; then echo "webit3sc pgrp=$PG"; return 0; fi
  [ -n "$EXISTS_UID" ]; }}
lsgroup() {{
  if [ "$1" = "-R" ]; then shift 2; fi
  if [ "$1" = "-a" ] && [ "$3" = "ALL" ]; then echo "system id=0"; [ -n "$TAKEN" ] && echo "$TAKEN id=$UID_STD"; [ -n "$GID" ] && echo "webit3sc id=$GID"; return 0; fi
  if [ "$1" = "-a" ] && [ "$2" = "id" ]; then [ -n "$GID" ] && echo "webit3sc id=$GID" && return 0; return 1; fi
  [ -n "$GID" ]; }}
ps() {{ if [ -n "$BUSY" ]; then echo "webit3sc root"; else echo "root root"; fi; }}
mkuser() {{ rec mkuser "$@"; }}; mkgroup() {{ rec mkgroup "$@"; }}; chuser() {{ rec chuser "$@"; }}; find() {{ rec find "$@"; }}
chgroup() {{ rec chgroup "$@"; }}
{_aix_frag()}
"""
    r = subprocess.run([_BASH, "-c", stub], capture_output=True, text=True, encoding="utf-8")
    calls = log.read_text(encoding="utf-8") if log.exists() else ""
    return r, calls


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_AIX_新建_50100沒人用(tmp_path):
    r, calls = _run_aix(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "mkgroup id=50100 webit3sc" in calls and "mkuser id=50100 pgrp=webit3sc" in calls


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_AIX_新建_50100被占_停(tmp_path):
    r, calls = _run_aix(tmp_path, taken_by="oracle")
    assert r.returncode == 6 and o.UID_TAKEN_MARK in r.stdout and "mkuser" not in calls


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_AIX_已建立_改成50100(tmp_path):
    r, calls = _run_aix(tmp_path, exists_uid=210)
    assert r.returncode == 0, r.stderr
    assert "chuser id=50100 webit3sc" in calls and "已由 210 改成 50100" in r.stdout


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_AIX_已建立_有程序在跑或被占_不改(tmp_path):
    r, calls = _run_aix(tmp_path, exists_uid=210, busy=True)
    assert "chuser id=" not in calls and "有程序在跑" in r.stdout
    r, calls = _run_aix(tmp_path, exists_uid=210, taken_by="oracle")
    assert "chuser id=" not in calls and o.UID_KEPT_MARK in r.stdout


def test_UID被占與確認沒過_畫面原因看得懂():
    st, msg = o.classify_failure(f"[!] {o.UID_TAKEN_MARK} UID／GID 50100 已被使用（帳號：oracle，群組：無）——依規定不自動換號\n")
    assert st == "execute" and "50100" in msg and "oracle" in msg
    st, msg = o.classify_failure(f"[!] {o.VERIFY_FAIL_MARK} 改後確認沒過： 收集公鑰不在 authorized_keys；\n")
    assert st == "execute" and "已還原" in msg and "authorized_keys" in msg


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_AIX_已建立_主要群組是staff_建群組50100並改主要群組_不動staff(tmp_path):
    r, calls = _run_aix(tmp_path, exists_uid=50100, pgrp="staff")
    assert r.returncode == 0, r.stderr
    assert "mkgroup id=50100 webit3sc" in calls and "chuser pgrp=webit3sc webit3sc" in calls
    assert "staff" not in calls


@pytest.mark.skipif(not _BASH, reason="沒有 bash")
def test_AIX_改UID時chown不跟符號連結不跨檔案系統():
    t = _aix()
    assert 'find "$HOME0" -xdev -user "$CUR_UID" -exec chown -h' in t and '"$HOME0" != "/"' in t


def test_改後確認用佈署時那一行公鑰_不被放行AllowUsers覆寫():
    for t in (_linux(), _aix()):
        assert 'KEY_LINE="$LINE"' in t
        seg = t[t.index('webit3_state > "$BK/state_after.txt"'):]
        assert '"$KEY_LINE" "$AUTH"' in seg and '"$LINE" "$AUTH"' not in seg


def test_三平台腳本沒有控制字元():
    import re
    for t in (_linux(), _aix(), _win()):
        assert not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", t)


def test_Windows_重啟sshd前先驗_失敗還原金鑰與設定():
    t = _win()
    i = t.index('Restore-Webit3 "重啟 sshd 失敗')
    assert t.index("if (-not (Test-Webit3Sshd))") < i
    assert "& $sx -t 2>&1" in t and "icacls $BK /inheritance:r" in t and "Start-Process" not in t
    assert "Remove-Item $key0" in t and "collector_key.orig" in t


def test_既有帳號沒改成50100_納管成功但講出來():
    msg = o.success_message(f"[!] {o.UID_KEPT_MARK} 這個帳號 UID 是 1008，但它現在有程序在跑\n完成。")
    assert "沒改成 50100" in msg and "1008" in msg
    st, m = o.classify_failure(f"[!] {o.UID_KEPT_MARK} x\n[!] {o.VERIFY_FAIL_MARK} 改後確認沒過： sshd 設定驗不過；\n")
    assert "已還原" in m


def test_AIX_判斷50100被占_本機列舉加單點查_不全量列舉LDAP():
    t = _aix()
    who = t[t.index("webit3_who() {"):t.index("webit3_busy() {")]
    assert "lsuser -R files -a id ALL" in who and "lsgroup -R files -a id ALL" in who
    assert "getpwuid" in who and "getgrgid" in who
    assert "lsuser -a id ALL" not in t   # 裁判 2026-12-11：不可對 LDAP 全量列舉
