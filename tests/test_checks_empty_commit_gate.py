"""U163：提交前檢查（.project/checks.py）在「掛鉤叫起、而且沒有任何已暫存改動」時不跑測試、馬上結束；
其餘每一種入口（手動單獨跑、有暫存改動走冒煙、太多退回同名、medium 切片、REQUIRE_TESTS、只改文件、
改到的檔對不到測試、沒有測試）行為都不變，各有一條釘住。

做法：在暫存目錄蓋一個迷你 repo，放入 checks.py 的複本與一個「假的 pytest」（記下被叫起的參數就結束），
真的用子行程跑 checks.py。不會真的跑任何整套測試；不依賴時間、也不依賴機器上有沒有哪個指令。
掛鉤叫起的判斷＝環境變數 GIT_INDEX_FILE（git 每次跑 pre-commit 都會設）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROJ = ROOT / ".project"

FAKE_PYTEST_MAIN = (
    "import sys\n"
    "open('pytest_calls.log', 'a', encoding='utf-8').write(' '.join(sys.argv[1:]) + '\\n')\n"
    "print('1 passed in 0.01s')\n"
)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          capture_output=True, text=True, encoding="utf-8", env=env)


def _make_repo(tmp_path: Path, *, with_tests: bool = True, extra_tests: int = 0) -> Path:
    repo = tmp_path / "repo"
    (repo / ".project").mkdir(parents=True)
    for name in ("checks.py", "git_env.py", "hooks_path.py"):
        shutil.copy(PROJ / name, repo / ".project" / name)
    (repo / "pytest").mkdir()
    (repo / "pytest" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pytest" / "__main__.py").write_text(FAKE_PYTEST_MAIN, encoding="utf-8")
    (repo / "APP").mkdir()
    (repo / "APP" / "x.py").write_text("X = 1\n", encoding="utf-8")
    (repo / "APP" / "page.vue").write_text("<template><p>a</p></template>\n", encoding="utf-8")
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    if with_tests:
        (repo / "tests").mkdir()
        (repo / "tests" / "test_x.py").write_text("def test_a():\n    assert True\n", encoding="utf-8")
        for i in range(extra_tests):          # 每個都提到模組名 x，用來把「用到 x 的測試」撐過 SMOKE_MAX
            (repo / "tests" / f"test_other_{i}.py").write_text("import x\n", encoding="utf-8")
    assert _git(repo, "init", "-q").returncode == 0
    assert _git(repo, "add", ".").returncode == 0
    assert _git(repo, "commit", "-q", "-m", "base", "--no-verify").returncode == 0
    (repo / "pytest_calls.log").write_text("", encoding="utf-8")
    _git(repo, "update-index", "--assume-unchanged", "pytest_calls.log")
    return repo


#: 子行程環境裡一律不繼承的變數（不管誰、用什麼環境叫起這個測試檔，結果都要一樣）。
#: - 開頭 PYTHON（PYTHONPATH／PYTHONHOME／PYTHONSAFEPATH／PYTHONSTARTUP…）：會改 import 路徑。
#:   2026-12-22 事故：pass_stamp 設 PYTHONPATH＝「真 .project＋分隔符＋空」，結尾空項＝目前資料夾，
#:   子行程 cwd 是迷你 repo，裡面的假 pytest 套件蓋掉真的，checks.py 內 `import xdist` 去 `import pytest` 就炸。
#:   例外：PYTHONUTF8／PYTHONIOENCODING 只管編碼、保留。
#: - 開頭 PYTEST_（PYTEST_ADDOPTS／PYTEST_PLUGINS／PYTEST_CURRENT_TEST）：會改 pytest 行為。
#: - 開頭 WEBIT_（WEBIT_STAMP_REPORT 是 pass_stamp 的報告路徑；WEBIT_FORCE_* 等部署開關）。
#: - 開頭 GIT_：會讓 git 打到別的 repo（掛鉤模擬由 _run_checks 自己明確設 GIT_INDEX_FILE）。
#: - SLICE_RISK／SLICE_REVIEW／REQUIRE_TESTS／SKIP_CI_CHECK：checks.py 自己讀的開關，由各測試明確給。
_KEEP_PY = {"PYTHONUTF8", "PYTHONIOENCODING"}
_DROP_EXACT = {"SLICE_RISK", "SLICE_REVIEW", "REQUIRE_TESTS", "SKIP_CI_CHECK"}


def _isolated_env(base: dict | None = None) -> dict:
    src = os.environ if base is None else base
    return {k: v for k, v in src.items()
            if not (k.startswith(("PYTEST_", "WEBIT_", "GIT_")) or k in _DROP_EXACT
                    or (k.startswith("PYTHON") and k not in _KEEP_PY))}


def _run_checks(repo: Path, *, hook: bool, extra_env: dict | None = None, index_file: str | None = None):
    env = _isolated_env()
    env["SKIP_CI_CHECK"] = "1"
    env["GIT_SSH_COMMAND"] = "false"          # relay 對帳連不出去、立刻失敗，測試不依賴網路
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_SYSTEM"] = os.devnull
    if hook:
        env["GIT_INDEX_FILE"] = index_file or str(repo / ".git" / "index")
    env.update(extra_env or {})
    t0 = time.monotonic()
    r = subprocess.run([sys.executable, str(repo / ".project" / "checks.py")], cwd=repo, env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    return r, time.monotonic() - t0


def _calls(repo: Path) -> list[str]:
    p = repo / "pytest_calls.log"
    return [ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


# ---------- 新行為 ----------

def test_掛鉤叫起且沒有已暫存改動_不跑測試馬上結束(tmp_path):
    repo = _make_repo(tmp_path)
    r, secs = _run_checks(repo, hook=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "沒有已暫存的改動，沒有跑測試" in r.stdout
    assert _calls(repo) == [], "沒有東西要驗，不可以叫起 pytest"
    assert "強制層檢查結果" not in r.stdout, "應在其他檢查之前就結束，不是跑完才說沒測"
    assert len([ln for ln in r.stdout.splitlines() if ln.strip()]) == 1, "只印一行"
    assert secs < 30


def test_git自己出錯_判不出來就照跑(tmp_path):
    repo = _make_repo(tmp_path)
    bad = tmp_path / "corrupt_index"
    bad.write_bytes(b"not an index at all")
    r, _ = _run_checks(repo, hook=True, index_file=str(bad))
    assert "沒有已暫存的改動，沒有跑測試" not in r.stdout
    calls = _calls(repo)
    assert len(calls) == 1 and calls[0].split()[-1] == "tests", "寧可多跑：應該走整套"


# ---------- 手動單獨跑：規則檔寫明維持整套 ----------

def test_手動單獨跑沒有暫存_仍跑整套(tmp_path):
    repo = _make_repo(tmp_path)
    r, _ = _run_checks(repo, hook=False)
    calls = _calls(repo)
    assert len(calls) == 1 and calls[0].split()[-1] == "tests", calls
    assert "驗收測試（全套，因為 手動單獨跑，沒有 staged 檔）" in r.stdout


# ---------- 有已暫存改動：行為不變 ----------

def test_掛鉤且有暫存程式檔_冒煙只跑同名測試(tmp_path):
    repo = _make_repo(tmp_path)
    (repo / "APP" / "x.py").write_text("X = 2\n", encoding="utf-8")
    _git(repo, "add", "APP/x.py")
    r, _ = _run_checks(repo, hook=True)
    assert _calls(repo) == ["-q tests/test_x.py"], _calls(repo)
    assert "驗收測試（只跑改到的檔，未跑全套）" in r.stdout


def test_掛鉤且有暫存程式檔_太多退回同名(tmp_path):
    repo = _make_repo(tmp_path, extra_tests=30)
    (repo / "APP" / "x.py").write_text("X = 2\n", encoding="utf-8")
    _git(repo, "add", "APP/x.py")
    _run_checks(repo, hook=True)
    calls = _calls(repo)
    assert len(calls) == 1 and calls[0].split()[-1] == "tests/test_x.py" and "test_other_" not in calls[0], calls


def test_掛鉤且只暫存文件_跳過測試(tmp_path):
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("hi 2\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    r, _ = _run_checks(repo, hook=True)
    assert _calls(repo) == []
    assert "本次無程式異動，跳過" in r.stdout


def test_掛鉤且暫存的程式檔對不到測試_印完全沒跑(tmp_path):
    repo = _make_repo(tmp_path)
    (repo / "APP" / "page.vue").write_text("<template><p>b</p></template>\n", encoding="utf-8")
    _git(repo, "add", "APP/page.vue")
    r, _ = _run_checks(repo, hook=True)
    assert _calls(repo) == []
    assert "完全沒跑" in r.stdout


def test_沒有測試目錄_警告放行_REQUIRE_TESTS則擋(tmp_path):
    repo = _make_repo(tmp_path, with_tests=False)
    r, _ = _run_checks(repo, hook=False)
    assert "驗收測試（警告放行）" in r.stdout and _calls(repo) == []
    r2, _ = _run_checks(repo, hook=False, extra_env={"REQUIRE_TESTS": "1"})
    assert "[FAIL] 驗收測試" in r2.stdout and r2.returncode == 1


# ---------- 沒有暫存、但環境要求嚴格：仍整套（新判斷不可放寬） ----------

@pytest.mark.parametrize("env,why", [
    ({"REQUIRE_TESTS": "1"}, "REQUIRE_TESTS=1"),
    ({"SLICE_RISK": "medium"}, "切片風險 medium"),
])
def test_掛鉤且沒暫存_但REQUIRE_TESTS或medium切片_仍跑整套(tmp_path, env, why):
    repo = _make_repo(tmp_path)
    r, _ = _run_checks(repo, hook=True, extra_env=env)
    calls = _calls(repo)
    assert len(calls) == 1 and calls[0].split()[-1] == "tests", calls
    assert why in r.stdout
    assert "沒有已暫存的改動，沒有跑測試" not in r.stdout


def test_掛鉤且有暫存_medium切片_仍跑整套(tmp_path):
    repo = _make_repo(tmp_path)
    (repo / "APP" / "x.py").write_text("X = 3\n", encoding="utf-8")
    _git(repo, "add", "APP/x.py")
    r, _ = _run_checks(repo, hook=True, extra_env={"SLICE_RISK": "medium"})
    calls = _calls(repo)
    assert len(calls) == 1 and calls[0].split()[-1] == "tests", calls
    assert "切片風險 medium" in r.stdout


def test_掛鉤且有暫存_REQUIRE_TESTS_仍跑整套(tmp_path):
    repo = _make_repo(tmp_path)
    (repo / "APP" / "x.py").write_text("X = 4\n", encoding="utf-8")
    _git(repo, "add", "APP/x.py")
    r, _ = _run_checks(repo, hook=True, extra_env={"REQUIRE_TESTS": "1"})
    calls = _calls(repo)
    assert len(calls) == 1 and calls[0].split()[-1] == "tests", calls


# ---------- 結構釘住 ----------

def test_沒有新增略過測試的環境變數開關():
    src = (PROJ / "checks.py").read_text(encoding="utf-8")
    names = set(__import__("re").findall(r'os\.environ(?:\.get)?\(\s*"([A-Z_]+)"', src)) | \
        set(__import__("re").findall(r'os\.environ\[\s*"([A-Z_]+)"', src))
    assert names <= {"REQUIRE_TESTS", "SLICE_RISK", "SLICE_REVIEW", "SKIP_CI_CHECK", "GIT_INDEX_FILE"}, names


def test_不寫死_n_auto():
    src = (PROJ / "checks.py").read_text(encoding="utf-8")
    assert src.count('"-n", "auto"') == 1 and "import xdist" in src


def test_外部環境帶pass_stamp的PYTHONPATH_夾具仍正常走完(tmp_path, monkeypatch):
    """釘住 2026-12-22 事故：整套（pass_stamp）把 PYTHONPATH 設成「真 .project＋分隔符＋空項」叫起本測試檔。"""
    monkeypatch.setenv("PYTHONPATH", str(PROJ) + os.pathsep)
    monkeypatch.setenv("WEBIT_STAMP_REPORT", str(tmp_path / "stamp_report.json"))
    monkeypatch.setenv("PYTEST_ADDOPTS", "-x")
    monkeypatch.setenv("PYTHONSAFEPATH", "")
    env = _isolated_env()
    assert not any(k.startswith(("PYTHONPATH", "WEBIT_", "PYTEST_")) or k == "PYTHONSAFEPATH" for k in env)
    repo = _make_repo(tmp_path)
    r, _ = _run_checks(repo, hook=False)
    assert "AttributeError" not in r.stderr, r.stderr
    assert "強制層檢查結果" in r.stdout, r.stdout + r.stderr
    calls = _calls(repo)
    assert len(calls) == 1 and calls[0].split()[-1] == "tests", calls


# ---------- R1：子模組指標有變更、但被設定成 ignore，不可被當成「沒有暫存」 ----------

def _stage_submodule_pointer_change(tmp_path: Path, repo: Path) -> None:
    """在迷你 repo 裡做出真的子模組，並暫存「子模組指標有變更」。"""
    sub = tmp_path / "subsrc"
    sub.mkdir()
    assert _git(sub, "init", "-q").returncode == 0
    (sub / "a.txt").write_text("1\n", encoding="utf-8")
    _git(sub, "add", "a.txt")
    assert _git(sub, "commit", "-q", "-m", "s1", "--no-verify").returncode == 0
    r = _git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "vendor_sub")
    assert r.returncode == 0, r.stderr
    assert _git(repo, "commit", "-q", "-m", "add sub", "--no-verify").returncode == 0
    inner = repo / "vendor_sub"
    (inner / "a.txt").write_text("2\n", encoding="utf-8")
    _git(inner, "add", "a.txt")
    assert _git(inner, "commit", "-q", "-m", "s2", "--no-verify").returncode == 0
    assert _git(repo, "add", "vendor_sub").returncode == 0


@pytest.mark.parametrize("how", ["gitmodules_ignore_all", "diff_ignoreSubmodules_all"])
def test_子模組指標變更被設成ignore_不可提前結束(tmp_path, how):
    repo = _make_repo(tmp_path)
    _stage_submodule_pointer_change(tmp_path, repo)
    if how == "gitmodules_ignore_all":
        assert _git(repo, "config", "-f", ".gitmodules", "submodule.vendor_sub.ignore", "all").returncode == 0
    else:
        assert _git(repo, "config", "diff.ignoreSubmodules", "all").returncode == 0
    # 前提驗證：不帶旗標時，這個設定真的會讓 diff 看不到指標變更（否則這條測試沒意義）
    assert "vendor_sub" not in _git(repo, "diff", "--cached", "--name-only").stdout
    assert "vendor_sub" in _git(repo, "diff", "--cached", "--ignore-submodules=none", "--name-only").stdout
    r, _ = _run_checks(repo, hook=True)
    assert "沒有已暫存的改動，沒有跑測試" not in r.stdout, r.stdout
    assert "強制層檢查結果" in r.stdout, "應走完整檢查，不是提前結束"
