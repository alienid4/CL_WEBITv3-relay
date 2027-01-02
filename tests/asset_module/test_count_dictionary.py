"""U140 W-B：台數詞典（count_dictionary）與月報納管涵蓋率的口徑。

釘住：
- 每個名字唯一、有定義／單位／算法；詞典與 docs/台數詞典.md 逐字一致（改程式忘了重產文件＝紅）
- 加總＝下鑽（機隊總機器＝計入＋疑似下線＋叢集 VIP＋退役；2.1 登記台數＝非退役）
- 「已納管」只有 7 天一個意思：涵蓋率（詞典）＝已納管（台）÷ 現役計入台數（台），分母 0 回 None 不是 0%；月報仍是改前的舊算法
- 缺表的舊庫：value 回 None（未知），不是 0
"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import count_dictionary as CD  # noqa: E402
import db  # noqa: E402


def _ago(days: float) -> str:
    return (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")


@pytest.fixture()
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    hw = db.insert_hardware
    hw(c, asset_serial="HW-A", hostname="alpha", ip="10.99.1.1", collect_ok=1, collect_checked_at=_ago(2))     # 7 天內：已納管
    hw(c, asset_serial="HW-B", hostname="bravo", ip="10.99.1.2", collect_ok=1, collect_checked_at=_ago(10))    # 曾連上但超過 7 天
    c.execute("INSERT INTO scan_history (scan_time, ip, hostname, scan_ok) VALUES (?, '10.99.1.2', 'bravo', 1)", (_ago(3),))
    hw(c, asset_serial="HW-E", hostname="echo", ip="10.99.1.5")                                                # 疑似下線
    hw(c, asset_serial="HW-G", hostname="golf", ip="10.99.1.7", asset_status="報廢")                            # 退役
    c.commit()
    yield c
    c.close()


def test_名字唯一_欄位齊全():
    names = [e["name"] for e in CD.ENTRIES]
    assert len(names) == len(set(names)) and tuple(names) == CD.NAMES
    for e in CD.ENTRIES:
        for k in ("name", "label", "unit", "definition", "scope", "source", "pages"):
            assert str(e[k]).strip(), (e["name"], k)
        assert callable(e["fn"])
        assert e["unit"] in (CD.UNIT_MACHINE, CD.UNIT_ROW, CD.UNIT_ADDR, CD.UNIT_PERCENT)


def test_docs說明檔與程式一致():
    doc = (ROOT / "docs" / "台數詞典.md").read_text(encoding="utf-8")
    assert doc.replace("\r\n", "\n") == CD.render_markdown().replace("\r\n", "\n"), \
        "docs/台數詞典.md 與 count_dictionary 不一致：python count_dictionary.py > docs/台數詞典.md 重產"


def test_不認得的名字直接拋_不猜(conn):
    with pytest.raises(KeyError):
        CD.value(conn, "no_such_number")


def test_加總等於下鑽(conn):
    v = CD.all_values(conn, ["machines_total", "machines_counted", "machines_suspect_offline", "machines_cluster_vip",
                             "machines_retired", "hosts_registered"])
    assert v["machines_total"] == v["machines_counted"] + v["machines_suspect_offline"] + v["machines_cluster_vip"] + v["machines_retired"]
    assert v["hosts_registered"] == v["machines_counted"] + v["machines_suspect_offline"] + v["machines_cluster_vip"]
    assert (v["machines_counted"], v["machines_suspect_offline"], v["machines_retired"]) == (2, 1, 1)


def test_已納管只認7天_涵蓋率台數口徑(conn):
    assert CD.value(conn, "onboarded_7d") == 1                       # bravo 10 天前連上＝已納管但失聯，不算
    assert CD.value(conn, "onboarded_stale") == 1
    assert CD.value(conn, "onboarded_coverage_pct") == 50.0          # 1 ÷ 2 台（計入）


def test_月報納管涵蓋率維持改前算法_詞典另名記錄_不接月報輸出(conn):
    """使用者看得到的檯面數字改變要本人點頭：月報仍是資產登記「筆」、不限天數的舊算法（HW-A、HW-B 兩筆 collect_ok＝1），
    詞典把它叫 monthly_coverage_pct_legacy；新算法 onboarded_coverage_pct 只在詞典裡，沒有接到月報。"""
    import monthly_report
    av = next(s["data"] for s in monthly_report.collect(conn)["sections"] if s.get("name") == "納管涵蓋率（不是可用率）")
    assert av["收得到"] == 2 and "已納管（台，7 天內連得上）" not in av
    assert av["納管涵蓋率(%)"] == CD.value(conn, "monthly_coverage_pct_legacy")
    # 單位與分母不同（筆 vs 台）：這份種子剛好都是 50.0，所以只釘定義不同、不比數字
    assert CD.BY_NAME["monthly_coverage_pct_legacy"]["source"] != CD.BY_NAME["onboarded_coverage_pct"]["source"]


def test_兩個納管百分比各自命名_分母不同():
    for n in ("onboarded_coverage_pct", "onboard_progress_pct", "monthly_coverage_pct_legacy"):
        assert CD.BY_NAME[n]["unit"] == CD.UNIT_PERCENT
    assert "machines_counted" in CD.BY_NAME["onboarded_coverage_pct"]["source"]
    assert "online" in CD.BY_NAME["onboard_progress_pct"]["source"] and "伺服器大類" in CD.BY_NAME["onboard_progress_pct"]["scope"]
    assert "月報、首頁、6.1 進度都用這一個" not in CD.render_markdown()


def test_沒有計入的機器_涵蓋率是None不是0(tmp_path):
    p = tmp_path / "e.db"
    db.init_db(p)
    c = db.get_connection(p)
    try:
        assert CD.value(c, "machines_counted") == 0
        assert CD.value(c, "onboarded_coverage_pct") is None
    finally:
        c.close()


def test_缺表的舊庫回None不是0():
    import sqlite3
    c = sqlite3.connect(":memory:")
    assert CD.value(c, "hardware_rows") is None
