"""守門：完整安裝包預設一律重新建置前端；--reuse-output 才沿用，且舊建置會被擋。

起因：2026-12-24 發現 12-18 的 2.123.2 可能帶舊畫面（紀錄有「沿用」）。
全部用替身，不打包、不跑 npm、不連網。
"""
from __future__ import annotations

import importlib.util
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load():
    spec = importlib.util.spec_from_file_location("mip_stale", ROOT / ".project" / "make_install_pack.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules["mip_stale"] = m
    spec.loader.exec_module(m)
    return m


mip = _load()


# ---- 參數決策（純函式）----

def test_default_is_build_even_if_output_exists():
    assert mip.decide_frontend_mode(set(), True)[0] == "build"
    assert mip.decide_frontend_mode(set(), False)[0] == "build"


def test_rebuild_alone_is_build():
    assert mip.decide_frontend_mode({"--rebuild"}, True)[0] == "build"


def test_reuse_with_output_is_reuse():
    assert mip.decide_frontend_mode({"--reuse-output"}, True)[0] == "reuse"


def test_reuse_without_output_is_error():
    mode, why = mip.decide_frontend_mode({"--reuse-output"}, False)
    assert mode == "error" and "--reuse-output" in why


def test_both_flags_is_error():
    assert mip.decide_frontend_mode({"--rebuild", "--reuse-output"}, True)[0] == "error"


# ---- 新舊判斷（純函式）----

def test_stale_message_mentions_both_times_and_how_to_fix():
    msg = mip.stale_output_message(1_000_000.0, 2_000_000.0)
    assert "--reuse-output" in msg and "前端建置" in msg and "最後一次改動" in msg


def test_fresh_or_equal_is_ok():
    assert mip.stale_output_message(2_000_000.0, 1_000_000.0) is None
    assert mip.stale_output_message(1_000_000.0, 1_000_000.0) is None


def test_unknown_time_does_not_block():
    assert mip.stale_output_message(None, 2_000_000.0) is None
    assert mip.stale_output_message(1_000_000.0, None) is None


# ---- ensure_frontend_output（替身，不真的跑 npm）----

@pytest.fixture
def fake_fe(tmp_path, monkeypatch):
    """假的 APP：frontend/.output/server/index.mjs 存在、node_modules 存在；不碰真的 repo。"""
    out = tmp_path / "frontend" / ".output" / "server"
    out.mkdir(parents=True)
    (out / "index.mjs").write_text("x", encoding="utf-8")
    (tmp_path / "frontend" / "node_modules").mkdir()
    monkeypatch.setattr(mip, "APP", tmp_path)
    monkeypatch.setattr(mip.shutil, "which", lambda n: "npm")
    return tmp_path


def _record_runs(monkeypatch):
    calls = []
    monkeypatch.setattr(mip.subprocess, "run", lambda cmd, **k: calls.append(cmd))
    return calls


def test_default_builds_even_with_existing_output(fake_fe, monkeypatch):
    monkeypatch.setattr(mip, "_frontend_times", lambda out: pytest.fail("預設重建，不該做新舊檢查"))
    calls = _record_runs(monkeypatch)
    mip.ensure_frontend_output(set())
    assert calls and calls[-1][1:] == ["run", "build"]


def test_rebuild_flag_alone_builds(fake_fe, monkeypatch):
    calls = _record_runs(monkeypatch)
    mip.ensure_frontend_output({"--rebuild"})
    assert calls and calls[-1][1:] == ["run", "build"]


def test_reuse_with_fresh_output_reuses_and_warns(fake_fe, monkeypatch, capsys):
    monkeypatch.setattr(mip, "_frontend_times", lambda out: (time.time(), time.time() - 1000))
    monkeypatch.setattr(mip.subprocess, "run", lambda *a, **k: pytest.fail("沿用時不該跑任何指令"))
    mip.ensure_frontend_output({"--reuse-output"})
    assert "不要拿去發佈" in capsys.readouterr().out


def test_reuse_with_stale_output_blocks(fake_fe, monkeypatch):
    monkeypatch.setattr(mip, "_frontend_times", lambda out: (time.time() - 1000, time.time()))
    monkeypatch.setattr(mip.subprocess, "run", lambda *a, **k: pytest.fail("不該建置"))
    with pytest.raises(SystemExit) as e:
        mip.ensure_frontend_output({"--reuse-output"})
    assert "--reuse-output" in str(e.value) and e.value.code != 0


def test_reuse_without_output_blocks(tmp_path, monkeypatch):
    monkeypatch.setattr(mip, "APP", tmp_path)
    monkeypatch.setattr(mip.subprocess, "run", lambda *a, **k: pytest.fail("不該悄悄改成建置"))
    with pytest.raises(SystemExit) as e:
        mip.ensure_frontend_output({"--reuse-output"})
    assert e.value.code != 0


def test_both_flags_block(fake_fe, monkeypatch):
    monkeypatch.setattr(mip.subprocess, "run", lambda *a, **k: pytest.fail("不該建置"))
    with pytest.raises(SystemExit):
        mip.ensure_frontend_output({"--rebuild", "--reuse-output"})


def test_no_output_default_goes_to_build(tmp_path, monkeypatch):
    (tmp_path / "frontend" / "node_modules").mkdir(parents=True)
    monkeypatch.setattr(mip, "APP", tmp_path)
    monkeypatch.setattr(mip.shutil, "which", lambda n: "npm")
    calls = []

    def fake_run(cmd, **k):
        calls.append(cmd)
        _touch_index(tmp_path)
    monkeypatch.setattr(mip.subprocess, "run", fake_run)
    assert mip.ensure_frontend_output(set()) == "build"
    assert calls and calls[-1][1:] == ["run", "build"]


def _touch_index(app: Path, age: float = 0.0):
    f = app / "frontend" / ".output" / "server" / "index.mjs"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("x", encoding="utf-8")
    t = time.time() - age
    os.utime(f, (t, t))


def test_frontend_times_never_raises_when_no_output(tmp_path):
    b, c = mip._frontend_times(tmp_path / "nope")
    assert b is None


def test_frontend_times_returns_index_mtime_and_uses_frontend_path(tmp_path, monkeypatch):
    _touch_index(tmp_path, age=500)
    seen = []

    class R:
        returncode, stdout = 0, "1700000000\n"
    monkeypatch.setattr(mip.subprocess, "run", lambda cmd, **k: seen.append(cmd) or R())
    b, c = mip._frontend_times(tmp_path / "frontend" / ".output")
    assert b is not None and abs(b - (time.time() - 500)) < 30 and c == 1700000000.0
    cmd = seen[0]
    assert cmd[cmd.index("--") + 1] == "APP/asset-module/frontend/"


# ---- 建置後要確認產物真的是這次建的 ----

def test_not_refreshed_message_cases():
    assert mip.build_not_refreshed_message(1000.0, 1000.0) is None
    assert mip.build_not_refreshed_message(1000.0, 998.5) is None          # 2 秒誤差內
    assert mip.build_not_refreshed_message(1000.0, 2000.0) is None
    assert "沒有更新" in mip.build_not_refreshed_message(1000.0, 900.0)
    assert "找不到" in mip.build_not_refreshed_message(1000.0, None)


def test_build_that_leaves_old_output_stops(fake_fe, monkeypatch):
    old = fake_fe / "frontend" / ".output" / "server" / "index.mjs"
    t = time.time() - 86400
    os.utime(old, (t, t))
    monkeypatch.setattr(mip.subprocess, "run", lambda *a, **k: None)      # 建置「成功」但沒更新
    with pytest.raises(SystemExit) as e:
        mip.ensure_frontend_output(set())
    assert "沒有更新" in str(e.value) and e.value.code != 0


def test_build_that_refreshes_output_passes(fake_fe, monkeypatch):
    old = fake_fe / "frontend" / ".output" / "server" / "index.mjs"
    t = time.time() - 86400
    os.utime(old, (t, t))
    monkeypatch.setattr(mip.subprocess, "run", lambda *a, **k: _touch_index(fake_fe))
    assert mip.ensure_frontend_output(set()) == "build"


def test_npm_build_failure_propagates(fake_fe, monkeypatch):
    def boom(cmd, **k):
        raise mip.subprocess.CalledProcessError(1, cmd)
    monkeypatch.setattr(mip.subprocess, "run", boom)
    with pytest.raises(mip.subprocess.CalledProcessError):
        mip.ensure_frontend_output(set())


def test_npm_build_nonzero_exit_is_raised_by_check_true(fake_fe, monkeypatch):
    """建置失敗要停：npm run build 必須以 check=True 呼叫（替身依 check 決定要不要丟）。"""
    def fake(cmd, check=False, **k):
        if check:
            raise mip.subprocess.CalledProcessError(1, cmd)
    monkeypatch.setattr(mip.subprocess, "run", fake)
    with pytest.raises(mip.subprocess.CalledProcessError):
        mip.ensure_frontend_output(set())


def test_npm_missing_stops_with_hint(fake_fe, monkeypatch):
    monkeypatch.setattr(mip.shutil, "which", lambda n: None)
    with pytest.raises(SystemExit) as e:
        mip.ensure_frontend_output(set())
    assert "--reuse-output" in str(e.value) and "node" in str(e.value)


# ---- 鎖定檔（package-lock.json）：npm install 會改寫，成功失敗都要還原 ----

LOCK_ORIG = b'{"lockfileVersion": 3, "note": "committed \\xe2\\x9c\\x93"}\n'


@pytest.fixture
def lock_fe(tmp_path, monkeypatch):
    """沒有 node_modules（會走 npm install）、有提交的鎖定檔；npm 全用替身。"""
    fe = tmp_path / "frontend"
    fe.mkdir()
    (fe / "package-lock.json").write_bytes(LOCK_ORIG)
    monkeypatch.setattr(mip, "APP", tmp_path)
    monkeypatch.setattr(mip.shutil, "which", lambda n: "npm")
    return tmp_path


def _fake_npm(app, mutate_lock=True, fail_build=False):
    lock = app / "frontend" / "package-lock.json"

    def run(cmd, **k):
        if cmd[1] == "install" and mutate_lock:
            lock.write_bytes(b'{"lockfileVersion": 3, "note": "rewritten by npm"}\n')
        if cmd[1] == "run":
            if fail_build:
                raise mip.subprocess.CalledProcessError(1, cmd)
            _touch_index(app)
    return run


def test_lock_rewritten_by_install_is_restored_and_announced(lock_fe, monkeypatch, capsys):
    monkeypatch.setattr(mip.subprocess, "run", _fake_npm(lock_fe))
    assert mip.ensure_frontend_output(set()) == "build"
    assert (lock_fe / "frontend" / "package-lock.json").read_bytes() == LOCK_ORIG
    assert "鎖定檔被改動，已還原成建置前的內容" in capsys.readouterr().out


def test_lock_restored_even_when_build_fails(lock_fe, monkeypatch):
    monkeypatch.setattr(mip.subprocess, "run", _fake_npm(lock_fe, fail_build=True))
    with pytest.raises(mip.subprocess.CalledProcessError):
        mip.ensure_frontend_output(set())
    assert (lock_fe / "frontend" / "package-lock.json").read_bytes() == LOCK_ORIG


def test_unchanged_lock_is_not_written_and_not_announced(lock_fe, monkeypatch, capsys):
    lock = lock_fe / "frontend" / "package-lock.json"
    os.utime(lock, (1_000_000_000, 1_000_000_000))
    monkeypatch.setattr(mip.subprocess, "run", _fake_npm(lock_fe, mutate_lock=False))
    mip.ensure_frontend_output(set())
    assert lock.stat().st_mtime == 1_000_000_000          # 沒寫檔
    assert "已還原" not in capsys.readouterr().out


def _break_restore(monkeypatch):
    """還原時的寫檔失敗（檔案被咬住／唯讀）。只讓 write_bytes 失敗，其他照常。"""
    real = Path.write_bytes

    def wb(self, data):
        if self.name == "package-lock.json" and data == LOCK_ORIG:
            raise PermissionError("檔案被其他程式使用")
        return real(self, data)
    monkeypatch.setattr(Path, "write_bytes", wb)


def test_restore_failure_after_good_build_stops_the_pack(lock_fe, monkeypatch, capsys):
    monkeypatch.setattr(mip.subprocess, "run", _fake_npm(lock_fe))
    _break_restore(monkeypatch)
    with pytest.raises(SystemExit) as e:
        mip.ensure_frontend_output(set())
    assert e.value.code != 0 and "還原失敗" in str(e.value)
    assert "鎖定檔還原失敗" in capsys.readouterr().out


def test_restore_failure_does_not_hide_the_build_error(lock_fe, monkeypatch, capsys):
    monkeypatch.setattr(mip.subprocess, "run", _fake_npm(lock_fe, fail_build=True))
    _break_restore(monkeypatch)
    with pytest.raises(mip.subprocess.CalledProcessError):               # 原本的例外照常往外
        mip.ensure_frontend_output(set())
    assert "鎖定檔還原失敗" in capsys.readouterr().out


def test_lock_deleted_by_npm_is_put_back(lock_fe, monkeypatch, capsys):
    lock = lock_fe / "frontend" / "package-lock.json"

    def run(cmd, **k):
        if cmd[1] == "install":
            lock.unlink()
        if cmd[1] == "run":
            _touch_index(lock_fe)
    monkeypatch.setattr(mip.subprocess, "run", run)
    mip.ensure_frontend_output(set())
    assert lock.read_bytes() == LOCK_ORIG
    assert "已還原成建置前的內容" in capsys.readouterr().out


def test_reuse_mode_never_touches_lock(lock_fe, monkeypatch):
    _touch_index(lock_fe)
    monkeypatch.setattr(mip, "_frontend_times", lambda out: (time.time(), time.time() - 1000))
    monkeypatch.setattr(mip, "restore_lock_if_changed", lambda *a: pytest.fail("沿用模式不該碰鎖定檔"))
    monkeypatch.setattr(mip.subprocess, "run", lambda *a, **k: pytest.fail("不該跑指令"))
    mip.ensure_frontend_output({"--reuse-output"})
    assert (lock_fe / "frontend" / "package-lock.json").read_bytes() == LOCK_ORIG


def test_restore_lock_function_cases(tmp_path):
    lock = tmp_path / "package-lock.json"
    assert mip.restore_lock_if_changed(lock, None) is None                 # 原本沒有、現在也沒有
    lock.write_bytes(b"new")
    msg = mip.restore_lock_if_changed(lock, None)                          # 原本沒有、多出來：不刪
    assert msg and lock.read_bytes() == b"new"
    assert mip.restore_lock_if_changed(lock, b"new") is None               # 沒變
    assert "已還原" in mip.restore_lock_if_changed(lock, b"old") and lock.read_bytes() == b"old"


def test_build_prints_start_and_artifact_times(fake_fe, monkeypatch, capsys):
    monkeypatch.setattr(mip.subprocess, "run", lambda *a, **k: _touch_index(fake_fe))
    mip.ensure_frontend_output(set())
    assert "前端建置完成：開始 " in capsys.readouterr().out


def test_output_missing_after_build_stops(tmp_path, monkeypatch):
    (tmp_path / "frontend" / "node_modules").mkdir(parents=True)
    monkeypatch.setattr(mip, "APP", tmp_path)
    monkeypatch.setattr(mip.shutil, "which", lambda n: "npm")
    monkeypatch.setattr(mip.subprocess, "run", lambda *a, **k: None)     # 建置沒產出任何東西
    with pytest.raises(SystemExit) as e:
        mip.ensure_frontend_output(set())
    assert e.value.code != 0


def test_reuse_mode_is_returned(fake_fe, monkeypatch):
    monkeypatch.setattr(mip, "_frontend_times", lambda out: (time.time(), time.time() - 1000))
    assert mip.ensure_frontend_output({"--reuse-output"}) == "reuse"


# ---- main 接線：用 ast 讀原始碼鎖住（main 太重，不整支跑）----

def _main_calls():
    import ast
    import inspect
    import textwrap
    tree = ast.parse(textwrap.dedent(inspect.getsource(mip.main)))
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call)], tree


def _name(call):
    f = call.func
    return f.id if hasattr(f, "id") else getattr(f, "attr", "")


def test_main_wiring_early_check_and_flags_passed_before_copy():
    import ast
    calls, tree = _main_calls()
    early = [c for c in calls if _name(c) == "decide_frontend_mode"]
    ens = [c for c in calls if _name(c) == "ensure_frontend_output"]
    copy = [c for c in calls if _name(c) == "copytree" and c.args
            and ast.unparse(c.args[0]) == "APP / 'frontend'"]
    mkdir = [c for c in calls if _name(c) == "mkdir"]
    assert early and ens and copy and mkdir
    assert min(c.lineno for c in early) < min(c.lineno for c in mkdir)     # 提早檢查在動手之前
    assert [ast.unparse(a) for a in ens[0].args] == ["flags"]              # 傳整組參數，不是舊的布林
    assert ens[0].lineno < copy[0].lineno                                   # 先確保 .output 再複製 frontend
    assigns = [n for n in ast.walk(tree) if isinstance(n, ast.Assign) and n.value is ens[0]]
    assert assigns and ast.unparse(assigns[0].targets[0]) == "fe_mode"       # 回傳值有接去印提醒


def test_main_prints_reuse_warning_at_the_end():
    import inspect
    src = inspect.getsource(mip.main)
    tail = src.split("升版時只要重出並重傳 app 包", 1)[1]
    assert 'fe_mode == "reuse"' in tail and "不要拿去發佈" in tail
