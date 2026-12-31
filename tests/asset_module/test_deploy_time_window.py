"""2.060.x：平日 07:00–09:30 不部署（1.5 每日檢查 06:30 快照、08:30 開盤前送出）；WEBIT_DEPLOY_ANYTIME=1 可強制。

只在有 bash 與 tzdata 的環境實跑（221 會跑）；Windows 開發機上 TZ=Asia/Taipei 不一定有效，只做靜態檢查。
2.127.6：守門段在 2.127.x 改成巢狀（外層 if 包內層 if/else/fi），原本「取到第一個 fi」只取到內層，
測試機上 bash 語法錯。改成取完整守門段（從 _TIME_RC=1 到頂格的外層 fi），並加一個任何平台都跑的結構檢查。
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "APP" / "asset-module" / "deploy.sh"

_NOW_LINE = "_now=\"$(TZ=Asia/Taipei date '+%u %H%M %F %H:%M')\""


def extract_guard(text: str) -> str:
    """從行首的 _TIME_RC=1 開始，取到外層守門 if 對應的頂格 fi（含）。找不到就明確失敗。"""
    m = re.search(r"^_TIME_RC=1[ \t]*$", text, re.M)
    assert m, "deploy.sh 找不到行首的 _TIME_RC=1（守門段的起點）；守門段結構被改了，請同步修這個測試"
    start = m.start()
    cond = re.compile(r'^if \[ "\$\{WEBIT_DEPLOY_ANYTIME:-0\}" != "1" \] && \[ "\$_dow" -le 5 \].*-ge 700.*; then[ \t]*$', re.M)
    mo = cond.search(text, start)
    assert mo, "起點之後找不到外層守門 if（WEBIT_DEPLOY_ANYTIME … -ge 700 … then）"
    mf = re.compile(r"^fi[ \t]*$", re.M).search(text, mo.end())
    assert mf, "外層守門 if 之後找不到行首的 fi；守門段沒有關好"
    return text[start:mf.end()] + "\n"


def check_guard_structure(g: str) -> list:
    """回傳結構問題清單（空＝完整）。不需要 bash。單行 `if …; fi` 自己就關好了，算一對。"""
    problems = []
    lines = g.split("\n")
    opens = sum(1 for ln in lines if re.match(r"^\s*if\b", ln))
    closes = sum(1 for ln in lines if re.match(r"^\s*fi\b", ln))
    closes += sum(1 for ln in lines if re.match(r"^\s*if\b", ln) and re.search(r";\s*fi\s*$", ln))
    if opens != closes:
        problems.append(f"if 有 {opens} 個但 fi 有 {closes} 個")
    if 'exit "$_TIME_RC"' not in g:
        problems.append('缺 exit "$_TIME_RC"')
    if "_TIME_RC=1" not in g:
        problems.append("缺 _TIME_RC=1")
    if _NOW_LINE not in g:
        problems.append("缺 _now= 取時間那一行")
    if not re.search(r"(^|\n)fi\s*$", g):
        problems.append("最後一行不是行首 fi")
    return problems


def _guard() -> str:
    return extract_guard(DEPLOY.read_text(encoding="utf-8"))


def test_守門在最前面_有強制開關():
    s = DEPLOY.read_text(encoding="utf-8")
    assert s.index("WEBIT_DEPLOY_ANYTIME") < s.index("API_HOST")
    assert "-ge 700" in _guard() and "-lt 930" in _guard() and "-le 5" in _guard()


def test_守門段結構完整_任何平台都跑():
    g = _guard()
    assert check_guard_structure(g) == [], g


def test_結構檢查抓得到壞掉的守門段():
    """突變：拿掉內層 fi 或外層 fi 要被判為壞；原樣要被判為好；起點不見要明確失敗。"""
    s = DEPLOY.read_text(encoding="utf-8")
    g = extract_guard(s)
    assert check_guard_structure(g) == []
    lines = g.rstrip("\n").split("\n")
    inner = [i for i, ln in enumerate(lines) if re.match(r"^\s+fi\s*$", ln)]
    assert inner, "守門段內應有縮排的內層 fi"
    broken_inner = "\n".join(l for i, l in enumerate(lines) if i != inner[0]) + "\n"
    assert check_guard_structure(broken_inner), "拿掉內層 fi 沒被抓到"
    broken_outer = "\n".join(lines[:-1]) + "\n"
    assert check_guard_structure(broken_outer), "拿掉外層 fi 沒被抓到"
    with pytest.raises(AssertionError):
        extract_guard(s.replace("_TIME_RC=1\n", "_TIME_RC=2\n", 1))


_CASES = [
    # (假時間, 額外環境, 預期被擋, 預期離開碼)
    ("1 0659", {}, False, 0),
    ("1 0700", {}, True, 1),
    ("3 0929", {}, True, 1),
    ("5 0930", {}, False, 0),
    ("6 0800", {}, False, 0),
    ("1 0700", {"WEBIT_SPACE_PRECHECK_ONLY": "install"}, True, 12),
    ("3 0929", {"WEBIT_SPACE_PRECHECK_ONLY": "install"}, True, 12),
    ("1 0659", {"WEBIT_SPACE_PRECHECK_ONLY": "install"}, False, 0),
    ("1 0700", {"WEBIT_DEPLOY_ANYTIME": "1"}, False, 0),
    ("3 0929", {"WEBIT_DEPLOY_ANYTIME": "1", "WEBIT_SPACE_PRECHECK_ONLY": "install"}, False, 0),
]


@pytest.mark.skipif(shutil.which("bash") is None or not Path("/usr/share/zoneinfo/Asia/Taipei").exists(), reason="需要 bash 與 tzdata")
@pytest.mark.parametrize("fake,extra,blocked,rc", _CASES)
def test_時段判斷(fake, extra, blocked, rc):
    dow, hm = fake.split()
    g = _guard()
    assert _NOW_LINE in g
    g = g.replace(_NOW_LINE, f'_now="{dow} {hm} 2026-11-10 00:00"')
    # 部署本身可能帶著強制開關／預檢開關跑測試，不能繼承（2.060.16 在 221 踩到）；先拿掉再照案例加回
    env = {k: v for k, v in os.environ.items() if k not in ("WEBIT_DEPLOY_ANYTIME", "WEBIT_SPACE_PRECHECK_ONLY")}
    env.update(extra)
    r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + g + "\necho PASSED"], capture_output=True, text=True, env=env)
    msg = f"rc={r.returncode}\nstdout={r.stdout}\nstderr={r.stderr}"
    assert r.returncode == rc, msg
    if blocked:
        assert "不部署" in r.stdout, msg
        assert "PASSED" not in r.stdout, msg
    else:
        assert "PASSED" in r.stdout, msg
        assert "不部署" not in r.stdout, msg
