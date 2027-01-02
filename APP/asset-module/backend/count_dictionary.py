"""台數詞典：全站每一個「台數／筆數」數字一個固定名字、一個定義、一支算它的函式（U140 W-B，2026-12-21）。

為什麼要有（U140 報告 X02／X10）：同一個「台數」各頁有 9 種數字（4,919／5,107／5,039／3,852／3,308／3,432／3,286／
5,886／6,087），「已納管」有兩個意思，未納管有五個數字，畫面都沒說是哪一種。每個數字本來都有自己的道理（範圍不同、
單位不同），缺的是**名字**——使用者問「為什麼這頁 4,919、那頁 3,852」時，沒有一份文件能回答。

規則（給之後改頁面的人）：
  1. 頁面要顯示「N 台」，先在這裡找對應的名字；找不到才新增一個（名字固定、不改義、不重用）。
  2. 數字一律呼叫這裡的 value()／all_values()，或這裡 source 欄寫的同一支函式；不自己再寫一份 SQL／迴圈。
  3. 單位要寫清楚：台（machine_key 去重）／筆（資產登記列）／位址（IP）。**不同單位的數字不可以互相比較或相減。**
  4. 「已納管」全站只有一個意思：收集帳號 7 天內連得上（existence.onboarded）。「曾經連上過」要用別的名字。
  5. 同一把尺：台＝system_stats.machine_key（見專案 CLAUDE.md「同一台」規則），這裡不自寫 (host, ip) 去重。

人看的說明在 docs/台數詞典.md（由 render_markdown() 產生，test_count_dictionary 比對兩邊一致，不會漂移）。
這支只讀、不連任何主機、不寫任何表。
"""
from __future__ import annotations

import sqlite3

UNIT_MACHINE = "台"
UNIT_ROW = "筆"
UNIT_ADDR = "位址"
UNIT_PERCENT = "%"


def _existence(conn) -> dict:
    import existence

    return existence.compute(conn)["summary"]


def _v_total(c):
    return _existence(c)["total_machines"]


def _v_counted(c):
    return _existence(c)["counted"]


def _v_suspect(c):
    return _existence(c)["suspect_offline"]


def _v_vip(c):
    return _existence(c)["cluster_vip"]


def _v_retired(c):
    return _existence(c)["retired"]


def _v_hosts_registered(c):
    import v2_hosts

    return len(v2_hosts.machines(c))


def _v_onboarded(c):
    return _existence(c)["onboarded"]


def _v_onboarded_stale(c):
    return _existence(c)["onboarded_stale"]


def _v_onboarded_pct(c):
    s = _existence(c)
    return round(s["onboarded"] * 100.0 / s["counted"], 1) if s["counted"] else None


def _v_progress(c, k):
    import v2_onboard

    return v2_onboard.progress(c)["server"][k]


def _v_progress_online(c):
    return _v_progress(c, "online")


def _v_progress_onboarded(c):
    return _v_progress(c, "onboarded")


def _v_progress_pct(c):
    return _v_progress(c, "pct")


def _v_monthly_legacy_pct(c):
    """月報「納管涵蓋率(%)」現行（舊）算法：hardware 登記「筆」的 collect_ok＝1 ÷（＝1＋＝0 未取消納管＋從未試連）；沒有 7 天條件。
    與 monthly_report._availability 的三個 SQL 同式（月報沒有改，U140 另案待使用者拍板）。"""
    def one(sql):
        return c.execute(sql).fetchone()[0] or 0
    ok = one("SELECT COUNT(*) FROM hardware WHERE collect_ok = 1")
    failed = one("SELECT COUNT(*) FROM hardware WHERE collect_ok = 0 AND COALESCE(collect_error,'') NOT LIKE '%取消納管%'")
    never = one("SELECT COUNT(*) FROM hardware WHERE collect_ok IS NULL")
    return round(ok / max(ok + failed + never, 1) * 100, 1)


def _v_hardware_rows(c):
    return c.execute("SELECT COUNT(*) FROM hardware").fetchone()[0]


def _v_machine_keys(c):
    import system_stats

    return len({system_stats.machine_key(r[0], r[1], r[2])
                for r in c.execute("SELECT hostname, ip, asset_serial FROM hardware")})


def _v_composition(c):
    import manage_state

    return manage_state.composition(c)["total"]


def _v_legacy_hosts(c):
    import host_view

    return host_view.list_hosts(c)["total_hosts"]


def _v_not_onboarded_cov(c):
    import data_coverage

    return data_coverage.coverage(c, "account")["counts"]["unmanaged"]


def _v_not_onboarded_ms(c):
    import manage_state

    return manage_state.summarize(c)["counts"].get("未納管")


def _v_unreachable_ms(c):
    import manage_state

    return manage_state.summarize(c)["counts"].get("失聯")


def _v_pending(c):
    import v2_onboard

    return v2_onboard.pending(c)["counts"]["pending"]


def _v_systems_sum(c):
    import v2_systems

    return v2_systems.listing(c)["hosts"]


#: 詞典本體。順序＝文件順序。key 是固定名字（程式與文件都用它）；不准改義、不准重用。
#: scope：這個數字包含誰、不包含誰（使用者問「為什麼跟那頁不同」時答案就在這一欄）。
ENTRIES: list[dict] = [
    {"name": "machines_total", "label": "機隊總機器", "unit": UNIT_MACHINE, "fn": _v_total,
     "source": "existence.compute()['summary']['total_machines']",
     "definition": "存在性判斷看過的全部機器：計入＋疑似下線＋叢集 VIP＋退役；含只在掃描／收集帳號看得到、資產庫沒登記的。",
     "scope": "全部，不分現役退役。＝ machines_counted ＋ machines_suspect_offline ＋ machines_cluster_vip ＋ machines_retired。",
     "pages": "existence／pipeline 總覽、疑似下線下鑽"},
    {"name": "machines_counted", "label": "現役計入台數", "unit": UNIT_MACHINE, "fn": _v_counted,
     "source": "existence.compute()['summary']['counted']",
     "definition": "非退役、存在可信度達門檻（score ≥ count_threshold）、不是叢集 VIP 的機器。月報「總台數」、CIA 完整率的分母。",
     "scope": "不含疑似下線、叢集 VIP、退役。這是對外說「我們有幾台」時該用的數字。",
     "pages": "首頁／月報資產總覽／3-x 各頁分母"},
    {"name": "machines_suspect_offline", "label": "疑似下線", "unit": UNIT_MACHINE, "fn": _v_suspect,
     "source": "existence.compute()['summary']['suspect_offline']",
     "definition": "非退役、非 VIP，但存在可信度低於門檻（30 天內沒有任何證據）。不計入台數、另列清單。",
     "scope": "疑似＝缺證據，不是確定下線。「疑似設備」「疑似登記錯誤」是別的名字、別的意思。",
     "pages": "存在性下鑽、2.1 主機清單（狀態）"},
    {"name": "machines_cluster_vip", "label": "叢集虛擬 IP", "unit": UNIT_MACHINE, "fn": _v_vip,
     "source": "existence.compute()['summary']['cluster_vip']",
     "definition": "CIA 沒登記、沒納管、沒收集、無 vCenter 證據，且每個 IP 都是已登記主機的 BIG-IP／VIP 者（U26）。不是另一台機器。",
     "scope": "不計入台數、不算疑似下線。", "pages": "存在性下鑽"},
    {"name": "machines_retired", "label": "退役備查（存在性口徑）", "unit": UNIT_MACHINE, "fn": _v_retired,
     "source": "existence.compute()['summary']['retired']",
     "definition": "登記狀態是停用／報廢／閒置的機器，自成一組、不跟現役合併、不計入任何台數。",
     "scope": "以 machine_key 分組的「台」。資產登記列口徑的退役筆數是 hardware_rows 的子集，單位不同（筆數見 hardware_rows 與 rows_active_composition 的差）。",
     "pages": "存在性下鑽"},
    {"name": "hosts_registered", "label": "2.1 登記台數", "unit": UNIT_MACHINE, "fn": _v_hosts_registered,
     "source": "v2_hosts.machines(conn)（不含退役）",
     "definition": "2.1 主機清單「全部」那一格：非退役的全部機器＝計入＋疑似下線＋叢集 VIP。",
     "scope": "＝ machines_counted ＋ machines_suspect_offline ＋ machines_cluster_vip。",
     "pages": "2.1 主機清單、7.x 覆蓋率的母體（應收＋範圍外）"},
    {"name": "onboarded_7d", "label": "已納管（7 天）", "unit": UNIT_MACHINE, "fn": _v_onboarded,
     "source": "existence.compute()['summary']['onboarded']",
     "definition": "全站「已納管」唯一的意思：收集帳號 7 天內連得上（hardware.collect_ok＝1 且試連時間在 7 天內，或帳號／服務收集 7 天內有資料）。",
     "scope": "「曾經連上過、但超過 7 天」不是已納管，是 onboarded_stale。首頁、6.1 進度的分子都用這一個意思（各自的分母不同，見 onboarded_coverage_pct、onboard_progress_pct）。",
     "pages": "首頁、6.1 納管進度"},
    {"name": "onboarded_stale", "label": "已納管但失聯", "unit": UNIT_MACHINE, "fn": _v_onboarded_stale,
     "source": "existence.compute()['summary']['onboarded_stale']",
     "definition": "曾經收集成功、但最近 7 天連不上的機器（30 天內仍有收集證據者仍計入台數）。",
     "scope": "跟 onboarded_7d 互斥。", "pages": "存在性下鑽、7.2 覆蓋率（失敗／過期）"},
    {"name": "onboarded_coverage_pct", "label": "納管涵蓋率（占現役計入台數）", "unit": UNIT_PERCENT, "fn": _v_onboarded_pct,
     "source": "onboarded_7d ÷ machines_counted × 100（取一位小數；分母 0＝None，不是 0%）",
     "definition": "現役計入台數裡，有幾成 7 天內收得到。分母＝machines_counted（含非伺服器大類）。",
     "scope": "目前沒有接到任何畫面或月報輸出，只是詞典裡的說明用算法（月報仍是 monthly_coverage_pct_legacy，U140 另案待使用者拍板）。"
              "跟 6.1 的 onboard_progress_pct 分母不同（那個只算伺服器大類運作中），兩個百分比不可互比。",
     "pages": "僅說明，未被呼叫"},
    {"name": "onboard_progress_online", "label": "6.1 運作中伺服器（大類）", "unit": UNIT_MACHINE, "fn": _v_progress_online,
     "source": "v2_onboard.progress(conn)['server']['online']",
     "definition": "6.1 納管進度的分母：伺服器大類（SERVER_FAMILIES）裡狀態為運作中的機器。",
     "scope": "只算伺服器大類且運作中；比 machines_counted 少（不含網路／儲存設備、非運作中）。", "pages": "6.1 納管進度（畫面上「運作中 N 台」）"},
    {"name": "onboard_progress_onboarded", "label": "6.1 已納管（伺服器大類運作中）", "unit": UNIT_MACHINE, "fn": _v_progress_onboarded,
     "source": "v2_onboard.progress(conn)['server']['onboarded']",
     "definition": "6.1 納管進度的分子：上述運作中伺服器裡已納管的（已納管的意思同 onboarded_7d）。",
     "scope": "是 onboarded_7d 的子集（只算伺服器大類運作中）。", "pages": "6.1 納管進度"},
    {"name": "onboard_progress_pct", "label": "6.1 納管覆蓋率（伺服器大類）", "unit": UNIT_PERCENT, "fn": _v_progress_pct,
     "source": "v2_onboard.progress(conn)['server']['pct']（＝onboard_progress_onboarded ÷ onboard_progress_online）",
     "definition": "6.1 納管進度畫面的「納管覆蓋率」。",
     "scope": "分母是伺服器大類運作中台數，不是 machines_counted；與月報納管涵蓋率、7.x 覆蓋率是不同的百分比。", "pages": "6.1 納管進度、長官總覽"},
    {"name": "monthly_coverage_pct_legacy", "label": "月報納管涵蓋率（現行算法）", "unit": UNIT_PERCENT, "fn": _v_monthly_legacy_pct,
     "source": "monthly_report._availability 的三個 SQL（hardware.collect_ok＝1 ÷ 全部有試連結果或從未試連的登記列）",
     "definition": "月報「納管涵蓋率(%)」目前畫面上的數字：以資產登記「筆」計、不限天數（月報標題寫「近 7 天」，SQL 沒有 7 天條件）。",
     "scope": "單位是筆、沒有 7 天條件，不是「已納管」；與 onboarded_coverage_pct（台、7 天）數字不同。口徑是否要改要使用者點頭，目前維持原樣。",
     "pages": "月報納管涵蓋率"},
    {"name": "hardware_rows", "label": "資產登記筆數", "unit": UNIT_ROW, "fn": _v_hardware_rows,
     "source": "SELECT COUNT(*) FROM hardware",
     "definition": "資產庫登記列總數，含 CIA（HW-）、診斷平台空殼（DYN-）、vCenter（VC-）、已退役；一台機器可有多筆。",
     "scope": "是筆數不是台數；不要拿來當「幾台」。", "pages": "月報登記筆數、資料匯入"},
    {"name": "hardware_machine_keys", "label": "登記列的 machine_key 數", "unit": UNIT_MACHINE, "fn": _v_machine_keys,
     "source": "len({system_stats.machine_key(hostname, ip, asset_serial) for hardware 每一列})",
     "definition": "把資產登記列逐筆算 machine_key 後的不重複數（不含只在掃描／收集看得到的機器、退役跟現役分開前的原始數）。",
     "scope": "比 machines_total 少：沒有納入掃描／收集帳號才看到的機器，也沒把退役分組。",
     "pages": "同名同台檢查（verify_numbers）"},
    {"name": "rows_active_composition", "label": "現役登記筆數（總覽組成）", "unit": UNIT_ROW, "fn": _v_composition,
     "source": "manage_state.composition(conn)['total']",
     "definition": "總覽「組成」那一欄：資產登記列扣掉退役列，以筆計。",
     "scope": "是筆數。＝ hardware_rows − 退役登記筆數。", "pages": "1.x 總覽組成、數字橋"},
    {"name": "hosts_legacy", "label": "舊清單在管台數", "unit": UNIT_MACHINE, "fn": _v_legacy_hosts,
     "source": "host_view.list_hosts(conn)['total_hosts']",
     "definition": "舊主機清單（/api/hosts）依 machine_key 去重後的現役台數；只算 CIA 有登記的。",
     "scope": "不含只在 DY／vCenter 的空殼，所以比 hosts_registered 少。", "pages": "舊清單、舊帳號涵蓋矩陣"},
    {"name": "not_onboarded_coverage", "label": "未納管（7.x 覆蓋率口徑）", "unit": UNIT_MACHINE, "fn": _v_not_onboarded_cov,
     "source": "data_coverage.coverage(conn,'account')['counts']['unmanaged']",
     "definition": "7.x 覆蓋率裡「還沒納管、所以不在應收範圍」的機器（state＝unmanaged）。",
     "scope": "母體是 hosts_registered：應收（已納管四態）＋ 範圍外（未納管＋不支援平台 unsupported）＝ hosts_registered；不支援平台另算、不在這個數字裡。",
     "pages": "7.2／7.3／7.4 覆蓋率"},
    {"name": "not_onboarded_manage_state", "label": "未納管（納管四態口徑）", "unit": UNIT_MACHINE, "fn": _v_not_onboarded_ms,
     "source": "manage_state.summarize(conn)['counts']['未納管']",
     "definition": "納管狀態四態裡「已登記、最新掃描有它、還沒納管」的機器。",
     "scope": "看最新一次掃描有沒有它；掃描太舊時失聯（unreachable_manage_state）會變多、這個變少。", "pages": "納管進度、auto_onboard 候選"},
    {"name": "unreachable_manage_state", "label": "失聯（納管四態口徑）", "unit": UNIT_MACHINE, "fn": _v_unreachable_ms,
     "source": "manage_state.summarize(conn)['counts']['失聯']",
     "definition": "已登記但最新一次掃描沒掃到它的機器。",
     "scope": "掃描資料越舊越多。", "pages": "納管進度"},
    {"name": "pending_onboard", "label": "6.1 待納管", "unit": UNIT_ADDR, "fn": _v_pending,
     "source": "v2_onboard.pending(conn)['counts']['pending']",
     "definition": "收集分派每個位址最新一次結果中，可處理三條路（SSH／WinRM／Push Agent）且還沒收到資料的列；單位是位址（IP）。",
     "scope": "不經 machine_key；開關 onboard_exclude_not_actionable 開著時，只在這三條路裡扣掉疑似下線／叢集 VIP／全退役（被排除的列在 API 欄位 not_actionable_rows）。OCP、大型主機、儲存、網路、疑似設備另列、不加進這個數字、也不套過濾。",
     "pages": "6.1 待納管"},
    {"name": "systems_host_sum", "label": "業務系統台數加總", "unit": UNIT_MACHINE, "fn": _v_systems_sum,
     "source": "v2_systems.listing(conn)['hosts']",
     "definition": "各業務系統底下的台數相加；一台機器屬於多個系統就算多次。",
     "scope": "不是台數，是「系統×機器」的對應數。不可跟 machines_counted 比。", "pages": "3.1 業務系統"},
]

BY_NAME: dict[str, dict] = {e["name"]: e for e in ENTRIES}
NAMES: tuple[str, ...] = tuple(e["name"] for e in ENTRIES)


def value(conn, name: str):
    """某個名字現在的值。名字不在詞典＝KeyError（不猜）；舊庫缺表＝None（未知，不是 0）。"""
    e = BY_NAME[name]
    try:
        return e["fn"](conn)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return None
        raise


def all_values(conn, names=None) -> dict:
    """{名字: 值}；缺表的是 None。名字順序同詞典。"""
    return {n: value(conn, n) for n in (names or NAMES)}


def render_markdown() -> str:
    """docs/台數詞典.md 的內容（test_count_dictionary 比對檔案與這裡一致）。"""
    md_doc_lines = [
        "# 台數詞典",
        "",
        "> 由 `APP/asset-module/backend/count_dictionary.py` 的 `render_markdown()` 產生，**不要手改**；改定義請改程式再重產",
        "> （`python count_dictionary.py > docs/台數詞典.md`）。測試 `test_count_dictionary.py` 會比對兩邊，不一致就紅。",
        "",
        "規則：",
        "1. 頁面要顯示「N 台」，先在這裡找名字；找不到才新增（名字固定、不改義、不重用）。",
        "2. 數字一律呼叫詞典函式（`count_dictionary.value(conn, name)`）或「算法」欄寫的同一支函式，不自己再寫一份。",
        "3. 單位要分清：台（machine_key 去重）／筆（資產登記列）／位址（IP）。不同單位不可互相比較或相減。",
        "4. 「已納管」全站只有一個意思：收集帳號 7 天內連得上（`onboarded_7d`）。「曾經連上過」要用別的名字。**百分比要連分母一起命名**：月報、6.1、7.x 各有自己的分母，不可互比。",
        "5. 同一台＝`system_stats.machine_key`（全站唯一一把尺）。",
        "",
        "| 名字 | 中文 | 單位 | 定義 | 範圍／跟別的數字的關係 | 算法（單一來源） | 出現在（僅說明，程式不依它呼叫） |",
        "|---|---|---|---|---|---|---|",
    ]
    for e in ENTRIES:
        md_doc_lines.append("| `{name}` | {label} | {unit} | {definition} | {scope} | `{source}` | {pages} |".format(
            **{k: str(v).replace("|", "／") for k, v in e.items() if k != "fn"}))
    md_doc_lines.append("")
    return "\n".join(md_doc_lines)


if __name__ == "__main__":    # python count_dictionary.py > docs/台數詞典.md
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(render_markdown())
