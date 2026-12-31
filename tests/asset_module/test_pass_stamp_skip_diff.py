"""守門：pass_stamp 跑完全套後的「略過變多」提醒（純函式比對，只提醒、不改結果）。

起因：2026-12-24 共用環境少裝 pyyaml，7 條測試默默略過、整套仍全綠，靠人工比對兩份證明才發現。
"""
from __future__ import annotations

import importlib.util
import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load():
    import sys
    sys.path.insert(0, str(ROOT / ".project"))
    spec = importlib.util.spec_from_file_location("pass_stamp_skipdiff", ROOT / ".project" / "pass_stamp.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ps = _load()


def _prev(passed, skipped=0):
    return {"schema": 1, "status": "passed", "exitstatus": 0,
            "counts": {"passed": len(passed), "skipped": skipped, "failed": 0, "error": 0},
            "passed": list(passed)}


def test_newly_skipped_is_listed():
    prev = _prev(["a.py::t1", "a.py::t2", "b.py::t3"], skipped=1)
    now = {"a.py::t1": "passed", "a.py::t2": "skipped", "b.py::t3": "skipped", "c.py::t4": "skipped"}
    d = ps.skip_diff(prev, now)
    assert d["newly"] == ["a.py::t2", "b.py::t3"]      # c.py::t4 上一份就沒跑過，不算「變成」略過
    assert d["now_skipped"] == 3 and d["prev_skipped"] == 1 and d["more"] == 0
    text = "\n".join(ps.format_skip_report(d))
    assert "a.py::t2" in text and "這次 3 條，上一份 1 條" in text and "requirements-test" in text


def test_nothing_newly_skipped_prints_no_warning():
    d = ps.skip_diff(_prev(["a::t"]), {"a::t": "passed", "z::u": "skipped"})
    assert d["newly"] == []
    assert "注意" not in "\n".join(ps.format_skip_report(d))


def test_renamed_parametrized_test_not_false_alarm():
    """參數改名：舊 id 消失、新 id 略過 → nodeid 不同，不誤報（只比完全相同的 id）。"""
    prev = _prev([f"a.py::t[old{i}]" for i in range(50)])
    now = {f"a.py::t[new{i}]": "skipped" for i in range(50)}
    assert ps.skip_diff(prev, now)["newly_total"] == 0


def test_truncates_at_limit_and_reports_total():
    ids = [f"a.py::t{i:03d}" for i in range(45)]
    d = ps.skip_diff(_prev(ids), {i: "skipped" for i in ids})
    assert len(d["newly"]) == 30 and d["more"] == 15 and d["newly_total"] == 45
    assert "還有 15 條沒列出" in "\n".join(ps.format_skip_report(d))


def test_very_long_id_is_shortened_when_printed():
    long_id = "a.py::t[" + "x" * 400 + "]"
    d = ps.skip_diff(_prev([long_id]), {long_id: "skipped"})
    assert all(len(ln) < 200 for ln in ps.format_skip_report(d))


def test_unusable_previous_returns_none_and_plain_sentence():
    for bad in (None, "x", [], {}, {"passed": "oops"}, {"counts": {}}):
        assert ps.skip_diff(bad, {"a": "skipped"}) is None
    assert "沒有上一份可比" in "\n".join(ps.format_skip_report(None))


def _put(d, name, obj, age):
    f = d / name
    f.write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")
    t = time.time() - age
    os.utime(f, (t, t))


def test_find_previous_picks_newest_and_skips_broken(tmp_path):
    _put(tmp_path, "old.json", _prev(["old"]), 500)
    _put(tmp_path, "mid.json", _prev(["mid"]), 100)
    _put(tmp_path, "broken.json", "{not json", 10)            # 壞檔跳過
    _put(tmp_path, ".report_1.json", _prev(["tmp"]), 1)       # 暫存報告不算
    assert ps.find_previous_stamp(tmp_path)["passed"] == ["mid"]
    assert ps.find_previous_stamp(tmp_path / "nope") is None


def test_find_previous_includes_same_key_stamp(tmp_path):
    """同一份內容強制重跑：資料夾裡只有同鍵的舊證明，也要找得到。"""
    _put(tmp_path, "samekey.json", _prev(["a::t"]), 100)
    assert ps.find_previous_stamp(tmp_path)["passed"] == ["a::t"]


def test_whole_file_skipped_at_collection_lists_its_tests():
    prev = _prev(["tests/x/test_a.py::test_1", "tests/x/test_a.py::test_2",
                  "tests/x/test_a.py2::t", "tests/x/test_ab.py::t", "tests/x/other.py::t"])
    now = {"tests/x/test_a.py": "skipped", "<collect>": "skipped"}
    d = ps.skip_diff(prev, now)
    assert d["newly"] == ["tests/x/test_a.py::test_1", "tests/x/test_a.py::test_2"]


def test_find_previous_skips_non_passed_status(tmp_path):
    _put(tmp_path, "good.json", _prev(["good"]), 500)
    bad = _prev(["bad"])
    bad["status"] = "failed"
    _put(tmp_path, "bad.json", bad, 10)            # 較新但狀態不是通過 → 跳過
    assert ps.find_previous_stamp(tmp_path)["passed"] == ["good"]


def test_find_previous_skips_other_schema(tmp_path):
    _put(tmp_path, "good.json", _prev(["good"]), 500)
    other = _prev(["other"])
    other["schema"] = ps.SCHEMA + 1
    _put(tmp_path, "other.json", other, 10)        # 較新但格式版本不同 → 跳過
    assert ps.find_previous_stamp(tmp_path)["passed"] == ["good"]


def test_report_shows_previous_stamp_info_and_unknown_fields():
    prev = _prev(["a::t"])
    prev.update(finished_at="2026-12-24T10:00:00+08:00", host="pc1", python=__import__("platform").python_version())
    text = "\n".join(ps.format_skip_report(ps.skip_diff(prev, {"a::t": "passed"})))
    assert "上一份：2026-12-24T10:00:00+08:00｜pc1｜Python " in text and "只供參考" not in text
    bare = "\n".join(ps.format_skip_report(ps.skip_diff(_prev(["a::t"]), {"a::t": "passed"})))
    assert "上一份：不明｜不明｜Python 不明" in bare


def test_report_warns_when_previous_env_differs():
    for field, value in (("python", "2.7.18"), ("platform", "no-such-os")):
        prev = _prev(["a::t"])
        prev[field] = value
        text = "\n".join(ps.format_skip_report(ps.skip_diff(prev, {"a::t": "passed"})))
        assert "不是同一種環境跑的" in text, field


def _g(repo, *a):
    import subprocess
    r = subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t",
                        "-c", "commit.gpgsign=false", *a], capture_output=True, text=True,
                       env=ps.clean_git_env())
    assert r.returncode == 0, r.stderr


def test_cmd_run_prints_newly_skipped_before_writing_stamp(tmp_path, capfd, monkeypatch):
    """接線：cmd_run 真的呼叫略過比對，而且在寫入本次證明「之前」（否則會讀到自己、永遠不報）。

    做法：內容鍵不同的兩次（第二次改 test_a.py 變成整檔略過），不用 WEBIT_FORCE_TESTS。
    """
    monkeypatch.delenv("WEBIT_FORCE_TESTS", raising=False)
    repo, out = tmp_path / "repo", tmp_path / "out"
    for d in ("APP", "tests", ".project"):
        (repo / d).mkdir(parents=True)
    (repo / "APP" / "a.txt").write_text("1", encoding="utf-8")
    (repo / ".project" / "n.txt").write_text("n", encoding="utf-8")
    body = "def test_1():\n    pass\n\ndef test_2():\n    pass\n"
    (repo / "tests" / "test_a.py").write_text(body, encoding="utf-8")
    (repo / "tests" / "test_b.py").write_text("def test_3():\n    pass\n", encoding="utf-8")
    _g(repo, "init", "-q", "-b", "main")
    # 跟真的 repo 一樣忽略 __pycache__；沒有這行，跑測試產生的 .pyc 會被當成「工作區有未提交的改動」
    (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    _g(repo, "add", ".gitignore", "APP", "tests", ".project")
    _g(repo, "commit", "-q", "-m", "c1")
    assert ps.cmd_run(repo, out, None) == 0
    capfd.readouterr()
    (repo / "tests" / "test_a.py").write_text("import pytest\npytest.importorskip('no_such_pkg_xyz')\n" + body,
                                              encoding="utf-8")
    _g(repo, "commit", "-q", "-am", "c2")
    rc = ps.cmd_run(repo, out, None)
    text = capfd.readouterr().out
    assert rc == 0 and len(list(out.glob("*.json"))) == 2          # 離開碼 0、第二份證明有寫出
    assert "變成略過" in text and "tests/test_a.py::test_1" in text and "tests/test_a.py::test_2" in text
    assert "test_b.py::test_3" not in text.split("變成略過", 1)[1]


def test_print_skip_report_never_raises(tmp_path, capsys):
    ps.print_skip_report(tmp_path, {"a": "skipped"})          # 沒有上一份
    assert "沒有上一份可比" in capsys.readouterr().out
    ps.print_skip_report(tmp_path, None)                      # 怪輸入也不炸
    capsys.readouterr()


def test_real_stamps_both_directions():
    d = Path.home() / ".webit3" / "test_pass"
    try:  # 只讀修改時間最新的兩份（資料夾會越長越大）
        files = sorted((f for f in d.glob("*.json") if not f.name.startswith(".")),
                       key=lambda f: f.stat().st_mtime, reverse=True)[:2] if d.is_dir() else []
    except OSError:
        files = []
    stamps = []
    for f in files:
        try:
            s = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(s.get("passed"), list):
            stamps.append(s)
    if len(stamps) < 2:
        import pytest
        pytest.skip("這台沒有兩份真實通過證明")
    # 證明檔只存 passed 清單，這裡只確認函式吃得下真實格式
    a, b = stamps[0], stamps[1]
    now = {k: "passed" for k in b["passed"]}
    d1 = ps.skip_diff(a, now)
    assert d1 is not None and d1["newly"] == []
