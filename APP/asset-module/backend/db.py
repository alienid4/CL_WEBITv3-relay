"""資產盤點模組 — SQLite 連線與初始化。

D13：SQLite。正式環境路徑預期為 /opt/webit3/data/asset.db（D34：與 app/ 分開）；
本機開發預設用相對路徑 data/asset.db，透過環境變數 ASSET_DB_PATH 可覆蓋。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path

SCHEMA_PATH = Path(__file__).parent / "schema.sql"
DEFAULT_DB_PATH = Path(__file__).parent / "data" / "asset.db"


def get_db_path() -> Path:
    override = os.environ.get("ASSET_DB_PATH")
    return Path(override) if override else DEFAULT_DB_PATH


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    """建立一條 SQLite 連線。

    check_same_thread=False 的理由（這是實際線上故障的修正，不是為了方便）：
    FastAPI 把 sync 的 get_db 依賴與 sync 的路由函式都丟進 anyio threadpool，
    但**不保證兩者落在同一條 worker 執行緒**。單一請求時通常剛好同一條，看起來沒事；
    一旦頁面同時發多個請求（資產查詢頁一次打 5 支 API），執行緒被打散就會炸出
    `SQLite objects created in a thread can only be used in that same thread`，
    前端顯示成「資產資料載入失敗，請稍後再試」——這就是先前被誤判為「暫時性快取問題、
    硬重整就好」的偶發故障的真正病根。

    關掉這個檢查是安全的：每個請求各自建立、使用、關閉自己的連線，
    連線不會被兩條執行緒「同時」使用，只是可能在 worker 之間交手。
    （這也代表不可以把連線改成跨請求共用的全域單例——那才會真的資料競爭。）
    """
    path = db_path or get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL：讀不會被寫擋住（儀表板一次並行打 5 支 API，預設 rollback journal 下
    # 讀寫互卡會出現 database is locked），而且備份用的 VACUUM INTO 可以在有人讀寫時
    # 安全進行。這是資料庫層設定，只要有人開過一次就永久生效，之後每次連線讀到的都是 wal。
    conn.execute("PRAGMA journal_mode = WAL")
    # 併發寫入時等一下再放棄，不要一碰到鎖就直接丟 database is locked 給使用者
    conn.execute("PRAGMA busy_timeout = 5000")
    _register_ip_int(conn)
    # 台數口徑（Q79）：依這個資料庫的設定與待確認名單重設 machine_key 的判斷
    import machine_identity
    machine_identity.refresh(conn)
    return conn


def _register_ip_int(conn: sqlite3.Connection) -> None:
    """SQL 函式 `_ip_int('10.99.1.5')` → 整數，供網段範圍查詢用。

    註冊在這裡（每條連線都有）而不是各模組自己註冊：漏註冊的症狀是
    `no such function: _ip_int`，會在某支查詢上偶發爆掉，很難查。
    IPv4 以外或格式不對回 NULL，讓 BETWEEN 自然不成立，不要讓整句查詢失敗。
    """
    import ipaddress as _ipa

    def _ip_int(s):
        try:
            addr = _ipa.ip_address(str(s).strip())
        except (ValueError, AttributeError):
            return None
        # 只認 IPv4——網段的 net_start/net_end 是拿 IPv4 位址灌的整數（SQLite INTEGER
        # 64位元有號範圍內）；IPv6 的整數值可以到 2^128，讓 SQLite 收這個回傳值會炸
        # OverflowError，而且不是「NULL 讓 BETWEEN 自然不成立」那種安全失敗，是直接
        # 整條查詢／整批批次處理中斷。2026-08-19 正式機真的踩到（vCenter 收到 VM 的
        # IPv6 link-local 位址 fe80::... 當 hardware.ip，害 CI 圖譜整批重建中途炸掉）。
        if addr.version != 4:
            return None
        return int(addr)

    conn.create_function("_ip_int", 1, _ip_int)


def init_db(db_path: Path | None = None) -> None:
    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _migrate(conn)
        conn.commit()
        # Windows 勾選才收（2026-10-22）：上線前已 WinRM 收成功過的主機視為已納管，不然升版後會突然停收。
        # 一次性（app_settings 記已跑過），之後人取消納管的不會因重啟又被收回來。只新增列，不改既有資料。
        # 失敗不可以擋住服務啟動：記下來、不設「已跑過」，下次啟動再試（那之前那幾台是「待納管」，不登入＝安全的那一邊）
        try:
            import win_onboard

            _wg = win_onboard.grandfather(conn)
            if _wg:
                print(f"[win_onboard] 上線前已收成功的 Windows {_wg} 台視為已納管")
        except Exception as exc:  # noqa: BLE001 - 見上一行
            conn.rollback()
            print(f"[win_onboard] 舊資料轉成已納管失敗（下次啟動重試）：{type(exc).__name__}: {exc}")
        # 事件表建立／補欄位只在啟動時做（讀取路徑不遷移，Codex 57）；失敗不擋啟動，讀取會降級
        try:
            import incident

            incident.ensure_tables(conn)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 見上一行
            conn.rollback()
            print(f"[incident] 事件表遷移失敗（讀取會降級）：{type(exc).__name__}: {exc}")
        # 已知例外（容量／磁碟不提醒，2026-11-14）：新表，只在啟動時建；建不起來＝沒有例外、照常提醒
        try:
            import capacity_exempt

            capacity_exempt.ensure(conn)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 見上一行
            conn.rollback()
            print(f"[capacity_exempt] 已知例外表建立失敗（全部照常提醒）：{type(exc).__name__}: {exc}")
        # IBM FlashSystem 收集（G1，2026-12-10）：flash_* 七張表，CREATE IF NOT EXISTS 可重跑；建不起來＝畫面顯示沒收過、收集時再建一次
        try:
            import flash_collector

            flash_collector.ensure(conn)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 見上一行
            conn.rollback()
            print(f"[flash_collector] FlashSystem 表建立失敗（收集時再建）：{type(exc).__name__}: {exc}")
        # VIOS 上次嘗試三欄（2026-12-11 審查第 10 點）：舊庫 ALTER 補上，先查欄位在不在（可重跑）；補不上＝收集時再補
        try:
            import vios_collector

            vios_collector.ensure_columns(conn)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 見上一行
            conn.rollback()
            print(f"[vios_collector] VIOS 上次嘗試欄位補欄失敗（收集時再補）：{type(exc).__name__}: {exc}")
        # U139 6.2 設備「最後一次有主機回應」：device_reach 補 alive_at／alive_src 兩欄（可重跑）並用舊紀錄回填；
        # 人工確認兩張表在 schema.sql。失敗不擋啟動：沒有這兩欄＝設備證據只看最新一次的測連線／嘗試（較保守）
        try:
            import device_reach

            import device_scope

            device_reach.ensure(conn)
            device_scope.ensure_mark_tables(conn)          # 人工確認表補 serials／addrs 兩欄（可重跑）。用 executescript，會先提交前面的 DDL，所以排在回填之前：
            device_reach.backfill_alive(conn)              # 回填出錯時 rollback 退得回整個回填，不會只退一半
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 見上一行
            conn.rollback()
            print(f"[device_reach] alive 欄位補欄／回填失敗（設備證據退回只看最新一次）：{type(exc).__name__}: {exc}")
        # AIX 磁碟路徑／網卡位置（G4，2026-12-10）：只在啟動與寫入時建；建不起來＝畫面顯示沒收過
        try:
            import aix_disk_paths

            aix_disk_paths.ensure_tables(conn)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 見上一行
            conn.rollback()
            print(f"[aix_disk_paths] 磁碟路徑表建立失敗（畫面顯示沒收過）：{type(exc).__name__}: {exc}")
        # 長期關機起點（U24，2026-12-08）：只在啟動時建；建不起來＝5.3 API 收集的 VM 長期關機天數不明
        try:
            import vm_advice

            vm_advice.ensure_off(conn)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 見上一行
            conn.rollback()
            print(f"[vm_advice] 長期關機起點表建立失敗（天數不明）：{type(exc).__name__}: {exc}")
        # SAN Fabric／成員／ISL／生效 zone（G6，2026-12-10）：只在啟動時建表（讀取 API 不跑 DDL）；
        # 剛升版、表是空的就從既有原文整理一次（不連設備）。失敗不擋啟動，下次收集／重判讀會再整理
        try:
            import san_fabric

            san_fabric.ensure(conn)
            san_fabric.rebuild_if_empty(conn)
        except Exception as exc:  # noqa: BLE001 - 見上一行
            conn.rollback()
            print(f"[san_fabric] SAN Fabric 表建立／整理失敗（頁籤會顯示載入失敗）：{type(exc).__name__}: {exc}")
        # 憑證管理表（2026-11-01）：只在啟動時建；讀取路徑不建表。失敗不擋啟動，讀取降級成空清單
        try:
            import certs

            certs.ensure_tables(conn)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 見上一行
            conn.rollback()
            print(f"[certs] 憑證表建立失敗（讀取會降級）：{type(exc).__name__}: {exc}")
        # 2.113.0 OCP 叢集 API 唯讀收集（U86）：設定／快照／執行紀錄／設定稽核四張表，CREATE IF NOT EXISTS 可重跑；
        # 建不起來＝讀取時再建（各函式開頭都有 ensure_tables）
        try:
            import ocp_api

            ocp_api.ensure_tables(conn)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 見上一行
            conn.rollback()
            print(f"[ocp_api] OCP API 表建立失敗（讀取時再建）：{type(exc).__name__}: {exc}")
        # U76 業務系統營運持續資訊（bs_* 五張表，2026-12-12 裁判：建表放啟動）：讀取路徑不建表；建不起來＝畫面空、匯入時再建
        try:
            import bs_info

            bs_info.ensure_tables(conn)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - 見上一行
            conn.rollback()
            print(f"[bs_info] 營運持續表建立失敗（讀取會降級、匯入時再建）：{type(exc).__name__}: {exc}")
        # 生命週期一次性遷移（2026-10-20：資產狀態只有 CIA 匯入可以寫）。冪等、逐格留紀錄、可還原。
        import lifecycle

        _lc = lifecycle.migrate_v1(conn)
        if any(_lc.get(k) for k in ("merged", "merged_blocked", "status_fix", "env_fix", "pending", "offbook_retired")):
            print(f"[lifecycle] 生命週期遷移：{_lc}")
    finally:
        conn.close()


# 時間欄位改存本地時間後，既有資料要一次性換算。用 app_settings 記已完成，避免重複換算
# （跑第二次會再加一次時差，資料就毀了）。
_TZ_MIGRATION_KEY = "tz_localtime_migrated_v1"
_TZ_MIGRATION_TARGETS = [
    ("scan_history", "scan_time"),
    ("comparison_result", "detected_at"),
    ("comparison_result", "handled_at"),
    ("import_log", "imported_at"),
    ("connections", "last_tested_at"),
    ("connections", "updated_at"),
    ("connections", "created_at"),
    ("hardware", "created_at"),
    ("hardware", "updated_at"),
    ("personnel", "created_at"),
    ("software", "created_at"),
    ("systems", "created_at"),
    ("systems", "updated_at"),
    ("system_deps", "created_at"),
    ("feature_flags", "updated_at"),
    ("users", "created_at"),
]


# 2026-08-26：分類名稱改以系統管理員那份盤點表為準。原本白名單是照部門簡報抄的，
# 有 8 個名字抄歪了（嘉寶/嘉實、電子/雷影、版控/監控…）。使用者拍板「管理員那份是源頭」。
#
# ⚠️ 為什麼要 migration 而不是只改 JSON：APID→分類 對照表存在 app_settings 裡，
# **值就是分類名稱字串**。只改白名單的話，DB 裡那些舊名稱不會報錯，只會在
# `_category_defs()` 查不到而靜靜地從報表上消失（歸不進核心/非核心，變成未分類）。
# 「不會報錯但數字悄悄變了」正是報表最不能接受的失敗方式。
_SYSTEM_CATEGORY_RENAMES = {
    "嘉寶新樹精靈AP": "嘉實新樹精靈AP",
    "嘉寶新樹精靈Web": "嘉實新樹精靈Web",
    "金融交易處理服務": "金融交易服務",
    "財務/服務/法遵系統": "財務/股務/法遵系統",
    "開發版控平台": "開發監控平台",
    "電子密碼中心": "雷影密碼中心",
    # ⚠️ 這張表**不可以出現含公司識別字的名稱**。原本還有一條
    # 「<公司>證券中心 → <公司>證券中台」，2026-08-26 移除：`APP/` 底下的檔案一定會
    # 走去識別化，那條的兩端在打包後都會變成假名字，等於永遠對不到任何東西——
    # 而且不會報錯。含公司字的改名交給 _prefix_categories()，它拿 DB 裡那份
    # 清單（app_settings，不進版控）去比對，程式碼裡不需要出現真實名稱。
    "全景通路系統": "全景憑證系統",
}


def _prefix_categories(conn: sqlite3.Connection) -> int:
    """把 DB 裡沒有字母編號的舊分類值，補成清單裡對應的完整名稱。

    例：存的是 `資安管理系統`，清單裡是 `X.資安管理系統` → 改成後者。

    ## 為什麼用「比對」而不是寫死一張對應表

    2026-08-26 打 patch 時踩到：分類名稱含公司識別字，而 `APP/` 底下的檔案
    **一定會走去識別化**。寫死一張 `"<公司>證券App": "C.<公司>證券App"` 的表，
    打包後兩邊都會變成假名字，這條 migration 就等於沒作用——而且不會報錯。

    改成拿**DB 裡那份清單**（app_settings，不進版控、不被去識別化）去比對，
    程式碼裡就完全不需要出現真實名稱。

    只在「去掉前綴後唯一對上一個」時才改；對到多個或對不到就不動，
    留著讓人在分類頁上看得到那台是未分類，自己決定要歸哪一類——
    猜錯會把機器歸到錯的分類，代價比留著未分類高。
    """
    import json as _json

    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = 'report_system_categories'"
    ).fetchone()
    if not row or not row[0]:
        return 0
    try:
        defs = _json.loads(row[0])
    except (ValueError, TypeError):
        return 0
    if not isinstance(defs, list):
        return 0

    strip = lambda v: re.sub(r"^[A-Za-z]{1,3}[.．、]\s*", "", str(v or "").strip()).strip()  # noqa: E731
    valid = {c.get("name") for c in defs if isinstance(c, dict)}
    by_bare: dict[str, list[str]] = {}
    for n in valid:
        by_bare.setdefault(strip(n), []).append(n)

    changed = 0
    stored = {r[0] for r in conn.execute(
        "SELECT DISTINCT system_category FROM hardware "
        "WHERE system_category IS NOT NULL AND TRIM(system_category) <> ''")}
    for cur in stored:
        if cur in valid:
            continue
        hits = by_bare.get(strip(cur), [])
        if len(hits) == 1:
            changed += conn.execute(
                "UPDATE hardware SET system_category = ? WHERE system_category = ?",
                (hits[0], cur)).rowcount
    if changed:
        conn.commit()
    return changed


def _resolve_renames(raw: dict[str, str]) -> dict[str, str]:
    """把鏈式改名收斂成「一步到位」的對應。

    ⚠️ 這裡有一個很容易漏的坑：上面的表同時有
        「電子密碼中心 → 雷影密碼中心」（第一輪改錯字）
        「雷影密碼中心 → A.雷影密碼中心」（第二輪加回字母編號）
    如果只套一次，`電子密碼中心` 會停在中間的 `雷影密碼中心`——那個值**不在白名單裡**，
    於是那批機器會靜靜地變成未分類（就是這個 migration 當初要防的那個症狀）。

    hardware 那邊因為是逐條 UPDATE 跑完整張表，剛好會被下一條接著改到，
    **但那是靠 dict 的插入順序，重排一下就壞**；app_settings 那份 JSON 更是只套一次。
    與其依賴順序，不如在這裡把鏈走完。
    """
    out: dict[str, str] = {}
    for old_name in raw:
        seen = {old_name}
        cur = raw[old_name]
        while cur in raw and cur not in seen:
            seen.add(cur)
            cur = raw[cur]
        if cur != old_name:
            out[old_name] = cur
    return out


def _rename_system_categories(conn: sqlite3.Connection) -> int:
    """把 DB 裡存的舊分類名稱換成新的。兩處都要換：逐台的 hardware.system_category，
    以及 app_settings 裡那份 APID→分類 對照表（JSON）。

    冪等：換過之後舊名稱就不存在，再跑一次是 no-op。"""
    renames = _resolve_renames(_SYSTEM_CATEGORY_RENAMES)
    changed = 0
    for old, new in renames.items():
        changed += conn.execute(
            "UPDATE hardware SET system_category = ? WHERE system_category = ?",
            (new, old),
        ).rowcount

    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = ?", ("report_system_category",)
    ).fetchone()
    if row and row[0]:
        try:
            mapping = json.loads(row[0])
        except (ValueError, TypeError):
            mapping = None
        if isinstance(mapping, dict):
            fixed = {k: renames.get(v, v) for k, v in mapping.items()}
            if fixed != mapping:
                changed += sum(1 for k in fixed if fixed[k] != mapping[k])
                conn.execute(
                    "UPDATE app_settings SET value = ? WHERE key = ?",
                    (json.dumps(fixed, ensure_ascii=False), "report_system_category"),
                )
    if changed:
        conn.commit()
    return changed


def _migrate(conn: sqlite3.Connection) -> None:
    """既有 DB 的欄位遷移（CREATE TABLE IF NOT EXISTS 不會替既有表加欄位，故手動補）。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(hardware)")}
    for col in ("subnet", "mac", "hw_serial"):
        if col not in cols:
            conn.execute(f"ALTER TABLE hardware ADD COLUMN {col} TEXT")
    # 最強識別碼：vCenter 的 instanceUuid。換 IP、換主機名都不變，
    # 是多來源合併時唯一能單獨定案的東西（見 identity.py 的強度階梯）。
    if "vm_uuid" not in cols:
        conn.execute("ALTER TABLE hardware ADD COLUMN vm_uuid TEXT")
    # U25（裁判 12-08）：待審核結案原因另放一欄，decided_by 只記帳號／系統
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='merge_review'").fetchone() and \
            "decided_reason" not in {r[1] for r in conn.execute("PRAGMA table_info(merge_review)")}:
        conn.execute("ALTER TABLE merge_review ADD COLUMN decided_reason TEXT")
    # 納管狀態（與 asset_status 不同軸，見 schema.sql 註解）
    for col, coltype in (("collect_ok", "INTEGER"), ("collect_checked_at", "TEXT"),
                         ("collect_error", "TEXT")):
        if col not in cols:
            conn.execute(f"ALTER TABLE hardware ADD COLUMN {col} {coltype}")
    # 「人」最後一次修改這筆的時間。跟 updated_at 分開是必要的：updated_at 每次自動
    # 匯入都會被刷新，拿它當「有沒有人在維護」的新鮮度指標，匯一次 Excel 全部變新鮮，
    # 那個數字是假的（2026-08-15 自我檢查抓到）。只有編輯 API 會寫這欄。
    if "manual_updated_at" not in cols:
        conn.execute("ALTER TABLE hardware ADD COLUMN manual_updated_at TEXT")
    # 業務用途分類。掛每一台不是掛 api_id——2026-08-26 驗證：155 個 api_id 有 88 個
    # 橫跨多種分類，分類是逐台的人工判斷。詳見 schema.sql 該欄位的說明。
    if "system_category" not in cols:
        conn.execute("ALTER TABLE hardware ADD COLUMN system_category TEXT")
    # 這一台的收集帳號（NULL ＝ 沿用全域設定）。2026-09-24 收集帳號統一成 webit3sc
    # 的遷移需要它：沒有這一欄就只能全域一次翻，而全域一次翻＝ 09-23 那個
    # 「好好的機器變成 0/9」的機隊放大版。驗過的那一台才寫新帳號，其餘不受影響。
    if "collect_account" not in cols:
        conn.execute("ALTER TABLE hardware ADD COLUMN collect_account TEXT")
    # 這台用 root 收集金鑰收需要 root 的項目（決策 ROOTKEY1，暫時，待收斂）。
    # 值＝確認 root 金鑰登得進去的時間；NULL＝沒有（照舊走收集帳號）。取消納管會清掉。
    if "root_key_at" not in cols:
        conn.execute("ALTER TABLE hardware ADD COLUMN root_key_at TEXT")
    # 「這台在哪個 vCenter 上」是很常追的問題，但原本一律寫死 source='vcenter'，
    # 多座 VC 的匯出混成一池就查不出來了。欄位名用 vi_sdk_server 而不是 vcenter——
    # RVTools 也能直連單台 ESXi，這欄只保證是「RVTools 連的那個管理端」。
    # 既有列一律 NULL，畫面要講清楚是「匯入早於此功能」不是「查過沒有」。
    if "vi_sdk_server" not in cols:
        conn.execute("ALTER TABLE hardware ADD COLUMN vi_sdk_server TEXT")
    # 值班電話名冊匯入（W221 #11）：每系統除了一組值班電話（phone／note）外，還能有備援、負責人。
    # 加一個 JSON 欄存各角色的姓名／電話／備註；既有列 NULL，不動既有資料（只加欄）。
    oc_cols = {r[1] for r in conn.execute("PRAGMA table_info(system_oncall)")}
    if oc_cols and "roles_json" not in oc_cols:
        conn.execute("ALTER TABLE system_oncall ADD COLUMN roles_json TEXT")
    # CIA 清冊登記的作業系統原值（2026-10-16，決策 Q80）。hardware.os 是「實測優先、沒有才用 CIA」
    # 的顯示值；CIA 匯入只寫這一欄（有實測證據時不蓋 os），掃描／收集不寫這一欄。
    # 既有列一律 NULL（不回填、不改既有資料），下一次 CIA 匯入才有值。
    if "os_cia" not in cols:
        conn.execute("ALTER TABLE hardware ADD COLUMN os_cia TEXT")
    # SSH／WinRM 收集到的主機名（Q80 補洞）：主機名是 CIA 管的身分欄，收集值另存這裡，畫面並列、不符標出
    if "hostname_observed" not in cols:
        conn.execute("ALTER TABLE hardware ADD COLUMN hostname_observed TEXT")
    # 稽核發現處置補欄（#7，2026-10-31）：實際修復時間／複驗成功時間／複驗期限／來源連結。
    # 全部可空、無預設、不回填既有列；PRAGMA 先看有沒有，重跑不會重複 ALTER（冪等）。
    fd_cols = {r[1] for r in conn.execute("PRAGMA table_info(finding_disposition)")}
    if fd_cols:
        for col in ("fixed_at", "verified_at", "verify_due", "ref_url"):
            if col not in fd_cols:
                conn.execute(f"ALTER TABLE finding_disposition ADD COLUMN {col} TEXT")
    # 待 CIA 異動欄位＋合併紀錄表＋遷移紀錄表（2026-10-20，見 lifecycle.py）
    import lifecycle

    lifecycle.ensure(conn)
    import capacity_archive

    capacity_archive.ensure(conn)      # 容量日摘要封存表：啟動時建好，讀取 API 不必（也不會）在 GET 時建表
    import relay_import

    relay_import.ensure(conn)          # 中繼匯入的批次紀錄／未匹配清單／磁碟序列表
    relay_import.migrate_wug_percent(conn)   # 2.047.6：舊 WhatsUp 小數列 ×100；只在啟動跑（做過有紀錄就跳過，失敗回滾、下次啟動再試）
    _rename_system_categories(conn)
    _prefix_categories(conn)

    # san_switch 補 raw_json（2026-09-13：既有庫的表是 v1.144 建的、沒這欄；存原始輸出用）
    try:
        san_cols = {r[1] for r in conn.execute("PRAGMA table_info(san_switch)")}
        if san_cols and "raw_json" not in san_cols:
            conn.execute("ALTER TABLE san_switch ADD COLUMN raw_json TEXT")
    except sqlite3.OperationalError:
        pass

    # 收集分派：自動分批的進度欄（2026-09-16「你應該幫我自動分」）。既有庫沒這三欄。
    try:
        d_cols = {r[1] for r in conn.execute("PRAGMA table_info(collect_dispatch_run)")}
        if d_cols:
            # v1.468.4：skipped_count（只收新的略過幾個）、timing（各階段秒數 JSON）
            for col, decl in (("batch_total", "INTEGER"), ("batch_done", "INTEGER DEFAULT 0"),
                              ("done_count", "INTEGER DEFAULT 0"),
                              ("skipped_count", "INTEGER DEFAULT 0"), ("timing", "TEXT"),
                              # 2026-10-20 心跳：判斷 running 的列是不是真的還在跑
                              ("heartbeat_at", "TEXT"), ("next_batch_at", "TEXT")):
                if col not in d_cols:
                    conn.execute(f"ALTER TABLE collect_dispatch_run ADD COLUMN {col} {decl}")
    except sqlite3.OperationalError:
        pass

    # 收集分派逐台結果：不納管是哪一類（2026-10-13「可把 storage 獨立分類出來」）。
    # 既有庫沒這欄，而 latest_run 會 SELECT 它——不補就是重新整理後整頁掛掉。
    # 既有列留 NULL 是對的：那些 run 跑的當下程式真的沒記類別，不要替它們填空。
    try:
        dr_cols = {r[1] for r in conn.execute("PRAGMA table_info(collect_dispatch_result)")}
        if dr_cols and "not_onboardable_kind" not in dr_cols:
            conn.execute(
                "ALTER TABLE collect_dispatch_result ADD COLUMN not_onboardable_kind TEXT")
        # 2026-10-19：探測當下的 TTL（判斷「進不去的機器」是什麼用）。既有列留 NULL＝當時沒取
        if dr_cols and "ttl" not in dr_cols:
            conn.execute("ALTER TABLE collect_dispatch_result ADD COLUMN ttl INTEGER")
        # v1.468.4 合併檢視：每個位址取最新一筆（MAX(id) GROUP BY ip）
        if dr_cols:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_dispatch_result_ip "
                         "ON collect_dispatch_result(ip, id)")
    except sqlite3.OperationalError:
        pass

    # 網段配置表：使用者 2026-08-26 提供的版本多了 環境別／註解／VLAN 三欄。
    seg_cols = {r[1] for r in conn.execute("PRAGMA table_info(network_segment)")}
    for col in ("environment_raw", "vlan", "remark", "expanded_from"):
        if col not in seg_cols:
            conn.execute(f"ALTER TABLE network_segment ADD COLUMN {col} TEXT")

    # 業務系統對照表：同一 api_id 多組名字要標「多來源·待確認」，不靜默蓋（既有 DB 補欄）
    bs_cols = {r[1] for r in conn.execute("PRAGMA table_info(business_system)")}
    if "needs_review" not in bs_cols:
        conn.execute("ALTER TABLE business_system ADD COLUMN needs_review INTEGER DEFAULT 0")
    if "name_candidates" not in bs_cols:
        conn.execute("ALTER TABLE business_system ADD COLUMN name_candidates TEXT")
    # 系統類別（第一／二／三類，2026-09-10）：公司機與 221 都是既有 DB，要補欄
    if "sys_class" not in bs_cols:
        conn.execute("ALTER TABLE business_system ADD COLUMN sys_class TEXT")
    # 系統分級的手動覆寫（2026-09-11）：分級表是整份取代匯入，會把手動分級沖掉；
    # 存成獨立欄、匯入永不碰它，顯示時覆寫優先（同 host_account.kind_override）。
    if "sys_class_override" not in bs_cols:
        conn.execute("ALTER TABLE business_system ADD COLUMN sys_class_override TEXT")

    # 主機規格：Storage 依 VG／掛載點分組、PSU、其餘規格 spec_json（2026-09-14；既有 DB 補欄）
    try:
        hs_cols = {r[1] for r in conn.execute("PRAGMA table_info(host_spec)")}
        if hs_cols:
            for col in ("storage_json", "psu_json", "spec_json"):
                if col not in hs_cols:
                    conn.execute(f"ALTER TABLE host_spec ADD COLUMN {col} TEXT")
    except sqlite3.Error:
        pass
    # OS 重建資料表（2026-10-16 機房搬遷；host_rebuild 是新表，既有 DB 要補建）。
    # store_rebuild 也會 CREATE TABLE IF NOT EXISTS 當保底，這裡先建好讓詳細頁查得到空表。
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS host_rebuild (
                asset_serial TEXT PRIMARY KEY,
                ip           TEXT,
                platform     TEXT,
                data_json    TEXT,
                raw_json     TEXT,
                collected_at TEXT
            )""")
    except sqlite3.Error:
        pass
    # NIC 明細補欄（driver/model；asset_nic 是 v1.167 才建，既有 DB 要補）
    try:
        nic_cols = {r[1] for r in conn.execute("PRAGMA table_info(asset_nic)")}
        if nic_cols:
            for col in ("driver", "model", "nic_type", "ips"):
                if col not in nic_cols:
                    conn.execute(f"ALTER TABLE asset_nic ADD COLUMN {col} TEXT")
    except sqlite3.Error:
        pass
    # 批次納管：存目標清單，供中斷後算「還剩哪幾台」＋繼續（2026-09-17；既有 DB 補欄）
    try:
        bo_cols = {r[1] for r in conn.execute("PRAGMA table_info(batch_onboard_run)")}
        if bo_cols and "targets_json" not in bo_cols:
            conn.execute("ALTER TABLE batch_onboard_run ADD COLUMN targets_json TEXT")
    except sqlite3.Error:
        pass

    # Q91 權限分級：users.role（admin／user／viewer）。既有 DB 沒這欄：補欄，並一次性把 admin 帳號設成 admin、
    # 其餘一律「一般」(user)。**只在補欄那一次做**——之後管理員在系統設定改的等級不會被重啟蓋回去。
    user_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
    if "role" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN role TEXT DEFAULT 'user'")
        conn.execute("UPDATE users SET role = CASE WHEN username = 'admin' THEN 'admin' ELSE 'user' END")

    # 「誰在線上」用的心跳欄位。既有 DB 的 sessions 表要手動補。
    sess_cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
    for col in ("last_seen_at", "last_ip", "user_agent"):
        if col not in sess_cols:
            conn.execute(f"ALTER TABLE sessions ADD COLUMN {col} TEXT")

    # 連線來源開關：既有 DB 已經有 connections 表，光改 schema.sql 不會補欄位
    conn_cols = {r[1] for r in conn.execute("PRAGMA table_info(connections)")}
    if "enabled" not in conn_cols:
        conn.execute("ALTER TABLE connections ADD COLUMN enabled INTEGER DEFAULT 1")
    # 各網段自己的排程時間（2026-09-12）：既有 DB 補欄。NULL＝跟全域排程一起掃。
    for col in ("scan_time", "last_scan_at"):
        if col not in conn_cols:
            conn.execute(f"ALTER TABLE connections ADD COLUMN {col} TEXT")

    # S16 未知主機指紋：既有 DB（含 221 正式庫）已經有 scan_history，光改 schema.sql 沒用
    scan_cols = {r[1] for r in conn.execute("PRAGMA table_info(scan_history)")}
    for col, coltype in (
        ("mac", "TEXT"), ("mac_vendor", "TEXT"), ("open_ports", "TEXT"),
        ("ttl", "INTEGER"), ("os_guess", "TEXT"),
    ):
        if col not in scan_cols:
            conn.execute(f"ALTER TABLE scan_history ADD COLUMN {col} {coltype}")
    # 帳號盤點：既有 DB（含 221 正式庫）已經建過 host_account，
    # 改 schema.sql 不會替既有表補欄位——這個坑本檔開頭就寫過，這裡照辦。
    acct_tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='host_account'")}
    if acct_tables:
        acct_cols = {r[1] for r in conn.execute("PRAGMA table_info(host_account)")}
        # note＝稽核人員「手動輸入的備註」（跟 gecos 自動備註是兩回事）。
        # kind_override＝稽核人員手動改的帳號類型（程式判錯時蓋過 kind，收集永不覆寫，同 note）。
        # sid／local_groups／principal_class／principal_source＝Windows 帳號表專屬欄（2026-10-21）
        for col in ("login_source", "os_family", "os_id", "os_version", "note", "kind_override",
                    "sid", "local_groups", "principal_class", "principal_source"):
            if col not in acct_cols:
                conn.execute(f"ALTER TABLE host_account ADD COLUMN {col} TEXT")

    # U140 W-U140-A：帳號／服務盤點 run 表補 ok_count（「成功 x／共 y」的 x）。
    # 舊列留 NULL（不改寫歷史、不亂推），只有之後的新輪才有值。
    for _t in ("account_collect_runs", "service_collect_runs"):
        if conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (_t,)).fetchone():
            if "ok_count" not in {r[1] for r in conn.execute(f"PRAGMA table_info({_t})")}:
                conn.execute(f"ALTER TABLE {_t} ADD COLUMN ok_count INTEGER")

    # Windows 服務表的 Windows 專屬欄（2026-10-21）：執行檔路徑、說明、自動（延遲）、檔案公司名
    if conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='host_winservice'").fetchone():
        ws_cols = {r[1] for r in conn.execute("PRAGMA table_info(host_winservice)")}
        for col, typ in (("path_name", "TEXT"), ("description", "TEXT"),
                         ("delayed", "INTEGER"), ("vendor", "TEXT")):
            if col not in ws_cols:
                conn.execute(f"ALTER TABLE host_winservice ADD COLUMN {col} {typ}")

    # 單據檔案室：既有 DB 已經建過 doc_archive 時，改 schema.sql 不會補欄位
    if conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='doc_archive'"
    ).fetchone():
        doc_cols = {r[1] for r in conn.execute("PRAGMA table_info(doc_archive)")}
        for col in ("full_text", "checkboxes", "values_json", "sections_json",
                    "checklist_json", "review_status", "reviewed_by", "reviewed_at"):
            if col not in doc_cols:
                conn.execute(f"ALTER TABLE doc_archive ADD COLUMN {col} TEXT")
        for col in ("is_current", "has_secrets", "is_decommission"):
            if col not in doc_cols:
                default = 1 if col == "is_current" else 0
                conn.execute(
                    f"ALTER TABLE doc_archive ADD COLUMN {col} INTEGER DEFAULT {default}")

    # 匯入紀錄要能區分「這是哪一種匯入」跟「哪個檔案」——2026-08-19 使用者反映：
    # 一次要匯6份RVTools檔案，需要看得出「已經匯過哪些」，原本 import_log 只有
    # 數字統計，看不出來源跟檔名，等於每次都要憑記憶判斷匯過沒。
    #
    # exported_at 是**哪天從 vCenter 匯出的**，跟 imported_at（哪天匯進系統）是兩件事。
    # 2026-08-20 實際踩到：8/20 匯進來的五個檔，全部是 7/30 匯出的，中間隔了三週。
    # 拿三週前的快照算爆炸半徑，會漏掉搬過來的 VM、也會多算搬走的——查 8/18 事故那台
    # ESXI169-220 只列出 16 台，當天手抄是 30 台，差一半。
    # 畫面只寫「最後匯入 8/20」會讓人以為資料是新的，那比沒有這個資訊更糟。
    log_cols = {r[1] for r in conn.execute("PRAGMA table_info(import_log)")}
    for col in ("source", "file_name", "exported_at"):
        if col not in log_cols:
            conn.execute(f"ALTER TABLE import_log ADD COLUMN {col} TEXT")

    # 既有的匯入紀錄補上 exported_at——檔名本來就存著，資訊一直都在，只是沒解析。
    # 不補的話正式庫要等下次匯入才看得到匯出日期，而「現在這批多舊」正是當下最想知道的。
    # 解析用 rvtools_import 那支唯一的實作，不在這裡再寫一份正則（規則有兩份必然漂走）。
    try:
        import rvtools_import  # noqa: PLC0415 - 延遲匯入，避免模組載入順序相依

        rows = conn.execute(
            "SELECT id, file_name FROM import_log "
            "WHERE source = 'rvtools' AND exported_at IS NULL AND file_name IS NOT NULL"
        ).fetchall()
        for r in rows:
            got = rvtools_import.export_time_from_filename(r[1])
            if got:
                conn.execute("UPDATE import_log SET exported_at = ? WHERE id = ?", (got, r[0]))
    except Exception:  # noqa: BLE001 - 回填失敗不該擋住服務啟動，下次匯入自然會有
        pass

    # 檢查清單從「人」改成「機器」為單位：2026-08-20 使用者反映事故當下要看的是
    # 「這台機器多重要、聯絡不到怎麼辦」，不是姓名/部門主管這種通訊錄欄位——補上
    # 機器身分（環境/位置）跟排序依據（severity/sort_depth，只給系統用不對人顯示）。
    checklist_cols = {r[1] for r in conn.execute("PRAGMA table_info(checklist_item)")}
    for col in ("environment", "physical_location", "severity", "sort_depth"):
        if col not in checklist_cols:
            coltype = "INTEGER" if col == "sort_depth" else "TEXT"
            conn.execute(f"ALTER TABLE checklist_item ADD COLUMN {col} {coltype}")

    # 新模組的功能開關：feature_flags 用 INSERT OR IGNORE 建在 schema.sql 裡，
    # 但既有 DB（含 221 正式庫）已經有這張表，executescript 不會補新的列。
    for key, label in (
        ("golive", "上線前檢查與基線"), ("documents", "單據檔案室"),
        ("segments", "網段配置表"), ("data_quality", "資料品質"),
        ("eos", "EOS 生命週期"), ("adopt", "納入管理"), ("pipeline", "納管漏斗"),
    ):
        conn.execute(
            "INSERT OR IGNORE INTO feature_flags (module_key, label, enabled) VALUES (?, ?, 1)",
            (key, label),
        )

    # 2026-08-21 起的新模組**預設關閉**，跟上面那批（既有功能，補登記用）不同。
    # 理由：這個開關是路由層真攔截，關著的功能連網址直接打都進不去。預設關比較安全，
    # 也讓使用者自己決定什麼時候讓同事看到——不要一部署就出現在別人的選單上。
    for key, label in (
        ("report_system", "系統組報告"),
        # Q94 檔案傳送／批次查詢：只有 admin、只有登入啟用時能用，預設關，手動開關（不自動關）。
        ("file_transfer", "檔案傳送／批次查詢"),
        # Q92／Q93 外部系統 API 整合：預設關閉，公司網路實測過再開。
        ("vrops_api", "Aria Operations 匯入（未實機驗證）"),
        ("whatsup_api", "WhatsUp Gold 告警（未實機驗證）"),
        # 批 S1：儲存設備（Dell Unity）API 設定與連線測試；唯讀、未實機驗證，預設關。
        ("storage_api", "儲存設備 API（Dell Unity，未實機驗證）"),
        # 主機關聯探索（規格 docs/host-relations/）：只讀圖，P0 驗收通過前不開。
        ("host_relations", "主機關聯探索（未上線驗證）"),
        # 2.068.0 AD 人員名單每日同步（LDAPS 636 直連 DC）：預設關，服務帳號建好、公司網路實測過再開。
        ("ad_ldap", "AD 人員名單同步（LDAPS，未實機驗證）"),
        # NB-Q6 新機上線在網頁按 A：會連進主機以 root 改設定，預設關；管理員設好名單再開。
        ("golive_run", "新機上線按 A（連線執行上線工具）"),
        # 2.113.0 OCP 叢集 API 唯讀收集（U86）：預設關，唯讀權杖建好、防火牆 6443 開通、公司網路實測過再開。
        ("ocp_api", "OCP 叢集 API 唯讀收集（未實機驗證）"),
    ):
        conn.execute(
            "INSERT OR IGNORE INTO feature_flags (module_key, label, enabled) VALUES (?, ?, 0)",
            (key, label),
        )

    conn.commit()
    _migrate_timestamps_to_localtime(conn)


def _migrate_timestamps_to_localtime(conn: sqlite3.Connection) -> None:
    """把既有的 UTC 時間欄位換算成本地時間。

    背景：schema 原本用 `datetime('now')`，那是 **UTC**；但 scan_runs 是 Python
    `datetime.now()` 寫的本地時間。同一次掃描在兩張表差了一個時差（台灣是 8 小時），
    畫面上的「最後掃描」因此顯示成 8 小時前的時間。已把 schema 全面改成
    `datetime('now','localtime')`，這裡負責把舊資料一起換過來，不然新舊混在一起更難查。

    sessions 表刻意不動：它的 expires_at 由 auth.py 用 UTC 寫、也用 UTC 比對，
    自成一套是正確的；動它會讓所有人的登入立刻失效或提早過期。
    """
    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = ?", (_TZ_MIGRATION_KEY,)
    ).fetchone()
    if row is not None:
        return  # 已換算過，再跑一次會重複加時差

    existing_tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    for table, col in _TZ_MIGRATION_TARGETS:
        if table not in existing_tables:
            continue
        if col not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            continue
        # datetime(col,'localtime') 把值當 UTC 換算成本地；NULL 保持 NULL
        conn.execute(
            f"UPDATE {table} SET {col} = datetime({col}, 'localtime') WHERE {col} IS NOT NULL"
        )
    conn.execute(
        "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, '1')", (_TZ_MIGRATION_KEY,)
    )
    conn.commit()


def insert_hardware(conn: sqlite3.Connection, **fields) -> int:
    columns = ", ".join(fields.keys())
    placeholders = ", ".join("?" for _ in fields)
    cur = conn.execute(
        f"INSERT INTO hardware ({columns}) VALUES ({placeholders})",
        tuple(fields.values()),
    )
    conn.commit()
    return cur.lastrowid


def update_hardware(conn: sqlite3.Connection, asset_serial: str, fields: dict, commit: bool = True) -> int:
    """更新一台資產的欄位。回傳實際被改的列數（0＝查無此序號）。

    只接受 hardware 表真實存在的欄位（呼叫端已擋過一次，這裡是第二道），
    欄位名不參數化但來源受限於白名單，值一律參數化。
    asset_serial 是主鍵不允許改（要改序號等於換一台，走刪除＋新增才不會弄丟關聯）。
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(hardware)")}
    # 2.055.1（批 19 審查 P2-4）：建立／更新時間也不給改——手打的 PUT 帶 created_at／updated_at 會被丟掉（updated_at 由下面自己蓋）
    safe = {k: v for k, v in fields.items() if k in cols and k not in ("id", "asset_serial", "created_at", "updated_at")}
    if not safe:
        return 0
    assignments = ", ".join(f"{k} = ?" for k in safe)
    cur = conn.execute(
        f"UPDATE hardware SET {assignments}, updated_at = datetime('now','localtime') "
        "WHERE asset_serial = ?",
        (*safe.values(), asset_serial),
    )
    if commit:                # commit=False：呼叫端跟其他寫入同一筆交易（Codex 1163）
        conn.commit()
    return cur.rowcount


def get_hardware_by_serial(conn: sqlite3.Connection, asset_serial: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM hardware WHERE asset_serial = ?", (asset_serial,)
    ).fetchone()


def list_hardware(conn: sqlite3.Connection, environment: str | None = None) -> list[sqlite3.Row]:
    if environment:
        return conn.execute(
            "SELECT * FROM hardware WHERE environment = ? ORDER BY hostname", (environment,)
        ).fetchall()
    return conn.execute("SELECT * FROM hardware ORDER BY hostname").fetchall()


# ⚠️ 時間欄位一律由 Python 明確寫入本地時間，不倚賴資料表的 DEFAULT。
# 理由（實際踩到）：`CREATE TABLE IF NOT EXISTS` 不會修改既有資料表的欄位預設值，
# 所以就算 schema.sql 改成 datetime('now','localtime')，既有資料庫上的新資料
# 仍然會用舊的 UTC 預設寫入——改了 schema 卻只對全新資料庫生效，是最容易漏掉的那種。
def insert_comparison_result(conn: sqlite3.Connection, hostname: str, ip: str, issue_type: str) -> int:
    cur = conn.execute(
        "INSERT INTO comparison_result (hostname, ip, issue_type, detected_at) VALUES (?, ?, ?, ?)",
        (hostname, ip, issue_type, _now_local()),
    )
    conn.commit()
    return cur.lastrowid


def mark_comparison_read(conn: sqlite3.Connection, result_id: int) -> None:
    conn.execute(
        "UPDATE comparison_result SET is_read = 1, handled_at = datetime('now','localtime') WHERE id = ?",
        (result_id,),
    )
    conn.commit()


VALID_ROLES = ("admin", "user", "viewer")


def create_user(conn: sqlite3.Connection, username: str, password_hash: str, role: str | None = None) -> int:
    """role 沒給：帳號名 admin → admin，其餘 → user（一般）。不允許不認得的等級。"""
    if role is None:
        role = "admin" if username == "admin" else "user"
    if role not in VALID_ROLES:
        raise ValueError(f"不認得的權限等級：{role!r}")
    cur = conn.execute(
        "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
        (username, password_hash, role),
    )
    conn.commit()
    return cur.lastrowid


def get_user_by_username(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()


def create_session(conn: sqlite3.Connection, token: str, user_id: int, expires_at: str) -> None:
    conn.execute(
        "INSERT INTO sessions (token, user_id, expires_at) VALUES (?, ?, ?)",
        (token, user_id, expires_at),
    )
    conn.commit()


def get_valid_session(
    conn: sqlite3.Connection, token: str, now: str
) -> sqlite3.Row | None:
    """回傳未過期的 session（含關聯的 user 欄位），過期或不存在都回傳 None。"""
    return conn.execute(
        "SELECT sessions.*, users.username AS username, users.role AS role FROM sessions "
        "JOIN users ON users.id = sessions.user_id "
        "WHERE sessions.token = ? AND sessions.expires_at > ?",
        (token, now),
    ).fetchone()


def delete_session(conn: sqlite3.Connection, token: str) -> None:
    conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
    conn.commit()


def create_import_log(
    conn: sqlite3.Connection,
    imported_by: str | None,
    hardware_count: int,
    personnel_count: int,
    software_count: int,
    error_count: int,
    source: str | None = None,
    file_name: str | None = None,
    exported_at: str | None = None,
    commit: bool = True,
) -> int:
    """commit=False：由呼叫端跟資料寫入包成同一筆交易（2.055.4，CIA 匯入：資料與匯入紀錄要嘛都有、要嘛都沒有）。"""
    cur = conn.execute(
        "INSERT INTO import_log (imported_by, hardware_count, personnel_count, software_count, "
        "error_count, imported_at, source, file_name, exported_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (imported_by, hardware_count, personnel_count, software_count, error_count, _now_local(),
         source, file_name, exported_at),
    )
    if commit:
        conn.commit()
    return cur.lastrowid


def list_import_log(conn: sqlite3.Connection, source: str | None = None, limit: int = 20) -> list[sqlite3.Row]:
    """最近的匯入紀錄——2026-08-19 使用者原話「要有紀錄表讓我查」：一次要匯好幾份
    RVTools檔案時，需要看得出哪些已經匯過（檔名+時間），不用憑記憶判斷。"""
    if source:
        return conn.execute(
            "SELECT * FROM import_log WHERE source = ? ORDER BY id DESC LIMIT ?", (source, limit)
        ).fetchall()
    return conn.execute("SELECT * FROM import_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def get_latest_import_log(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM import_log ORDER BY imported_at DESC, id DESC LIMIT 1"
    ).fetchone()


def list_connections(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM connections ORDER BY name").fetchall()


def get_connection_by_id(conn: sqlite3.Connection, connection_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM connections WHERE id = ?", (connection_id,)).fetchone()


def create_connection_record(
    conn: sqlite3.Connection,
    name: str,
    connection_type: str | None,
    target: str,
    port: int | None,
    username: str | None,
    password: str | None,
) -> int:
    cur = conn.execute(
        "INSERT INTO connections (name, connection_type, target, port, username, password) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (name, connection_type, target, port, username, password),
    )
    conn.commit()
    return cur.lastrowid


def update_connection_record(
    conn: sqlite3.Connection,
    connection_id: int,
    name: str,
    connection_type: str | None,
    target: str,
    port: int | None,
    username: str | None,
    password: str | None,
) -> None:
    """password=None代表這次不更動密碼（write-only的「留空=不變更」UX）。"""
    if password is None:
        conn.execute(
            "UPDATE connections SET name=?, connection_type=?, target=?, port=?, "
            "username=?, updated_at=datetime('now','localtime') WHERE id=?",
            (name, connection_type, target, port, username, connection_id),
        )
    else:
        conn.execute(
            "UPDATE connections SET name=?, connection_type=?, target=?, port=?, "
            "username=?, password=?, updated_at=datetime('now','localtime') WHERE id=?",
            (name, connection_type, target, port, username, password, connection_id),
        )
    conn.commit()


def set_connection_enabled(conn: sqlite3.Connection, connection_id: int, enabled: bool) -> None:
    """來源開關。停用＝排程掃描直接跳過，不會被算成「掃描失敗」。

    需要這個是因為：有些來源現階段本來就連不到（例如公司內網的 CMDB Gateway，
    在家裡開發時碰不到）。沒有開關的話它每次都失敗、每次都把「掃描不完整」點亮，
    久了那個警示就沒人看了——真正的掃描問題會被這種常態假警報淹掉。
    """
    conn.execute(
        "UPDATE connections SET enabled = ?, updated_at = datetime('now','localtime') WHERE id = ?",
        (1 if enabled else 0, connection_id),
    )
    conn.commit()


def set_connection_scan_time(conn: sqlite3.Connection, connection_id: int, scan_time: str | None) -> None:
    """設這個網段自己的每日排程時間（HH:MM）；None／空＝清掉、回到跟全域排程一起掃。"""
    t = (scan_time or "").strip() or None
    conn.execute(
        "UPDATE connections SET scan_time = ?, updated_at = datetime('now','localtime') WHERE id = ?",
        (t, connection_id),
    )
    conn.commit()


def mark_connection_scanned(conn: sqlite3.Connection, connection_id: int, when: str) -> None:
    """記錄這個網段被自己的排程掃過的時間（判當天是否已掃，避免同一天重複觸發）。"""
    conn.execute("UPDATE connections SET last_scan_at = ? WHERE id = ?", (when, connection_id))
    conn.commit()


def delete_connection_record(conn: sqlite3.Connection, connection_id: int) -> None:
    conn.execute("DELETE FROM connections WHERE id = ?", (connection_id,))
    conn.commit()


def update_connection_status(
    conn: sqlite3.Connection, connection_id: int, status: str
) -> None:
    conn.execute(
        "UPDATE connections SET last_status = ?, last_tested_at = datetime('now','localtime') WHERE id = ?",
        (status, connection_id),
    )
    conn.commit()


def list_feature_flags(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM feature_flags ORDER BY module_key").fetchall()


def get_feature_flag(conn: sqlite3.Connection, module_key: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM feature_flags WHERE module_key = ?", (module_key,)
    ).fetchone()


def set_feature_flag(conn: sqlite3.Connection, module_key: str, enabled: bool) -> None:
    conn.execute(
        "UPDATE feature_flags SET enabled = ?, updated_at = datetime('now','localtime') WHERE module_key = ?",
        (int(enabled), module_key),
    )
    conn.commit()


# ---- app_settings（鍵值設定）----
def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str, commit: bool = True) -> None:
    """commit=False：呼叫端要把好幾個設定包成同一筆交易時用（自己 commit／rollback）。"""
    conn.execute(
        "INSERT INTO app_settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    if commit:
        conn.commit()


# ---- scan_runs（掃描執行紀錄）----
def _now_local() -> str:
    """本地時間字串——掃描排程判定要跟 datetime.now() 一致，故不用 SQLite 的 UTC datetime('now')。"""
    from datetime import datetime

    import transfer_policy as _tp
    return datetime.now(_tp.TZ).strftime("%Y-%m-%d %H:%M:%S")      # 台北牆上時間（台灣主機上與以往相同；UTC 主機也不會跟排程時鐘錯開）


def create_scan_run(conn: sqlite3.Connection, trigger: str) -> int:
    cur = conn.execute(
        "INSERT INTO scan_runs (trigger, status, started_at) VALUES (?, 'running', ?)",
        (trigger, _now_local()),
    )
    conn.commit()
    return cur.lastrowid


def finish_scan_run(
    conn: sqlite3.Connection, run_id: int, status: str, found_count: int, error: str | None
) -> None:
    conn.execute(
        "UPDATE scan_runs SET status = ?, found_count = ?, error = ?, finished_at = ? WHERE id = ?",
        (status, found_count, error, _now_local(), run_id),
    )
    conn.commit()


def get_latest_scan_run(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM scan_runs ORDER BY id DESC LIMIT 1").fetchone()


def get_last_schedule_run_time(conn: sqlite3.Connection):
    """最近一次「排程觸發」掃描的開始時間（datetime，本地）；沒有回 None。"""
    row = conn.execute(
        "SELECT started_at FROM scan_runs WHERE trigger = 'schedule' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if not row or not row["started_at"]:
        return None
    from datetime import datetime

    return datetime.strptime(row["started_at"], "%Y-%m-%d %H:%M:%S")


if __name__ == "__main__":
    init_db()
    print(f"DB initialized at {get_db_path()}")
    # 台數口徑（Q79）的判定不在這裡：deploy.sh／patch.sh 另跑 `machine_identity.py decide-verify`
    # （判定後馬上數字核對，有 ❌ 自動回舊規則）。
