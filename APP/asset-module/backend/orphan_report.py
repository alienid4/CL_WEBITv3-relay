"""孤兒資料清單（U140 W-C，2026-12-21）：**只讀、只列、不刪、不改**。

調查 B 量到的「寫了沒人讀／積壓沒人處理／兩處不一致」的資料，這裡只負責把它們列清楚、並讓守門測試釘住現況：

1. 子表掛在「不在 hardware 的序號」上（serial_orphans）——能不能自動補搬（serial_relink）、是釋放重複序號時
   刻意保留的、還是完全查不到去處；
2. RVTools 寫進 source_record 但沒有程式讀的分頁（rvtools_unread_sheets）；
3. comparison_result 積壓（comparison_backlog）：異常新增／消失全未讀、影子模式自動結案建議全部沒套用；
4. hardware.os 與 os_cia 不同（os_mismatch）：分「只是寫法不同」與「產品或主版本真的不同」；
5. 登記但不搬的 os_type_override（併回範圍外，待主管拍板）。

**這支模組沒有任何寫入**：沒有 INSERT／UPDATE／DELETE／DROP／ALTER，守門測試 test_u140c_serial_children.py
用原始碼掃描釘住這件事。要不要清、怎麼清，由人看過清單後決定（刪除要使用者明說可以）。

用法：
    python orphan_report.py                 # 印摘要
    python orphan_report.py --out <資料夾>   # 另外寫 CSV 清單（每類一檔，UTF-8 帶 BOM 給 Excel 開）
資料庫路徑用環境變數 ASSET_DB_PATH。命令列用唯讀模式開庫（SQLite URI mode=ro；U157），連誤寫都寫不進去，
資料庫檔案不存在也不會被默默建成空庫。--out 沒給資料夾、或有不認得的參數，印用法並以離開碼 2 結束；不是資料庫的檔案印中文訊息、離開碼 1。
注意：唯讀開庫指「資料庫內容不會被改」，WAL 模式的資料庫唯讀開啟時仍可能在資料庫旁產生 -wal／-shm 檔；
用 root 執行時這兩個檔的擁有者會是 root，服務帳號之後可能打不開，請自行確認擁有者（本工具不做 chown）。
"""
from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

import serial_children
import serial_relink

#: 靜態掃描後端原始碼找不到讀取者的 RVTools 分頁（source_record.source = 'vcenter_extra:<分頁>'）。
#: 前 5 個是調查 B 點名的（6,058 列）；後 7 個是這次掃描另外發現、列數很少，**是否真的沒人讀未驗證**（grep 抓不到動態拼字）。
#: 守門測試兩個方向都釘：多了沒讀者的分頁要登記；名單裡的分頁有人開始讀了要移出去。
RVTOOLS_UNREAD_CONFIRMED = ("vNetwork", "vNIC", "vHBA", "vMultiPath", "vPort")
RVTOOLS_UNREAD_UNVERIFIED = ("dvPort", "dvSwitch", "vCluster", "vRP", "vSource", "vLicense", "vFolder")
RVTOOLS_UNREAD = RVTOOLS_UNREAD_CONFIRMED + RVTOOLS_UNREAD_UNVERIFIED


#: 釋放重複序號時刻意保留（host_release.KEEP_TABLES）、帳號稽核讀端會沿釋放紀錄追到接手序號的表
RELEASE_KEPT = ("account_finding", "account_collect_host")


def _q(name: str) -> str:
    return serial_children._q(name)


def _released_to_alive(conn: sqlite3.Connection, serials) -> set:
    """這些舊序號裡，沿釋放紀錄（merge_audit，還原過的不算）／併號紀錄走得到現存序號的。"""
    import account_inventory

    nxt = account_inventory._serial_successors(conn)
    alive = {r[0] for r in conn.execute("SELECT asset_serial FROM hardware")}
    out = set()
    for start in serials:
        todo, seen = [start], set()
        while todo:
            s = todo.pop()
            if s in seen:
                continue
            seen.add(s)
            if s in alive:
                out.add(start)
                break
            todo.extend(nxt.get(s, ()))
    return out


def serial_orphans(conn: sqlite3.Connection) -> dict:
    """各子表掛在「hardware 裡已不存在的序號」上的筆數，分「查得到去處（hardware_merged）」、「釋放保留」
    （RELEASE_KEPT 的表、釋放紀錄走得到現存序號）與「查無去處」。"""
    mapping, unresolved = serial_relink.resolve_map(conn)
    policy = {t: "move" for t in serial_children.discover(conn)}
    policy.update({t: "hold" for t in serial_children.HOLD_FOR_DECISION})
    policy["os_type_override"] = "exempt"
    tables = list(policy)
    existing = set(serial_children.list_tables(conn))
    out: dict[str, dict] = {}
    for t in tables:
        if t not in existing:
            continue
        q = _q(t)
        rows = conn.execute(
            f"SELECT asset_serial, COUNT(*) FROM {q} WHERE asset_serial IS NOT NULL AND TRIM(asset_serial) <> '' "
            "AND asset_serial NOT IN (SELECT asset_serial FROM hardware) GROUP BY asset_serial").fetchall()
        if not rows:
            continue
        relinkable = sum(n for s, n in rows if s in mapping)
        kept = _released_to_alive(conn, [s for s, _n in rows if s not in mapping]) if t in RELEASE_KEPT else set()
        out[t] = {"rows": sum(n for _s, n in rows), "serials": len(rows),
                  "relinkable_rows": relinkable, "relinkable_serials": sum(1 for s, _n in rows if s in mapping),
                  "released_rows": sum(n for s, n in rows if s in kept), "released_serials": len(kept),
                  "no_trace_rows": sum(n for s, n in rows if s not in mapping and s not in kept),
                  "no_trace_serials": sum(1 for s, _n in rows if s not in mapping and s not in kept),
                  "policy": policy[t],      # move＝補搬會搬；hold＝等拍板才搬；exempt＝刻意不搬
                  "why_not_moved": (serial_children.HOLD_FOR_DECISION.get(t) or serial_children.EXEMPT.get(t))}
    return {"tables": out, "merged_old_serials": len(mapping), "unresolved_targets": unresolved,
            "total_rows": sum(v["rows"] for v in out.values()),
            "relinkable_rows": sum(v["relinkable_rows"] for v in out.values()),
            "released_rows": sum(v["released_rows"] for v in out.values()),
            "no_trace_rows": sum(v["no_trace_rows"] for v in out.values())}


def rvtools_unread_sheets(conn: sqlite3.Connection) -> dict:
    """沒有程式讀的 RVTools 分頁在 source_record 裡各有幾列。"""
    sheets = {}
    for sh in RVTOOLS_UNREAD:
        n = conn.execute("SELECT COUNT(*) FROM source_record WHERE source = ?", (f"vcenter_extra:{sh}",)).fetchone()[0]
        sheets[sh] = {"rows": n, "confirmed": sh in RVTOOLS_UNREAD_CONFIRMED}
    return {"sheets": sheets,
            "confirmed_rows": sum(v["rows"] for v in sheets.values() if v["confirmed"]),
            "unverified_rows": sum(v["rows"] for v in sheets.values() if not v["confirmed"])}


def comparison_backlog(conn: sqlite3.Connection) -> dict:
    """comparison_result 積壓：各類型總數、未讀數；影子模式自動結案建議（comparison_auto_close_log）沒套用的數量。"""
    by_type = {t: {"total": n, "unread": u or 0} for t, n, u in conn.execute(
        "SELECT issue_type, COUNT(*), SUM(CASE WHEN is_read = 0 THEN 1 ELSE 0 END) FROM comparison_result GROUP BY 1")}
    shadow = None
    try:
        total, unapplied = conn.execute(
            "SELECT COUNT(*), SUM(CASE WHEN COALESCE(applied, 0) = 0 THEN 1 ELSE 0 END) FROM comparison_auto_close_log"
        ).fetchone()
        shadow = {"total": total, "not_applied": unapplied or 0}
    except sqlite3.OperationalError:
        pass
    return {"by_type": by_type, "total": sum(v["total"] for v in by_type.values()),
            "unread": sum(v["unread"] for v in by_type.values()), "auto_close_log": shadow}


def os_mismatch(conn: sqlite3.Connection, sample: int = 20) -> dict:
    """hardware.os 與 os_cia 不同的登記，分兩類：寫法不同（認得出來、產品與主版本相同）／產品或主版本不同／認不出來。"""
    import normalize

    cols = {r[1] for r in conn.execute("PRAGMA table_info(hardware)")}
    if "os_cia" not in cols:
        return {"total": 0, "wording_only": 0, "different": 0, "unrecognized": 0, "sample": []}
    rows = conn.execute(
        "SELECT asset_serial, hostname, ip, os, os_cia FROM hardware "
        "WHERE TRIM(COALESCE(os_cia,'')) <> '' AND TRIM(COALESCE(os,'')) <> TRIM(os_cia) ORDER BY asset_serial").fetchall()
    wording, diff, unk, items = 0, 0, 0, []
    for r in rows:
        a, b = normalize.normalize_os(r["os"]), normalize.normalize_os(r["os_cia"])
        if not (a["matched"] and b["matched"]):
            kind = "unrecognized"
            unk += 1
        elif a["product"] == b["product"] and (not (a["version"] and b["version"])
                                               or str(a["version"]).split(".")[0] == str(b["version"]).split(".")[0]):
            kind = "wording_only"
            wording += 1
        else:
            kind = "different"
            diff += 1
        items.append({"asset_serial": r["asset_serial"], "hostname": r["hostname"], "ip": r["ip"],
                      "os": r["os"], "os_cia": r["os_cia"], "kind": kind})
    return {"total": len(rows), "wording_only": wording, "different": diff, "unrecognized": unk,
            "sample": [i for i in items if i["kind"] == "different"][:sample], "items": items}


def all_orphans(conn: sqlite3.Connection) -> dict:
    return {"serial_orphans": serial_orphans(conn), "rvtools_unread": rvtools_unread_sheets(conn),
            "comparison_backlog": comparison_backlog(conn), "os_mismatch": os_mismatch(conn)}


def write_csv(rep: dict, out_dir: str | Path) -> list[Path]:
    """每類一個 CSV（UTF-8 帶 BOM）。只寫到使用者指定的資料夾，不碰資料庫。"""
    d = Path(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    files = []

    def put(name: str, header: list[str], rows: list[list]) -> None:
        p = d / name
        with p.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(rows)
        files.append(p)

    so = rep["serial_orphans"]
    put("孤兒_子表掛已併走序號.csv",
        ["表", "筆數", "序號數", "查得到去處筆數", "查無去處筆數", "處理方式", "不搬的原因", "釋放保留筆數"],
        [[t, v["rows"], v["serials"], v["relinkable_rows"], v["no_trace_rows"], v["policy"], v["why_not_moved"] or "",
          v["released_rows"]]
         for t, v in so["tables"].items()])
    ru = rep["rvtools_unread"]
    put("孤兒_RVTools沒人讀的分頁.csv", ["分頁", "列數", "已確認沒人讀"],
        [[s, v["rows"], "是" if v["confirmed"] else "未驗證"] for s, v in ru["sheets"].items()])
    cb = rep["comparison_backlog"]
    put("孤兒_comparison_result積壓.csv", ["類型", "總數", "未讀"], [[t, v["total"], v["unread"]] for t, v in cb["by_type"].items()])
    om = rep["os_mismatch"]
    put("孤兒_OS與CIA登記不同.csv", ["資產序號", "主機名", "IP", "目前OS", "CIA登記OS", "類別"],
        [[i["asset_serial"], i["hostname"], i["ip"], i["os"], i["os_cia"], i["kind"]] for i in om.get("items", [])])
    return files


USAGE = "用法：python orphan_report.py [--out <資料夾>]（資料庫路徑用環境變數 ASSET_DB_PATH；以唯讀模式開庫）"


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    """唯讀開庫（URI mode=ro）：任何寫入都會被 SQLite 擋下；檔案不存在直接報錯而不是建空庫。"""
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _parse_out(argv: list[str]):
    """回 (是否要寫 CSV, 資料夾)；參數不對回 None。"""
    if not argv:
        return False, None
    if argv[0] == "--out" and len(argv) == 2 and not argv[1].startswith("--"):
        return True, argv[1]
    return None


def _cli(argv: list[str]) -> int:
    """命令列入口：整個流程（開庫、印摘要、寫檔、清單）外面包一道網；開過資料庫之後不論成敗，執行者不是擁有者就印請檢查清單。"""
    ctx = {"db_path": None, "opened": False, "done": False}
    try:
        rc = _cli_run(argv, ctx)
    except KeyboardInterrupt:
        print("!! 被中斷（Ctrl-C）。唯讀開庫，資料庫沒有被改；已寫出的 CSV（如果有）留在原處。")
        rc = 130
    except Exception as exc:  # noqa: BLE001 - 最後一道網：不讓使用者看到英文 traceback
        print(f"!! 未預期的錯誤（{type(exc).__name__}: {exc}）。唯讀開庫，資料庫沒有被改。")
        rc = 1
    if ctx["opened"] and not ctx["done"]:
        serial_relink.print_owner_checklist(ctx["db_path"], only_if_mismatch=True, with_backup=False)
    return rc


def _cli_run(argv: list[str], ctx: dict) -> int:
    import os

    import db

    parsed = _parse_out(argv)
    if parsed is None:
        print(USAGE)
        return 2
    want_out, out_dir = parsed
    p = os.environ.get("ASSET_DB_PATH")
    db_path = Path(p) if p else db.get_db_path()
    ctx["db_path"] = db_path
    try:
        conn = _open_readonly(db_path)
    except sqlite3.Error as exc:
        print(f"!! 無法以唯讀開啟資料庫 {db_path}：{exc}")
        return 1
    ctx["opened"] = True
    try:
        try:
            rep = all_orphans(conn)
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                print(f"!! 資料庫目前被鎖住，讀不到（{exc}）：請稍後再試。沒有改任何資料。")
            else:
                print(f"!! 讀取失敗：{db_path} 缺少必要的表或無法讀取（{type(exc).__name__}: {exc}）。沒有改任何資料。")
            return 1
        except sqlite3.Error as exc:
            print(f"!! 讀取失敗：{db_path} 不是可讀的資料庫（{type(exc).__name__}: {exc}）。沒有改任何資料。")
            return 1
        so, ru, cb, om = rep["serial_orphans"], rep["rvtools_unread"], rep["comparison_backlog"], rep["os_mismatch"]
        print(f"子表掛已併走序號：{so['total_rows']} 列（查得到去處 {so['relinkable_rows']}、"
              f"釋放保留 {so['released_rows']}、查無去處 {so['no_trace_rows']}）")
        for t, v in sorted(so["tables"].items(), key=lambda kv: -kv[1]["rows"]):
            tag = {"move": "", "hold": "【等拍板，暫不搬】", "exempt": "【刻意不搬】"}[v["policy"]]
            print(f"  {t}: {v['rows']} 列／{v['serials']} 個序號（查得到去處 {v['relinkable_rows']}）{tag}")
        print(f"RVTools 沒人讀的分頁：確認 {ru['confirmed_rows']} 列、未驗證 {ru['unverified_rows']} 列")
        print(f"comparison_result：{cb['total']} 筆、未讀 {cb['unread']}；影子模式 {cb['auto_close_log']}")
        print(f"OS 與 CIA 登記不同：{om['total']} 列（只是寫法 {om['wording_only']}、產品或主版本不同 {om['different']}、"
              f"認不出 {om['unrecognized']}）")
        if want_out:
            try:
                for f in write_csv(rep, out_dir):
                    print("已寫", f)
            except OSError as exc:
                print(f"!! 寫不進資料夾 {out_dir}（{type(exc).__name__}: {exc}）：資料庫沒有被改，上面的摘要仍然有效。")
                return 1
        ctx["done"] = True
        serial_relink.print_owner_checklist(db_path, only_if_mismatch=True, with_backup=False)   # 以 root 跑時提醒檢查 -wal／-shm 擁有者
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    import sys

    sys.exit(_cli(sys.argv[1:]))
