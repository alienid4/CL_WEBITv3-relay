"""SI-4（2.083.3）：開發協作頁每一支 PowerShell 收集腳本，出貨前用本機 Windows PowerShell 5.1 的剖析器過一次。

起因：aria_daily_snap 曾用 script block 當憑證回呼，在 5.1 的背景執行緒會炸（公司跳板機實跑才發現）。
這裡釘兩件：
  1. 每支 .ps1 在 5.1 剖析器下沒有語法錯誤（5.1 不認得的 7.x 語法——三元運算子、?? 、&&——會在這裡紅）。
  2. 不准用 script block 指派給 ServerCertificateValidationCallback（要用已編譯的委派，例如 Linq Lambda.Compile()）。
只在有 Windows PowerShell 的機器跑剖析（221 是 Linux，跳過；PC／NB 出包前一定會跑到）。
"""
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEVKIT = ROOT / "APP" / "asset-module" / "frontend" / "content" / "devkit.ts"
PS = shutil.which("powershell")

BT = chr(96)          # 反引號
BS = chr(92)          # 反斜線
# 每支腳本是同一個物件裡的 text: <範本字串>（內含跳脫的反引號與 ${）＋ file: 'xxx.ps1'，兩者先後不一定
_TEXT_RE = re.compile(r"\btext:\s*" + BT + "((?:" + re.escape(BS) + ".|[^" + BT + re.escape(BS) + "])*)" + BT)
_FILE_RE = re.compile(r"\bfile:\s*'([^']+\.ps1)'")
_UNESC = re.compile(re.escape(BS) + "(.)", re.S)


def _scripts() -> dict[str, str]:
    src = DEVKIT.read_text(encoding="utf-8")
    texts = [(m.start(), m.end(), m.group(1)) for m in _TEXT_RE.finditer(src)]
    files = [(m.start(), m.group(1)) for m in _FILE_RE.finditer(src)]
    out = {}
    for pos, name in files:
        # 同一個物件：取距離最近的那段 text，且兩者之間沒有夾著別的 file:
        best = min(texts, key=lambda t: (pos - t[1]) if t[1] <= pos else (t[0] - pos))
        lo, hi = sorted((pos, best[1] if best[1] <= pos else best[0]))
        if any(lo < p < hi for p, _ in files if p != pos):
            continue
        out[name] = _UNESC.sub(lambda x: x.group(1), best[2])
    return out


def test_每支ps1都抽得到():
    s = _scripts()
    assert len(s) == len(_FILE_RE.findall(DEVKIT.read_text(encoding="utf-8"))), sorted(s)
    assert "aria_daily_snap.ps1" in s and "wug_probe.ps1" in s


def test_憑證回呼不可以用script_block():
    bad = [f for f, body in _scripts().items()
           if re.search(r"ServerCertificateValidationCallback\s*=\s*\{", body)]
    assert bad == [], f"這幾支用 script block 當憑證回呼，5.1 背景執行緒會失敗：{bad}"


@pytest.mark.skipif(PS is None, reason="需要 Windows PowerShell 5.1（221 沒有）")
def test_每支腳本在PowerShell51剖析無錯():
    scripts = _scripts()
    with tempfile.TemporaryDirectory() as tmp:
        for name, body in scripts.items():
            (Path(tmp) / name).write_text(body, encoding="utf-8-sig")       # 5.1 讀無 BOM 的 UTF-8 會把中文當 ANSI
        ps = (
            "$ErrorActionPreference='Stop'; $r=@{}; "
            f"Get-ChildItem -LiteralPath '{tmp}' -Filter *.ps1 | ForEach-Object {{ "
            "$t=$null; $e=$null; [void][System.Management.Automation.Language.Parser]::ParseFile($_.FullName,[ref]$t,[ref]$e); "
            "$r[$_.Name]=@($e | ForEach-Object { ('{0}:{1} {2}' -f $_.Extent.StartLineNumber,$_.Extent.StartColumnNumber,$_.Message) }) }; "
            "'VER=' + $PSVersionTable.PSVersion.Major; $r | ConvertTo-Json -Depth 3 -Compress"
        )
        p = subprocess.run([PS, "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, timeout=120)
    out = p.stdout.decode("utf-8", "replace").strip().splitlines()
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")
    assert out[0] == "VER=5", f"不是 Windows PowerShell 5.1：{out[0]}"
    errs = {k: v for k, v in json.loads(out[1]).items() if v}
    assert errs == {}, f"5.1 剖析錯誤：{errs}"
