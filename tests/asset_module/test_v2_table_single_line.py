"""W-U138（2026-12-18）守門：v2 的清單一律走共用表格 V2Table（components/v2/Table.vue），自己畫 <table> 要進白名單。

起因：使用者在正式機看已納管清單，主機名、類型、業務系統各折成四五行，一屏只看得到 4～5 台。
共用表格現在預設「一格一行、超出用…、全文在 title、欄寬可拖拉並記在瀏覽器」；自己畫的表格不會自動得到這些，
所以新增的 <table> 沒走 V2Table 也沒進白名單就紅。

白名單 OWN_TABLES：**只能減不能加**（檔案路徑 → 該檔 <table 的個數）。
  - 實際個數比白名單多＝新增了自畫表格 → 改用 V2Table；真的不能換（輸入框／按鈕表、列印版面）才寫進白名單並註明原因。
  - 實際個數比白名單少＝有表格換成 V2Table 了 → 把白名單同步縮小（讓清單只減不增）。
不在這裡管：舊版頁面（pages/ 下非 v2）、components/ 下非 v2 的舊元件（見 deliverables/清單佔空間盤查_2026-12-18.html）。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FE = ROOT / "APP" / "asset-module" / "frontend"

#: 目前還留著的自畫表格（路徑相對 frontend/）。原因都是「不是唯讀清單」：
OWN_TABLES: dict[str, int] = {
    "components/v2/HostMonthly.vue": 3,     # 月報編輯表（輸入框、加列／刪列），列印預覽用
    "components/v2/InventoryFlow.vue": 1,   # 盤點差異表：每列有狀態按鈕與處理人，已套同一套單行截斷（td 單行、title、.keep 例外）
    "components/v2/RackFillSheet.vue": 1,   # 機櫃盤點現場填寫表：每格是輸入框／在不在按鈕
    "components/v2/Rebuild.vue": 1,         # 分組可展開的明細，每列有勾選與操作
    "pages/v2/capacity.vue": 1,             # 容量分析的時段設定表（輸入框）
    "pages/v2/incident/[id].vue": 2,        # 事件應變任務表（下拉＋輸入框）與列印用 HTML 字串
    "pages/v2/print/rack-sheet.vue": 1,     # 列印版面，不是畫面清單
}
SKIP = {"components/v2/Table.vue"}          # 共用元件本身

_TABLE = re.compile(r"<table\b")


def _count() -> dict[str, int]:
    out: dict[str, int] = {}
    for base in ("pages/v2", "components/v2"):
        for p in sorted((FE / base).rglob("*.vue")):
            rel = p.relative_to(FE).as_posix()
            if rel in SKIP:
                continue
            n = len(_TABLE.findall(p.read_text(encoding="utf-8")))
            if n:
                out[rel] = n
    return out


def test_new_table_must_use_v2table_or_be_whitelisted():
    actual = _count()
    added = {k: v for k, v in actual.items() if v > OWN_TABLES.get(k, 0)}
    assert not added, (
        "v2 頁面／元件新增了自畫 <table>：請改用共用表格 V2Table（預設一格一行、可拖拉欄寬、匯出）；"
        f"真的不能換才進 OWN_TABLES 白名單並寫原因：{added}"
    )


def test_whitelist_only_shrinks():
    actual = _count()
    stale = {k: (OWN_TABLES[k], actual.get(k, 0)) for k in OWN_TABLES if actual.get(k, 0) < OWN_TABLES[k]}
    assert not stale, f"白名單比實際多（表格已換成 V2Table 或移除）：請把 OWN_TABLES 同步縮小（白名單值, 實際值）：{stale}"


def test_shared_table_is_single_line_by_default():
    """共用表格的預設行為（樣式層）：一格一行、超出用「…」、固定版面才拉得動欄寬、表內橫向捲動。"""
    s = (FE / "components/v2/Table.vue").read_text(encoding="utf-8")
    css = s.split("<style scoped>", 1)[1]

    def rule(sel: str) -> str:
        m = re.search(re.escape(sel) + r"\s*\{([^}]*)\}", css)
        return m.group(1) if m else ""

    td = rule(".t td")
    assert "white-space: nowrap" in td and "text-overflow: ellipsis" in td and "overflow: hidden" in td
    assert "table-layout: fixed" in rule(".t")
    assert "overflow-x: auto" in rule(".tw")
    assert "pre-line" in rule(".t td.wrap"), "允許折行要靠欄位明確宣告 wrap，樣式要保留"
    # 每格要有 title（截斷後看全文）、欄寬要記在 localStorage、要有還原
    assert ':title="titleOf(c, r)"' in s
    assert "localStorage.setItem" in s and "還原欄寬" in s


def test_managed_tab_columns_order():
    """6.1 已納管清單欄位順序（W-U138 使用者定）：OS 與 VM／實體分開兩欄，資產序號放後面。"""
    s = (FE / "components/v2/AdoptManaged.vue").read_text(encoding="utf-8")
    block = s.split("const MANAGED_COLS = [", 1)[1].split("]\nconst kw", 1)[0]
    labels = re.findall(r"label: '([^']+)'", block)
    head = ["主機名稱", "IP", "OS（版本）", "VM／實體", "OS 分類", "納管狀態", "最後確認收得到", "上次失敗", "業務系統", "等級", "標籤", "資產序號"]
    assert labels[: len(head)] == head, labels
