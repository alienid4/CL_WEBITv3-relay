"""守門：雲端對話的推送關卡（.project/hooks/pre-push）。

雲端只准往前推私有版本庫的 claude/ 分支；主線、標籤、其他分支、刪除、強推、別的版本庫都要擋。PC／NB 不受影響。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / ".project" / "hooks" / "pre-push"
SH = shutil.which("sh")
pytestmark = pytest.mark.skipif(SH is None, reason="需要 POSIX 環境的 sh")

SHA = "a" * 40
ZERO = "0" * 40
URL = "https://github.com/alienid4/CL_WEBITv3"


def _push(*lines: str, cloud: str | None = "true", url: str = URL, cwd=None):
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_REMOTE" and not k.startswith("GIT_")}
    if cloud is not None:
        env["CLAUDE_CODE_REMOTE"] = cloud
    return subprocess.run([SH, str(HOOK), "origin", url], input="".join(x + "\n" for x in lines).encode(),
                          capture_output=True, env=env, cwd=cwd).returncode


def test_刪除是被刪除那段擋的_不是碰巧被強推檢查擋到():
    env = {**os.environ, "CLAUDE_CODE_REMOTE": "true"}
    r = subprocess.run([SH, str(HOOK), "origin", URL], input=(DELETE + "\n").encode(), capture_output=True, env=env)
    assert r.returncode != 0 and "不准刪" in r.stderr.decode("utf-8")


BRANCH = f"refs/heads/claude/x {SHA} refs/heads/claude/x {ZERO}"
MAIN = f"refs/heads/claude/x {SHA} refs/heads/main {ZERO}"
TAG = f"refs/tags/v1 {SHA} refs/tags/v1 {ZERO}"
DELETE = f"(delete) {ZERO} refs/heads/claude/x {SHA}"


def test_雲端推分支放行():
    assert _push(BRANCH) == 0
    assert _push() == 0                       # 沒有東西要推


@pytest.mark.parametrize("line", [MAIN, MAIN.replace("main", "master"), TAG, DELETE])
def test_雲端推主線_標籤_刪除都擋(line):
    assert _push(line) != 0


def test_一次推多個_有一個不行就整批擋():
    assert _push(MAIN, BRANCH) != 0
    assert _push(BRANCH, DELETE) != 0


@pytest.mark.parametrize("line", [MAIN, TAG, DELETE])
def test_PC與NB不受影響(line):
    assert _push(line, cloud=None) == 0


@pytest.mark.parametrize("ref", ["pc/x", "nb-fix", "claude", "claude/", "xclaude/y", "feature/claude/x"])
def test_不是claude開頭的分支都擋(ref):
    assert _push(BRANCH.replace("refs/heads/claude/x " + ZERO, f"refs/heads/{ref} {ZERO}")) != 0


@pytest.fixture()
def history(tmp_path):
    """真的 git 歷史：base → ahead（往前推）；base → other（分岔，推上去就是強推）。"""
    def g(*a):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
                              capture_output=True, text=True, check=True, env=env).stdout.strip()
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    g("init", "-q")
    tree = g("write-tree")
    base = g("commit-tree", tree, "-m", "base")
    return tmp_path, base, g("commit-tree", tree, "-p", base, "-m", "ahead"), g("commit-tree", tree, "-p", base, "-m", "other")


def _update(local, remote):
    return f"refs/heads/claude/x {local} refs/heads/claude/x {remote}"


def test_往前推放行_強推擋(history):
    repo, base, ahead, other = history
    assert _push(_update(ahead, base), cwd=repo) == 0
    assert _push(_update(other, ahead), cwd=repo) != 0      # 分岔
    assert _push(_update(base, ahead), cwd=repo) != 0       # 倒退
    assert _push(_update(ahead, SHA), cwd=repo) != 0        # 遠端那個提交本地沒有，無法判斷就擋


@pytest.mark.parametrize("url", [
    URL, URL + ".git", URL + "/", URL.lower(), "https://user:tok@github.com/alienid4/CL_WEBITv3.git",
    "git@github.com:alienid4/CL_WEBITv3.git", "ssh://git@github.com/alienid4/CL_WEBITv3"])
def test_私有版本庫的各種寫法都放行(url):
    assert _push(BRANCH, url=url) == 0


@pytest.mark.parametrize("url", [
    URL + "-relay", "git@github.com:alienid4/CL_WEBITv3-relay.git", "https://github.com/someone/CL_WEBITv3",
    "https://example.com/github.com/alienid4/CL_WEBITv3", "https://example.com/alienid4/CL_WEBITv3", ""])
def test_推到別的版本庫擋(url):
    assert _push(BRANCH, url=url) != 0


@pytest.mark.parametrize("value,blocked", [("true", True), ("1", True), ("yes", True),
                                            ("0", False), ("false", False), ("False", False), ("", False)])
def test_環境變數_有值且不是0或false就當雲端(value, blocked):
    assert (_push(MAIN, cloud=value) != 0) is blocked


def test_有執行權限_否則git會靜默略過():
    r = subprocess.run(["git", "-C", str(HOOK.parent), "ls-files", "-s", "--", "pre-push"], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        pytest.skip("不在 git 工作區（部署包）")
    assert r.stdout.startswith("100755"), r.stdout


def test_換行固定成LF_否則Windows取出後會擋住PC推送():
    lines = (HOOK.parents[2] / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "pre-push text eol=lf" in lines
    assert b"\r" not in HOOK.read_bytes()
