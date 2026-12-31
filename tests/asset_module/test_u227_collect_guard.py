"""U227：更版重啟前的收集狀態檢查（running_collect_check.py）與四支更版腳本的接線。

用手造的「執行中」紀錄；不連任何服務。服務狀態用參數注入（不呼叫 systemctl）。
"""
import datetime as dt
import io
import json
import shutil
import subprocess
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import collect_dispatch  # noqa: E402
import db  # noqa: E402
import running_collect_check as rc  # noqa: E402

NOW = dt.datetime(2026, 11, 2, 10, 0, 0)
SINCE = dt.datetime(2026, 11, 2, 8, 0, 0)            # 服務 08:00 啟動


@pytest.fixture
def dbfile(tmp_path):
    p = tmp_path / "asset.db"
    db.init_db(p)
    return p


def _exec(p, sql, *args):
    c = sqlite3.connect(p)
    c.execute(sql, args)
    c.commit()
    c.close()


def _scan(p, started):
    _exec(p, "INSERT INTO scan_runs (trigger, status, started_at) VALUES ('schedule','running',?)", started)


def _run(p, env=None, state=("active", SINCE)):
    out = io.StringIO()
    code = rc.main(["--db", str(p), "--rerun", "deploy.sh"], env=env or {}, now=NOW, state=state, out=out)
    return code, out.getvalue()


def test_沒有在跑_放行(dbfile):
    code, out = _run(dbfile)
    assert code == 0 and "沒有收集在跑" in out


def test_有在跑_停下來並講種類_開始時間_跑多久_兩條路_且資料庫沒被改(dbfile):
    _scan(dbfile, "2026-11-02 08:45:00")
    before = dbfile.read_bytes()
    code, out = _run(dbfile)
    assert code == rc.RC_RUNNING, out
    assert "網段掃描：2026-11-02 08:45:00 開始，已經跑 1 小時 15 分" in out
    assert "等它跑完" in out and "WEBIT_ALLOW_INTERRUPT_COLLECT=1 bash deploy.sh" in out
    assert dbfile.read_bytes() == before


def test_設了變數_放行並印警告(dbfile):
    _scan(dbfile, "2026-11-02 08:45:00")
    code, out = _run(dbfile, env={rc.ALLOW_ENV: "1"})
    assert code == 0 and "⚠" in out and "網段掃描" in out


def test_查不到狀態_停_設變數才放行(tmp_path):
    bad = tmp_path / "asset.db"
    bad.write_bytes(b"not a database" * 100)
    code, out = _run(bad)
    assert code == rc.RC_UNKNOWN and "查不到收集狀態" in out, out
    code, out = _run(bad, env={rc.ALLOW_ENV: "1"})
    assert code == 0 and "照樣更新" in out


def test_殘留_開始早於服務啟動_不擋(dbfile):
    _scan(dbfile, "2026-10-25 03:00:00")
    code, out = _run(dbfile)
    assert code == 0 and "殘留" in out and "早於服務這次啟動" in out, out


def test_服務沒在跑_任何執行中紀錄都不擋(dbfile):
    _scan(dbfile, "2026-11-02 09:59:00")
    code, out = _run(dbfile, state=("inactive", None))
    assert code == 0 and "沒在跑" in out


def test_服務狀態查不到_不拿來放行(dbfile):
    _scan(dbfile, "2026-10-25 03:00:00")
    code, out = _run(dbfile, state=("unknown", None))
    assert code == rc.RC_RUNNING, out


def test_分派收集看心跳_逾時是殘留_下一批還沒到就是活的(dbfile):
    sql = ("INSERT INTO collect_dispatch_run (status, started_at, heartbeat_at, next_batch_at) VALUES ('running',?,?,?)")
    c = sqlite3.connect(dbfile)
    collect_dispatch.ensure_tables(c) if hasattr(collect_dispatch, "ensure_tables") else None
    cols = {r[1] for r in c.execute("PRAGMA table_info(collect_dispatch_run)")}
    c.close()
    assert {"status", "started_at", "heartbeat_at", "next_batch_at"} <= cols, cols
    _exec(dbfile, sql, "2026-11-02 08:30:00", "2026-11-02 09:00:00", None)
    code, out = _run(dbfile)
    assert code == 0 and "心跳超過 5 分鐘" in out, out
    _exec(dbfile, sql, "2026-11-02 08:30:00", "2026-11-02 09:00:00", "2026-11-02 10:20:00")
    code, out = _run(dbfile)
    assert code == rc.RC_RUNNING and "分派收集" in out, out


def test_WhatsUp直抓的執行中狀態_帶時區換算成台北(dbfile):
    db_conn = db.get_connection(dbfile)
    db.set_setting(db_conn, rc.WUG_LP_KEY, json.dumps({"status": "running", "started_at": "2026-11-02T01:30:00+00:00"}))
    db_conn.commit()
    db_conn.close()
    code, out = _run(dbfile)
    assert code == rc.RC_RUNNING and "2026-11-02 09:30:00 開始，已經跑 30 分鐘" in out, out


def test_心跳常數跟正本一致():
    assert rc.HEARTBEAT_DEFAULT_MIN == collect_dispatch.DEFAULT_HEARTBEAT_STALE_MINUTES
    import wug_lastpoll_direct
    assert rc.WUG_LP_KEY == wug_lastpoll_direct.LAST_KEY
    import ad_ldap_sync, host_diag
    stale = {t[0]: t[4] for t in rc.TABLES}
    assert stale["ad_ldap_runs"] == ad_ldap_sync.STALE_RUNNING_MIN * 60
    assert stale["host_diag_run"] == host_diag.RUNNING_STALE_SEC


def _src(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


#: 公開中繼（去識別產出物）刻意不帶打包工具 make_patch.py（make_relay.EXCLUDE：它的替換表寫著真實識別字），
#: 更新腳本的樣板在那裡面，所以只有「看更新腳本樣板」的項目在產出物上略過；主線照跑。
needs_make_patch = pytest.mark.skipif(not (ROOT / ".project" / "make_patch.py").is_file(),
                                      reason="這份產出物不含 .project/make_patch.py（relay 不帶打包工具）")


def test_三支更版腳本_檢查都在停服務與改檔之前():
    dep = _src("APP/asset-module/deploy.sh")
    assert dep.index("running_collect_check.py") < dep.index('echo "===== [1/7]') < dep.index("systemctl restart webit3-api")
    ins = _src("APP/asset-module/install.sh")
    assert ins.index("running_collect_check.py") < ins.index('BK_DIR="$WORK/backup_')
    setup = _src("APP/asset-module/setup.sh")
    assert setup.index("running_collect_check.py") < setup.index('cp -r "$HERE/backend"')


@needs_make_patch
def test_更新包腳本_檢查在備份之前且每包附檢查程式():
    mp = _src(".project/make_patch.py")
    assert mp.index('running_collect_check.py" --db') < mp.index("# ===== 1. 備份 =====")
    assert 'stage / "running_collect_check.py"' in mp


def test_批次納管在跑也會擋(dbfile):
    import batch_onboard_service as bos
    c = db.get_connection(dbfile)
    bos.ensure_schema(c) if hasattr(bos, "ensure_schema") else None
    cols = {r[1] for r in c.execute("PRAGMA table_info(batch_onboard_run)")}
    if not cols:
        c.execute("CREATE TABLE batch_onboard_run (id INTEGER PRIMARY KEY, status TEXT, started_at TEXT)")
        cols = {"status", "started_at"}
    row = {"triggered_by": "a", "target_count": 1, "unify": 0, "targets_json": "[]", "status": "running", "started_at": "2026-11-02 09:00:00"}
    row = {k: v for k, v in row.items() if k in cols}
    c.execute(f"INSERT INTO batch_onboard_run ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    c.commit()
    c.close()
    code, out = _run(dbfile)
    assert code == rc.RC_RUNNING and "批次納管" in out, out


@pytest.mark.parametrize("value", ["0", "true", "yes", " 1", ""])
def test_放行變數只認1(dbfile, value):
    _scan(dbfile, "2026-11-02 08:45:00")
    assert _run(dbfile, env={rc.ALLOW_ENV: value})[0] == rc.RC_RUNNING


@pytest.mark.parametrize("word,state", [("failed", "inactive"), ("inactive", "inactive"), ("activating", "inactive"),
                                        ("deactivating", "unknown"), ("", "unknown")])
def test_服務狀態判讀_failed與重啟迴圈視為沒在跑(monkeypatch, word, state):
    class R:
        stdout = word + "\n"
    monkeypatch.setattr(rc.subprocess, "run", lambda *a, **k: R())
    assert rc.service_state(NOW)[0] == state


def test_納管後收集佇列非空就擋_清空就放行(dbfile):
    import post_onboard
    assert rc.POST_QUEUE_KEY == post_onboard.SNAPSHOT_KEY
    c = db.get_connection(dbfile)
    db.set_setting(c, rc.POST_QUEUE_KEY, json.dumps(["SN1", "SN2"]))
    c.commit()
    code, out = _run(dbfile)
    assert code == rc.RC_RUNNING and "納管後收集佇列（2 台）" in out, out
    db.set_setting(c, rc.POST_QUEUE_KEY, "[]")
    c.commit()
    c.close()
    assert _run(dbfile)[0] == 0


def test_主機時區不是台北_正在跑的分派收集不可判成殘留(dbfile, monkeypatch):
    monkeypatch.setattr(rc, "HOST_TZ", dt.timezone.utc)
    # 主機是 UTC：寫入端的 localtime 就是 UTC（台北 09:58＝UTC 01:58）
    _exec(dbfile, "INSERT INTO collect_dispatch_run (status, started_at, heartbeat_at) VALUES ('running', '2026-11-02 01:30:00', '2026-11-02 01:58:00')")
    code, out = _run(dbfile)
    assert code == rc.RC_RUNNING and "2026-11-02 09:30:00 開始，已經跑 30 分鐘" in out, out


def test_重跑提示帶上必要變數_訊息不說什麼都沒改(dbfile):
    _scan(dbfile, "2026-11-02 08:45:00")
    out = io.StringIO()
    rc.main(["--db", str(dbfile), "--rerun", "deploy.sh", "--rerun-env", "API_HOST=10.99.0.1"], env={}, now=NOW, state=("active", SINCE), out=out)
    text = out.getvalue()
    assert "sudo WEBIT_ALLOW_INTERRUPT_COLLECT=1 API_HOST=10.99.0.1 bash deploy.sh" in text, text
    assert "什麼都沒改" not in text and "服務、資料庫、已安裝的程式都還沒動" in text


# ---- 四支腳本的檢查段真的執行：被擋就不可往下走 ----
def _block(rel, start, end):
    s = _src(rel)
    return s[s.index(start):s.index(end, s.index(start))]


BLOCKS = {
    "deploy": lambda: _block("APP/asset-module/deploy.sh", "# >>> COLLECT_GUARD_BEGIN", "# <<< COLLECT_GUARD_END"),
    "install": lambda: _block("APP/asset-module/install.sh", "  # U227：有收集正在跑就不停服務", '  BK_DIR="$WORK/backup_'),
    "setup": lambda: _block("APP/asset-module/setup.sh", "# U227：直接重跑 setup.sh", 'mkdir -p "$APP_DIR"'),
    "patch": lambda: _block(".project/make_patch.py", "# ===== 0.9 有收集正在跑就不套", "# ===== 1. 備份 ====="),
}


def _bash(script, allow=None, via_runtime=False):
    """假 python：venv（或 venv 不在時的自帶 runtime）放一支回傳指定離開碼的腳本。"""
    head = """set -u
T=$(mktemp -d)
mkdir -p $T/data $T/backend $T/venv/bin $T/rt/python311/bin
touch $T/data/asset.db $T/backend/running_collect_check.py $T/running_collect_check.py
die() { echo "DIE: $1"; exit 1; }
DATA=$T/data; DATA_DIR=$T/data; APP=$T; APP_SRC=$T; HERE=$T; WORK=$T; APP_DIR=$T/app; API_HOST=10.99.0.1
VENV=$T/venv; VENV_DIR=$T/venv; RUNTIME=$T/rt
export WEBIT_DATA=$T/data WEBIT_VENV=$T/venv WEBIT_RUNTIME=$T/rt
"""
    where = "$T/rt/python311/bin/python3" if via_runtime else "$T/venv/bin/python"
    head += f"printf '#!/bin/sh\\nexit %s\\n' \"$FAKE_RC\" > {where}; chmod +x {where}\n"
    if allow:
        head += f"export WEBIT_ALLOW_INTERRUPT_COLLECT={allow}\n"
    return head, script + "\necho REACHED_NEXT_STEP\n"


def _exec_block(name, fake_rc, allow=None, via_runtime=False):
    head, body = _bash(BLOCKS[name](), allow, via_runtime)
    r = subprocess.run([shutil.which("bash"), "-s"], input=f"FAKE_RC={fake_rc}\n{head}{body}".encode("utf-8"), capture_output=True, timeout=120)
    return r.returncode, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")


needs_bash = pytest.mark.skipif(not shutil.which("bash"), reason="這台沒有 bash")


BLOCK_PARAMS = [pytest.param(n, marks=needs_make_patch) if n == "patch" else n for n in BLOCKS]


@needs_bash
@pytest.mark.parametrize("name", BLOCK_PARAMS)
def test_腳本段_擋下就中止_放行與沒收集才往下(name):
    code, out = _exec_block(name, 10)
    assert code != 0 and "REACHED_NEXT_STEP" not in out, out
    code, out = _exec_block(name, 0)
    assert code == 0 and "REACHED_NEXT_STEP" in out, out
    code, out = _exec_block(name, 127, allow="1")      # 檢查程式本身跑不起來時，放行變數在腳本層也認
    assert code == 0 and "REACHED_NEXT_STEP" in out, out


@needs_bash
@pytest.mark.parametrize("name", BLOCK_PARAMS)
def test_腳本段_venv不在時用自帶runtime的Python(name):
    code, out = _exec_block(name, 0, via_runtime=True)
    assert code == 0 and "REACHED_NEXT_STEP" in out, out
    code, out = _exec_block(name, 10, via_runtime=True)
    assert code != 0 and "REACHED_NEXT_STEP" not in out, out


# ── U234③：組態檢核與主機診斷的時間基準、部署重跑提示帶位址參數 ──

def _columns_of(p, table):
    c = sqlite3.connect(p)
    try:
        return c.execute(f"PRAGMA table_info({table})").fetchall()
    finally:
        c.close()


def _insert_running(p, table, **given):
    """只填指定欄位，其他 NOT NULL 且沒預設的欄位塞佔位值。"""
    row = dict(given)
    for _cid, name, ctype, notnull, default, pk in _columns_of(p, table):
        if notnull and default is None and not pk and name not in row:
            row[name] = 0 if "INT" in ctype.upper() else "x"
    _exec(p, f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})", *row.values())


@pytest.mark.parametrize("table,label,started", [
    # 主機是 UTC：兩支寫入端用 datetime.now()（主機本地時間）。01:30 UTC＝台北 09:30（服務啟動之後）
    ("golive_run_job", "組態／上線檢核執行", "2026-11-02 01:30:00"),
    # 主機診斷 300 秒就算逾時：01:58 UTC＝台北 09:58，才 2 分鐘
    ("host_diag_run", "主機診斷", "2026-11-02 01:58:00"),
])
def test_組態檢核與診斷用主機時間判斷(dbfile, monkeypatch, table, label, started):
    import golive_run
    import host_diag

    monkeypatch.setattr(rc, "HOST_TZ", dt.timezone.utc)
    c = db.get_connection(dbfile)
    if not _columns_of(dbfile, table):
        (golive_run.ensure if table == "golive_run_job" else host_diag.ensure)(c)
        c.commit()
    c.close()
    extra = {"queued_at": started} if table == "golive_run_job" else {}
    _insert_running(dbfile, table, status="running", started_at=started, **extra)
    code, out = _run(dbfile)
    assert code == rc.RC_RUNNING and label in out, out


@needs_bash
@pytest.mark.parametrize("https,want", [("", "API_HOST=10.99.0.1"), ("1", "API_HOST=10.99.0.1 WEBIT_HTTPS=1")])
def test_部署檢查段把位址參數交給重跑提示(https, want):
    head, body = _bash(BLOCKS["deploy"]())
    # 假 python 改成印出收到的參數
    head += "printf '#!/bin/sh\\nfor a in \"$@\"; do echo \"ARG:$a\"; done\\nexit 10\\n' > $T/venv/bin/python\n"
    if https:
        head += "export WEBIT_HTTPS=1\n"
    r = subprocess.run([shutil.which("bash"), "-s"], input=f"FAKE_RC=10\n{head}{body}".encode("utf-8"),
                       capture_output=True, timeout=120)
    out = r.stdout.decode("utf-8", "replace")
    assert f"ARG:--rerun-env\nARG:{want}\n" in out, out
