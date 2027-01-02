"""把「已併走序號」底下殘留的子表資料補搬到正本（U140 W-C，2026-12-21，危險區 D4：會改寫正式資料）。

## 為什麼要有

以前併回只搬 3 張表，所以 `hardware_merged`（舊序號→新序號）裡的 2,164 個舊序號，在其他子表仍有資料
（複本實量：vuln_finding 2,072 列、account_finding 9,306 列、collect_dispatch_result 1,445 列…，見調查 B）。
新的併回（dyn_shell.apply）已改成掃描搬全部；這支把**既有的**殘留補一次，之後可以放著不管。

## 安全做法（全域鐵規定：異動前記錄、異動後確認、可還原）

* 預設 dry-run：同一段程式在交易裡真的跑一遍、列出每張表「候選／會搬／衝突」筆數，然後**回滾**（所以數字就是實跑的數字）。
* 實跑：BEGIN IMMEDIATE → 每一列搬了什麼寫進 `serial_relink_log`（表、rowid、舊序號、新序號）→ 只改 `asset_serial` 一欄、
  不 DELETE → 讀回確認（各表總筆數不變、搬走的列確實掛在正本、舊序號只剩衝突列）→ 任一項不符整個回滾。
* 衝突（正本自己已有同鍵的列，如 host_spec 一台一列）**不覆蓋、不刪**，留在舊序號並列出來。
* 還原：`revert(run_id)` 照紀錄把「現在仍掛在正本」的那幾列改回舊序號；dyn_shell.restore（還原某次併回）也會
  順手還原屬於那個空殼的補搬列，空殼回來時它的資料跟著回來。
* 不碰正式機：這支只對傳進來的連線動作；CLI 用 ASSET_DB_PATH 指定資料庫。

## 命令列的防護（U157，2026-12-21：人工在命令列對正式資料庫跑，所以防護放在命令列這一層，函式層介面不變）

* plan（試跑）：先以「唯讀」連線把資料庫線上複製一份到記憶體（只開讀交易，不擋別人寫），在複本上跑 plan()。
  不持有正式庫的寫鎖（正式服務每分鐘有監控寫入，plan 若在正式庫上 BEGIN IMMEDIATE 拿寫鎖，跑久了服務會報資料庫被鎖），
  也不會改資料庫檔頭（正式的開庫函式 db.get_connection 會把資料庫切成 WAL，所以 plan 不用它）。
  不直接用唯讀連線算的理由：plan 要建紀錄表、要真的搬一遍再回滾才算得出「會搬／衝突」筆數，唯讀連線做不到；
  在複本上跑則輸出與原本完全相同，紀錄表還不存在也沒問題。
* journal_mode 檢查（在開庫函式之前、用唯讀連線讀）：資料庫不是 WAL 時，plan 照跑但印警告（複製期間會擋住別人寫入）；
  apply／revert 直接拒絕（離開碼 1）——因為接下來的開庫函式會把它切成 WAL（改檔頭、需要獨佔、執行期間擋其他寫入），
  這超出本工具的範圍且備份還原不掉；請維運先確認為什麼不是 WAL（正式庫本來就是 WAL）。
* apply／revert：先印將要改什麼（筆數摘要）→ 盤中（沿用 quiet_window.is_market_hours）另外要 --confirm-in-window
  → 備份後剩餘空間不足一份「資料庫＋-wal」時另外要 --confirm-low-space
  → 確認（互動輸入大寫 APPLY／REVERT；非互動必須帶 --yes，沒帶就印說明、離開碼 3）→ 先做資料庫備份
  （backup.snapshot＝VACUUM INTO，再 integrity_check；備份失敗就中止、什麼都不改）→ 動手 →
  交易內讀回驗證 → 不符整個回滾、離開碼 1。apply 驗：各表總筆數不變、搬的筆數與紀錄表相符、孤兒數少了剛好搬走的列數。
  revert 驗：各表總筆數不變、「這一次」還原的列確實掛回舊序號（不混算先前已還原的列）、剩餘數與回報一致；不驗孤兒數
  （舊序號若已被還原成現役，孤兒數本來就不會回到原值）。有衝突沒還原的列：照實講還原幾列、幾列沒還原、是哪幾列，離開碼 4。
* 備份放在 backup.get_backup_dir 的目錄（環境變數 ASSET_BACKUP_DIR，沒設就是資料庫旁的 backups/），檔名 pre_relink_<apply|revert>_<時間>.db；
  還原方法會印在畫面上（含把擁有者與權限改回、移走舊 -wal／-shm）。備份前先看備份目的地的剩餘空間（要大於資料庫＋-wal 檔大小，不夠就中止）；
  備份失敗或完整性沒過留下的半成品改名成 .db.partial（已存在就換不重複的名字，不覆蓋）並印出完整路徑；改名失敗時在同目錄留 .bad 標記檔，
  該檔不算正常備份。這些備份不會自動清，排程備份的自動清舊可能把它們算進保留份數而擠掉，要保留請先搬走。
* 擁有者與權限：執行者不是資料庫檔擁有者時（例如 root 跑）開頭就印醒目提醒；本工具新建的備份目錄與備份檔會嘗試 chown 成與資料庫檔相同
  （失敗只提醒、不中止；-wal／-shm 不動，只提醒）；結束時印「請檢查」清單。
* 離開碼：0 成功（含沒有東西要搬）；1 失敗或取消（資料已回滾）；2 用法錯誤；
  3 需要確認（沒帶 --yes、盤中沒帶 --confirm-in-window、或備份後空間偏低沒帶 --confirm-low-space）；4 還原部分完成（有列沒還原）。

用法（在 backend 目錄；資料庫路徑用環境變數 ASSET_DB_PATH）：
    python serial_relink.py plan                                          # 試跑：只列筆數，不改資料、不鎖正式庫
    python serial_relink.py apply [--yes] [--confirm-in-window] [--confirm-low-space]           # 實跑（先備份、要確認）
    python serial_relink.py revert <run_id> [--yes] [--confirm-in-window] [--confirm-low-space] # 還原那一次（先備份、要確認）
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sqlite3
import sys
import stat as _stat
from collections import namedtuple
from pathlib import Path

import serial_children
from db import _now_local

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS serial_relink_run (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at      TEXT NOT NULL,
    actor       TEXT,
    summary     TEXT,                  -- JSON：每張表候選／搬／衝突筆數
    reverted_at TEXT,
    reverted_by TEXT
);
CREATE TABLE IF NOT EXISTS serial_relink_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      INTEGER NOT NULL,
    table_name  TEXT NOT NULL,
    row_id      INTEGER NOT NULL,      -- 該表的 rowid
    old_serial  TEXT NOT NULL,
    new_serial  TEXT NOT NULL,
    reverted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_relink_log_run ON serial_relink_log(run_id);
CREATE INDEX IF NOT EXISTS idx_relink_log_old ON serial_relink_log(old_serial);
"""
MAX_CHAIN = 5


def ensure(conn: sqlite3.Connection) -> None:
    """建紀錄表。逐句 execute（executescript 會先 COMMIT，不能用在呼叫端已開好的交易裡）。"""
    for stmt in SCHEMA_SQL.split(";"):
        if stmt.strip():
            conn.execute(stmt)


class LockNotAcquired(sqlite3.OperationalError):
    """拿不到資料庫寫鎖（還沒開始動，什麼都沒改）。仍是 sqlite3.OperationalError 的子類，既有呼叫端的 except 不受影響。"""


def _begin(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        raise RuntimeError("補搬需要在沒有進行中交易的連線上呼叫")
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        if re.search(r"locked|busy", str(exc), re.I):       # 只有真的是鎖才說「拿不到寫鎖」；唯讀、磁碟錯誤照原樣丟出
            raise LockNotAcquired(str(exc)) from exc
        raise


def resolve_map(conn: sqlite3.Connection) -> tuple[dict[str, str], list[dict]]:
    """舊序號→現存正本序號。回 (對照表, 解不出來的)。

    取每個舊序號**最新一筆**合併紀錄；若正本自己後來也被併走就沿著鏈走（最多 5 層）；
    舊序號本人還在 hardware（例如被還原了）就不搬；終點不在 hardware 的列入「解不出來」。"""
    merged: dict[str, str] = {}
    try:
        for s, into in conn.execute("SELECT asset_serial, merged_into FROM hardware_merged ORDER BY id"):
            merged[s] = into              # 後來的覆蓋前面的＝取最新
    except sqlite3.OperationalError:
        return {}, []
    alive = {r[0] for r in conn.execute("SELECT asset_serial FROM hardware")}
    out: dict[str, str] = {}
    bad: list[dict] = []
    for s in merged:
        if s in alive:
            continue
        cur, seen = merged[s], {s}
        for _ in range(MAX_CHAIN):
            if cur in alive:
                break
            nxt = merged.get(cur)
            if nxt is None or nxt in seen:
                cur = None
                break
            seen.add(cur)
            cur = nxt
        if cur and cur in alive:
            out[s] = cur
        else:
            bad.append({"old_serial": s, "reason": "正本已不在 hardware（鏈走不到現存序號）"})
    return out, bad


def _run(conn: sqlite3.Connection, actor: str | None, dry_run: bool) -> dict:
    """在已開好的交易內做補搬並讀回確認。回報告；任何不符 raise（呼叫端回滾）。"""
    mapping, unresolved = resolve_map(conn)
    tables = serial_children.discover(conn)
    before = serial_children.table_counts(conn, tables)
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _relink_map (old TEXT PRIMARY KEY, new TEXT NOT NULL)")
    conn.execute("DELETE FROM _relink_map")
    conn.executemany("INSERT INTO _relink_map (old, new) VALUES (?,?)", list(mapping.items()))
    run_id = None
    if not dry_run:
        cur = conn.execute("INSERT INTO serial_relink_run (run_at, actor) VALUES (?,?)", (_now_local(), actor))
        run_id = cur.lastrowid
    per: dict[str, dict] = {}
    for t in tables:
        q = serial_children._q(t)
        rows = conn.execute(
            f"SELECT t.rowid, t.asset_serial, m.new FROM {q} t JOIN _relink_map m ON m.old = t.asset_serial").fetchall()
        if not rows:
            continue
        groups: dict[tuple[str, str], list[int]] = {}
        for rid, old, new in rows:
            groups.setdefault((old, new), []).append(rid)
        moved_n, conflict_n, log_rows = 0, 0, []
        for (old, new), rids in groups.items():
            n, conflicts = serial_children.move_rows(conn, t, rids, old, new)
            moved_n += n
            conflict_n += len(conflicts)
            skip = set(conflicts)
            log_rows += [(run_id, t, rid, old, new) for rid in rids if rid not in skip]
        if len(log_rows) != moved_n:
            raise RuntimeError(f"{t}：搬了 {moved_n} 列但紀錄 {len(log_rows)} 列，不一致")
        if run_id is not None and log_rows:
            conn.executemany("INSERT INTO serial_relink_log (run_id, table_name, row_id, old_serial, new_serial) "
                             "VALUES (?,?,?,?,?)", log_rows)
        per[t] = {"candidates": len(rows), "moved": moved_n, "conflicts": conflict_n,
                  "old_serials": len({g[0] for g in groups})}
    after = serial_children.table_counts(conn, tables)
    if before != after:
        diff = {t: (before[t], after[t]) for t in before if before[t] != after[t]}
        raise RuntimeError(f"各表總筆數改前改後不一致：{diff}")
    # 讀回確認：每張表舊序號只剩衝突列；搬走的列確實掛在正本
    for t, info in per.items():
        q = serial_children._q(t)
        left = conn.execute(f"SELECT COUNT(*) FROM {q} t JOIN _relink_map m ON m.old = t.asset_serial").fetchone()[0]
        if left != info["conflicts"]:
            raise RuntimeError(f"{t}：搬完舊序號還剩 {left} 列，預期只剩衝突 {info['conflicts']} 列")
    if run_id is not None:
        for t, info in per.items():
            ok = conn.execute(
                "SELECT COUNT(*) FROM serial_relink_log l JOIN " + serial_children._q(t) + " x ON x.rowid = l.row_id "
                "AND x.asset_serial = l.new_serial WHERE l.run_id = ? AND l.table_name = ?", (run_id, t)).fetchone()[0]
            if ok != info["moved"]:
                raise RuntimeError(f"{t}：讀回確認掛在正本的有 {ok} 列，預期 {info['moved']} 列")
    conn.execute("DROP TABLE IF EXISTS _relink_map")
    report = {"run_id": run_id, "dry_run": dry_run, "old_serials_mapped": len(mapping),
              "unresolved": unresolved, "tables": per,
              "total_candidates": sum(v["candidates"] for v in per.values()),
              "total_moved": sum(v["moved"] for v in per.values()),
              "total_conflicts": sum(v["conflicts"] for v in per.values()),
              "table_counts_unchanged": True}
    if run_id is not None:
        conn.execute("UPDATE serial_relink_run SET summary = ? WHERE id = ?",
                     (json.dumps(report, ensure_ascii=False), run_id))
    return report


def plan(conn: sqlite3.Connection) -> dict:
    """dry-run：同一段程式在交易裡跑完後回滾。不改任何資料（連建紀錄表也在交易內，一併回滾）。
    ⚠️ 傳進來的連線會在跑的期間持有寫鎖（BEGIN IMMEDIATE）。對正式庫請用 plan_on_copy（命令列就是這樣）。"""
    _begin(conn)
    try:
        ensure(conn)
        return _run(conn, None, dry_run=True)
    finally:
        conn.rollback()


def plan_on_copy(conn: sqlite3.Connection) -> dict:
    """命令列的試跑：把資料庫線上複製到記憶體，在複本上跑 plan()。
    來源連線只做讀取（WAL 下不擋別人寫入），不持有正式庫的寫鎖；報告與 plan(conn) 完全相同。"""
    mem = sqlite3.connect(":memory:", check_same_thread=False)
    mem.row_factory = sqlite3.Row
    try:
        conn.backup(mem)
        mem.execute("PRAGMA foreign_keys = ON")     # 與正式連線（db.get_connection）一致，預覽才不會少報外鍵衝突
        return plan(mem)
    finally:
        mem.close()


def apply(conn: sqlite3.Connection, actor: str | None = None, *, verify=None, pre=None) -> dict:
    """實跑補搬。整段一個交易，讀回確認不符就整個回滾。
    verify（選用）：commit 前呼叫 verify(conn, 報告)，丟例外就整個回滾（命令列用它做改後驗證）。
    pre（選用）：拿到寫鎖之後、搬動之前呼叫 pre(conn)，讓「改前狀態」與改後驗證在同一個交易裡取（命令列用）。"""
    _begin(conn)
    try:
        ensure(conn)
        if pre is not None:
            pre(conn)
        rep = _run(conn, actor, dry_run=False)
        if verify is not None:
            verify(conn, rep)
    except Exception:
        conn.rollback()
        raise
    conn.commit()
    return rep


def _revert_rows(conn: sqlite3.Connection, where: str, params: tuple) -> dict:
    rows = conn.execute(
        f"SELECT id, table_name, row_id, old_serial, new_serial FROM serial_relink_log "
        f"WHERE reverted_at IS NULL AND {where}", params).fetchall()
    groups: dict[tuple[str, str, str], list[tuple[int, int]]] = {}
    for lid, t, rid, old, new in rows:
        groups.setdefault((t, old, new), []).append((lid, rid))
    reverted, conflicts, now = 0, 0, _now_local()
    per: dict[str, int] = {}
    actually: dict[str, int] = {}          # 這次真的搬動了幾列（已經在原序號的列只標已還原、不算搬動）
    for (t, old, new), items in groups.items():
        n, bad = serial_children.move_rows(conn, t, [rid for _l, rid in items], new, old)
        bad_set = set(bad)
        done_ids = [lid for lid, rid in items if rid not in bad_set]
        # move_rows 的 AND asset_serial = new 擋住「已被別人改走」的列：它們 rowcount 不算，也不標已還原
        if n != len(done_ids):
            still = {rid for _l, rid in items
                     if conn.execute(f"SELECT 1 FROM {serial_children._q(t)} WHERE rowid = ? AND asset_serial = ?",
                                     (rid, old)).fetchone()}
            done_ids = [lid for lid, rid in items if rid in still]
        for chunk in serial_children._chunks(done_ids, 500):
            ph = ",".join("?" for _ in chunk)
            conn.execute(f"UPDATE serial_relink_log SET reverted_at = ? WHERE id IN ({ph})", (now, *chunk))
        reverted += len(done_ids)
        conflicts += len(items) - len(done_ids)
        per[t] = per.get(t, 0) + len(done_ids)
        actually[t] = actually.get(t, 0) + n
    return {"reverted": reverted, "not_reverted": conflicts, "tables": per, "moved_tables": actually}


def revert(conn: sqlite3.Connection, run_id: int, actor: str | None = None, *, verify=None, pre=None) -> dict:
    """還原某一次補搬：只改回「現在仍掛在正本」的列。verify／pre 同 apply（pre 在拿到寫鎖後、還原前呼叫；verify 丟例外就回滾）。"""
    _begin(conn)
    try:
        ensure(conn)
        run = conn.execute("SELECT * FROM serial_relink_run WHERE id = ?", (run_id,)).fetchone()
        if run is None:
            raise ValueError("查無這次補搬紀錄")
        if pre is not None:
            pre(conn)
        rep = _revert_rows(conn, "run_id = ?", (run_id,))
        left = conn.execute("SELECT COUNT(*) FROM serial_relink_log WHERE run_id = ? AND reverted_at IS NULL",
                            (run_id,)).fetchone()[0]
        if left == 0:
            conn.execute("UPDATE serial_relink_run SET reverted_at = ?, reverted_by = ? WHERE id = ?",
                         (_now_local(), actor, run_id))
        rep["run_id"] = run_id
        rep["remaining"] = left
        if verify is not None:
            verify(conn, rep)
    except Exception:
        conn.rollback()
        raise
    conn.commit()
    return rep


def revert_for_shell(conn: sqlite3.Connection, shell_serial: str) -> dict:
    """dyn_shell.restore 用（呼叫端已在交易內）：空殼被還原時，把補搬到正本的那幾列搬回空殼。"""
    ensure(conn)
    return _revert_rows(conn, "old_serial = ?", (shell_serial,))


def orphan_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """各子表仍掛在「已併走、不在 hardware」序號上的筆數（只讀，不留下交易；驗收與 verify_numbers 用）。"""
    try:
        conn.execute("SELECT 1 FROM hardware_merged LIMIT 1")
    except sqlite3.OperationalError:
        return {}          # 舊庫沒有 hardware_merged：沒有併走過
    out = {}
    for t in serial_children.discover(conn):
        n = conn.execute(
            f"SELECT COUNT(*) FROM {serial_children._q(t)} WHERE asset_serial IN (SELECT asset_serial FROM hardware_merged) "
            "AND asset_serial NOT IN (SELECT asset_serial FROM hardware)").fetchone()[0]
        if n:
            out[t] = n
    return out


# ============================================================ 命令列（U157：先備份、要確認、試跑不鎖庫）
USAGE = ("用法：python serial_relink.py plan | apply [--yes] [--confirm-in-window] [--confirm-low-space] | "
         "revert <run_id> [--yes] [--confirm-in-window] [--confirm-low-space]\n"
         "資料庫路徑用環境變數 ASSET_DB_PATH，備份放哪用環境變數 ASSET_BACKUP_DIR。plan 只列筆數不改資料；apply／revert 會先備份、要確認"
         "（非互動要帶 --yes；盤中另外要 --confirm-in-window；備份後剩餘空間偏低另外要 --confirm-low-space）。")
RC_OK, RC_FAIL, RC_USAGE, RC_NEED_CONFIRM, RC_PARTIAL = 0, 1, 2, 3, 4
RC_INTERRUPT = 130        # 被 Ctrl-C 中斷（慣例 128＋SIGINT）


def _parse(argv: list[str]):
    """回 (子命令, run_id, yes, confirm_in_window, confirm_low_space)；參數不對回 None。"""
    if not argv or argv[0] not in ("plan", "apply", "revert"):
        return None
    cmd, rest = argv[0], list(argv[1:])
    flags = {a for a in rest if a.startswith("--")}
    pos = [a for a in rest if not a.startswith("--")]
    allowed = set() if cmd == "plan" else {"--yes", "--confirm-in-window", "--confirm-low-space"}
    if flags - allowed:
        return None
    run_id = None
    if cmd == "revert":
        if len(pos) != 1 or not re.fullmatch(r"[0-9]+", pos[0]):
            return None
        run_id = int(pos[0])
    elif pos:
        return None
    return cmd, run_id, "--yes" in flags, "--confirm-in-window" in flags, "--confirm-low-space" in flags


def _is_interactive() -> bool:
    import sys

    try:
        return bool(sys.stdin and sys.stdin.isatty())
    except Exception:  # noqa: BLE001 - 判斷不出來就當非互動（要求 --yes，比較保守）
        return False


def _market_hours(conn: sqlite3.Connection) -> bool:
    """沿用 quiet_window.is_market_hours（靜默窗的起訖與休市日）。判斷不出來視為盤中（fail-closed，只會多問一句）。"""
    import quiet_window

    try:
        # is_market_hours 遇到設定壞掉不會丟例外、只是退回預設時段；所以先自己看 broken 標記（靜默窗設定讀不到／格式壞）
        if quiet_window.get_config(conn).get("broken"):
            print("[注意] 盤中時段設定讀不到／壞了，保守當成盤中。")
            return True
        return bool(quiet_window.is_market_hours(conn))
    except Exception:  # noqa: BLE001
        return True


# ------------------------------------------------------------ 擁有者與權限（POSIX 才有意義；Windows 自動略過）
Owner = namedtuple("Owner", "uid gid mode user group")


def _is_posix() -> bool:
    return os.name == "posix"


def _euid():
    return os.geteuid() if hasattr(os, "geteuid") else None


def _owner_of(path) -> Owner | None:
    """檔案現在的擁有者／群組／權限；讀不到回 None。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    user, group = str(st.st_uid), str(st.st_gid)
    try:
        import pwd

        user = pwd.getpwuid(st.st_uid).pw_name
    except Exception:  # noqa: BLE001 - Windows 沒有 pwd／查不到名字就用數字
        pass
    try:
        import grp

        group = grp.getgrgid(st.st_gid).gr_name
    except Exception:  # noqa: BLE001
        pass
    return Owner(st.st_uid, st.st_gid, st.st_mode, user, group)


def _owner_mismatch(db_path) -> Owner | None:
    """執行者不是資料庫檔擁有者時回資料庫檔的擁有者，否則 None（Windows 或讀不到也是 None）。"""
    me, o = _euid(), _owner_of(db_path)
    if me is None or o is None or me == o.uid:
        return None
    return o


def _ls_cmd(db_path, backup_dir=None) -> str:
    q = shlex.quote
    base = f"ls -l {q(str(db_path))} {q(str(db_path) + '-wal')} {q(str(db_path) + '-shm')}"
    return base if backup_dir is None else f"{base} {q(str(backup_dir))}"


def _owner_warning(db_path, backup_dir, will_backup: bool = True) -> None:
    """開頭的擁有者提醒。試跑（will_backup=False）不備份，只提醒 -wal／-shm，並印到 stderr（stdout 留給程式讀的 JSON）。"""
    o = _owner_mismatch(db_path)
    if o is None:
        return
    out = sys.stdout if will_backup else sys.stderr
    print(f"!! 提醒：現在執行的帳號（uid {_euid()}）不是資料庫檔的擁有者（{o.user}:{o.group}）。", file=out)
    if will_backup:
        print("   這次新建的備份目錄、備份檔，以及資料庫旁的 -wal／-shm 檔，可能屬於現在這個帳號，服務帳號之後可能打不開。", file=out)
    else:
        print("   試跑不會建立備份，但開庫時資料庫旁的 -wal／-shm 檔可能由現在這個帳號建立，服務帳號之後可能打不開。", file=out)
    print(f"   跑完請檢查並改回 {o.user}:{o.group}：{_ls_cmd(db_path, backup_dir)}", file=out)


def print_owner_checklist(db_path, backup_dir=None, only_if_mismatch: bool = False, with_backup: bool = True,
                          file=None) -> None:
    """結束時的「請檢查」清單（apply／revert 成功一律印；失敗或被中斷、以及 orphan_report，只有執行者不是擁有者時印）。
    with_backup=False（plan、orphan_report 不備份）：清單不提備份目錄；file 指定輸出（plan 走 stderr）。"""
    o = _owner_of(db_path)
    mismatch = _owner_mismatch(db_path) is not None
    if only_if_mismatch and not mismatch:
        return
    if with_backup and backup_dir is None:
        import backup

        backup_dir = backup.get_backup_dir(Path(db_path))
    who = f"{o.user}:{o.group}" if o else "（資料庫檔原本的擁有者）"
    print("[請檢查] 跑完請確認下面這些檔的擁有者與權限，服務帳號要開得起來：", file=file)
    if with_backup:
        print(f"   資料庫與 -wal／-shm、備份目錄與備份檔（含 .partial 半成品、.bad 標記檔）：{_ls_cmd(db_path, backup_dir)}", file=file)
    else:
        print(f"   資料庫與 -wal／-shm：{_ls_cmd(db_path)}", file=file)
    print(f"   擁有者應為 {who}；不是的請改回（本工具不動 -wal／-shm，服務可能正開著）。", file=file)


def _chown_like_db(path, db_owner: Owner | None) -> None:
    """只對本工具自己剛建立的備份目錄／備份檔：擁有者與群組設成跟資料庫檔一樣。失敗只提醒、不中止。"""
    chown = getattr(os, "chown", None)
    if chown is None or db_owner is None:
        return
    cur = _owner_of(path)
    if cur is not None and (cur.uid, cur.gid) == (db_owner.uid, db_owner.gid):
        return
    try:
        chown(path, db_owner.uid, db_owner.gid)
    except OSError as exc:
        print(f"[提醒] chown 失敗（{exc}）：{path} 的擁有者請自行改成 {db_owner.user}:{db_owner.group}，否則服務帳號可能讀寫不到。")


# ------------------------------------------------------------ 備份
def _db_files_size(db_path) -> int:
    """資料庫檔＋-wal 檔的大小＝備份檔大小的上限（備份是這份資料的壓縮重寫，不會更大）。"""
    total = 0
    for suffix in ("", "-wal"):
        total += _safe_size(Path(str(db_path) + suffix)) or 0      # 檔案剛好不見（例如 -wal 被 checkpoint 掉）當 0
    return total


def _existing_ancestor(d):
    d = d.resolve() if d.exists() else d.absolute()
    while not d.exists() and d.parent != d:
        d = d.parent
    return d


class BackupSpaceError(RuntimeError):
    """備份目的地剩餘空間不夠：還沒開始備份。"""


def _space_status(db_path, quiet: bool = False):
    """(備份目錄, 需要的大小, 備份目的地剩餘空間或 None)。看的是「備份目的地」所在磁區，不是資料庫所在目錄。"""
    import backup

    d = backup.get_backup_dir(Path(db_path))
    need = _db_files_size(db_path)
    try:
        free = shutil.disk_usage(_existing_ancestor(d)).free
    except (OSError, ValueError) as exc:
        free = None
        if not quiet:
            print(f"[警告] 讀不到備份目的地的剩餘空間（{type(exc).__name__}: {exc}），照常備份；備份失敗本來就會中止。")
    return d, need, free


def _space_msg(d, need, free) -> str:
    return (f"備份目的地剩餘空間不夠：剩 {free / 1048576:.1f} MB，需要大於 {need / 1048576:.1f} MB（資料庫＋-wal 檔大小）。"
            f"備份目的地：{d}。可用環境變數 ASSET_BACKUP_DIR 把備份改放到空間夠的磁碟；沒有設就放在資料庫旁的 backups/。")


def _low_space(need, free) -> bool:
    """備份得下，但備份後剩餘空間不足一份「資料庫＋-wal」（可推導的規則，不另外發明倍數）。"""
    return free is not None and free > need and free - need < need


def _safe_size(f) -> int | None:
    """檔案大小；檔案剛好不見或讀不到回 None（備份目錄的清單與統計都要能承受檔案被人同時移走）。"""
    try:
        return Path(f).stat().st_size
    except OSError:
        return None


def _mb(f) -> str:
    n = _safe_size(f)
    return "大小讀不到" if n is None else f"{n / 1048576:.1f} MB"


def _partial_files(d) -> list:
    return sorted(d.glob("pre_relink_*.db.partial*")) if d.exists() else []


def _bad_backups(d) -> list:
    """改名失敗而留了 .bad 標記檔、且壞備份本體仍在的檔（原檔名仍是 .db，但不是正常備份）。"""
    if not d.exists():
        return []
    return sorted(b for b in (Path(str(m)[:-4]) for m in d.glob("pre_relink_*.db.bad")) if b.exists())


def _stale_markers(d) -> list:
    """只剩 .bad 標記檔、它標的備份檔已經不在了（被人移走，或被排程備份的清舊刪掉）。"""
    if not d.exists():
        return []
    return sorted(m for m in d.glob("pre_relink_*.db.bad") if not Path(str(m)[:-4]).exists())


def _name_taken(dest) -> bool:
    s = str(dest)
    return (dest.exists() or Path(s + ".partial").exists() or Path(s + ".bad").exists()
            or any(dest.parent.glob(dest.name + ".partial.*")))


def _pick_backup_name(d, label: str, stamp: str):
    """選備份檔名：同時避開已存在的 .db、.db.partial（含 .partial.N）、.db.bad。"""
    dest, seq = d / f"pre_relink_{label}_{stamp}.db", 2
    while _name_taken(dest):
        dest, seq = d / f"pre_relink_{label}_{stamp}_{seq}.db", seq + 1
    return dest


def make_backup(db_path, label: str):
    """動手前的資料庫備份（沿用 backup.snapshot＝VACUUM INTO 與 backup.verify_integrity）。失敗 raise，呼叫端必須中止。
    備份前先看剩餘空間（要大於資料庫＋-wal 大小；讀不到可用空間只警告、照常備份）。
    失敗或完整性沒過留下的半成品改名成 .db.partial（只改名不刪、不覆蓋既有檔），並印出完整路徑與大小。"""
    from datetime import datetime

    import backup

    db_path = Path(db_path)
    d, need, free = _space_status(db_path)
    if free is not None and free <= need:
        raise BackupSpaceError(_space_msg(d, need, free))
    old, bad, stale = _partial_files(d), _bad_backups(d), _stale_markers(d)
    if old or bad:
        print("[提醒] 備份目錄裡還有之前失敗留下的半成品或壞備份（確認後可自行移走，本工具不會刪；壞備份不要拿來還原，"
              "移走壞備份時請連同 .bad 標記檔一起移走）：")
        for f in old + bad:
            print(f"       {f}（{_mb(f)}）")
    for m in stale:
        print(f"[提醒] 標記檔還在、但它標的備份檔已經不在：{m}（可自行移走這個標記檔）。")
    owner = _owner_of(db_path)
    created, x = [], d
    while not x.exists() and x.parent != x:
        created.append(x)
        x = x.parent
    d.mkdir(parents=True, exist_ok=True)
    for x in reversed(created):                  # 只處理本工具自己剛建的目錄
        _chown_like_db(x, owner)
    dest = _pick_backup_name(d, label, datetime.now().strftime("%Y%m%d_%H%M%S"))
    try:
        backup.snapshot(db_path, dest)
    except FileExistsError:                      # 目的檔本來就在（可能是別人的）：不是我們留下的半成品，不能動它
        raise
    except BaseException:                        # 含 Ctrl-C（KeyboardInterrupt）、SystemExit：沒做完的備份一律標成半成品再往上拋
        _mark_partial(dest)
        raise
    try:
        ok, detail = backup.verify_integrity(dest)
    except BaseException:                        # 驗證本身出錯或被中斷：這份備份沒驗過，不能當正常備份
        _mark_partial(dest)
        raise
    if not ok:
        _mark_partial(dest)
        raise RuntimeError(f"備份檔完整性檢查沒過（{detail}）")
    _chown_like_db(dest, owner)
    return dest


def _mark_partial(dest) -> None:
    """失敗後若留下檔案：改名 .partial（不刪、絕不覆蓋既有檔）；改名失敗就在同目錄留 .bad 標記檔並照實講。"""
    dest = Path(dest)
    if not dest.exists():
        return
    size = _safe_size(dest) or 0
    target, n = Path(str(dest) + ".partial"), 2
    while target.exists():
        target, n = Path(f"{dest}.partial.{n}"), n + 1
    try:
        dest.rename(target)
    except OSError as exc:
        marker = Path(str(dest) + ".bad")
        try:
            marker.write_text("這個備份檔是失敗的半成品（改名失敗，未能標成 .partial），不要拿來還原。\n", encoding="utf-8")
            note = f"已在同目錄留標記檔 {marker}，統計與清單不會把它算成正常備份"
        except OSError:
            note = "標記檔也寫不進去，請自行處理"
        print(f"[殘檔] 改名失敗（{exc}），壞的備份仍是這個檔名：{dest}（{size / 1048576:.1f} MB），不要拿它來還原。{note}。"
              "確認後可自行移走（本工具不會刪）；之後移走壞備份時請連同 .bad 標記檔一起移走。")
        return
    print(f"[殘檔] {target}（{size / 1048576:.1f} MB）：這個檔是失敗留下的半成品，確認後可自行移走（本工具不會刪）。")


def _backup_summary(d) -> str:
    files = [f for f in sorted(d.glob("pre_relink_*.db")) if not Path(str(f) + ".bad").exists()]
    total = sum(_safe_size(f) or 0 for f in files)
    return (f"[備份目錄] {d} 內現有 pre_relink_* 備份 {len(files)} 份、共 {total / 1048576:.1f} MB。"
            "這些備份不會自動清；但排程備份的自動清舊會把備份目錄內所有 *.db 算進保留份數，可能把它們擠掉，要長期保留請先搬到別處。")


# ------------------------------------------------------------ 改後驗證
def _verify_apply(conn: sqlite3.Connection, rep: dict, orphans_before: dict[str, int]) -> None:
    """交易內讀回：孤兒數少了剛好搬走的列數；這次紀錄表裡「尚未還原」的列數＝搬的列數。"""
    got, exp = sum(orphan_counts(conn).values()), sum(orphans_before.values()) - rep["total_moved"]
    if got != exp:
        raise RuntimeError(f"改後驗證不符：孤兒列數改後 {got}，預期 {exp}（改前 {sum(orphans_before.values())} 減搬走 {rep['total_moved']}）")
    logged = conn.execute("SELECT COUNT(*) FROM serial_relink_log WHERE run_id = ? AND reverted_at IS NULL",
                          (rep["run_id"],)).fetchone()[0]
    if logged != rep["total_moved"]:
        raise RuntimeError(f"改後驗證不符：紀錄表有 {logged} 列，預期 {rep['total_moved']} 列")


def _revert_state(conn: sqlite3.Connection, run_id: int) -> dict:
    """還原前（交易內、拿到寫鎖後）的狀態：各表總筆數、這次還原要動的紀錄列（尚未還原的）。"""
    tables = serial_children.discover(conn)
    return {"tables": tables, "counts": serial_children.table_counts(conn, tables),
            "pending": [r[0] for r in conn.execute(
                "SELECT id FROM serial_relink_log WHERE run_id = ? AND reverted_at IS NULL ORDER BY id", (run_id,))]}


def _verify_revert(conn: sqlite3.Connection, rep: dict, state: dict) -> None:
    """交易內讀回：各表總筆數不變；「這一次」還原的列（以還原前尚未還原的紀錄 id 為準，不混入先前已還原的列）
    確實掛回舊序號；還剩的筆數與回報一致。"""
    if rep["remaining"] != rep["not_reverted"]:
        raise RuntimeError(f"改後驗證不符：還剩 {rep['remaining']} 列未還原，回報卻是 {rep['not_reverted']} 列")
    after = serial_children.table_counts(conn, state["tables"])
    if after != state["counts"]:
        diff = {t: (state["counts"][t], after[t]) for t in after if after[t] != state["counts"][t]}
        raise RuntimeError(f"改後驗證不符：各表總筆數改前改後不一致：{diff}")
    pending = state["pending"]
    done: dict[str, int] = {}
    ok: dict[str, int] = {}
    for chunk in serial_children._chunks(pending, 500):
        ph = ",".join("?" for _ in chunk)
        for t, n in conn.execute(f"SELECT table_name, COUNT(*) FROM serial_relink_log WHERE id IN ({ph}) "
                                 "AND reverted_at IS NOT NULL GROUP BY 1", chunk):
            done[t] = done.get(t, 0) + n
            ok[t] = ok.get(t, 0) + conn.execute(
                "SELECT COUNT(*) FROM serial_relink_log l JOIN " + serial_children._q(t) + " x ON x.rowid = l.row_id "
                f"AND x.asset_serial = l.old_serial WHERE l.id IN ({ph}) AND l.table_name = ? AND l.reverted_at IS NOT NULL",
                (*chunk, t)).fetchone()[0]
    if sum(done.values()) != rep["reverted"] or len(pending) - sum(done.values()) != rep["not_reverted"]:
        raise RuntimeError(f"改後驗證不符：這次應還原 {len(pending)} 列，紀錄標成已還原 {sum(done.values())} 列，"
                           f"回報還原 {rep['reverted']} 列／未還原 {rep['not_reverted']} 列")
    for t, n in done.items():
        if ok[t] != n:
            raise RuntimeError(f"改後驗證不符：{t} 這次還原 {n} 列，讀回掛在舊序號的只有 {ok[t]} 列")


def _revert_preview(conn: sqlite3.Connection, run_id: int) -> dict | None:
    """還原預覽（只讀）：這次補搬還有幾列沒還原。查無這次紀錄（含紀錄表還不存在＝從沒補搬過）回 None；
    其他讀取錯誤（資料庫被鎖、讀不到）照常丟出——「不知道」與「沒有」要分得出來。"""
    try:
        run = conn.execute("SELECT id, run_at, reverted_at FROM serial_relink_run WHERE id = ?", (run_id,)).fetchone()
        if run is None:
            return None
        per = {t: n for t, n in conn.execute(
            "SELECT table_name, COUNT(*) FROM serial_relink_log WHERE run_id = ? AND reverted_at IS NULL GROUP BY 1", (run_id,))}
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return None
        raise
    return {"run_at": run[1], "reverted_at": run[2], "tables": per, "total": sum(per.values())}


def _ask(word: str, yes: bool, market: bool, confirm_in_window: bool) -> int | None:
    """確認關卡。回 None＝可以動手；否則回離開碼。"""
    if market:
        print("!! 現在是盤中（開盤時段）：正式服務正在寫入，這個動作會短暫持有寫鎖。")
        if not confirm_in_window:
            print("   盤中要明確同意才會動手：請加 --confirm-in-window（建議改到收盤後再做）。沒有改任何資料。")
            return RC_NEED_CONFIRM
    if yes:
        return None
    if not _is_interactive():
        print("!! 非互動執行且沒有 --yes：為安全起見不動手，沒有改任何資料。確認要做請加 --yes。")
        return RC_NEED_CONFIRM
    try:
        ans = input(f"確定要執行請輸入大寫 {word}，其他任何輸入都會取消： ").strip()
    except EOFError:
        print("\n!! 讀不到確認輸入（非互動執行）：為安全起見不動手，沒有改任何資料。確認要做請加 --yes。")
        return RC_NEED_CONFIRM
    if ans != word:
        print("已取消，沒有改任何資料。")
        return RC_FAIL
    return None


def _restore_hint(db_path) -> str:
    o = _owner_of(db_path)
    back = ""
    if o is not None and _is_posix():          # Windows 沒有 chown／chmod，不印
        q = shlex.quote(str(db_path))
        back = (f"；覆蓋後把資料庫檔的擁有者與權限改回原本的（原本是 {o.user}:{o.group}，權限 {_stat.S_IMODE(o.mode):04o}；"
                f"以下指令只適用 Linux）：chown {o.user}:{o.group} {q} && chmod {_stat.S_IMODE(o.mode):04o} {q}")
    return (f"還原方法：先停止使用這個資料庫的服務；把 {db_path} 同資料夾裡舊的 -wal 與 -shm 檔一併移走"
            f"（留著可能被套用到還原後的檔案上）；再把該備份檔複製成 {db_path}（覆蓋）{back}；最後啟動服務。")


def _backup_or_abort(db_path, label: str):
    import backup

    try:
        dest = make_backup(db_path, label)
    except BackupSpaceError as exc:
        print(f"!! 動手前的備份沒有開始，資料庫沒有改：{exc}")
        return None
    except Exception as exc:  # noqa: BLE001 - 任何備份失敗都不准往下改
        print(f"!! 動手前的備份失敗，資料庫沒有改：{type(exc).__name__}: {exc}")
        return None
    print(f"[備份] 已備份並通過 integrity_check：{dest}")
    print("       " + _restore_hint(db_path))
    print(_backup_summary(backup.get_backup_dir(Path(db_path))))
    return dest


def _post_check(conn: sqlite3.Connection, db_path) -> bool:
    row = conn.execute("PRAGMA quick_check").fetchone()
    ok = bool(row) and str(row[0]).lower() == "ok"
    print(f"[改後] 資料庫 quick_check：{row[0] if row else '（無回應）'}")
    if not ok:
        print(f"!! 資料庫自我檢查沒過（資料已提交），請用上面的備份檔還原到 {db_path}。")
    return ok


def _journal_mode(conn: sqlite3.Connection) -> str:
    row = conn.execute("PRAGMA journal_mode").fetchone()
    return str(row[0]).lower() if row else ""


def _open_ro(db_path) -> sqlite3.Connection:
    """唯讀連線（URI mode=ro）：不改檔頭、不會把資料庫切成 WAL。"""
    c = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=10, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def _print_revert_partial(conn: sqlite3.Connection, run_id: int, rep: dict) -> None:
    if rep["reverted"] == 0:
        print(f"[沒有任何一列還原成功] 補搬紀錄 #{run_id}：{rep['not_reverted']} 列全部沒還原（資料庫沒有被改）。")
    else:
        print(f"[部分完成] 補搬紀錄 #{run_id}：還原了 {rep['reverted']} 列（已寫入資料庫），還有 {rep['not_reverted']} 列沒還原。")
    print("   沒還原的原因通常是：該列現在已不在正本序號上（被別的流程改走了），或舊序號上已有同鍵的列（唯一鍵衝突）。"
          "這些列沒有被覆蓋、也沒有被刪，維持原狀。")
    rows = conn.execute("SELECT table_name, row_id, old_serial, new_serial FROM serial_relink_log "
                        "WHERE run_id = ? AND reverted_at IS NULL ORDER BY id LIMIT 20", (run_id,)).fetchall()
    for t, rid, old, new in rows:
        print(f"   {t} rowid {rid}（應回 {old}，目前記錄在 {new}）")
    if rep["not_reverted"] > len(rows):
        print(f"   …其餘 {rep['not_reverted'] - len(rows)} 列略。")
    print(f"   完整清單：SELECT * FROM serial_relink_log WHERE run_id = {run_id} AND reverted_at IS NULL;")


def _state_text(ctx: dict) -> str:
    """依目前階段照實講資料庫的狀態。"""
    if ctx["committed"]:
        return "資料已經提交（補搬／還原本身已完成）；請檢查資料庫狀態，必要時用備份還原。"
    if ctx["writing"]:
        return ("正在寫入、尚未提交：連線關閉時交易會回滾，通常資料庫維持改之前的樣子；"
                "若中斷剛好發生在提交的瞬間，請查 serial_relink_run／serial_relink_log 確認，不確定就用備份還原。")
    return "資料庫沒有被改。"


def _cli(argv: list[str]) -> int:
    """命令列入口。分階段記在 ctx，任何沒被個別處理的例外都在這裡接住：印中文、講資料庫動了沒、備份在哪，離開碼 1；
    Ctrl-C 離開碼 130（慣例：128＋SIGINT 2）。最後（成功路徑自己已印過的除外）對「已開過資料庫」補印擁有者清單。"""
    ctx = {"stage": "解析參數", "backup": None, "committed": False, "writing": False,
           "opened": False, "checklist_done": False, "db_path": None, "cmd": None}
    try:
        rc = _cli_run(argv, ctx)
    except KeyboardInterrupt:
        print(f"!! 被中斷（Ctrl-C；階段：{ctx['stage']}）。{_state_text(ctx)}")
        if ctx["backup"]:
            print(f"   這次的備份在：{ctx['backup']}")
        print("   動手前沒做完的備份已標成 .partial 半成品（見上面[殘檔]），不要拿來還原。")
        rc = RC_INTERRUPT
    except Exception as exc:  # noqa: BLE001 - 最後一道網：不讓使用者看到英文 traceback，也不讓人誤判資料庫狀態
        print(f"!! 未預期的錯誤（階段：{ctx['stage']}；{type(exc).__name__}: {exc}）。{_state_text(ctx)}")
        if ctx["backup"]:
            print(f"   這次的備份在：{ctx['backup']}")
        rc = RC_FAIL
    if ctx["opened"] and not ctx["checklist_done"] and (rc != RC_OK or ctx["cmd"] != "plan"):
        # 失敗／被中斷之前，唯讀開庫、備份（讀寫開庫）、可寫連線都已跑過，root 留下的檔一樣可能在
        if ctx["cmd"] == "plan":
            print_owner_checklist(ctx["db_path"], only_if_mismatch=True, with_backup=False, file=sys.stderr)
        else:
            print_owner_checklist(ctx["db_path"], only_if_mismatch=True)
    return rc


def _cli_run(argv: list[str], ctx: dict) -> int:
    import backup
    import db

    parsed = _parse(argv)
    if parsed is None:
        print(USAGE)
        return RC_USAGE
    cmd, run_id, yes, confirm_in_window, confirm_low_space = parsed
    ctx["cmd"] = cmd
    ctx["stage"] = "找資料庫"
    p = os.environ.get("ASSET_DB_PATH")
    db_path = Path(p) if p else db.get_db_path()
    if not db_path.is_file():              # 不要讓 sqlite 默默建一個空庫
        print(f"!! 找不到資料庫：{db_path}（用 ASSET_DB_PATH 指定）")
        return RC_FAIL
    ctx["db_path"] = db_path
    bdir = backup.get_backup_dir(db_path)
    ctx["stage"] = "擁有者偵測"
    _owner_warning(db_path, bdir, will_backup=(cmd != "plan"))
    ctx["stage"] = "唯讀開庫"
    try:                                   # 先用唯讀連線看清楚，之前不呼叫 db.get_connection（它會把資料庫切成 WAL）
        ro = _open_ro(db_path)
    except sqlite3.Error as exc:
        print(f"!! 無法以唯讀開啟資料庫 {db_path}：{exc}。沒有改任何資料。")
        return RC_FAIL
    ctx["opened"] = True
    conn = None
    try:
        ctx["stage"] = "讀 journal_mode"
        try:
            mode = _journal_mode(ro)
        except sqlite3.Error as exc:
            print(f"!! 讀不出資料庫的 journal_mode（不知道是不是 WAL；可能被鎖、不是資料庫檔或無法讀取）：{exc}。沒有改任何資料。")
            return RC_FAIL
        if mode != "wal":
            if cmd == "plan":
                print(f"[警告] 這個資料庫的 journal_mode 是 {mode}，不是 WAL：試跑複製到記憶體的期間會擋住別的連線寫入"
                      "（WAL 才不擋）；本次試跑沒有改這個資料庫的檔頭。正式服務正在寫入時請改到沒人寫的時段。", file=sys.stderr)
            else:
                print(f"!! 這個資料庫的 journal_mode 是 {mode}，不是 WAL：{cmd} 不執行（沒有改任何資料）。"
                      "接下來用的開庫函式會把資料庫切成 WAL（改檔頭、需要獨佔、執行期間擋住其他寫入），"
                      "這超出本工具的範圍，備份也還原不掉這個變更。正式庫本來就該是 WAL，請先查為什麼不是。")
                return RC_FAIL
        ctx["stage"] = "預覽（試跑複本）"
        if cmd in ("plan", "apply"):
            try:
                pre = plan_on_copy(ro)
            except sqlite3.Error as exc:
                print(f"!! 試跑失敗（資料庫被鎖、無法讀取或不是可讀的資料庫）：{type(exc).__name__}: {exc}。資料庫沒有被改。")
                return RC_FAIL
            if cmd == "plan":
                print(json.dumps(pre, ensure_ascii=False, indent=1))
                return RC_OK
            print(f"將要補搬：{pre['total_moved']} 列（候選 {pre['total_candidates']}、衝突不搬 {pre['total_conflicts']}、"
                  f"解不出正本的舊序號 {len(pre['unresolved'])} 個）")
            for t, v in pre["tables"].items():
                print(f"  {t}: 搬 {v['moved']}／衝突 {v['conflicts']}（{v['old_serials']} 個舊序號）")
            if pre["total_moved"] == 0:
                print("沒有要搬的列，不備份、不改資料。")
                return RC_OK
            word, label, expect = "APPLY", "apply", pre["total_moved"]
        else:
            try:
                pv = _revert_preview(ro, run_id)
            except sqlite3.Error as exc:
                print(f"!! 讀不到補搬紀錄（資料庫被鎖或無法讀取，不是「查無」）：{type(exc).__name__}: {exc}。沒有改任何資料，請稍後再試。")
                return RC_FAIL
            if pv is None:
                print(f"!! 查無補搬紀錄 #{run_id}，沒有改任何資料。")
                return RC_FAIL
            print(f"將要還原補搬紀錄 #{run_id}（{pv['run_at']} 做的）：還有 {pv['total']} 列沒還原"
                  + ("（這次已整個還原過）" if pv["reverted_at"] else ""))
            for t, n in pv["tables"].items():
                print(f"  {t}: {n} 列")
            if pv["total"] == 0:
                print("沒有要還原的列，不備份、不改資料。")
                return RC_OK
            word, label, expect = "REVERT", "revert", pv["total"]
        ctx["stage"] = "盤中判斷與空間檢查"
        market = _market_hours(ro)
        d, need, free = _space_status(db_path, quiet=True)
        if free is not None and free <= need:
            print(f"!! {_space_msg(d, need, free)}沒有改任何資料。")
            return RC_FAIL
        if _low_space(need, free):
            print(f"!! 備份後備份目的地只會剩約 {(free - need) / 1048576:.1f} MB，不足一份「資料庫＋-wal」（{need / 1048576:.1f} MB）。"
                  f"建議用環境變數 ASSET_BACKUP_DIR 把備份改放到別的磁區。備份目的地：{d}")
            if not confirm_low_space:
                print("   仍要在這裡備份請加 --confirm-low-space。沒有改任何資料。")
                return RC_NEED_CONFIRM
        ctx["stage"] = "確認"
        rc = _ask(word, yes, market, confirm_in_window)
        if rc is not None:
            return rc
        ro.close()
        ro = None
        ctx["stage"] = "備份"
        backup_file = _backup_or_abort(db_path, label)
        if backup_file is None:
            return RC_FAIL
        ctx["backup"] = backup_file
        ctx["stage"] = "開可寫連線"
        try:
            conn = db.get_connection(db_path)
        except Exception as exc:  # noqa: BLE001 - 備份已做完：講清楚資料庫沒動、備份在哪
            print(f"!! 備份之後開資料庫連線失敗（{type(exc).__name__}: {exc}）：資料庫沒有被改；這次的備份在：{backup_file}"
                  "（不需要時可自行移走）。請排除原因（被鎖、唯讀、磁碟錯誤、不是資料庫檔）後再試。")
            return RC_FAIL
        ctx["stage"] = "寫入（交易）"
        ctx["writing"] = True
        try:
            if cmd == "apply":
                state: dict = {}
                # 改前孤兒數在拿到寫鎖之後、交易內取，與改後驗證同一個交易（中間不會被別的連線插進來）
                rep = apply(conn, "CLI", pre=lambda c: state.update(before=orphan_counts(c)),
                            verify=lambda c, r: _verify_apply(c, r, state["before"]))
                actual = rep["total_moved"]
            else:
                state = {}
                rep = revert(conn, run_id, "CLI", pre=lambda c: state.update(_revert_state(c, run_id)),
                             verify=lambda c, r: _verify_revert(c, r, state))
                actual = rep["reverted"]
        except LockNotAcquired as exc:
            print(f"!! 拿不到資料庫寫鎖（{exc}）：還沒開始、什麼都沒改（備份已做好：{backup_file}，不需要時可自行移走）。請稍後再試。")
            return RC_FAIL
        except Exception as exc:  # noqa: BLE001 - 交易沒有提交；講清楚並回非 0
            try:
                if conn.in_transaction:
                    conn.rollback()
            except sqlite3.Error as rb_exc:
                print(f"!! 執行或改後驗證失敗（{type(exc).__name__}: {exc}），而且回滾時也出錯（{rb_exc}）：不確定資料庫是不是維持改之前的樣子，"
                      f"請用這次的備份確認或還原：{backup_file}")
                return RC_FAIL
            print(f"!! 執行或改後驗證失敗，沒有提交任何變更（資料庫維持改之前的樣子）：{type(exc).__name__}: {exc}。"
                  f"這次的備份在：{backup_file}")
            return RC_FAIL
        ctx["writing"] = False
        ctx["committed"] = not (cmd == "revert" and rep["reverted"] == 0)      # 一列都沒還原＝沒有變更，不能說成已提交
        ctx["stage"] = "提交後檢查"
        print(json.dumps(rep, ensure_ascii=False, indent=1))
        final = RC_OK
        if cmd == "apply":
            if actual != expect:
                print(f"[注意] 確認前預覽 {expect} 列，實際搬 {actual} 列（預覽到動手之間資料有變動；已照實處理，不是錯誤）。")
            print("[改後] 讀回驗證通過（各表總筆數不變、搬的筆數與紀錄表相符、孤兒列數少了剛好搬走的列數）。"
                  f"還原這次請用：python serial_relink.py revert {rep['run_id']}")
        elif rep["not_reverted"] > 0:
            _print_revert_partial(conn, run_id, rep)
            if rep["reverted"] == 0:
                print("[改後] 沒有任何一列還原成功；資料庫沒有被改。")
                final = RC_FAIL
            else:
                print(f"[改後] 已還原的 {rep['reverted']} 列讀回驗證通過（各表總筆數不變、這次還原的列確實掛回舊序號）；沒還原的列見上。"
                      f"離開碼 {RC_PARTIAL}＝部分完成，資料庫已有變動（不是「沒動」）。")
                final = RC_PARTIAL
        else:
            if actual != expect:
                print(f"[注意] 確認前預覽 {expect} 列，實際還原 {actual} 列（預覽到動手之間資料有變動；已照實處理）。")
            print("[改後] 讀回驗證通過（各表總筆數不變、這次還原的列確實掛回舊序號、剩餘筆數與回報一致）。這項沒有驗孤兒列數。")
        post_ok = _post_check(conn, db_path)
        ctx["checklist_done"] = True
        print_owner_checklist(db_path, bdir)
        return final if post_ok else RC_FAIL
    finally:
        if ro is not None:
            ro.close()
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
