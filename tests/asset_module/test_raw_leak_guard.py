"""守門：目標主機／設備／第三方系統帶回來的「原文」不可以再多一個出口給一般、唯讀帳號。

三個檔：raw_leak_probe.py（建結構、種標記、打路由）、raw_columns.json（每個文字欄的分類：
原文／不是原文／盤點事實；拿不準的標原文）、raw_leak_baseline.json（現在還在漏的「身分|路由|表.欄」，只能減）。

G1 結構與宣告雙向一致：新增文字欄一定要先宣告。
G2 每個原文欄種一個不同的標記，用一般、唯讀打全部 GET 路由；基準外的組合＝紅，基準裡不再出現的＝紅。
G3 非 GET 路由用一般、唯讀加通用假資料打一遍，回應出現遮罩名單欄的標記＝紅（打不到 2xx 的只印筆數）。

沒涵蓋（要靠之後的實作包另外守）：
- 只存在記憶體的 4 個來源：onboard_engine._PROGRESS、post_onboard._progress、_progress 的 error、_q_state 的 error
- 非 GET 端點回應裡「不在遮罩名單」的原文；通用假資料打不到 2xx 的非 GET 端點
- 通知訊息（Teams、寄信、轉發檔）與排程產出的檔案
- 500／4xx 錯誤說明裡現場例外的原文（這裡只種資料庫裡的值）
- 管理員也拿不到 2xx 的路由，以及參數值湊不出資料的回應分支（執行時印筆數）
- 回應把原文截短、改寫、編碼後輸出（標記不完整就比不到）
- 資料庫以外、以檔案存放的原文
"""
from __future__ import annotations

import json
import warnings
from pathlib import Path

import raw_leak_probe as probe

BASELINE = Path(__file__).with_name("raw_leak_baseline.json")
#: 只能往好的方向改：修掉一批後把上限改小；原文欄只能增加（把原文改標成別的要在這裡被看到）
BASELINE_MAX = 259
RAW_COLUMNS_MIN = 142
#: 遮罩開關比對時允許的差異：從名單欄算出來的值
DERIVED_DIFFS = {"GET /api/san/switches/{ip}/archive|$.items[0].size"}      # 存檔原文的大小（length(content)）


def test_每個文字欄都有宣告(tmp_path):
    schema = probe.run("schema", tmp_path)
    assert not schema["missing_tables"], f"原始碼有建表、探測沒建出來（守門看不到）：{schema['missing_tables']}"
    assert not schema["missing_columns"], f"原始碼有補欄、探測沒建出來：{schema['missing_columns']}"
    declared = {f"{t}.{c}" for t, cols in probe.load_declaration().items() for c in cols}
    actual = {f"{t}.{c}" for t, cols in schema["text_columns"].items() for c in cols}
    assert not actual - declared, (
        f"新的文字欄沒宣告，請加進 raw_columns.json（原文／不是原文／盤點事實，拿不準標原文）：{sorted(actual - declared)}")
    assert not declared - actual, f"raw_columns.json 有、結構沒有（改名或移除了就同步刪掉）：{sorted(declared - actual)}"


def test_遮罩開與關只差在名單欄(tmp_path):
    result = probe.run("compare", tmp_path)
    assert result["masked_seen"], "比對沒看到任何名單欄（種子或路由壞了，比對等於沒做）"
    diffs = set(result["mask_diffs"])
    assert diffs <= DERIVED_DIFFS, (
        "遮罩開與關，唯讀的回應差到名單欄以外（回應碼、欄名、筆數、其他值）：\n" + "\n".join(sorted(diffs - DERIVED_DIFFS)))


def test_原文不可多出新的出口(tmp_path):
    result = probe.run("leak", tmp_path)
    assert not result["seed_failed"], f"種子資料種不進去（那幾張表等於沒測）：{result['seed_failed']}"
    warnings.warn(
        f"原文守門：GET 路由 {result['routes']} 支，沒走到（管理員沒拿到 2xx）{len(result['unreached'])} 支；"
        f"原文欄 {result['raw_columns']} 個，連管理員都沒看到（等於沒測到）{len(result['admin_missing'])} 個；"
        f"仍在漏 {len(result['leaks'])} 筆。沒走到：{result['unreached']}；管理員沒看到：{result['admin_missing']}")
    assert not result["broken"], "管理員打得開、一般或唯讀卻伺服器錯誤（不可當成沒漏）：\n" + "\n".join(result["broken"])
    assert result["raw_columns"] >= RAW_COLUMNS_MIN, "raw_columns.json 的原文欄變少了：改分類不算把洞補起來"
    baseline = set(json.loads(BASELINE.read_text(encoding="utf-8")))
    assert len(baseline) <= BASELINE_MAX, f"基準只能減不能加（上限 {BASELINE_MAX}，現在 {len(baseline)}）"
    found = set(result["leaks"])
    new = sorted(found - baseline)
    gone = sorted(baseline - found)
    assert not new, "新的原文外洩（身分|路由|表.欄），請在端點擋掉，不要加進基準：\n" + "\n".join(new)
    assert not gone, (
        "基準裡這些已經不再出現。先確認是真的擋住了（不是端點壞掉或種子帶不出來），"
        "再從 raw_leak_baseline.json 刪掉：\n" + "\n".join(gone))


def test_非讀取端點不可回傳遮罩名單欄(tmp_path):
    """讀取層遮罩只管 GET：非讀取端點要自己不帶出名單欄。"""
    result = probe.run("write", tmp_path)
    assert not result["seed_failed"], result["seed_failed"]
    warnings.warn(
        f"原文守門：非 GET 路由 {result['routes']} 支，走到 2xx {len(result['reached'])} 支，"
        f"兩種身分都 403 {result['denied']} 支，沒走到 {len(result['unreached'])} 支：{result['unreached']}")
    assert "POST /api/assets/batch-lookup" in result["reached"], "批次查詢沒走到（假資料或路由壞了，守門等於沒做）"
    assert not result["leaks"], "非讀取端點把遮罩名單欄回給一般／唯讀（身分|路由|表.欄）：\n" + "\n".join(result["leaks"])
