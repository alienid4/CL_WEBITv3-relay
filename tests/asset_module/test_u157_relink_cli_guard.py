"""U157（2026-12-21，危險區 D4）：併檔工具 serial_relink 命令列的防護——先備份、要確認、試跑不鎖庫、改後驗證；
orphan_report 命令列唯讀開庫。

每一條都做過突變抽查（把防護拿掉，對應測試必須轉紅）：
1. 拿掉強制備份 → 「備份失敗時不動資料庫」轉紅
2. 拿掉確認參數檢查 → 「沒帶確認參數不動資料庫」轉紅
3. plan 改回在正式庫上 BEGIN IMMEDIATE → 「plan 執行期間另一條連線可以寫入」轉紅
"""
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import backup  # noqa: E402
import dyn_shell  # noqa: E402
import orphan_report  # noqa: E402
import quiet_window  # noqa: E402
import serial_children  # noqa: E402
import serial_relink  # noqa: E402
from test_u140c_serial_children import (  # noqa: E402
    CIA, SHELL, _conn, _fingerprint, _make_legacy_orphans, _seed_pair)


_REAL_MARKET_HOURS = serial_relink._market_hours          # 載入時的真函式（env fixture 會換成假的）


@pytest.fixture
def env(tmp_path, monkeypatch):
    """臨時資料庫（已併走空殼＋人工造出殘留），ASSET_DB_PATH／備份目錄都指到臨時資料夾，預設非盤中、非互動。"""
    c = _conn(tmp_path)
    _seed_pair(c)
    dyn_shell.auto_merge(c)
    _make_legacy_orphans(c)
    c.close()
    db_path = tmp_path / "t.db"
    bdir = tmp_path / "bk"
    monkeypatch.setenv("ASSET_DB_PATH", str(db_path))
    monkeypatch.setenv("ASSET_BACKUP_DIR", str(bdir))
    monkeypatch.setattr(serial_relink, "_market_hours", lambda conn: False)
    monkeypatch.setattr(serial_relink, "_is_interactive", lambda: False)
    return {"db": db_path, "bk": bdir}


def _fp(db_path):
    import db

    c = db.get_connection(db_path)
    try:
        return _fingerprint(c), serial_relink.orphan_counts(c)
    finally:
        c.close()


def _runs(db_path):
    c = sqlite3.connect(db_path)
    try:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='serial_relink_run'").fetchone():
            return 0
        return c.execute("SELECT COUNT(*) FROM serial_relink_run").fetchone()[0]
    finally:
        c.close()


# ---------------------------------------------------------------- 備份
def test_備份失敗時不動資料庫(env, monkeypatch, capsys):
    before = _fp(env["db"])

    def boom(db_path, dest):
        raise OSError("磁碟已滿（測試注入）")

    monkeypatch.setattr(backup, "snapshot", boom)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    assert "備份失敗" in capsys.readouterr().out
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0


def test_備份檔完整性沒過也不動資料庫(env, monkeypatch, capsys):
    before = _fp(env["db"])
    monkeypatch.setattr(backup, "verify_integrity", lambda f: (False, "page 3 corrupt（測試注入）"))
    assert serial_relink._cli(["apply", "--yes"]) == 1
    assert "備份失敗" in capsys.readouterr().out
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0


def test_apply帶確認_先有備份且備份是改之前的樣子(env, capsys):
    before_fp, before_orphans = _fp(env["db"])
    assert serial_relink._cli(["apply", "--yes"]) == 0
    out = capsys.readouterr().out
    files = list(env["bk"].glob("pre_relink_apply_*.db"))
    assert len(files) == 1 and str(files[0]) in out and "還原方法" in out and "integrity_check" in out
    assert backup.verify_integrity(files[0])[0]
    import db

    b = db.get_connection(files[0])
    try:
        assert serial_relink.orphan_counts(b) == before_orphans         # 備份＝改之前
        assert _fingerprint(b) == before_fp
    finally:
        b.close()
    after_fp, after_orphans = _fp(env["db"])
    assert sum(after_orphans.values()) < sum(before_orphans.values()) and _runs(env["db"]) == 1
    assert "讀回驗證通過" in out


# ---------------------------------------------------------------- 確認
def test_沒帶確認參數不動資料庫_離開碼非0(env, capsys):
    before = _fp(env["db"])
    assert serial_relink._cli(["apply"]) == 3
    assert "--yes" in capsys.readouterr().out
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0
    assert not env["bk"].exists() or not list(env["bk"].glob("*.db"))     # 沒確認也不留備份垃圾
    # revert 同樣
    assert serial_relink._cli(["revert", "1"]) != 0
    assert _fp(env["db"]) == before


def test_revert沒帶確認不動_帶了才動(env, capsys):
    assert serial_relink._cli(["apply", "--yes"]) == 0
    capsys.readouterr()
    after_apply = _fp(env["db"])
    assert serial_relink._cli(["revert", "1"]) == 3
    assert _fp(env["db"]) == after_apply
    assert serial_relink._cli(["revert", "1", "--yes"]) == 0
    assert _fp(env["db"]) != after_apply
    assert list(env["bk"].glob("pre_relink_revert_*.db"))


def test_互動輸入大寫APPLY才動手_其他輸入取消(env, monkeypatch, capsys):
    before = _fp(env["db"])
    monkeypatch.setattr(serial_relink, "_is_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "yes")
    assert serial_relink._cli(["apply"]) == 1
    assert _fp(env["db"]) == before
    monkeypatch.setattr("builtins.input", lambda prompt="": "APPLY")
    assert serial_relink._cli(["apply"]) == 0
    assert _fp(env["db"]) != before


def test_盤中沒帶confirm_in_window不動_帶了才動(env, monkeypatch, capsys):
    before = _fp(env["db"])
    monkeypatch.setattr(serial_relink, "_market_hours", lambda conn: True)
    assert serial_relink._cli(["apply", "--yes"]) == 3
    out = capsys.readouterr().out
    assert "盤中" in out and "--confirm-in-window" in out
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0
    assert serial_relink._cli(["apply", "--yes", "--confirm-in-window"]) == 0
    assert _fp(env["db"]) != before


def test_盤中判斷沿用quiet_window_判斷出錯視為盤中(env, monkeypatch):
    import db

    monkeypatch.undo()                       # 還原 fixture 的假判斷，直接測真的包裝函式
    c = db.get_connection(env["db"])
    try:
        monkeypatch.setattr(quiet_window, "is_market_hours", lambda conn: False)
        assert serial_relink._market_hours(c) is False
        monkeypatch.setattr(quiet_window, "is_market_hours", lambda conn: True)
        assert serial_relink._market_hours(c) is True

        def boom(conn):
            raise RuntimeError("設定壞了")

        monkeypatch.setattr(quiet_window, "is_market_hours", boom)
        assert serial_relink._market_hours(c) is True
    finally:
        c.close()


# ---------------------------------------------------------------- plan 不鎖庫、結果不變
def test_plan執行期間另一條連線可以寫入_不持有寫鎖(env, monkeypatch, capsys):
    """重點：plan 跑到一半，另一條連線對正式庫寫入必須成功（沒有 database is locked）。"""
    attempts = []
    orig = serial_relink.resolve_map

    def probe(conn):
        w = sqlite3.connect(env["db"], timeout=0.3)
        try:
            w.execute("CREATE TABLE IF NOT EXISTS zz_probe (x INTEGER)")
            w.execute("INSERT INTO zz_probe VALUES (1)")
            w.commit()
            attempts.append("寫入成功")
        except sqlite3.OperationalError as exc:
            attempts.append(f"失敗：{exc}")
        finally:
            w.close()
        return orig(conn)

    monkeypatch.setattr(serial_relink, "resolve_map", probe)
    assert serial_relink._cli(["plan"]) == 0
    assert attempts == ["寫入成功"], attempts


def test_plan結果與原本直接跑plan一致_且不改正式庫(env, capsys):
    import db

    before = _fp(env["db"])
    c = db.get_connection(env["db"])
    try:
        expected = serial_relink.plan(c)               # 函式層原本的 plan（跑完回滾）
    finally:
        c.close()
    assert serial_relink._cli(["plan"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got == expected and got["dry_run"] and got["run_id"] is None and got["total_moved"] > 0
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0
    assert not env["bk"].exists() or not list(env["bk"].glob("*.db"))


def test_plan在紀錄表還不存在的庫上也能跑(env, capsys):
    c = sqlite3.connect(env["db"])
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='serial_relink_run'").fetchone()
    c.close()
    assert serial_relink._cli(["plan"]) == 0
    c = sqlite3.connect(env["db"])
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='serial_relink_run'").fetchone()   # plan 沒建任何東西
    c.close()


# ---------------------------------------------------------------- 改後驗證不符 → 還原
def test_apply改後驗證不符整個回滾_離開碼非0(env, monkeypatch, capsys):
    before = _fp(env["db"])
    orig = serial_relink.orphan_counts
    calls = {"n": 0}

    def liar(conn):
        calls["n"] += 1
        r = dict(orig(conn))
        if calls["n"] == 2 and r:              # 第 2 次（改後）謊報多一列孤兒
            k = next(iter(r))
            r[k] += 1
        return r

    monkeypatch.setattr(serial_relink, "orphan_counts", liar)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    assert "沒有提交任何變更" in capsys.readouterr().out
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0         # 資料與紀錄都退回
    assert list(env["bk"].glob("pre_relink_apply_*.db"))               # 備份仍在


def test_revert改後驗證不符整個回滾(env, monkeypatch, capsys):
    assert serial_relink._cli(["apply", "--yes"]) == 0
    capsys.readouterr()
    after_apply = _fp(env["db"])

    def bad(conn, rep, state):
        raise RuntimeError("改後驗證不符（測試注入）")

    monkeypatch.setattr(serial_relink, "_verify_revert", bad)
    assert serial_relink._cli(["revert", "1", "--yes"]) == 1
    assert _fp(env["db"]) == after_apply
    c = sqlite3.connect(env["db"])
    assert c.execute("SELECT COUNT(*) FROM serial_relink_log WHERE reverted_at IS NOT NULL").fetchone()[0] == 0
    c.close()


def test_沒有東西要搬時不備份不改(env, capsys):
    assert serial_relink._cli(["apply", "--yes"]) == 0
    capsys.readouterr()
    n_backups = len(list(env["bk"].glob("*.db")))
    assert serial_relink._cli(["apply", "--yes"]) == 0       # 第二次：只剩衝突列，沒有可搬的
    assert "沒有要搬的列" in capsys.readouterr().out
    assert len(list(env["bk"].glob("*.db"))) == n_backups and _runs(env["db"]) == 1


# ---------------------------------------------------------------- 參數
@pytest.mark.parametrize("argv", [[], ["foo"], ["revert"], ["revert", "abc"], ["revert", "1", "2"], ["apply", "--bogus"],
                                  ["plan", "--yes"], ["apply", "extra"]])
def test_缺參數或未知子命令印用法_離開碼2(env, argv, capsys):
    before = _fp(env["db"])
    assert serial_relink._cli(argv) == 2
    assert "用法" in capsys.readouterr().out
    assert _fp(env["db"]) == before


def test_revert查無紀錄_不噴例外(env, capsys):
    assert serial_relink._cli(["revert", "999", "--yes"]) == 1
    assert "查無補搬紀錄" in capsys.readouterr().out


def test_找不到資料庫不會建空庫(tmp_path, monkeypatch, capsys):
    p = tmp_path / "nope.db"
    monkeypatch.setenv("ASSET_DB_PATH", str(p))
    assert serial_relink._cli(["plan"]) == 1
    assert not p.exists()


# ---------------------------------------------------------------- 函式層介面不變（呼叫端相容）
def test_函式層介面不變_apply_revert不帶verify照舊(env):
    import db

    c = db.get_connection(env["db"])
    try:
        rep = serial_relink.apply(c, "t")
        assert rep["total_moved"] > 0
        rv = serial_relink.revert(c, rep["run_id"], "t")
        assert rv["remaining"] == 0
        assert serial_relink.revert_for_shell(c, SHELL)["reverted"] == 0
    finally:
        c.close()


# ---------------------------------------------------------------- orphan_report 命令列
def test_orphan_report以唯讀開庫_寫入會被擋(env):
    c = orphan_report._open_readonly(env["db"])
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            c.execute("CREATE TABLE zz_nope (x)")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            c.execute("UPDATE hardware SET hostname = hostname")
    finally:
        c.close()


def test_orphan_report命令列走唯讀_且不改庫(env, monkeypatch, capsys):
    opened = []
    orig = orphan_report._open_readonly
    monkeypatch.setattr(orphan_report, "_open_readonly", lambda p: opened.append(p) or orig(p))
    before = _fp(env["db"])
    assert orphan_report._cli([]) == 0
    assert opened == [env["db"]] and "子表掛已併走序號" in capsys.readouterr().out
    assert _fp(env["db"]) == before


def test_orphan_report的out漏給資料夾印用法(env, tmp_path, capsys):
    assert orphan_report._cli(["--out"]) == 2
    assert "用法" in capsys.readouterr().out
    assert orphan_report._cli(["--out", "--x"]) == 2
    assert orphan_report._cli(["--bogus"]) == 2
    out = tmp_path / "csvs"
    assert orphan_report._cli(["--out", str(out)]) == 0
    assert len(list(out.glob("*.csv"))) == 4


def test_orphan_report資料庫不存在不建空庫(tmp_path, monkeypatch, capsys):
    p = tmp_path / "nope.db"
    monkeypatch.setenv("ASSET_DB_PATH", str(p))
    assert orphan_report._cli([]) == 1
    assert not p.exists()


# ====================================================================== R1 補單（獨立審查後補）
def test_EOF不算同意_不動資料庫(env, monkeypatch, capsys):
    before = _fp(env["db"])
    monkeypatch.setattr(serial_relink, "_is_interactive", lambda: True)

    def eof(prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    assert serial_relink._cli(["apply"]) == 3
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0
    assert not env["bk"].exists() or not list(env["bk"].glob("*.db"))


def test_還原做兩次_第二次不備份離開碼0(env, capsys):
    assert serial_relink._cli(["apply", "--yes"]) == 0
    assert serial_relink._cli(["revert", "1", "--yes"]) == 0
    capsys.readouterr()
    n = len(list(env["bk"].glob("*.db")))
    fp = _fp(env["db"])
    assert serial_relink._cli(["revert", "1", "--yes"]) == 0
    assert "沒有要還原的列" in capsys.readouterr().out
    assert len(list(env["bk"].glob("*.db"))) == n and _fp(env["db"]) == fp


def test_空間不足時不備份不改庫_訊息講清楚(env, monkeypatch, capsys):
    before = _fp(env["db"])
    Usage = type("U", (), {})

    def tiny(path):
        u = Usage()
        u.total, u.used, u.free = 100, 99, 1
        return u

    monkeypatch.setattr(serial_relink.shutil, "disk_usage", tiny)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "剩餘空間不夠" in out and "ASSET_BACKUP_DIR" in out and str(env["bk"]) in out and "MB" in out
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0
    assert not env["bk"].exists() or not list(env["bk"].glob("*.db"))


def test_讀不到空間時警告後照常備份(env, monkeypatch, capsys):
    def nope(path):
        raise OSError("讀不到（測試注入）")

    monkeypatch.setattr(serial_relink.shutil, "disk_usage", nope)
    assert serial_relink._cli(["apply", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "讀不到備份目的地的剩餘空間" in out
    assert list(env["bk"].glob("pre_relink_apply_*.db"))


def test_備份失敗訊息含殘檔完整路徑_改名不刪_重試會提醒(env, monkeypatch, capsys):
    real = backup.snapshot

    def half(db_path, dest):
        Path(dest).write_bytes(b"x" * 2048)          # 留下半成品
        raise OSError("磁碟已滿（測試注入）")

    monkeypatch.setattr(backup, "snapshot", half)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    parts = list(env["bk"].glob("pre_relink_apply_*.db.partial"))
    assert len(parts) == 1 and str(parts[0]) in out and "半成品" in out and "自行移走" in out
    assert parts[0].stat().st_size == 2048                   # 沒刪、內容原樣
    assert not list(env["bk"].glob("*.db"))
    monkeypatch.setattr(backup, "snapshot", real)           # 重試：提醒還有半成品
    assert serial_relink._cli(["apply", "--yes"]) == 0
    out = capsys.readouterr().out
    assert str(parts[0]) in out and "之前失敗留下的半成品" in out and parts[0].exists()


def test_備份成功印出既有備份份數與提醒(env, capsys):
    assert serial_relink._cli(["apply", "--yes"]) == 0
    capsys.readouterr()
    assert serial_relink._cli(["revert", "1", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "pre_relink_* 備份 2 份" in out and "不會自動清" in out and "擠掉" in out
    assert "-wal" in out and "-shm" in out and "停止使用" in out          # 還原方法補了 -wal／-shm


def test_改前孤兒數在交易內取_備份完成後到拿到寫鎖之前有人新增孤兒列仍成功(env, monkeypatch, capsys):
    """審查 M-2（R2 修假綠）：干擾插在「備份完成之後、拿到寫鎖之前」（包住 _begin）。
    把「改前孤兒數」搬回交易外（_begin 之前）取，這條一定紅。"""
    orig_begin = serial_relink._begin
    fired = []

    def interfere_then_begin(conn):
        if fired or not list(env["bk"].glob("pre_relink_apply_*.db")):      # 只在備份完成後、真正的交易之前干擾一次（試跑的複本不算）
            return orig_begin(conn)
        w = sqlite3.connect(env["db"], timeout=5)
        n = w.execute("UPDATE zz_new_child SET asset_serial = ? WHERE rowid = (SELECT MIN(rowid) FROM zz_new_child "
                      "WHERE asset_serial = ?)", (SHELL, CIA)).rowcount
        w.commit()
        w.close()
        assert n == 1
        fired.append(1)
        return orig_begin(conn)

    monkeypatch.setattr(serial_relink, "_begin", interfere_then_begin)
    import db

    c = db.get_connection(env["db"])
    before_total = sum(serial_relink.orphan_counts(c).values())
    c.close()
    assert serial_relink._cli(["apply", "--yes"]) == 0
    out = capsys.readouterr().out
    assert fired and "沒有提交任何變更" not in out and "讀回驗證通過" in out
    assert "確認前預覽 4 列，實際搬 5 列" in out            # 預覽與實際不一致時照實講兩個數字
    c = db.get_connection(env["db"])
    try:
        assert sum(serial_relink.orphan_counts(c).values()) == before_total + 1 - 5     # 多出的一列也被搬了
    finally:
        c.close()


def test_拿不到寫鎖訊息講還沒開始(env, monkeypatch, capsys):
    import db

    orig = db.get_connection

    def quick(path=None):
        c = orig(path)
        c.execute("PRAGMA busy_timeout = 100")
        return c

    monkeypatch.setattr(db, "get_connection", quick)
    before = _fp(env["db"])
    holder = sqlite3.connect(env["db"], timeout=1)
    holder.execute("BEGIN IMMEDIATE")
    try:
        assert serial_relink._cli(["apply", "--yes"]) == 1
    finally:
        holder.rollback()
        holder.close()
    out = capsys.readouterr().out
    assert "還沒開始、什麼都沒改" in out and "沒有提交任何變更" not in out
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0


def test_還原成功訊息不宣稱驗了孤兒數(env, capsys):
    assert serial_relink._cli(["apply", "--yes"]) == 0
    capsys.readouterr()
    assert serial_relink._cli(["revert", "1", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "這項沒有驗孤兒列數" in out and "孤兒列數少了" not in out


def test_還原預覽_查無與讀不到要分開講(env, monkeypatch, capsys):
    import db

    c = db.get_connection(env["db"])
    try:                                        # 紀錄表還不存在＝查無
        assert serial_relink._revert_preview(c, 1) is None

        class Locked:
            def execute(self, *a, **k):
                raise sqlite3.OperationalError("database is locked")

        with pytest.raises(sqlite3.OperationalError):
            serial_relink._revert_preview(Locked(), 1)
    finally:
        c.close()
    assert serial_relink._cli(["revert", "999", "--yes"]) == 1
    assert "查無補搬紀錄" in capsys.readouterr().out

    def locked(conn, run_id):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(serial_relink, "_revert_preview", locked)
    assert serial_relink._cli(["revert", "1", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "不是「查無」" in out and "查無補搬紀錄" not in out


def test_run_id是上標數字這類字元印用法不噴例外(env, capsys):
    assert serial_relink._cli(["revert", "²"]) == 2
    assert "用法" in capsys.readouterr().out


def test_orphan_report遇到不是資料庫的檔_中文訊息離開碼非0(tmp_path, monkeypatch, capsys):
    p = tmp_path / "fake.db"
    p.write_bytes(b"this is not a sqlite database at all" * 100)
    monkeypatch.setenv("ASSET_DB_PATH", str(p))
    assert orphan_report._cli([]) == 1
    out = capsys.readouterr().out
    assert "不是可讀的資料庫" in out and "Traceback" not in out


# ====================================================================== R2 補單（Antigravity 檢核後補）
def _to_delete_mode(db_path):
    c = sqlite3.connect(db_path)
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert c.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    c.close()
    for suffix in ("-wal", "-shm"):
        assert not Path(str(db_path) + suffix).exists()


def _hdr(db_path):
    """SQLite 檔頭第 18、19 byte：1＝rollback journal（非 WAL），2＝WAL。"""
    return Path(db_path).read_bytes()[18:20]


def test_真的非WAL庫_plan不改檔頭只印警告(env, capsys):
    _to_delete_mode(env["db"])
    assert _hdr(env["db"]) == b"\x01\x01"
    before = _fp_ro(env["db"])
    assert serial_relink._cli(["plan"]) == 0
    cap = capsys.readouterr()
    assert "不是 WAL" in cap.err and "沒有改這個資料庫的檔頭" in cap.err      # 警告走 stderr
    assert json.loads(cap.out)["total_moved"] > 0                        # stdout 仍是純 JSON，程式讀得動
    assert _hdr(env["db"]) == b"\x01\x01"                                # 檔頭沒被切成 WAL
    assert _fp_ro(env["db"]) == before


def _fp_ro(db_path):
    c = orphan_report._open_readonly(db_path)
    try:
        return _fingerprint(c), serial_relink.orphan_counts(c)
    finally:
        c.close()


@pytest.mark.parametrize("argv", [["apply", "--yes"], ["revert", "1", "--yes"]])
def test_真的非WAL庫_apply與revert拒絕且檔頭不變(env, argv, capsys):
    _to_delete_mode(env["db"])
    before = _fp_ro(env["db"])
    assert serial_relink._cli(argv) == 1
    out = capsys.readouterr().out
    assert "不是 WAL" in out and "不執行" in out and "切成 WAL" in out
    assert _hdr(env["db"]) == b"\x01\x01"
    assert _fp_ro(env["db"]) == before
    assert not env["bk"].exists() or not list(env["bk"].glob("*.db"))


def _fake_usage(table, calls):
    """依「被問的路徑」回不同的剩餘空間：table＝[(路徑前綴, free)]，最長前綴優先。"""
    def du(path):
        calls.append(Path(path))
        best = None
        for prefix, free in table:
            try:
                Path(path).resolve().relative_to(Path(prefix).resolve())
            except ValueError:
                continue
            if best is None or len(str(prefix)) > len(str(best[0])):
                best = (prefix, free)
        if best is None:
            raise OSError("不認得的路徑（測試）")
        u = type("U", (), {})()
        u.total, u.used, u.free = 10 ** 12, 0, best[1]
        return u
    return du


def test_空間檢查看的是備份目的地_不是資料庫所在目錄_且多層不存在的資料夾也讀得到(env, tmp_path, monkeypatch, capsys):
    root = tmp_path / "bkroot"
    root.mkdir()
    deep = root / "a" / "b" / "c"                        # 多層、還不存在
    monkeypatch.setenv("ASSET_BACKUP_DIR", str(deep))
    calls = []
    big = 10 ** 11
    # 資料庫所在目錄（tmp_path）給很小、備份目的地所在磁區（bkroot）給很大 → 應該通過
    monkeypatch.setattr(serial_relink.shutil, "disk_usage", _fake_usage([(tmp_path, 1), (root, big)], calls))
    assert serial_relink._cli(["apply", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "讀不到備份目的地" not in out and list(deep.glob("pre_relink_apply_*.db"))
    assert calls and all(c.resolve() == root.resolve() for c in calls)      # 問的是備份目的地最近的既有上層
    # 反過來：備份目的地很小、資料庫目錄很大 → 必須被擋
    monkeypatch.setenv("ASSET_BACKUP_DIR", str(root / "x" / "y"))
    monkeypatch.setattr(serial_relink.shutil, "disk_usage", _fake_usage([(tmp_path, big), (root, 1)], []))
    assert serial_relink._cli(["revert", "1", "--yes"]) == 1
    assert "剩餘空間不夠" in capsys.readouterr().out


def test_空間要把wal算進去_剩餘空間介於只有主檔與主檔加wal之間就被擋(env, tmp_path, monkeypatch, capsys):
    w = sqlite3.connect(env["db"])
    w.execute("PRAGMA wal_autocheckpoint = 0")
    w.execute("CREATE TABLE zz_wal_filler (x TEXT)")
    w.executemany("INSERT INTO zz_wal_filler VALUES (?)", [("y" * 500,) for _ in range(3000)])
    w.commit()
    try:
        main = Path(env["db"]).stat().st_size
        wal = Path(str(env["db"]) + "-wal").stat().st_size
        assert wal > 100_000
        free = main + wal // 2                          # 夠放主檔、不夠放主檔＋wal
        monkeypatch.setattr(serial_relink.shutil, "disk_usage", _fake_usage([(tmp_path, free)], []))
        before = _fp_ro(env["db"])
        assert serial_relink._cli(["apply", "--yes"]) == 1
        assert "剩餘空間不夠" in capsys.readouterr().out
        assert _fp_ro(env["db"]) == before and not env["bk"].exists()
    finally:
        w.close()


def test_備份後剩餘空間不足一份_要另外帶confirm_low_space(env, tmp_path, monkeypatch, capsys):
    need = serial_relink._db_files_size(env["db"])
    free = need + need // 2                              # 備份得下，但備份後只剩半份
    monkeypatch.setattr(serial_relink.shutil, "disk_usage", _fake_usage([(tmp_path, free)], []))
    before = _fp(env["db"])
    assert serial_relink._cli(["apply", "--yes"]) == 3
    out = capsys.readouterr().out
    assert "--confirm-low-space" in out and "ASSET_BACKUP_DIR" in out
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0
    assert not env["bk"].exists() or not list(env["bk"].glob("*.db"))
    assert serial_relink._cli(["apply", "--yes", "--confirm-low-space"]) == 0     # 帶了才動
    assert _fp(env["db"]) != before
    # 空間夠（至少兩份）就不用另外確認
    monkeypatch.setattr(serial_relink.shutil, "disk_usage", _fake_usage([(tmp_path, need * 3)], []))
    assert serial_relink._cli(["revert", "1", "--yes"]) == 0


# ---------------------------------------------------------------- 半成品
def _snapshot_leaves_file_then_fails(db_path, dest):
    Path(dest).write_bytes(b"x" * 1024)
    raise OSError("磁碟已滿（測試注入）")


def test_完整性失敗也標成半成品(env, monkeypatch, capsys):
    before = _fp(env["db"])
    monkeypatch.setattr(backup, "verify_integrity", lambda f: (False, "page 3 corrupt（測試注入）"))
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    assert list(env["bk"].glob("pre_relink_apply_*.db.partial")) and not list(env["bk"].glob("pre_relink_apply_*.db"))
    assert "半成品" in out and _fp(env["db"]) == before


def test_partial已存在時不覆蓋_兩份都在(tmp_path, capsys):
    d = tmp_path
    dest = d / "pre_relink_apply_20260101_000000.db"
    first = Path(str(dest) + ".partial")
    first.write_bytes(b"AAAA")
    dest.write_bytes(b"BBBBBB")
    serial_relink._mark_partial(dest)
    assert first.read_bytes() == b"AAAA"                                  # 前一份沒被蓋掉
    second = Path(str(dest) + ".partial.2")
    assert second.read_bytes() == b"BBBBBB" and not dest.exists()
    dest.write_bytes(b"CC")
    serial_relink._mark_partial(dest)
    assert Path(str(dest) + ".partial.3").read_bytes() == b"CC" and first.exists() and second.exists()


def test_選備份檔名會避開已存在的partial與bad(tmp_path):
    d = tmp_path
    base = d / "pre_relink_apply_20260101_000000.db"
    Path(str(base) + ".partial").write_bytes(b"a")
    assert serial_relink._pick_backup_name(d, "apply", "20260101_000000").name == "pre_relink_apply_20260101_000000_2.db"
    Path(str(d / "pre_relink_apply_20260101_000000_2.db") + ".bad").write_bytes(b"a")
    assert serial_relink._pick_backup_name(d, "apply", "20260101_000000").name == "pre_relink_apply_20260101_000000_3.db"


def test_改名失敗時訊息照實_留標記檔_不被算成正常備份(env, monkeypatch, capsys):
    monkeypatch.setattr(backup, "snapshot", _snapshot_leaves_file_then_fails)

    def no_rename(self, target):
        raise PermissionError("不給改名（測試注入）")

    monkeypatch.setattr(Path, "rename", no_rename)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    bad = list(env["bk"].glob("pre_relink_apply_*.db"))
    assert len(bad) == 1 and "改名失敗" in out and str(bad[0]) in out and "不要拿它來還原" in out
    assert Path(str(bad[0]) + ".bad").exists()
    assert "備份 0 份" in serial_relink._backup_summary(env["bk"])        # 不算正常備份
    assert serial_relink._bad_backups(env["bk"]) == [bad[0]]


def test_備份函式因目的檔已存在而失敗_不可動那個既有檔(env, monkeypatch, capsys):
    made = []

    def someone_elses(db_path, dest):
        Path(dest).write_bytes("別人的檔".encode())
        made.append(Path(dest))
        raise FileExistsError("備份目標已存在，不覆蓋（測試注入）")

    monkeypatch.setattr(backup, "snapshot", someone_elses)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    assert made[0].read_bytes() == "別人的檔".encode() and not list(env["bk"].glob("*.partial*"))


# ---------------------------------------------------------------- 擁有者與權限
def _fake_owner(monkeypatch, db_path, uid=424242, gid=424243, user="svcuser", group="svcgrp", mode=0o100640):
    real = serial_relink._owner_of

    def fake(path):
        if str(path) == str(db_path):
            return serial_relink.Owner(uid, gid, mode, user, group)
        return real(path)

    monkeypatch.setattr(serial_relink, "_owner_of", fake)


def test_執行者不是資料庫擁有者_開頭印醒目提醒(env, monkeypatch, capsys):
    _fake_owner(monkeypatch, env["db"])
    monkeypatch.setattr(serial_relink, "_euid", lambda: 0)
    assert serial_relink._cli(["plan"]) == 0
    cap = capsys.readouterr()
    out = cap.err                                                          # 試跑的提醒走 stderr，stdout 留給 JSON
    assert "不是資料庫檔的擁有者（svcuser:svcgrp）" in out and "ls -l" in out and str(env["db"]) in out
    assert "-wal" in out and "-shm" in out and "改回 svcuser:svcgrp" in out
    assert "新建的備份目錄" not in out and "試跑不會建立備份" in out        # 試跑不備份，不能講備份
    assert json.loads(cap.out)["dry_run"] is True                          # stdout 純 JSON
    assert serial_relink._cli(["apply", "--yes"]) == 0                     # 真的會備份的子命令：講新建的備份目錄、印在 stdout
    assert "新建的備份目錄、備份檔" in capsys.readouterr().out
    monkeypatch.setattr(serial_relink, "_euid", lambda: 424242)           # 同一個擁有者：不提醒
    assert serial_relink._cli(["plan"]) == 0
    cap = capsys.readouterr()
    assert "不是資料庫檔的擁有者" not in cap.out + cap.err
    monkeypatch.setattr(serial_relink, "_euid", lambda: None)             # Windows：略過
    assert serial_relink._cli(["plan"]) == 0
    cap = capsys.readouterr()
    assert "不是資料庫檔的擁有者" not in cap.out + cap.err


def test_還原提示含原擁有者與權限_結束印請檢查清單(env, monkeypatch, capsys):
    _fake_owner(monkeypatch, env["db"])
    monkeypatch.setattr(serial_relink, "_euid", lambda: 424242)
    monkeypatch.setattr(serial_relink, "_is_posix", lambda: True)
    assert serial_relink._cli(["apply", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "chown svcuser:svcgrp" in out and "chmod 0640" in out and "-wal" in out
    assert "[請檢查]" in out and "擁有者應為 svcuser:svcgrp" in out and out.rindex("[請檢查]") > out.index("quick_check")
    assert serial_relink._cli(["revert", "1", "--yes"]) == 0
    assert "[請檢查]" in capsys.readouterr().out


def test_自己新建的備份目錄與備份檔會chown成資料庫的擁有者_不碰wal與shm(env, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(os, "chown", lambda path, uid, gid: calls.append((str(path), uid, gid)), raising=False)
    _fake_owner(monkeypatch, env["db"])
    monkeypatch.setattr(serial_relink, "_euid", lambda: 0)
    assert not env["bk"].exists()
    assert serial_relink._cli(["apply", "--yes"]) == 0
    paths = [c[0] for c in calls]
    assert str(env["bk"]) in paths                                         # 新建的備份目錄
    assert any(p.endswith(".db") and "pre_relink_apply_" in p for p in paths)   # 備份檔
    assert all((c[1], c[2]) == (424242, 424243) for c in calls)
    assert not any(p.endswith(("-wal", "-shm")) or p == str(env["db"]) for p in paths)


def test_chown失敗只提醒不中止(env, monkeypatch, capsys):
    def deny(path, uid, gid):
        raise PermissionError("Operation not permitted（測試注入）")

    monkeypatch.setattr(os, "chown", deny, raising=False)
    _fake_owner(monkeypatch, env["db"])
    assert serial_relink._cli(["apply", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "chown 失敗" in out and "自行改成 svcuser:svcgrp" in out and list(env["bk"].glob("pre_relink_apply_*.db"))


def test_orphan_report以root之類非擁有者執行後印請檢查清單(env, monkeypatch, capsys):
    _fake_owner(monkeypatch, env["db"])
    monkeypatch.setattr(serial_relink, "_euid", lambda: 0)
    assert orphan_report._cli([]) == 0
    assert "[請檢查]" in capsys.readouterr().out
    monkeypatch.setattr(serial_relink, "_euid", lambda: 424242)
    assert orphan_report._cli([]) == 0
    assert "[請檢查]" not in capsys.readouterr().out


# ---------------------------------------------------------------- 還原後驗證
def test_還原驗證不混算先前已還原的列_這次的列沒真的掛回去必須失敗回滾(env, monkeypatch, capsys):
    """檢核舉的例子：同一個 run_id 先前已被別的流程還原過同一張表的列；這次還原的那一列其實沒掛回去，
    舊做法（數整張表所有已還原的列）會因為先前那列而誤判通過。"""
    assert serial_relink._cli(["apply", "--yes"]) == 0
    capsys.readouterr()
    c = sqlite3.connect(env["db"])
    cur = c.execute("INSERT INTO zz_new_child (asset_serial, note) VALUES (?, ?)", (SHELL, "先前被別的流程還原過"))
    c.execute("INSERT INTO serial_relink_log (run_id, table_name, row_id, old_serial, new_serial, reverted_at) "
              "VALUES (1, 'zz_new_child', ?, ?, ?, '2026-01-01 00:00:00')", (cur.lastrowid, SHELL, CIA))
    c.commit()
    c.close()
    orig = serial_children.move_rows

    def liar_for_zz(conn, table, rowids, old, new):
        if table == "zz_new_child":
            return len(rowids), []                       # 謊報搬了、其實沒搬
        return orig(conn, table, rowids, old, new)

    monkeypatch.setattr(serial_children, "move_rows", liar_for_zz)
    c = sqlite3.connect(env["db"])
    before = c.execute("SELECT id, reverted_at FROM serial_relink_log ORDER BY id").fetchall()
    c.close()
    assert serial_relink._cli(["revert", "1", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "沒有提交任何變更" in out and "zz_new_child 這次還原 1 列，讀回掛在舊序號的只有 0 列" in out
    c = sqlite3.connect(env["db"])
    assert c.execute("SELECT id, reverted_at FROM serial_relink_log ORDER BY id").fetchall() == before      # 紀錄也退回
    c.close()


def test_還原驗證各表總筆數改變就失敗(env, monkeypatch, capsys):
    assert serial_relink._cli(["apply", "--yes"]) == 0
    capsys.readouterr()
    orig = serial_children.move_rows

    def eat_a_row(conn, table, rowids, old, new):
        r = orig(conn, table, rowids, old, new)
        conn.execute(f"DELETE FROM {serial_children._q(table)} WHERE rowid = ?", (rowids[0],))     # 偷刪一列
        return r

    monkeypatch.setattr(serial_children, "move_rows", eat_a_row)
    before = _fp(env["db"])
    assert serial_relink._cli(["revert", "1", "--yes"]) == 1
    assert "總筆數" in capsys.readouterr().out and _fp(env["db"]) == before


def test_還原有衝突未還原_照實講_離開碼4_不說資料有變動不是錯誤(env, capsys):
    assert serial_relink._cli(["apply", "--yes"]) == 0
    capsys.readouterr()
    c = sqlite3.connect(env["db"])
    lid, t, rid = c.execute("SELECT id, table_name, row_id FROM serial_relink_log WHERE run_id = 1 ORDER BY id LIMIT 1").fetchone()
    c.execute(f'UPDATE "{t}" SET asset_serial = ? WHERE rowid = ?', ("ZZ-被別人改走了", rid))     # 這列不在正本了 → 還原不了
    c.commit()
    c.close()
    assert serial_relink._cli(["revert", "1", "--yes"]) == serial_relink.RC_PARTIAL == 4
    out = capsys.readouterr().out
    assert "[部分完成]" in out and "還原了 3 列" in out and "還有 1 列沒還原" in out and f"{t} rowid {rid}" in out
    assert "資料庫已有變動（不是「沒動」）" in out
    assert "唯一鍵衝突" in out and "SELECT * FROM serial_relink_log" in out
    assert "不是錯誤" not in out and "讀回驗證通過（各表總筆數不變、這次還原的列確實掛回舊序號、剩餘" not in out
    c = sqlite3.connect(env["db"])
    assert c.execute(f'SELECT asset_serial FROM "{t}" WHERE rowid = ?', (rid,)).fetchone()[0] == "ZZ-被別人改走了"    # 沒被動
    c.close()


def test_其他操作錯誤不說成拿不到寫鎖(env, monkeypatch, capsys):
    orig = serial_relink._begin

    # 直接測 _begin 對不同訊息的分類
    class FakeConn:
        in_transaction = False

        def __init__(self, msg):
            self.msg = msg

        def execute(self, sql):
            raise sqlite3.OperationalError(self.msg)

    with pytest.raises(serial_relink.LockNotAcquired):
        orig(FakeConn("database is locked"))
    with pytest.raises(serial_relink.LockNotAcquired):
        orig(FakeConn("database table is busy"))
    with pytest.raises(sqlite3.OperationalError) as ei:
        orig(FakeConn("attempt to write a readonly database"))
    assert not isinstance(ei.value, serial_relink.LockNotAcquired)


def test_備份空間不足訊息不露出英文類別名(env, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(serial_relink.shutil, "disk_usage", _fake_usage([(tmp_path, 1)], []))
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "BackupSpaceError" not in out and "剩餘空間不夠" in out
    with pytest.raises(serial_relink.BackupSpaceError):                 # 備份函式本身仍會擋
        serial_relink.make_backup(env["db"], "apply")


def test_plan的複本開了外鍵(env, monkeypatch):
    seen = []
    orig = serial_relink.plan

    def spy(mem):
        seen.append(mem.execute("PRAGMA foreign_keys").fetchone()[0])
        return orig(mem)

    monkeypatch.setattr(serial_relink, "plan", spy)
    assert serial_relink._cli(["plan"]) == 0
    assert seen == [1]


def test_orphan_report資料庫被鎖時訊息照實(env, monkeypatch, capsys):
    def locked(conn):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(orphan_report, "all_orphans", locked)
    assert orphan_report._cli([]) == 1
    out = capsys.readouterr().out
    assert "被鎖住" in out and "不是可讀的資料庫" not in out


# ====================================================================== R3 補單（全部失敗路徑盤點後補；都從命令列入口走）
def _no_traceback(text: str) -> None:
    assert "Traceback" not in text and 'File "' not in text


def test_備份那一步才空間不足_預檢夠_備份時不夠_訊息中文不露類別名(env, monkeypatch, capsys):
    """_cli 的預檢放行（空間夠），真正備份（make_backup）時才不夠：走 _backup_or_abort 的 BackupSpaceError 分支。"""
    before = _fp(env["db"])
    real = serial_relink._space_status
    calls = []

    def status(db_path, quiet=False):
        d, need, free = real(db_path, quiet=True)
        calls.append(quiet)
        return (d, need, free if quiet else 1)           # quiet=True 是預檢（夠）；False 是備份當下（不夠）

    monkeypatch.setattr(serial_relink, "_space_status", status)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    assert calls == [True, False]                                    # 兩關都走到
    assert "備份沒有開始" in out and "剩餘空間不夠" in out and "ASSET_BACKUP_DIR" in out
    assert "BackupSpaceError" not in out and "沒有改" in out
    _no_traceback(out)
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0
    assert not env["bk"].exists() or not list(env["bk"].glob("*.db"))


def test_備份目的地本來就存在時不對那個資料夾chown_只chown新備份檔(env, monkeypatch, capsys):
    env["bk"].mkdir()                                     # 既有的備份資料夾（可能是別人的）
    calls = []
    monkeypatch.setattr(os, "chown", lambda path, uid, gid: calls.append(str(path)), raising=False)
    _fake_owner(monkeypatch, env["db"])
    assert serial_relink._cli(["apply", "--yes"]) == 0
    assert str(env["bk"]) not in calls                    # 既有資料夾不碰
    assert any(p.endswith(".db") and "pre_relink_apply_" in p for p in calls)        # 新備份檔照樣 chown


def test_非鎖操作錯誤走完整流程_中文_無英文堆疊_不說成拿不到寫鎖(env, monkeypatch, capsys):
    orig = serial_relink._begin
    before = _fp(env["db"])

    def readonly_begin(conn):
        if list(env["bk"].glob("pre_relink_apply_*.db")):         # 只在備份完成後、真正的交易才失敗（試跑複本不算）
            raise sqlite3.OperationalError("attempt to write a readonly database")
        return orig(conn)

    monkeypatch.setattr(serial_relink, "_begin", readonly_begin)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    cap = capsys.readouterr()
    out = cap.out + cap.err
    _no_traceback(out)
    assert "readonly" in out and "拿不到資料庫寫鎖" not in out and "沒有提交任何變更" in out
    assert str(next(env["bk"].glob("pre_relink_apply_*.db"))) in out            # 備份在哪也講
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0


def test_備份之後開可寫連線失敗_講資料庫沒動_備份在哪(env, monkeypatch, capsys):
    import db

    before = _fp(env["db"])

    def locked(path=None):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "get_connection", locked)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    _no_traceback(out)
    bk = list(env["bk"].glob("pre_relink_apply_*.db"))
    assert len(bk) == 1 and str(bk[0]) in out and "資料庫沒有被改" in out and "備份之後開資料庫連線失敗" in out
    monkeypatch.undo()
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0


def test_試跑餵不是資料庫的檔_中文訊息_不印不是WAL(tmp_path, monkeypatch, capsys):
    p = tmp_path / "fake.db"
    p.write_bytes(b"this is not a sqlite database at all" * 200)
    monkeypatch.setenv("ASSET_DB_PATH", str(p))
    monkeypatch.setenv("ASSET_BACKUP_DIR", str(tmp_path / "bk"))
    for argv in (["plan"], ["apply", "--yes"], ["revert", "1", "--yes"]):
        assert serial_relink._cli(argv) == 1
        cap = capsys.readouterr()
        text = cap.out + cap.err
        _no_traceback(text)
        assert "讀不出資料庫的 journal_mode" in text and "journal_mode 是" not in text and "沒有改任何資料" in text
    assert not (tmp_path / "bk").exists()


@pytest.mark.parametrize("argv", [["plan"], ["apply", "--yes"]])
def test_試跑複本時資料庫被鎖或讀不到_中文離開碼1(env, monkeypatch, argv, capsys):
    before = _fp(env["db"])

    def boom(conn):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(serial_relink, "plan_on_copy", boom)
    assert serial_relink._cli(argv) == 1
    out = capsys.readouterr().out
    _no_traceback(out)
    assert "試跑失敗" in out and "資料庫沒有被改" in out
    assert _fp(env["db"]) == before and not env["bk"].exists()


def test_唯讀開庫失敗_中文離開碼1(env, monkeypatch, capsys):
    def nope(db_path):
        raise sqlite3.OperationalError("unable to open database file")

    monkeypatch.setattr(serial_relink, "_open_ro", nope)
    assert serial_relink._cli(["plan"]) == 1
    out = capsys.readouterr().out
    _no_traceback(out)
    assert "無法以唯讀開啟資料庫" in out and "沒有改任何資料" in out


def test_只剩bad標記檔而它標的備份已不在_套用照常成功並提示(env, capsys):
    env["bk"].mkdir()
    stale = env["bk"] / "pre_relink_apply_20200101_000000.db.bad"
    stale.write_text("標記", encoding="utf-8")
    assert serial_relink._cli(["apply", "--yes"]) == 0
    out = capsys.readouterr().out
    assert "標記檔還在、但它標的備份檔已經不在" in out and str(stale) in out and "可自行移走這個標記檔" in out
    new = [p.name for p in env["bk"].glob("pre_relink_apply_*.db")]      # 不比年份（跨年不可紅）
    assert stale.exists() and len(new) == 1 and new[0] != stale.stem      # 標記檔沒被刪、新備份成功
    assert "備份 1 份" in out
    assert serial_relink._cli(["revert", "1", "--yes"]) == 0                          # 之後每次都照常


def test_改名失敗訊息提醒連同bad標記檔一起移走(env, monkeypatch, capsys):
    monkeypatch.setattr(backup, "snapshot", _snapshot_leaves_file_then_fails)

    def no_rename(self, target):
        raise PermissionError("不給改名（測試注入）")

    monkeypatch.setattr(Path, "rename", no_rename)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    assert "連同 .bad 標記檔一起移走" in capsys.readouterr().out


def test_備份目錄清單遇到檔案剛好不見不會失敗(tmp_path):
    assert serial_relink._safe_size(tmp_path / "不存在") is None
    assert serial_relink._mb(tmp_path / "不存在") == "大小讀不到"
    (tmp_path / "pre_relink_apply_20200101_000000.db.bad").write_text("x")           # 只剩標記
    assert serial_relink._bad_backups(tmp_path) == []                                   # 本體不在 → 不算壞備份
    assert [m.name for m in serial_relink._stale_markers(tmp_path)] == ["pre_relink_apply_20200101_000000.db.bad"]
    assert "備份 0 份" in serial_relink._backup_summary(tmp_path)


def test_建備份資料夾失敗_備份失敗訊息_資料庫沒動(env, tmp_path, monkeypatch, capsys):
    blocker = tmp_path / "是個檔案.txt"
    blocker.write_text("x")
    monkeypatch.setenv("ASSET_BACKUP_DIR", str(blocker / "sub"))
    before = _fp(env["db"])
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    _no_traceback(out)
    assert "備份" in out and "資料庫沒有改" in out
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0


def test_備份驗證本身出錯_也標成半成品(env, monkeypatch, capsys):
    def explode(f):
        raise RuntimeError("驗證程式自己壞了（測試注入）")

    monkeypatch.setattr(backup, "verify_integrity", explode)
    before = _fp(env["db"])
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    _no_traceback(out)
    assert list(env["bk"].glob("pre_relink_apply_*.db.partial")) and not list(env["bk"].glob("pre_relink_apply_*.db"))
    assert _fp(env["db"]) == before


def test_提交後檢查失敗_講資料已提交_備份在哪_離開碼1(env, monkeypatch, capsys):
    def boom(conn, db_path):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(serial_relink, "_post_check", boom)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    _no_traceback(out)
    assert "資料已經提交" in out and "這次的備份在" in out and "提交後檢查" in out
    assert _runs(env["db"]) == 1                                          # 資料真的已提交，訊息沒說謊


def test_任何沒被個別處理的例外_最後一道網_中文_講資料庫沒動(env, monkeypatch, capsys):
    monkeypatch.setattr(serial_relink, "_low_space", lambda need, free: (_ for _ in ()).throw(RuntimeError("意外（測試注入）")))
    before = _fp(env["db"])
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    _no_traceback(out)
    assert "未預期的錯誤" in out and "盤中判斷與空間檢查" in out and "資料庫沒有被改" in out
    assert _fp(env["db"]) == before


def test_還原一列都沒成功_照實講_離開碼1(env, capsys):
    assert serial_relink._cli(["apply", "--yes"]) == 0
    capsys.readouterr()
    c = sqlite3.connect(env["db"])
    for lid, t, rid in c.execute("SELECT id, table_name, row_id FROM serial_relink_log WHERE run_id = 1").fetchall():
        c.execute(f'UPDATE "{t}" SET asset_serial = ? WHERE rowid = ?', ("ZZ-被別人改走了", rid))
    c.commit()
    c.close()
    assert serial_relink._cli(["revert", "1", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "沒有任何一列還原成功" in out and "部分完成" not in out and "資料庫沒有被改" in out


def test_還原提示_Windows不印權限指令_Linux印且路徑有空白加引號(tmp_path, monkeypatch):
    d = tmp_path / "有 空白"
    d.mkdir()
    p = d / "t.db"
    p.write_bytes(b"x")
    monkeypatch.setattr(serial_relink, "_owner_of", lambda path: serial_relink.Owner(1001, 1001, 0o100640, "svc", "svcgrp"))
    monkeypatch.setattr(serial_relink, "_is_posix", lambda: False)
    hint = serial_relink._restore_hint(p)
    assert "chown" not in hint and "chmod" not in hint and "還原方法" in hint
    monkeypatch.setattr(serial_relink, "_is_posix", lambda: True)
    hint = serial_relink._restore_hint(p)
    assert "chown svc:svcgrp" in hint and "chmod 0640" in hint and "只適用 Linux" in hint
    import shlex
    assert shlex.quote(str(p)) in hint and shlex.quote(str(p)) != str(p)          # 有空白 → 加了引號


def test_orphan_report寫CSV失敗_中文離開碼1(env, tmp_path, capsys):
    f = tmp_path / "是檔案"
    f.write_text("x")
    assert orphan_report._cli(["--out", str(f / "sub")]) == 1
    out = capsys.readouterr().out
    _no_traceback(out)
    assert "寫不進資料夾" in out and "子表掛已併走序號" in out            # 摘要仍已印出


def test_orphan_report未預期例外_中文離開碼1(env, monkeypatch, capsys):
    def boom(conn):
        raise KeyError("意外（測試注入）")

    monkeypatch.setattr(orphan_report, "all_orphans", boom)
    assert orphan_report._cli([]) == 1
    out = capsys.readouterr().out
    _no_traceback(out)
    assert "未預期的錯誤" in out and "資料庫沒有被改" in out


# ====================================================================== R4 補單（被 Ctrl-C 中斷、失敗後的擁有者清單、盤中 fail-closed）
def _interrupt_snapshot_leaving_file(db_path, dest):
    Path(dest).write_bytes(b"x" * 2048)                 # 備份跑到一半：已有半個檔
    raise KeyboardInterrupt


def test_備份中被Ctrl_C中斷_留下半成品檔名_不是正常備份_離開碼130(env, monkeypatch, capsys):
    before = _fp(env["db"])
    monkeypatch.setattr(backup, "snapshot", _interrupt_snapshot_leaving_file)
    assert serial_relink._cli(["apply", "--yes"]) == serial_relink.RC_INTERRUPT == 130
    out = capsys.readouterr().out
    _no_traceback(out)
    assert "被中斷" in out and "資料庫沒有被改" in out and ".partial" in out
    assert list(env["bk"].glob("pre_relink_apply_*.db.partial")) and not list(env["bk"].glob("pre_relink_apply_*.db"))
    assert "備份 0 份" in serial_relink._backup_summary(env["bk"])             # 統計不把半成品算成正常備份
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0


def test_備份中被中斷_make_backup本身標半成品後把中斷往上拋(env, monkeypatch):
    monkeypatch.setattr(backup, "snapshot", _interrupt_snapshot_leaving_file)
    with pytest.raises(KeyboardInterrupt):
        serial_relink.make_backup(env["db"], "apply")
    assert list(env["bk"].glob("*.db.partial")) and not list(env["bk"].glob("pre_relink_apply_*.db"))


def test_完整性檢查中被Ctrl_C中斷_也標成半成品_離開碼130(env, monkeypatch, capsys):
    before = _fp(env["db"])

    def interrupted(f):
        raise KeyboardInterrupt

    monkeypatch.setattr(backup, "verify_integrity", interrupted)
    assert serial_relink._cli(["apply", "--yes"]) == 130
    out = capsys.readouterr().out
    _no_traceback(out)
    assert list(env["bk"].glob("pre_relink_apply_*.db.partial")) and not list(env["bk"].glob("pre_relink_apply_*.db"))
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0


def test_備份目的檔本來就存在時被中斷_不動別人的檔(env, monkeypatch):
    made = []

    def someone_elses(db_path, dest):
        Path(dest).write_bytes("別人的檔".encode())
        made.append(Path(dest))
        raise FileExistsError("備份目標已存在，不覆蓋（測試注入）")

    monkeypatch.setattr(backup, "snapshot", someone_elses)
    with pytest.raises(FileExistsError):
        serial_relink.make_backup(env["db"], "apply")
    assert made[0].read_bytes() == "別人的檔".encode() and not list(env["bk"].glob("*.partial*"))


def test_交易中被Ctrl_C中斷_資料沒變_連線已關_講沒提交(env, monkeypatch, capsys):
    import db

    before = _fp(env["db"])
    opened = []
    orig = db.get_connection

    def spy(path=None):
        c = orig(path)
        opened.append(c)
        return c

    def interrupted(conn, rep, orphans_before):
        raise KeyboardInterrupt                           # 搬完、驗證時（交易還開著）被中斷

    monkeypatch.setattr(db, "get_connection", spy)
    monkeypatch.setattr(serial_relink, "_verify_apply", interrupted)
    assert serial_relink._cli(["apply", "--yes"]) == 130
    out = capsys.readouterr().out
    _no_traceback(out)
    assert "尚未提交" in out and "資料已經提交" not in out and "這次的備份在" in out
    assert opened and all(_closed(c) for c in opened)
    monkeypatch.undo()
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0


def _closed(c) -> bool:
    try:
        c.execute("SELECT 1")
    except sqlite3.ProgrammingError:
        return True
    return False


def test_plan與唯讀階段被Ctrl_C中斷_離開碼130_資料庫沒被改(env, monkeypatch, capsys):
    def interrupted(conn):
        raise KeyboardInterrupt

    monkeypatch.setattr(serial_relink, "plan_on_copy", interrupted)
    before = _fp(env["db"])
    assert serial_relink._cli(["plan"]) == 130
    assert "資料庫沒有被改" in capsys.readouterr().out
    assert _fp(env["db"]) == before


# ---- 失敗提前結束＋執行者不是擁有者 → 印請檢查清單；是擁有者 → 不印
def _fail_backup(monkeypatch):
    def boom(db_path, dest):
        raise OSError("磁碟已滿（測試注入）")

    monkeypatch.setattr(backup, "snapshot", boom)


def _fail_connect(monkeypatch):
    import db

    def locked(path=None):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "get_connection", locked)


def _fail_lock(monkeypatch):
    def nolock(conn):
        if list(Path(os.environ["ASSET_BACKUP_DIR"]).glob("pre_relink_apply_*.db")):
            raise serial_relink.LockNotAcquired("database is locked")
        return serial_relink._begin_orig(conn)

    serial_relink._begin_orig = serial_relink._begin
    monkeypatch.setattr(serial_relink, "_begin", nolock)


def _fail_verify(monkeypatch):
    def bad(conn, rep, before):
        raise RuntimeError("改後驗證不符（測試注入）")

    monkeypatch.setattr(serial_relink, "_verify_apply", bad)


@pytest.mark.parametrize("fail", [_fail_backup, _fail_connect, _fail_lock, _fail_verify],
                         ids=["備份失敗", "開連線失敗", "拿不到寫鎖", "驗證不符回滾"])
def test_失敗後執行者不是擁有者_結尾仍印請檢查清單_是擁有者就不印(env, monkeypatch, capsys, fail):
    _fake_owner(monkeypatch, env["db"])
    fail(monkeypatch)
    monkeypatch.setattr(serial_relink, "_euid", lambda: 0)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "資料庫沒有" in out or "沒有提交" in out or "什麼都沒改" in out            # 原本的失敗訊息保留
    assert "[請檢查]" in out and "-wal" in out and "svcuser:svcgrp" in out and "半成品" in out
    assert out.rindex("[請檢查]") > out.index("!!")                                    # 清單接在失敗訊息後面
    monkeypatch.setattr(serial_relink, "_euid", lambda: 424242)                       # 執行者就是擁有者
    assert serial_relink._cli(["apply", "--yes"]) == 1
    assert "[請檢查]" not in capsys.readouterr().out


def test_被中斷後執行者不是擁有者_也印請檢查清單(env, monkeypatch, capsys):
    _fake_owner(monkeypatch, env["db"])
    monkeypatch.setattr(serial_relink, "_euid", lambda: 0)
    monkeypatch.setattr(backup, "snapshot", _interrupt_snapshot_leaving_file)
    assert serial_relink._cli(["apply", "--yes"]) == 130
    assert "[請檢查]" in capsys.readouterr().out


def test_plan失敗後的擁有者清單走stderr_stdout不混入(env, monkeypatch, capsys):
    _fake_owner(monkeypatch, env["db"])
    monkeypatch.setattr(serial_relink, "_euid", lambda: 0)
    monkeypatch.setattr(serial_relink, "plan_on_copy", lambda c: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
    assert serial_relink._cli(["plan"]) == 1
    cap = capsys.readouterr()
    assert "[請檢查]" in cap.err and "備份目錄" not in cap.err.split("[請檢查]")[1] and "[請檢查]" not in cap.out


def test_orphan_report失敗後執行者不是擁有者_也印清單(env, monkeypatch, capsys):
    _fake_owner(monkeypatch, env["db"])
    monkeypatch.setattr(serial_relink, "_euid", lambda: 0)
    monkeypatch.setattr(orphan_report, "all_orphans", lambda c: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
    assert orphan_report._cli([]) == 1
    out = capsys.readouterr().out
    assert "[請檢查]" in out and "備份目錄" not in out.split("[請檢查]")[1]
    monkeypatch.setattr(serial_relink, "_euid", lambda: 424242)
    assert orphan_report._cli([]) == 1
    assert "[請檢查]" not in capsys.readouterr().out


def test_orphan_report外層網包住開庫與印摘要_不噴英文堆疊(env, monkeypatch, capsys):
    def boom(path):
        raise OSError("路徑解析失敗（測試注入）")

    monkeypatch.setattr(orphan_report, "_open_readonly", boom)
    assert orphan_report._cli([]) == 1                                                    # sqlite3 以外的 OSError 也要被外層接住
    out = capsys.readouterr().out
    _no_traceback(out)
    assert "未預期的錯誤" in out


def test_orphan_report缺表_中文離開碼1(tmp_path, monkeypatch, capsys):
    p = tmp_path / "empty.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE x (a)")
    c.commit()
    c.close()
    monkeypatch.setenv("ASSET_DB_PATH", str(p))
    assert orphan_report._cli([]) == 1
    out = capsys.readouterr().out
    _no_traceback(out)
    assert "缺少必要的表" in out and "沒有改任何資料" in out


# ---- V3：靜默窗設定壞掉 → 盤中判斷 fail-closed（用真的壞設定值，不 monkeypatch 判斷函式）
def _set_setting(db_path, key, value):
    c = sqlite3.connect(db_path)
    c.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
    c.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES (?, ?)", (key, value))
    c.commit()
    c.close()


@pytest.fixture
def night_clock():
    import datetime as dt

    quiet_window.set_clock(lambda: dt.datetime(2026, 12, 21, 22, 0))        # 週一 22:00，一定不是盤中
    yield
    quiet_window.set_clock(None)


def test_設定正常且非盤中_照常不要額外確認(env, monkeypatch, capsys, night_clock):
    monkeypatch.setattr(serial_relink, "_market_hours", _REAL_MARKET_HOURS)
    assert serial_relink._cli(["apply", "--yes"]) == 0
    assert "保守當成盤中" not in capsys.readouterr().out


@pytest.mark.parametrize("key,bad", [(quiet_window.KEY_START, "亂寫"), (quiet_window.KEY_ENABLED, "maybe"),
                                     (quiet_window.KEY_END, "25:99")], ids=["起始壞", "開關壞", "結束壞"])
def test_靜默窗設定壞掉_當成盤中_要額外確認(env, monkeypatch, capsys, night_clock, key, bad):
    monkeypatch.setattr(serial_relink, "_market_hours", _REAL_MARKET_HOURS)
    _set_setting(env["db"], key, bad)
    before = _fp(env["db"])
    assert serial_relink._cli(["apply", "--yes"]) == serial_relink.RC_NEED_CONFIRM
    out = capsys.readouterr().out
    assert "盤中時段設定讀不到／壞了，保守當成盤中" in out and "--confirm-in-window" in out
    assert _fp(env["db"]) == before and _runs(env["db"]) == 0
    assert serial_relink._cli(["apply", "--yes", "--confirm-in-window"]) == 0         # 帶了額外確認才動


def test_靜默窗設定表讀不到_也當成盤中(env, monkeypatch, capsys, night_clock):
    monkeypatch.setattr(serial_relink, "_market_hours", _REAL_MARKET_HOURS)
    c = sqlite3.connect(env["db"])
    c.execute("DROP TABLE IF EXISTS app_settings")
    c.commit()
    c.close()
    assert serial_relink._cli(["apply", "--yes"]) == serial_relink.RC_NEED_CONFIRM
    assert "保守當成盤中" in capsys.readouterr().out


# ---- V4
def test_提交後檢查不通過_離開碼1_提示用備份還原(env, monkeypatch, capsys):
    def bad_check(conn, db_path):
        print("[改後] 資料庫 quick_check：row 3 missing（測試注入）")
        print(f"!! 資料庫自我檢查沒過（資料已提交），請用上面的備份檔還原到 {db_path}。")
        return False

    monkeypatch.setattr(serial_relink, "_post_check", bad_check)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "自我檢查沒過" in out and "用上面的備份檔還原" in out and _runs(env["db"]) == 1


def test_真的quick_check回非ok_離開碼1_提示還原(env, monkeypatch, capsys):
    class FakeConn:
        def __init__(self, c):
            self.c = c

        def execute(self, sql, *a):
            if sql.strip().upper() == "PRAGMA QUICK_CHECK":
                class R:
                    @staticmethod
                    def fetchone():
                        return ("*** in database main *** page 7 is never used",)
                return R()
            return self.c.execute(sql, *a)

        def __getattr__(self, n):
            return getattr(self.c, n)

    real = serial_relink._post_check
    monkeypatch.setattr(serial_relink, "_post_check", lambda conn, p: real(FakeConn(conn), p))
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "quick_check：*** in database main" in out and "用上面的備份檔還原" in out


def test_還原全部衝突後後續步驟出錯_不可說成已寫入(env, monkeypatch, capsys):
    assert serial_relink._cli(["apply", "--yes"]) == 0
    capsys.readouterr()
    c = sqlite3.connect(env["db"])
    for lid, t, rid in c.execute("SELECT id, table_name, row_id FROM serial_relink_log WHERE run_id = 1").fetchall():
        c.execute(f'UPDATE "{t}" SET asset_serial = ? WHERE rowid = ?', ("ZZ-被別人改走了", rid))
    c.commit()
    c.close()

    def boom(conn, run_id, rep):
        raise sqlite3.OperationalError("disk I/O error（測試注入）")

    monkeypatch.setattr(serial_relink, "_print_revert_partial", boom)
    assert serial_relink._cli(["revert", "1", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "未預期的錯誤" in out and "已經提交" not in out and "資料庫沒有被改" in out


def test_還原部分成功後後續步驟出錯_才說已寫入(env, monkeypatch, capsys):
    assert serial_relink._cli(["apply", "--yes"]) == 0
    capsys.readouterr()
    c = sqlite3.connect(env["db"])
    lid, t, rid = c.execute("SELECT id, table_name, row_id FROM serial_relink_log WHERE run_id = 1 ORDER BY id LIMIT 1").fetchone()
    c.execute(f'UPDATE "{t}" SET asset_serial = ? WHERE rowid = ?', ("ZZ-被別人改走了", rid))
    c.commit()
    c.close()
    monkeypatch.setattr(serial_relink, "_print_revert_partial", lambda conn, run_id, rep: (_ for _ in ()).throw(RuntimeError("x")))
    assert serial_relink._cli(["revert", "1", "--yes"]) == 1
    assert "資料已經提交" in capsys.readouterr().out


# ---- V5
def test_回滾本身也失敗_訊息照實(env, monkeypatch, capsys):
    import db

    _fail_verify(monkeypatch)
    orig = db.get_connection

    class Wrap:
        def __init__(self, c):
            self._c = c

        def rollback(self):
            raise sqlite3.OperationalError("disk I/O error on rollback（測試注入）")

        def __getattr__(self, n):
            return getattr(self._c, n)

    monkeypatch.setattr(db, "get_connection", lambda path=None: Wrap(orig(path)))
    # apply() 內部也會 rollback；讓內部 rollback 走真連線、只有 _cli 的補救 rollback 失敗
    orig_apply = serial_relink.apply

    def apply_real(conn, *a, **k):
        return orig_apply(conn._c if isinstance(conn, Wrap) else conn, *a, **k)

    monkeypatch.setattr(serial_relink, "apply", apply_real)
    monkeypatch.setattr(Wrap, "in_transaction", property(lambda self: True), raising=False)
    assert serial_relink._cli(["apply", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "回滾時也出錯" in out and "維持改之前的樣子）：" not in out and "備份確認或還原" in out


def test_量資料庫加wal大小時檔案剛好不見_不中止(env, monkeypatch):
    real = serial_relink._safe_size

    def vanish(f):
        return None if str(f).endswith("-wal") else real(f)

    monkeypatch.setattr(serial_relink, "_safe_size", vanish)
    assert serial_relink._db_files_size(env["db"]) == real(env["db"])
