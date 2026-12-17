"""W-U118-R1：共用表格（components/v2/Table.vue）開了 progressive（分批畫）的頁面要在白名單上，並寫明理由。

為什麼要管：progressive 會讓已畫好的列只在「這一列自己的資料、勾選、能不能勾、展開狀態、欄位定義」變了才重畫（v-memo）。
所以那張表的欄位函式（text／link／tone／brief／xtext）**只能讀這一列的值**；讀了頁面其他狀態（例：另一支請求回來的對照表），
那個狀態變了畫面不會跟著變——這種錯測試很難抓、使用者看到的是「舊資料」。
新開一張 progressive 的表：先確認它的欄位函式只讀列本身（需要別的狀態就先算進列裡，像 6.1 的 alive_text），再加進白名單並寫理由。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FE = ROOT / "APP" / "asset-module" / "frontend"

#: 檔案（相對 frontend）→ 為什麼可以開、確認過什麼
WHITELIST = {
    "pages/v2/onboard.vue": "6.1 待納管一頁 2～3 千列（W-U118）；PEND_COLS 的欄位函式 osCell／osPlain／bizLink／levelTone／envTone／"
                            "ocpTo／guideTo／pendMsg／briefMsg 只讀列本身，存活欄（aliveNow）先算進列的 alive_text，換值時整列是新物件",
}

PAT = re.compile(r"(?<![\w-])(?::|v-bind:)?progressive(?:=|\s*=)")


def _users():
    out = set()
    for p in list(FE.glob("pages/**/*.vue")) + list(FE.glob("components/**/*.vue")):
        rel = p.relative_to(FE).as_posix()
        if rel == "components/v2/Table.vue":
            continue
        tpl = p.read_text(encoding="utf-8")
        if PAT.search(tpl):
            out.add(rel)
    return out


def test_開了分批畫的表格都在白名單():
    users = _users()
    extra = users - set(WHITELIST)
    assert not extra, (f"這些頁面開了 progressive 但不在白名單：{sorted(extra)}。先確認欄位函式只讀列本身"
                       f"（需要別的狀態就先算進列裡），再加進 WHITELIST 並寫理由")


def test_白名單沒有過期項目():
    stale = set(WHITELIST) - _users()
    assert not stale, f"白名單裡這些檔已經沒有開 progressive，請移除：{sorted(stale)}"


def test_白名單每一項都有理由():
    assert all(len(v.strip()) >= 10 for v in WHITELIST.values())
