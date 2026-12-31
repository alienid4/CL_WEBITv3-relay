"""U133：Debian／Ubuntu 主機收得到軟體清單（dpkg-query），而且「不支援」「收集失敗」畫面分得出來。

守的線：
1. 來源選擇四種：rpm 有套件→rpm；否則有 dpkg-query→dpkg；rpm 在但零套件又沒 dpkg→SRC=rpm 零筆；都沒有→none。
2. RHEL 家族的輸出跟舊版指令逐位元組相同（舊指令字串釘在這裡當對照）。
3. dpkg：只收 ii／hi（rc 不收）、Maintainer 去郵件、安裝時間留空、epoch／~／+ 版本原樣、多架構同名各一筆。
4. 指令純唯讀（不 sudo、不寫檔、不 base64）。
5. 寫入層＋資料狀態：SRC=none→「不支援」（不是尚未輪到收集）、SRC=dpkg 零筆→「收集失敗」（不是沒裝軟體）。

指令實跑用 bash（stdin 餵入，跟正式一樣走純文字 stdin）；`command` 以函式覆寫、rpm／dpkg-query 以函式假造，
不依賴這台機器真的有沒有 rpm／dpkg。全部假資料，例子 IP 一律 10.99.x。
"""
import datetime as dt
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import data_coverage as dc  # noqa: E402
import db  # noqa: E402
import software_collector as sc  # noqa: E402
import software_inventory as si  # noqa: E402

BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="這台沒有 bash，跳過指令實跑")

# 舊版（U133 之前）的 LINUX_CMD 原文，RHEL 輸出必須跟它逐位元組相同
OLD_LINUX_CMD = (
    "if command -v rpm >/dev/null 2>&1; then echo 'SRC=rpm'; "
    "LC_ALL=C rpm -qa --qf 'PKG\\t%{NAME}\\t%{VERSION}-%{RELEASE}\\t%{ARCH}\\t%{INSTALLTIME}\\t%{VENDOR}\\n' "
    "2>/dev/null | grep -v '^PKG\tgpg-pubkey\t'; "
    "else echo 'SRC=none'; fi"
)

RPM_RAW = (
    "PKG\tbash\t5.1.8-6.el9\tx86_64\t1700000000\tRocky Enterprise Software Foundation\n"
    "PKG\tgpg-pubkey\t350d275d-6279464b\t(none)\t1700000001\t(none)\n"
    "PKG\topenssl\t3.0.7-27.el9\tx86_64\t1700000002\tRocky Enterprise Software Foundation\n"
)

TAB = "\t"
DPKG_RAW = (
    f"ii {TAB}bash{TAB}5.1-2+deb11u1{TAB}amd64{TAB}GNU Bash Maintainers <bash@example.org>\n"
    f"ii {TAB}libc6{TAB}2.31-13+deb11u5{TAB}amd64{TAB}GNU Libc Maintainers <glibc@lists.example.org>\n"
    f"ii {TAB}libc6{TAB}2.31-13+deb11u5{TAB}i386{TAB}GNU Libc Maintainers <glibc@lists.example.org>\n"
    f"rc {TAB}old-removed{TAB}1.0-1{TAB}amd64{TAB}Someone Else <someone@example.org>\n"
    f"un {TAB}never-installed{TAB}{TAB}{TAB}\n"
    f"hi {TAB}held-pkg{TAB}7.7-1{TAB}all{TAB}Held Team <held@example.org>\n"
    f"ii {TAB}libfoo{TAB}1:2.3~rc1-1+b2{TAB}all{TAB}Jane Doe <jane@example.org>\n"
    f"ii {TAB}nomaint{TAB}1.0{TAB}all{TAB}\n"
    f"ii {TAB}onlymail{TAB}1{TAB}all{TAB}<noreply@example.org>\n"
)


def _run_cmd(cmd: str, *, rpm: str | None, dpkg: str | None) -> str:
    """在 bash 裡跑 cmd（走 stdin）。rpm／dpkg＝假的原始輸出；None＝這台沒有那個指令。"""
    import os

    # 用函式覆寫 `command -v`，不依賴這台機器真的有沒有 rpm／dpkg-query
    present = [n for n, v in (("rpm", rpm), ("dpkg-query", dpkg)) if v is not None]
    absent = [n for n, v in (("rpm", rpm), ("dpkg-query", dpkg)) if v is None]
    cases = ""
    if present:
        cases += "|".join(present) + ") return 0;; "
    if absent:
        cases += "|".join(absent) + ") return 1;; "
    pre = ("command() { if [ \"$1\" = -v ]; then case \"$2\" in " + cases
           + "*) builtin command \"$@\";; esac; else builtin command \"$@\"; fi; }\n")
    if rpm is not None:
        pre += "rpm() { printf '%s' \"$FAKE_RPM\"; }\n"
    if dpkg is not None:
        pre += "dpkg-query() { printf '%s' \"$FAKE_DPKG\"; }\n"
    env = {**os.environ, "FAKE_RPM": rpm or "", "FAKE_DPKG": dpkg or ""}
    r = subprocess.run([BASH, "-s"], input=pre + cmd + "\n", capture_output=True, text=True,
                       encoding="utf-8", env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.replace("\r\n", "\n")


# ---------------------------------------------------------------- 指令字串
def test_指令純唯讀_不sudo不寫檔不base64():
    cmd = sc.LINUX_CMD
    assert "dpkg-query" in cmd and "SRC=dpkg" in cmd
    assert "sudo" not in cmd and "base64" not in cmd and "mktemp" not in cmd
    # 所有重導向只准丟到 /dev/null 或 2>&1（不寫任何檔）
    targets = re.findall(r"(?:^|[\s\d])>>?\s*(&?[^\s;)|]+)", cmd)
    assert targets and all(t in ("/dev/null", "&1") for t in targets), targets


def test_AIX與Windows指令沒被動到():
    assert sc.PLATFORM_CMD["aix"] == sc.AIX_CMD
    assert "SRC=lslpp" in sc.AIX_CMD and "dpkg" not in sc.AIX_CMD
    assert "dpkg" not in sc.WINDOWS_PS


def test_dpkg指令有ii過濾與去郵件():
    assert '"ii"' in sc.LINUX_CMD, "只收已安裝（ii）"
    assert "<[^>]*>" in sc.LINUX_CMD, "Maintainer 要去掉 <電子郵件>"
    assert "${db:Status-Abbrev}" in sc.LINUX_CMD


# ---------------------------------------------------------------- 來源選擇（實跑）
@needs_bash
def test_來源_rpm有套件_選rpm():
    out = _run_cmd(sc.LINUX_CMD, rpm=RPM_RAW, dpkg=DPKG_RAW)       # 兩個都在：rpm 優先
    assert out.splitlines()[0] == "SRC=rpm"
    src, pkgs = sc.parse_packages(out)
    assert src == "rpm" and {p["name"] for p in pkgs} == {"bash", "openssl"}, "gpg-pubkey 不收"


@needs_bash
def test_來源_rpm零套件_有dpkg_選dpkg():
    out = _run_cmd(sc.LINUX_CMD, rpm="", dpkg=DPKG_RAW)
    assert out.splitlines()[0] == "SRC=dpkg"


@needs_bash
def test_來源_只有gpg_pubkey的rpm_當零套件_有dpkg就選dpkg():
    out = _run_cmd(sc.LINUX_CMD, rpm="PKG\tgpg-pubkey\tabc-1\t(none)\t1\t(none)\n", dpkg=DPKG_RAW)
    assert out.splitlines()[0] == "SRC=dpkg"


@needs_bash
def test_來源_沒有rpm有dpkg_選dpkg():
    out = _run_cmd(sc.LINUX_CMD, rpm=None, dpkg=DPKG_RAW)
    assert out.splitlines()[0] == "SRC=dpkg"


@needs_bash
def test_來源_rpm在但零套件_沒有dpkg_維持SRC_rpm零筆():
    out = _run_cmd(sc.LINUX_CMD, rpm="", dpkg=None)
    assert out == "SRC=rpm\n"
    assert sc.parse_packages(out) == ("rpm", [])


@needs_bash
def test_來源_兩個都沒有_SRC_none():
    assert _run_cmd(sc.LINUX_CMD, rpm=None, dpkg=None) == "SRC=none\n"


@needs_bash
def test_RHEL輸出跟舊指令逐位元組相同():
    new = _run_cmd(sc.LINUX_CMD, rpm=RPM_RAW, dpkg=None)
    old = _run_cmd(OLD_LINUX_CMD, rpm=RPM_RAW, dpkg=None)
    assert new == old and new.startswith("SRC=rpm\n")
    # 舊行為也一併確認：rpm 不存在時舊指令印 none、新指令也印 none
    assert _run_cmd(OLD_LINUX_CMD, rpm=None, dpkg=None) == _run_cmd(sc.LINUX_CMD, rpm=None, dpkg=None)


# ---------------------------------------------------------------- dpkg 解析（實跑指令＋解析器）
@needs_bash
def test_dpkg輸出_只收ii與hi_rc不收():
    out = _run_cmd(sc.LINUX_CMD, rpm=None, dpkg=DPKG_RAW)
    src, pkgs = sc.parse_packages(out)
    assert src == "dpkg"
    names = [p["name"] for p in pkgs]
    assert "old-removed" not in names and "never-installed" not in names, "rc／un 不是已安裝"
    assert "held-pkg" in names, "hi（保留版本但裝著）要收"


@needs_bash
def test_dpkg輸出_多架構同名各一筆_版本原樣_安裝時間留空():
    src, pkgs = sc.parse_packages(_run_cmd(sc.LINUX_CMD, rpm=None, dpkg=DPKG_RAW))
    libc = [p for p in pkgs if p["name"] == "libc6"]
    assert sorted(p["arch"] for p in libc) == ["amd64", "i386"]
    by = {p["name"]: p for p in pkgs}
    assert by["libfoo"]["version"] == "1:2.3~rc1-1+b2", "epoch、~、+ 原樣保留"
    assert by["bash"]["version"] == "5.1-2+deb11u1"
    assert all(p["installed_at"] is None for p in pkgs), "dpkg 查不到安裝時間，不可猜日期"


@needs_bash
def test_dpkg輸出_Maintainer去郵件():
    src, pkgs = sc.parse_packages(_run_cmd(sc.LINUX_CMD, rpm=None, dpkg=DPKG_RAW))
    by = {p["name"]: p for p in pkgs}
    assert by["bash"]["vendor"] == "GNU Bash Maintainers"
    assert by["nomaint"]["vendor"] is None
    assert by["onlymail"]["vendor"] is None, "只有郵件＝去完是空的"
    assert not any("@" in (p["vendor"] or "") or "<" in (p["vendor"] or "") for p in pkgs)


# ---------------------------------------------------------------- 寫入層＋畫面狀態
IP = "10.99.5.21"


def _conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    db.insert_hardware(c, asset_serial="D-1", hostname="deb01", ip=IP, os="Debian GNU/Linux 11", collect_ok=1,
                       collect_checked_at=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), asset_status="使用中")
    return c


def _sw_state(c):
    return dc.for_host(c, _key(c), "software")


def _key(c):
    import v2_hosts
    return next(m["key"] for m in v2_hosts.machines(c) if m.get("serial") == "D-1")


def test_寫入層_SRC_dpkg有套件_來源標ssh_dpkg_狀態有資料(tmp_path):
    c = _conn(tmp_path)
    out = "SRC=dpkg\nPKG\tbash\t5.1-2\tamd64\t\tGNU Bash Maintainers\nPKG\tlibc6\t2.31-1\tamd64\t\t\n"
    r = si.collect_software(c, runner=lambda h, cmd: out)
    assert r["hosts"][0]["found"] == 2 and not r["failed"] and not r["unsupported"]
    assert {x["source"] for x in si.host_packages(c, IP)} == {"ssh_dpkg"}
    assert _sw_state(c)["state"] == "ok"


def test_寫入層_SRC_none_標不支援_畫面顯示不支援不是尚未輪到收集(tmp_path):
    c = _conn(tmp_path)
    r = si.collect_software(c, runner=lambda h, cmd: "SRC=none\n")
    assert r["unsupported"] and not r["failed"]
    st = c.execute("SELECT outcome, reason FROM software_host_state WHERE ip = ?", (IP,)).fetchone()
    assert st["outcome"] == "unsupported" and "dpkg" in st["reason"]
    s = _sw_state(c)
    assert s["state"] == "unsupported" and s["state_label"] == "不支援"
    assert "尚未輪到收集" not in s["reason"]
    # 不支援＝範圍外，不計入覆蓋率分母
    cov = dc.coverage(c, "software")
    assert cov["counts"]["unsupported"] == 1 and cov["scope_total"] == 0


def test_寫入層_SRC_dpkg零筆_當收集失敗_不是沒裝軟體(tmp_path):
    c = _conn(tmp_path)
    r = si.collect_software(c, runner=lambda h, cmd: "SRC=dpkg\n")
    assert r["failed"] and not r["unsupported"]
    assert "dpkg" in r["failed"][0]["error"]
    assert c.execute("SELECT COUNT(*) FROM host_package").fetchone()[0] == 0
    s = _sw_state(c)
    assert s["state"] == "failed" and s["state_label"] == "收集失敗"
    assert "dpkg" in s["reason"] and s["state"] != "pending"


def test_寫入層_dpkg零筆不可把上一輪資料標成移除(tmp_path):
    c = _conn(tmp_path)
    si.collect_software(c, runner=lambda h, cmd: "SRC=dpkg\nPKG\tbash\t5.1-2\tamd64\t\t\n")
    si.collect_software(c, runner=lambda h, cmd: "SRC=dpkg\n")
    assert c.execute("SELECT COUNT(*) FROM host_package WHERE gone_at IS NOT NULL").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM package_change").fetchone()[0] == 0
    s = _sw_state(c)
    assert s["state"] in ("ok", "failed")        # 資料還新鮮時看有沒有失敗證據；至少不是「沒資料」


def test_寫入層_後來收得到就不再是不支援(tmp_path):
    c = _conn(tmp_path)
    si.collect_software(c, runner=lambda h, cmd: "SRC=none\n")
    assert _sw_state(c)["state"] == "unsupported"
    si.collect_software(c, runner=lambda h, cmd: "SRC=dpkg\nPKG\tbash\t5.1-2\tamd64\t\t\n")
    assert c.execute("SELECT outcome FROM software_host_state WHERE ip = ?", (IP,)).fetchone()[0] == "ok"
    assert _sw_state(c)["state"] == "ok"


def test_沒收過的主機還是尚未輪到收集(tmp_path):
    c = _conn(tmp_path)
    s = _sw_state(c)
    assert s["state"] in ("pending", "unmanaged")      # 沒有任何收集結果：維持原本的判定，不誤報不支援


def test_資料狀態_沒有software_host_state表也不會炸(tmp_path):
    c = _conn(tmp_path)
    c.execute("DROP TABLE software_host_state")
    c.commit()
    assert _sw_state(c)["state"] in ("pending", "unmanaged")


# ---------------------------------------------------------------- W-FIX-B（獨立審查補洞）
def test_已有套件資料的主機_不支援紀錄不套用(tmp_path):
    """手上已有新鮮的套件資料，就算 software_host_state 留著一筆「不支援」，也不可把這台標成不支援（資料優先）。"""
    c = _conn(tmp_path)
    si.collect_software(c, runner=lambda h, cmd: "SRC=dpkg\nPKG\tbash\t5.1-2\tamd64\t\t\n")
    c.execute("UPDATE software_host_state SET outcome = 'unsupported', reason = '這台沒有 rpm 也沒有 dpkg' WHERE ip = ?", (IP,))
    c.commit()
    for kind in ("software", "eos_sw"):
        s = dc.for_host(c, _key(c), kind)
        assert s["state"] != "unsupported", (kind, s)
    assert _sw_state(c)["state"] == "ok"


def _conn_os(tmp_path, os_: str):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    db.insert_hardware(c, asset_serial="D-1", hostname="deb01", ip=IP, os=os_, collect_ok=1,
                       collect_checked_at=dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), asset_status="使用中")
    c.commit()
    return c


def test_作業系統未知_收集回報沒有套件管理程式_不標不支援_留在應收(tmp_path):
    """審查 W-REV-B 重現 A：作業系統未知的主機收到 SRC=none，原本被標成「不支援」（移出分母），
    verify_numbers「作業系統未知不算不支援」因此紅、deploy.sh 會中止。改成：作業系統未知一律留在應收，
    狀態照其他證據落格（這台已納管、沒有失敗證據＝已納管尚無資料），原因寫出收集回報。"""
    import verify_numbers as vn
    c = _conn_os(tmp_path, "")
    si.collect_software(c, runner=lambda h, cmd: "SRC=none\n")
    for kind in ("software", "eos_sw"):
        cov = dc.coverage(c, kind)
        row = next(r for r in cov["rows"] if r["serial"] == "D-1")
        assert row["family"] == "未知"
        assert row["state"] != "unsupported", (kind, row)
        assert row["state"] in dc.IN_SCOPE, (kind, row)
        assert cov["scope_total"] == 1 and cov["counts"]["unsupported"] == 0, kind
        assert "rpm" in row["reason"] and "dpkg" in row["reason"], row["reason"]
    before, start = vn.FAILS, len(vn.RESULTS)
    try:
        vn.check_data_coverage(c)
        bad = [(x["page"], x["name"]) for x in vn.RESULTS[start:] if x["ok"] is False]
    finally:
        vn.FAILS = before
    assert not bad, bad


def test_作業系統已知的Linux_收集回報沒有套件管理程式_仍是不支援(tmp_path):
    """上一條只排除作業系統未知；已知是 Linux 的照 U133 標不支援（範圍外）。"""
    c = _conn_os(tmp_path, "Debian GNU/Linux 11")
    si.collect_software(c, runner=lambda h, cmd: "SRC=none\n")
    assert _sw_state(c)["state"] == "unsupported"
