"""V2Page 的 #tab 插槽只有傳了 :tabs 才會顯示；沒傳 tabs 卻把內容放在 #tab，整頁會空白。

起因：2.079.0 的 9.5 差異認領把全部內容放在 <template #tab>，但沒有頁籤，
畫面只剩標題（使用者驗收前截圖才發現）。這支守門防止同樣的錯再出現。
"""
from __future__ import annotations

import re
from pathlib import Path

PAGES = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "frontend" / "pages" / "v2"


def test_tab_slot_only_with_tabs_prop():
    bad = []
    for f in sorted(PAGES.rglob("*.vue")):
        src = f.read_text(encoding="utf-8")
        if not re.search(r"<V2Page\b", src):
            continue
        if "<template #tab>" in src and not re.search(r"<V2Page\b[^>]*:tabs=", src, re.S):
            bad.append(str(f.relative_to(PAGES)))
    assert not bad, f"這些頁把內容放在 #tab 卻沒傳 :tabs（畫面會空白）：{bad}"
