"""使用手冊：陣列裡一句以「,」結尾、下一行又以「+ '」開頭，會變成 +'字串' ＝ NaN 印在手冊上（2026-12-05 驗收抓到）。"""
import re
from pathlib import Path

MANUAL = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "frontend" / "content" / "manual.ts"


def test_no_unary_plus_string_after_comma():
    src = MANUAL.read_text(encoding="utf-8")
    bad = [m.start() for m in re.finditer(r"['`],\s*\n\s*\+\s*['`]", src)]
    lines = [src.count("\n", 0, i) + 2 for i in bad]
    assert not bad, f"manual.ts 這幾行以 + 開頭卻接在逗號後面（會印成 NaN）：{lines}"
