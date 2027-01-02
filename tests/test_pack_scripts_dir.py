"""完整包／patch 都要帶 scripts/（檢核腳本）——U98（2026-12-16）回歸測試。

起因：公司正式機用完整包重裝，納管後自動收集失敗：
    FileNotFoundError：找不到 fcb_rhelV*.sh（scripts/ 下沒有檢核腳本）
backend 的 config_audit／win_fcb／script_downloads 都到 backend 上一層的 scripts/ 找腳本，
但 make_install_pack 沒打包 scripts/、setup.sh 沒複製、patch 只帶改過的檔，三條路都補不回來。

這支釘住：
  1. 完整包：stage 會帶 scripts/（shell 腳本 LF）；出包後核對少一支就刪包中止。
  2. setup.sh：搬檔前確認包裡有、搬完確認 $APP_DIR/scripts 有；舊包（沒有 scripts/）明確中止。
  3. install.sh：重裝的備份含 scripts/，還原時放回。
  4. patch：每包整個帶 scripts/；patch.sh 套用前後都確認三種腳本在。
"""
from __future__ import annotations

import inspect
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
APP = REPO / "APP" / "asset-module"
sys.path.insert(0, str(REPO / ".project"))

import make_install_pack as mip  # noqa: E402

try:
    import make_patch as mp  # noqa: E402
except ImportError:  # pragma: no cover - relay 副本沒有 make_patch
    mp = None

REQUIRED = ("fcb_rhelV*.sh", "fcb_aixV*.ksh", "fcb_windowsV*.ps1")

# ---------------------------------------------------------------- 公開 relay 產出物（U98-R5）
# make_relay 會在「去識別後的產出物」上跑全部測試。產出物刻意不是 git 資料夾、也不帶
# .project/desensitize_rules.py——出包要靠這兩樣，在那裡本來就不能出包（見 make_install_pack）。
# 條件只看「真的沒有 .git」「真的沒有那個檔」：私有庫工作區（含 worktree，.git 是檔案）兩個都有，
# 一項都不會被跳過；git 在私有庫壞掉時照樣讓測試紅，不會被這裡蓋掉。
HAS_GIT = (REPO / ".git").exists()
needs_git = pytest.mark.skipif(
    not HAS_GIT, reason="relay 產出物不是 git 資料夾（沒有 .git）：出包時 scripts/ 要帶哪些檔由 git ls-files 決定")
needs_desens = pytest.mark.skipif(
    not (REPO / ".project" / "desensitize_rules.py").is_file(),
    reason="relay 產出物沒有 .project/desensitize_rules.py（去識別規則刻意不進產出物）")


# ---------------------------------------------------------------- bash 探針
def _bash_usable(b) -> bool:
    """bash 要真的跑得動帶原生路徑的腳本（WSL 的 bash.EXE 吃不下 C:/ 路徑，會假紅）。"""
    if not b:
        return False
    import tempfile as _tf
    d = _tf.mkdtemp()
    try:
        p = Path(d) / "probe.sh"
        p.write_text("#!/bin/sh\nprintf ok\n", encoding="utf-8", newline="\n")
        r = subprocess.run([b, str(p)], capture_output=True, timeout=30)
        return r.returncode == 0 and r.stdout.strip() == b"ok"
    except Exception:
        return False
    finally:
        shutil.rmtree(d, ignore_errors=True)


BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(not _bash_usable(BASH),
                                reason="這台的 bash 跑不了帶原生路徑的腳本（如 WSL）")


def _code_has_ls_grep_q(text: str) -> bool:
    """非註解行裡有沒有「ls … | grep -q」（pipefail 下會誤判的老問題）。"""
    return any(re.search(r"\bls\b[^|#]*\|\s*grep\s+-q", ln.split("#", 1)[0])
               for ln in text.splitlines())


def _run_bash(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([BASH, "-c", script, "t", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)


# ================================================================ 1. 完整包
def _stage_pack(tmp_path: Path, mutate=None) -> Path:
    stage = tmp_path / "stage"
    stage.mkdir()
    mip.copy_scripts_dir(APP / "scripts", stage / "scripts")
    if mutate:
        mutate(stage)
    pack = tmp_path / "webit3-app-vTEST.tar.gz"
    mip._tar_gz([(p, p.name) for p in sorted(stage.iterdir())], pack)
    (tmp_path / (pack.name + ".sha256")).write_text("dummy\n", encoding="utf-8")
    return pack


@needs_git
def test_出包的scripts含三種腳本且shell腳本都是LF(tmp_path):
    pack = _stage_pack(tmp_path)
    with tarfile.open(pack, "r:gz") as t:
        names = {m.name: m for m in t.getmembers() if m.isfile()}
        for pat in REQUIRED:
            assert any(re.fullmatch("scripts/" + pat.replace(".", r"\.").replace("*", "[^/]*"), n)
                       for n in names), f"包裡沒有 scripts/{pat}"
        for n, m in names.items():
            if n.endswith((".sh", ".ksh")):
                assert b"\r" not in t.extractfile(m).read(), f"{n} 帶 CR"
    mip.verify_app_pack_scripts_or_die(pack)      # 用真的 git ls-files 核對，要過
    assert pack.is_file()


@needs_git
def test_git追蹤的scripts每個檔都進包(tmp_path):
    want = mip._git_ls_scripts()
    assert want and len(want) >= 3
    pack = _stage_pack(tmp_path)
    with tarfile.open(pack, "r:gz") as t:
        have = {m.name for m in t.getmembers() if m.isfile()}
    assert not [w for w in want if w not in have]


@needs_git
@pytest.mark.parametrize("victim", ["fcb_rhelV001.sh", "fcb_aixV013.ksh", "fcb_windowsV001.ps1"])
def test_少一支腳本出包會中止並刪包(tmp_path, victim):
    pack = _stage_pack(tmp_path, mutate=lambda s: (s / "scripts" / victim).unlink())
    sha = pack.parent / (pack.name + ".sha256")
    with pytest.raises(SystemExit):
        mip.verify_app_pack_scripts_or_die(pack)
    assert not pack.exists() and not sha.exists(), "壞包與 .sha256 都要刪掉"


@needs_git
def test_三種腳本缺一種_即使git清單沒列也會擋(tmp_path):
    """want 注入「git 清單扣掉 ps1」：雙向核對都過，只剩「三種各至少一支」這道在擋。"""
    def drop_ps1(s):
        for f in (s / "scripts").glob("fcb_windowsV*.ps1"):
            f.unlink()
    pack = _stage_pack(tmp_path, mutate=drop_ps1)
    want = [w for w in mip._git_ls_scripts() if not w.endswith(".ps1")]
    with pytest.raises(SystemExit) as ei:
        mip.verify_app_pack_scripts_or_die(pack, want=want)
    assert "沒有任何 fcb_windowsV*.ps1" in str(ei.value)
    assert "git 追蹤" not in str(ei.value)


@needs_git
@pytest.mark.parametrize("victim", ["fcb_aix_onekey.ksh", "machine_key_trial.py"])
def test_少一支非必備的檔_是被git追蹤核對擋下(tmp_path, victim):
    """三種必備腳本都還在，只有「git 追蹤的每個檔都要在」這道能擋（U98-R2 審查補的缺口）。"""
    pack = _stage_pack(tmp_path, mutate=lambda s: (s / "scripts" / victim).unlink())
    with pytest.raises(SystemExit) as ei:
        mip.verify_app_pack_scripts_or_die(pack)
    msg = str(ei.value)
    assert "缺 1 個 git 追蹤的 scripts 檔" in msg and f"scripts/{victim}" in msg
    assert "沒有任何" not in msg


@needs_git
def test_工作區沒commit的檔不進包(tmp_path):
    src = tmp_path / "src_scripts"
    shutil.copytree(APP / "scripts", src)
    (src / "zz_local_untracked.sh").write_text("#!/bin/sh\necho x\n", encoding="utf-8", newline="\n")
    got = mip.copy_scripts_dir(src, tmp_path / "dst")      # names=None → 照 git 清單
    assert "zz_local_untracked.sh" not in got
    assert not (tmp_path / "dst" / "zz_local_untracked.sh").exists()
    assert "fcb_rhelV001.sh" in got


@needs_git
def test_手動塞進包的未追蹤檔_核對中止(tmp_path):
    pack = _stage_pack(tmp_path, mutate=lambda s: (s / "scripts" / "zz_local.sh").write_text(
        "#!/bin/sh\n", encoding="utf-8", newline="\n"))
    with pytest.raises(SystemExit) as ei:
        mip.verify_app_pack_scripts_or_die(pack)
    assert "git 沒追蹤" in str(ei.value) and "scripts/zz_local.sh" in str(ei.value)
    assert not pack.exists()


@needs_git
def test_沒副檔名的shebang腳本帶CR也會擋(tmp_path):
    pack = _stage_pack(tmp_path, mutate=lambda s: (s / "scripts" / "fcbtool").write_bytes(
        b"#!/usr/bin/ksh\r\necho x\r\n"))
    want = mip._git_ls_scripts() + ["scripts/fcbtool"]   # 當作有追蹤，只剩 CR 這道
    with pytest.raises(SystemExit) as ei:
        mip.verify_app_pack_scripts_or_die(pack, want=want)
    assert "scripts/fcbtool 帶 CR" in str(ei.value)


@needs_git
def test_沒副檔名但不是shebang的檔_不查CR(tmp_path):
    pack = _stage_pack(tmp_path, mutate=lambda s: (s / "scripts" / "NOTES").write_bytes(b"note\r\n"))
    mip.verify_app_pack_scripts_or_die(pack, want=mip._git_ls_scripts() + ["scripts/NOTES"])
    assert pack.is_file()


def test_shell判斷_複製與核對共用同一支():
    assert "is_shell_script(" in inspect.getsource(mip.copy_scripts_dir)
    assert "is_shell_script(" in inspect.getsource(mip.verify_app_pack_scripts_or_die)
    assert mip.is_shell_script("x.ksh", b"") and mip.is_shell_script("x", b"#!")
    assert not mip.is_shell_script("x", b"no") and not mip.is_shell_script("x.ps1", b"#!")


# ---- 公開前識別字掃描要涵蓋 .ksh／.ps1／.bash（U98-R2）----
def _scan_pack(tmp_path: Path, bad_name: str | None) -> Path:
    stage = tmp_path / "scanstage"
    (stage / "scripts").mkdir(parents=True)
    for i in range(110):                     # scan_pack_or_die 少於 100 個文字檔會判「假通過」
        (stage / f"f{i:03d}.txt").write_text("ok\n", encoding="utf-8")
    if bad_name:
        # 私有位址在執行時才組出來，免得這支測試檔本身被掃描判成洩漏
        bad_ip = ".".join(["192", "168", "57", "21"])
        (stage / "scripts" / bad_name).write_text(f"HOST={bad_ip}\n", encoding="utf-8", newline="\n")
    pack = tmp_path / "scan.tar.gz"
    mip._tar_gz([(p, p.name) for p in sorted(stage.iterdir())], pack)
    return pack


@needs_desens
def test_掃描副檔名含ksh_ps1_bash():
    _, _, text_ext = mip._pack_scan_rules()
    assert {".ksh", ".ps1", ".bash"} <= text_ext


@needs_desens
@pytest.mark.parametrize("bad", ["leak.ksh", "leak.ps1", "leak.bash"])
def test_ksh_ps1_bash含私有位址_出包掃描擋下(tmp_path, bad, capsys):
    mip.scan_pack_or_die(_scan_pack(tmp_path / "ok", None))          # 對照組：乾淨的會過
    pack = _scan_pack(tmp_path / "bad", bad)
    with pytest.raises(SystemExit):
        mip.scan_pack_or_die(pack)
    assert f"scripts/{bad}" in capsys.readouterr().out
    assert not pack.exists()


@needs_git
def test_shell腳本帶CR會擋(tmp_path):
    def crlf(s):
        f = s / "scripts" / "fcb_rhelV001.sh"
        f.write_bytes(f.read_bytes().replace(b"\n", b"\r\n"))
    pack = _stage_pack(tmp_path, mutate=crlf)
    with pytest.raises(SystemExit):
        mip.verify_app_pack_scripts_or_die(pack)


def test_copy_scripts_dir_轉LF_ps1照原樣_略過快取(tmp_path):
    src = tmp_path / "src"
    (src / "__pycache__").mkdir(parents=True)
    (src / "a.sh").write_bytes(b"#!/bin/sh\r\necho a\r\n")
    (src / "noext").write_bytes(b"#!/bin/ksh\r\necho b\r\n")
    (src / "w.ps1").write_bytes(b"Write-Host 1\r\n")
    (src / "__pycache__" / "x.pyc").write_bytes(b"\0")
    (src / "y.pyc").write_bytes(b"\0")
    got = mip.copy_scripts_dir(src, tmp_path / "dst",
                               names=["a.sh", "noext", "w.ps1", "__pycache__/x.pyc", "y.pyc"])
    assert sorted(got) == ["a.sh", "noext", "w.ps1"]
    assert (tmp_path / "dst" / "a.sh").read_bytes() == b"#!/bin/sh\necho a\n"
    assert (tmp_path / "dst" / "noext").read_bytes() == b"#!/bin/ksh\necho b\n"
    assert (tmp_path / "dst" / "w.ps1").read_bytes() == b"Write-Host 1\r\n"


def test_main有接上複製與核對():
    """突變防線：main() 拿掉任一行，這裡就紅（實際出包要 build 前端＋runtime，測試跑不動整支）。"""
    src = inspect.getsource(mip.main)
    assert 'copy_scripts_dir(APP / "scripts", stage / "scripts")' in src
    assert "verify_app_pack_scripts_or_die(app_pack)" in src
    # 核對要排在產 .sha256 之前（沒過就不該有 .sha256）
    assert src.index("verify_app_pack_scripts_or_die(app_pack)") < src.index("_write_sha256(app_pack)")


# ================================================================ 2. setup.sh
SETUP = (APP / "setup.sh").read_text(encoding="utf-8")


def _setup_step5() -> str:
    """取出 setup.sh 步驟 5「把程式碼搬到部署位置」的那一段（到「已就位」那行為止）。"""
    lines = SETUP.splitlines()
    s = next(i for i, ln in enumerate(lines) if ln.startswith('step "安裝程式碼到 $APP_DIR"'))
    assert lines[s - 1].startswith('APP_DIR="${WEBIT_APP:-'), "步驟 5 的形狀變了，請同步更新這支測試"
    e = next(i for i, ln in enumerate(lines) if "（重裝前的舊 scripts 留在" in ln) + 1   # 含那個 fi
    assert lines[e].strip() == "fi", "步驟 5 結尾的形狀變了，請同步更新這支測試"
    body = "\n".join(lines[s - 1:e + 1])
    return 'set -uo pipefail\nstep() { :; }\nHERE="$1"\nWEBIT_APP="$2"\n' + body + "\necho DONE\n"


def _fake_pack(root: Path, *, with_scripts=True, drop: str | None = None) -> Path:
    pk = root / "pack"
    (pk / "backend").mkdir(parents=True)
    (pk / "backend" / "version.json").write_text('{"version":"9.9.9"}\n', encoding="utf-8")
    (pk / "frontend").mkdir()
    (pk / "deploy.sh").write_text("#!/bin/bash\n", encoding="utf-8", newline="\n")
    if with_scripts:
        # 這裡驗的是 setup.sh，不是 git 清單：沒有 git 的產出物就照資料夾實際內容放（私有庫一律照 git）
        names = None if HAS_GIT else [p.relative_to(APP / "scripts").as_posix()
                                      for p in (APP / "scripts").rglob("*") if p.is_file()]
        mip.copy_scripts_dir(APP / "scripts", pk / "scripts", names=names)
        if drop:
            for f in (pk / "scripts").glob(drop):
                f.unlink()
    return pk


def test_setup靜態_有複製scripts且有事後確認():
    assert 'cp -r "$HERE/scripts"  "$APP_DIR/"' in SETUP
    assert '_scripts_ok "$APP_DIR/scripts"' in SETUP
    assert '_scripts_ok "$HERE/scripts"' in SETUP
    # U98-R2：重裝改成「搬到旁邊、不刪」
    assert 'rm -rf "$APP_DIR/scripts"' not in SETUP
    assert 'mv "$APP_DIR/scripts" "$_SC_OLD"' in SETUP
    assert not _code_has_ls_grep_q(_setup_step5())


@needs_bash
def test_setup實跑_複製後缺一種腳本會中止(tmp_path):
    """包裡三種都在、搬檔前那道會過；用替身 cp 讓「複製後」少一支 ps1，只剩事後確認能擋。"""
    pk, app = _fake_pack(tmp_path), tmp_path / "app"
    stub = ('cp() { command cp "$@"; local rc=$?; '
            'for f in "$WEBIT_APP"/scripts/fcb_windowsV*.ps1; do [ -e "$f" ] && command rm -f "$f"; done; '
            'return $rc; }\n')
    body = _setup_step5().replace('WEBIT_APP="$2"\n', 'WEBIT_APP="$2"\n' + stub, 1)
    r = _run_bash(body, pk.as_posix(), app.as_posix())
    assert r.returncode == 1, r.stdout + r.stderr
    assert "複製後" in r.stdout and "fcb_windowsV*.ps1" in r.stdout
    assert "DONE" not in r.stdout


@needs_bash
def test_setup實跑_新裝會把scripts放到APP_DIR(tmp_path):
    pk, app = _fake_pack(tmp_path), tmp_path / "app"
    r = _run_bash(_setup_step5(), pk.as_posix(), app.as_posix())
    assert r.returncode == 0, r.stdout + r.stderr
    assert "DONE" in r.stdout
    for pat in REQUIRED:
        assert list((app / "scripts").glob(pat)), f"{pat} 沒到 $APP_DIR/scripts"
    assert (app / "backend" / "version.json").is_file()


@needs_bash
def test_setup實跑_舊包沒有scripts會明確中止且還沒搬程式(tmp_path):
    pk, app = _fake_pack(tmp_path, with_scripts=False), tmp_path / "app"
    r = _run_bash(_setup_step5(), pk.as_posix(), app.as_posix())
    assert r.returncode == 1
    assert "舊格式的包" in r.stdout
    assert not (app / "backend").exists(), "中止時不該已經搬了 backend"


@needs_bash
def test_setup實跑_包裡缺一種腳本會中止(tmp_path):
    pk, app = _fake_pack(tmp_path, drop="fcb_aixV*.ksh"), tmp_path / "app"
    r = _run_bash(_setup_step5(), pk.as_posix(), app.as_posix())
    assert r.returncode == 1
    assert "fcb_aixV*.ksh" in r.stdout


@needs_bash
def test_setup實跑_重裝把舊scripts搬到旁邊不刪(tmp_path):
    pk, app = _fake_pack(tmp_path), tmp_path / "app"
    (app / "scripts").mkdir(parents=True)
    (app / "scripts" / "fcb_rhelV000_old.sh").write_text("old\n", encoding="utf-8")
    script = "REINSTALL_MODE=1\n" + _setup_step5()
    r = _run_bash(script, pk.as_posix(), app.as_posix())
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (app / "scripts" / "fcb_rhelV000_old.sh").exists(), "新的 scripts 裡不可混舊檔"
    assert list((app / "scripts").glob("fcb_rhelV*.sh"))
    olds = list(app.glob("scripts.old.*"))
    assert len(olds) == 1 and (olds[0] / "fcb_rhelV000_old.sh").read_text(encoding="utf-8") == "old\n"
    assert olds[0].name in r.stdout, "要講舊的放在哪"


@needs_bash
def test_setup實跑_重裝失敗時舊scripts還在旁邊且訊息講位置(tmp_path):
    pk, app = _fake_pack(tmp_path), tmp_path / "app"
    (app / "scripts").mkdir(parents=True)
    (app / "scripts" / "fcb_rhelV000_old.sh").write_text("old\n", encoding="utf-8")
    stub = ('cp() { command cp "$@"; local rc=$?; '
            'for f in "$WEBIT_APP"/scripts/fcb_aixV*.ksh; do [ -e "$f" ] && command rm -f "$f"; done; '
            'return $rc; }\n')
    body = "REINSTALL_MODE=1\n" + _setup_step5().replace('WEBIT_APP="$2"\n', 'WEBIT_APP="$2"\n' + stub, 1)
    r = _run_bash(body, pk.as_posix(), app.as_posix())
    assert r.returncode == 1, r.stdout + r.stderr
    olds = list(app.glob("scripts.old.*"))
    assert len(olds) == 1 and (olds[0] / "fcb_rhelV000_old.sh").exists()
    assert "舊 scripts 還在旁邊" in r.stdout and olds[0].name in r.stdout


# ================================================================ 3. install.sh
INSTALL = (APP / "install.sh").read_text(encoding="utf-8")


def _rollback_func() -> str:
    m = re.search(r"^rollback_install\(\) \{\n.*?^\}\n", INSTALL, re.S | re.M)
    assert m, "install.sh 找不到 rollback_install"
    return m.group(0)


def test_install重裝備份含scripts_還原先清再放():
    assert '[ -d "$APP_DIR/scripts" ] && _bk_items="$_bk_items scripts"' in INSTALL
    f = _rollback_func()
    i_if = f.index('if [ -d "$_tmp/scripts" ]; then')
    i_rm = f.index('rm -rf "$APP_DIR/scripts"')
    i_mv = f.index('mv "$_tmp/scripts" "$APP_DIR/scripts"')
    assert i_if < i_rm < i_mv, "只有備份裡有 scripts 時才先清再放回"


def _run_rollback(tmp_path: Path, *, backup_has_scripts: bool, stubs: str = "",
                  pre=None) -> subprocess.CompletedProcess:
    app, data = tmp_path / "app", tmp_path / "data"
    bk = data / "bk"
    (app / "backend").mkdir(parents=True)
    (app / "frontend").mkdir()
    (app / "scripts").mkdir()
    bk.mkdir(parents=True)
    (app / "backend" / "version.json").write_text('{"version": "1.0.0"}', encoding="utf-8")
    (app / "scripts" / "fcb_rhelV001.sh").write_text("OLD\n", encoding="utf-8")
    items = ["backend", "frontend"] + (["scripts"] if backup_has_scripts else [])
    with tarfile.open(bk / "app.tar.gz", "w:gz") as t:
        for n in items:
            t.add(app / n, arcname=n)
    # 模擬裝壞：新版蓋過去、scripts 多了一支 V002、舊那支內容被改
    (app / "backend" / "version.json").write_text('{"version": "2.0.0"}', encoding="utf-8")
    (app / "scripts" / "fcb_rhelV001.sh").write_text("NEW\n", encoding="utf-8")
    (app / "scripts" / "fcb_rhelV002.sh").write_text("NEW-V002\n", encoding="utf-8")
    if pre:
        pre(app)
    script = (f'cd "{tmp_path.as_posix()}"\n'
              'set -uo pipefail\n'
              'APP_DIR="app"; DATA_DIR="data"; BK_DIR="data/bk"; OLD_VER=1.0.0; ROLLED_BACK=0; BK_OK=1\n'
              "systemctl() { [ $1 = is-active ] && echo active; return 0; }\nchown() { :; }\nsleep() { :; }\n"
              + stubs + _rollback_func() + "rollback_install\necho RC=$?\n")
    return _run_bash(script)


def _verify_fail_block() -> str:
    """install.sh「自驗沒過 → 自動還原 → 結尾訊息」那一段。"""
    m = re.search(r'^if \[ -n "\$VERIFY_FAIL" \]; then\n.*?^fi\n', INSTALL, re.S | re.M)
    assert m, "install.sh 找不到自驗沒過那一段，切法要跟著改"
    return m.group(0)


def test_install自驗沒過_印已自動還原之前有看還原回傳值():
    blk = _verify_fail_block()
    assert "if rollback_install; then" in blk
    assert not re.search(r"^\s*rollback_install\s*$", blk, re.M), "不可以不看回傳值就呼叫還原"
    assert blk.index("if rollback_install; then") < blk.index("已自動還原到")
    assert "還原沒有完全成功" in blk


@needs_bash
@pytest.mark.parametrize("rb_rc", [0, 1])
def test_install自驗沒過_依還原回傳值分兩種結尾(rb_rc):
    script = ("set -uo pipefail\n"
              'VERIFY_FAIL=" 前端 /v2=HTTP 000;"; REINSTALL=1; ROLLED_BACK=0; _ok=1\n'
              'OLD_VER=1.0.0; BK_DIR=/opt/webit3/install/backup_X\n'
              f'rollback_install() {{ echo "!! 替身：某項沒完成"; return {rb_rc}; }}\n'
              + _verify_fail_block() + "echo 不該走到這裡\n")
    r = _run_bash(script)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "不該走到這裡" not in r.stdout
    if rb_rc == 0:
        assert "已自動還原到 1.0.0" in r.stdout and "沒有完全成功" not in r.stdout
    else:
        assert "已自動還原" not in r.stdout
        assert "還原沒有完全成功" in r.stdout and "/opt/webit3/install/backup_X" in r.stdout


@needs_bash
def test_install還原_scripts搬回失敗_講清楚_保留暫存_以失敗結束(tmp_path):
    stub = ('mv() { case "$1" in */.rollback_tmp/scripts) echo "mv: 替身失敗" >&2; return 1;; esac; '
            'command mv "$@"; }\n')
    r = _run_rollback(tmp_path, backup_has_scripts=True, stubs=stub)
    assert "RC=1" in r.stdout, r.stdout + r.stderr
    assert "scripts 尚未放回" in r.stdout and "data/bk/app.tar.gz" in r.stdout
    assert (tmp_path / "app" / ".rollback_tmp" / "scripts" / "fcb_rhelV001.sh").is_file(), "暫存要保留"
    assert "1.0.0" in (tmp_path / "app" / "backend" / "version.json").read_text(encoding="utf-8")


# ---- 還原資料庫：另存或放回失敗要以失敗結束（U98-R4）----
_DB_NEW, _DB_OLD, _WAL = b"NEW-DB-MIGRATED", b"OLD-DB-BACKUP", b"NEW-WAL"


def _mk_db(app):
    data = app.parent / "data"
    (data / "asset.db").write_bytes(_DB_NEW)
    (data / "asset.db-wal").write_bytes(_WAL)
    (data / "bk" / "asset.db").write_bytes(_DB_OLD)


def test_install還原資料庫靜態_另存失敗不往下覆蓋():
    f = _rollback_func()
    i_save = f.index('! cp -f "$DATA_DIR/asset.db" "$BK_DIR/asset.db.pre_rollback"')
    i_if = f.rindex("if ", 0, i_save)
    assert f[i_if:i_save].startswith("if ["), "另存要放在 if 條件裡，看得到成敗"
    i_else = f.index("    else\n", i_save)
    i_rm = f.index('rm -f "$DATA_DIR/asset.db-wal"')
    i_back = f.index('cp -f "$BK_DIR/asset.db" "$DATA_DIR/asset.db"')
    assert i_save < i_else < i_rm < i_back, "清 WAL 與覆蓋資料庫只能在另存成功那一支"
    assert "_DB_FAIL=1" in f[i_save:i_else] and "rm " not in f[i_save:i_else]
    assert '"$_DB_FAIL" = 1' in f[i_back:]


@needs_bash
def test_install還原資料庫_另存失敗_資料庫與WAL都沒動_回1(tmp_path):
    stub = ('cp() { case "$3" in *asset.db.pre_rollback) echo "cp: 替身失敗" >&2; return 1;; esac; '
            'command cp "$@"; }\n')
    r = _run_rollback(tmp_path, backup_has_scripts=True, stubs=stub, pre=_mk_db)
    out = r.stdout
    assert "RC=1" in out, out + r.stderr
    assert "!! 資料庫現況另存失敗，沒有還原資料庫；現有資料庫未動" in out
    assert "data/bk/asset.db" in out and "已還原（現況另存" not in out
    assert "還原沒有完全成功：資料庫沒有還原" in out
    data = tmp_path / "data"
    assert (data / "asset.db").read_bytes() == _DB_NEW and (data / "asset.db-wal").read_bytes() == _WAL
    assert "1.0.0" in (tmp_path / "app" / "backend" / "version.json").read_text(encoding="utf-8"), \
        "程式還原照常做完"


@needs_bash
def test_install還原資料庫_放回失敗_回1_訊息含兩個位置(tmp_path):
    stub = ('cp() { case "$3" in */asset.db) echo "cp: 替身失敗" >&2; return 1;; esac; '
            'command cp "$@"; }\n')
    r = _run_rollback(tmp_path, backup_has_scripts=True, stubs=stub, pre=_mk_db)
    out = r.stdout
    assert "RC=1" in out, out + r.stderr
    assert "!! 資料庫還原失敗" in out and "已還原（現況另存" not in out
    assert "data/bk/asset.db" in out and "data/bk/asset.db.pre_rollback" in out
    assert "還原沒有完全成功：資料庫沒有還原" in out
    assert (tmp_path / "data" / "bk" / "asset.db.pre_rollback").read_bytes() == _DB_NEW


@needs_bash
def test_install還原資料庫_成功路徑_回0_訊息照舊(tmp_path):
    r = _run_rollback(tmp_path, backup_has_scripts=True, pre=_mk_db)
    out = r.stdout
    assert "RC=0" in out, out + r.stderr
    assert "  ✓ asset.db 已還原（現況另存為 asset.db.pre_rollback）" in out
    assert "!!" not in out
    data = tmp_path / "data"
    assert (data / "asset.db").read_bytes() == _DB_OLD
    assert (data / "bk" / "asset.db.pre_rollback").read_bytes() == _DB_NEW
    assert not (data / "asset.db-wal").exists()


@needs_bash
def test_install還原_備份沒有scripts_旁邊有scripts_old只提示不搬回(tmp_path):
    def mk_old(app):
        (app / "scripts.old.20261216_120000").mkdir()
        (app / "scripts.old.20261216_120000" / "fcb_rhelV001.sh").write_text("OLDEST\n", encoding="utf-8")
    r = _run_rollback(tmp_path, backup_has_scripts=False, pre=mk_old)
    assert "RC=0" in r.stdout, r.stdout + r.stderr
    assert "scripts.old.20261216_120000" in r.stdout and "不自動搬回" in r.stdout
    assert (tmp_path / "app" / "scripts" / "fcb_rhelV002.sh").exists()
    assert (tmp_path / "app" / "scripts.old.20261216_120000" / "fcb_rhelV001.sh").is_file()


@needs_bash
def test_install還原_備份有scripts_新版多的檔不見_舊檔都回來(tmp_path):
    r = _run_rollback(tmp_path, backup_has_scripts=True)
    assert "RC=0" in r.stdout, r.stdout + r.stderr
    sc = tmp_path / "app" / "scripts"
    assert not (sc / "fcb_rhelV002.sh").exists(), "新版多出來的腳本要清掉"
    assert (sc / "fcb_rhelV001.sh").read_text(encoding="utf-8") == "OLD\n"
    assert "1.0.0" in (tmp_path / "app" / "backend" / "version.json").read_text(encoding="utf-8")


@needs_bash
def test_install還原_備份沒有scripts_現有的不動(tmp_path):
    r = _run_rollback(tmp_path, backup_has_scripts=False)
    assert "RC=0" in r.stdout, r.stdout + r.stderr
    assert "備份裡沒有 scripts/" in r.stdout
    sc = tmp_path / "app" / "scripts"
    assert (sc / "fcb_rhelV002.sh").read_text(encoding="utf-8") == "NEW-V002\n"
    assert (sc / "fcb_rhelV001.sh").read_text(encoding="utf-8") == "NEW\n"


# ================================================================ 5. 排除開發工具（U98-R1）
import ship_excludes  # noqa: E402


def test_排除清單_兩支出包程式用的是同一份():
    assert mip.is_excluded_script is ship_excludes.is_excluded_script
    assert mip.SCRIPTS_SHIP_EXCLUDE_GLOBS is ship_excludes.SCRIPTS_SHIP_EXCLUDE_GLOBS
    if mp is not None:
        assert mp.is_excluded_script is ship_excludes.is_excluded_script
    # 任何一支自己又寫了一份樣式字串就紅
    # make_patch.py 不進 relay 產出物（上面 import 失敗＝mp is None）；私有庫兩支都查
    paths = [REPO / ".project/make_install_pack.py"] + ([REPO / ".project/make_patch.py"] if mp is not None else [])
    for path in paths:
        assert '"fake_*.py"' not in path.read_text(encoding="utf-8"), path.name


@needs_git
def test_完整包沒有fake與bench_有machine_key_trial(tmp_path):
    pack = _stage_pack(tmp_path)
    with tarfile.open(pack, "r:gz") as t:
        names = {m.name for m in t.getmembers() if m.isfile()}
    assert not [n for n in names if re.match(r"scripts/(fake_|bench_)", n)]
    assert "scripts/machine_key_trial.py" in names
    assert not [w for w in mip._git_ls_scripts() if re.match(r"scripts/(fake_|bench_)", w)]


@needs_git
def test_開發工具混進包會擋(tmp_path):
    pack = _stage_pack(tmp_path, mutate=lambda s: (s / "scripts" / "fake_x.py").write_text("x\n"))
    with pytest.raises(SystemExit):
        mip.verify_app_pack_scripts_or_die(pack)


def test_patch清單_排除開發工具_含基準後改過的(patch_repo):
    r, base = patch_repo
    sc = r / mp.SCRIPTS_PREFIX
    (sc / "fake_api.py").write_text("x\n", encoding="utf-8", newline="\n")
    (sc / "bench_x.py").write_text("x\n", encoding="utf-8", newline="\n")
    (sc / "machine_key_trial.py").write_text("x\n", encoding="utf-8", newline="\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "加工具")
    files = mp.with_scripts_dir(mp.changed_files(base))
    assert mp.SCRIPTS_PREFIX + "fake_api.py" not in files
    assert mp.SCRIPTS_PREFIX + "bench_x.py" not in files
    assert mp.SCRIPTS_PREFIX + "machine_key_trial.py" in files


# ================================================================ 6. legacy_ssh 與 deploy_e2e_accept（U98-R1）
def _extras_pack(tmp_path: Path, *, whl=True, e2e=True) -> Path:
    stage = tmp_path / "stage_x"
    stage.mkdir()
    if whl:
        mip.copy_legacy_ssh(stage / "legacy_ssh")
    if e2e:
        shutil.copy2(APP / mip.E2E_ACCEPT, stage / mip.E2E_ACCEPT)
    (stage / "PLACEHOLDER").write_text("x\n", encoding="utf-8")
    pack = tmp_path / "webit3-app-vX.tar.gz"
    mip._tar_gz([(p, p.name) for p in sorted(stage.iterdir())], pack)
    return pack


def test_legacy_ssh原樣複製_大小在上限內(tmp_path):
    names = mip.copy_legacy_ssh(tmp_path / "ls")
    assert names and all(n.startswith("paramiko-3.5.1-") and n.endswith(".whl") for n in names)
    for n in names:
        assert (tmp_path / "ls" / n).read_bytes() == (mip.LEGACY_SSH_SRC_DIR / n).read_bytes()
    assert sum(w.stat().st_size for w in mip.legacy_ssh_wheels()) <= mip.LEGACY_SSH_MAX_BYTES


def test_legacy_ssh超過上限會中止(tmp_path, monkeypatch):
    monkeypatch.setattr(mip, "LEGACY_SSH_MAX_BYTES", 10)
    with pytest.raises(SystemExit):
        mip.copy_legacy_ssh(tmp_path / "ls")


def test_附帶檔都在_核對通過(tmp_path):
    pack = _extras_pack(tmp_path)
    mip.verify_app_pack_extras_or_die(pack)
    assert pack.is_file()


@pytest.mark.parametrize("whl,e2e", [(False, True), (True, False)])
def test_附帶檔缺一樣_出包中止並刪包(tmp_path, whl, e2e):
    pack = _extras_pack(tmp_path, whl=whl, e2e=e2e)
    with pytest.raises(SystemExit):
        mip.verify_app_pack_extras_or_die(pack)
    assert not pack.exists()


def test_main有接上附帶檔():
    src = inspect.getsource(mip.main)
    assert 'copy_legacy_ssh(stage / "legacy_ssh")' in src
    assert "shutil.copy2(APP / E2E_ACCEPT, stage / E2E_ACCEPT)" in src
    assert src.index("verify_app_pack_extras_or_die(app_pack)") < src.index("_write_sha256(app_pack)")


def test_setup靜態_搬附帶檔():
    assert 'cp "$HERE/deploy_e2e_accept.py" "$APP_DIR/"' in SETUP
    assert 'cp "$HERE"/legacy_ssh/paramiko-3.5.1-*.whl "$APP_DIR/legacy_ssh/"' in SETUP


@needs_bash
def test_setup實跑_附帶檔搬到位(tmp_path):
    pk, app = _fake_pack(tmp_path), tmp_path / "app"
    mip.copy_legacy_ssh(pk / "legacy_ssh")
    shutil.copy2(APP / mip.E2E_ACCEPT, pk / mip.E2E_ACCEPT)
    r = _run_bash(_setup_step5(), pk.as_posix(), app.as_posix())
    assert r.returncode == 0, r.stdout + r.stderr
    assert (app / mip.E2E_ACCEPT).is_file()
    assert list((app / "legacy_ssh").glob("paramiko-3.5.1-*.whl"))


@needs_bash
def test_setup實跑_舊包沒有附帶檔_講一聲不中止(tmp_path):
    pk, app = _fake_pack(tmp_path), tmp_path / "app"
    r = _run_bash(_setup_step5(), pk.as_posix(), app.as_posix())
    assert r.returncode == 0, r.stdout + r.stderr
    assert "沒有 deploy_e2e_accept.py" in r.stdout and "沒有 legacy_ssh/" in r.stdout


# ================================================================ 4. patch
_GIT_ENV_LEAK = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR",
                 "GIT_PREFIX", "GIT_CONFIG", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
                 "GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE")


def _git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_LEAK}
    r = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 0, f"git {' '.join(args)} 失敗：{r.stderr}"
    return r.stdout


@pytest.fixture()
def patch_repo(tmp_path: Path, monkeypatch) -> tuple[Path, str]:
    """暫存 repo：base 已有 scripts/ 三種腳本；第二個 commit 只改 backend/version.json。"""
    if mp is None:
        pytest.skip("relay 副本沒有 make_patch")
    for k in _GIT_ENV_LEAK:
        monkeypatch.delenv(k, raising=False)
    r = tmp_path / "repo"
    sc = r / mp.SHIP_PREFIX / "scripts"
    sc.mkdir(parents=True)
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    _git(r, "config", "core.autocrlf", "false")
    ver = r / mp.SHIP_PREFIX / "backend" / "version.json"
    ver.parent.mkdir(parents=True)
    ver.write_text('{"version": "1.0.0"}\n', encoding="utf-8", newline="\n")
    (sc / "fcb_rhelV001.sh").write_text("#!/bin/bash\necho r\n", encoding="utf-8", newline="\n")
    (sc / "fcb_aixV013.ksh").write_text("#!/usr/bin/ksh\necho a\n", encoding="utf-8", newline="\n")
    (sc / "fcb_windowsV001.ps1").write_text("Write-Host w\n", encoding="utf-8", newline="\n")
    (sc / "fcb_aix使用說明.md").write_text("# 說明\n", encoding="utf-8", newline="\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "base")
    base = _git(r, "rev-parse", "HEAD").strip()
    ver.write_text('{"version": "1.0.1"}\n', encoding="utf-8", newline="\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "只改 backend")
    assert Path(_git(r, "rev-parse", "--show-toplevel").strip()).resolve() == r.resolve()
    monkeypatch.setattr(mp, "REPO", r)
    return r, base


def test_patch清單_沒改到scripts也整個帶(patch_repo):
    r, base = patch_repo
    changed = mp.changed_files(base)
    assert changed == [mp.SHIP_PREFIX + "backend/version.json"]
    files = mp.with_scripts_dir(changed)
    for name in ("fcb_rhelV001.sh", "fcb_aixV013.ksh", "fcb_windowsV001.ps1", "fcb_aix使用說明.md"):
        assert mp.SCRIPTS_PREFIX + name in files, f"{name} 沒進 patch 清單"


def test_patch實際出包_tar裡有files_scripts(patch_repo, tmp_path, monkeypatch):
    r, base = patch_repo
    out = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["make_patch.py", base, str(out)])
    mp.main()
    tgz = sorted(out.rglob("*.tar.gz"))
    assert len(tgz) == 1
    with tarfile.open(tgz[0], "r:gz") as t:
        names = [m.name.split("/", 1)[1] for m in t.getmembers() if m.isfile()]
    for name in ("fcb_rhelV001.sh", "fcb_aixV013.ksh", "fcb_windowsV001.ps1"):
        assert "files/scripts/" + name in names, f"patch 包裡沒有 files/scripts/{name}"


def test_patch_scripts超過上限會中止(patch_repo, monkeypatch):
    monkeypatch.setattr(mp, "SCRIPTS_PATCH_MAX_BYTES", 10)
    with pytest.raises(SystemExit):
        mp.with_scripts_dir([])


def _patch_sh_scripts_ok() -> str:
    m = re.search(r"^_scripts_ok\(\) \{.*?^\}$", mp.PATCH_SH, re.S | re.M)
    assert m, "PATCH_SH 找不到 _scripts_ok"
    return m.group(0)


def test_patch_sh靜態_套用前後都有確認():
    if mp is None:
        pytest.skip("relay 副本沒有 make_patch")
    sh = mp.PATCH_SH
    pre, post = sh.index('_scripts_ok "$HERE/files/scripts"'), sh.index('_scripts_ok "$APP/scripts"')
    assert pre < sh.index("[1/5] 備份"), "套用前的確認要在動手（備份／換檔）之前"
    assert post > sh.index("[2/5] 套用新檔案")
    assert not _code_has_ls_grep_q(_patch_sh_scripts_ok())


@needs_bash
@pytest.mark.parametrize("drop,ok", [(None, True), ("fcb_rhelV*.sh", False),
                                     ("fcb_aixV*.ksh", False), ("fcb_windowsV*.ps1", False)])
def test_patch_sh實跑_三種腳本檢查(tmp_path, drop, ok):
    if mp is None:
        pytest.skip("relay 副本沒有 make_patch")
    d = tmp_path / "scripts"
    mip.copy_scripts_dir(APP / "scripts", d)
    if drop:
        for f in d.glob(drop):
            f.unlink()
    script = ("set -uo pipefail\n" + _patch_sh_scripts_ok()
              + '\nif _scripts_ok "$1"; then echo OK; else echo "MISS:$_SCRIPTS_MISSING"; fi\n')
    r = _run_bash(script, d.as_posix())
    assert r.returncode == 0, r.stderr
    assert (r.stdout.strip() == "OK") is ok, r.stdout


# ---- patch.sh [3/5] 不碰 scripts.old.*（U98-R3）----
def _patch_step3() -> str:
    m = re.search(r"^# ===== 3\..*?(?=^# ===== 4\.)", mp.PATCH_SH, re.S | re.M)
    assert m, "PATCH_SH 找不到第 3 步的段落標記"
    return m.group(0)


def test_patch_sh第3步靜態_排除scripts_old():
    if mp is None:
        pytest.skip("relay 副本沒有 make_patch")
    s3 = _patch_step3()
    assert "! -path '*/scripts.old.*'" in s3
    assert '"$APP/scripts.old' not in s3, "樣式不可帶 $APP（結尾斜線會讓它失效，U98-R4）"


@needs_bash
@pytest.mark.parametrize("slash", ["", "/"])
def test_patch_sh第3步實跑_APP帶結尾斜線也排除scripts_old且不誤排除(tmp_path, slash):
    if mp is None:
        pytest.skip("relay 副本沒有 make_patch")
    app = tmp_path / "app"
    for d in ("scripts", "backend", "scripts.old.20261216_120000"):
        (app / d).mkdir(parents=True)
    crlf = b"#!/bin/sh\r\necho x\r\n"
    lf = b"#!/bin/sh\necho x\n"
    want = ["scripts/a.sh", "backend/b.sh", "deploy.sh", "scripts.oldx.sh"]
    for n in want + ["scripts.old.20261216_120000/a.sh", "scripts.old.20261216_120000/noext"]:
        (app / n).write_bytes(crlf)
    script = ('set -uo pipefail\nAPP="$1"\nchown() { :; }\n' + _patch_step3())
    r = _run_bash(script, app.as_posix() + slash)
    assert r.returncode == 0, r.stdout + r.stderr
    for n in want:
        assert (app / n).read_bytes() == lf, f"{n} 應照常轉 LF（不可被誤排除）"
    for n in ("a.sh", "noext"):
        assert (app / "scripts.old.20261216_120000" / n).read_bytes() == crlf, "封存舊份不可被改"
    assert "正規化 4 支" in r.stdout, r.stdout


@needs_bash
def test_patch_sh第3步實跑_scripts_old的檔不動且不計數(tmp_path):
    if mp is None:
        pytest.skip("relay 副本沒有 make_patch")
    app = tmp_path / "app"
    (app / "scripts").mkdir(parents=True)
    old = app / "scripts.old.20261216_120000"
    old.mkdir()
    crlf = b"#!/bin/ksh\r\necho x\r\n"
    (app / "scripts" / "a.sh").write_bytes(crlf)
    (old / "a.sh").write_bytes(crlf)
    (old / "noext").write_bytes(crlf)
    script = ('set -uo pipefail\nAPP="$1"\nchown() { :; }\n' + _patch_step3())
    r = _run_bash(script, app.as_posix())
    assert r.returncode == 0, r.stdout + r.stderr
    assert (app / "scripts" / "a.sh").read_bytes() == b"#!/bin/ksh\necho x\n", "一般 scripts 照常轉 LF"
    assert (old / "a.sh").read_bytes() == crlf and (old / "noext").read_bytes() == crlf, "封存舊份不可被改"
    assert "正規化 1 支" in r.stdout, r.stdout
