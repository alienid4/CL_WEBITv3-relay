#!/usr/bin/env python3
"""U140 W-U140-A 上線後檢查（獨立於系統程式，只讀）：收集記帳有沒有照實。

用法（在正式機或複本上，唯讀開啟，不寫任何東西）：
    python verify_collect_booking.py /path/to/asset.db

「新版起點」＝帳號或服務盤點 run 表裡，第一筆 ok_count 有值的那一輪的開始時間
（ok_count 是新版才有的欄位；舊列留空、歷史不改寫）。起點之前的列只統計、不判錯。

檢查（起點之後的每一輪／每一列）：
  1. 帳號／服務／軟體三張 run 表：
       · status=ok 但 failed_count>0                    -> 違規（舊程式的謊：有失敗仍標成功）
       · status=partial 但 ok_count=0 或 failed_count=0  -> 違規
       · status=failed 但 ok_count>0                    -> 違規
       · 不是 ok／partial／failed／running 的狀態         -> 違規
  2. host_spec：必要欄位（cpu、cores、mem_mb、model、serial、storage）全空，
     而且 collected_at 在起點之後 -> 違規（新版程式不會再寫入這種空殼）
結束碼：0＝沒有違規（或新版尚未跑過第一輪）；1＝有違規；2＝用法錯誤。
"""
import sqlite3
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")      # Windows 預設 cp950 印不出中文符號
except Exception:  # noqa: BLE001
    pass

TABLES = ("account_collect_runs", "service_collect_runs", "software_collect_runs")


def main(path: str) -> int:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row

    def cols(t):
        return {r[1] for r in c.execute(f"PRAGMA table_info({t})")}

    cutover = None
    for t in ("account_collect_runs", "service_collect_runs"):
        if "ok_count" in cols(t):
            r = c.execute(f"SELECT MIN(started_at) FROM {t} WHERE ok_count IS NOT NULL").fetchone()[0]
            if r and (cutover is None or r < cutover):
                cutover = r
    if cutover is None:
        print("[略過] 新版程式還沒跑過任何一輪（run 表沒有 ok_count 有值的列），沒有可檢查的新紀錄。")
        for t in TABLES:
            if "failed_count" in cols(t):
                n = c.execute(f"SELECT COUNT(*) FROM {t} WHERE status='ok' AND failed_count>0").fetchone()[0]
                print(f"  {t}：歷史上 status=ok 卻有失敗的輪數 {n}（歷史不改寫，只供對照）")
        return 0

    print(f"新版起點：{cutover}")
    bad = 0
    for t in TABLES:
        if "ok_count" not in cols(t):
            print(f"[違規] {t}：沒有 ok_count 欄（遷移沒跑？）")
            bad += 1
            continue
        old_lies = c.execute(f"SELECT COUNT(*) FROM {t} WHERE started_at < ? AND status='ok' "
                             "AND failed_count>0", (cutover,)).fetchone()[0]
        rows = c.execute(f"SELECT id, status, ok_count, failed_count FROM {t} "
                         "WHERE started_at >= ? ORDER BY id", (cutover,)).fetchall()
        errs, by = [], {}
        for r in rows:
            st, ok, fl = r["status"], r["ok_count"], r["failed_count"] or 0
            by[st] = by.get(st, 0) + 1
            if st == "ok" and fl > 0:
                errs.append((r["id"], "ok 但有失敗"))
            elif st == "partial" and ((ok or 0) == 0 or fl == 0):
                errs.append((r["id"], "partial 但不是有成功也有失敗"))
            elif st == "failed" and (ok or 0) > 0:
                errs.append((r["id"], "failed 但有成功"))
            elif st not in ("ok", "partial", "failed", "running"):
                errs.append((r["id"], f"未知狀態 {st}"))
        print(f"[{'違規' if errs else '正常'}] {t}：起點之後 {len(rows)} 輪 {by}；"
              f"起點之前 ok 卻有失敗 {old_lies} 輪（歷史）；違規 {len(errs)}")
        for i, why in errs[:10]:
            print(f"     run {i}：{why}")
        bad += len(errs)

    empty = c.execute(
        "SELECT asset_serial, collected_at FROM host_spec WHERE COALESCE(cpu,'')='' AND COALESCE(cores,'')='' "
        "AND mem_mb IS NULL AND COALESCE(model,'')='' AND COALESCE(serial,'')='' AND COALESCE(storage,'')=''"
    ).fetchall()
    late = [r for r in empty if (r["collected_at"] or "") >= cutover]
    print(f"[{'違規' if late else '正常'}] host_spec：必要欄位全空 {len(empty)} 筆（歷史）；"
          f"起點之後寫入的空殼 {len(late)} 筆")
    for r in late[:10]:
        print(f"     {r['asset_serial']}  {r['collected_at']}")
    bad += len(late)
    print("結果：" + ("沒有違規" if not bad else f"有 {bad} 項違規"))
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(2)
    sys.exit(main(sys.argv[1]))
