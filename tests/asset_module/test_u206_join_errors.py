"""U206⑤：收集失敗原因同一句只寫一次並標次數（以前逐台相接，看過同一句 21 次）。"""
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import account_inventory  # noqa: E402
import collect_outcome  # noqa: E402
import db  # noqa: E402
import service_inventory  # noqa: E402
import software_inventory  # noqa: E402


def _f(*errors):
    return [{"error": e} for e in errors]


def test_二十一台同一句_寫一次並標次數():
    assert collect_outcome.join_errors(_f(*["連線逾時"] * 21)) == "連線逾時（21 台）"


def test_兩種原因各一次_照第一次出現的順序():
    got = collect_outcome.join_errors(_f("連線逾時", "密碼錯", "連線逾時"))
    assert got == "連線逾時（2 台）; 密碼錯"


def test_只有一台不加次數_沒有失敗是None():
    assert collect_outcome.join_errors(_f("密碼錯")) == "密碼錯"
    assert collect_outcome.join_errors([]) is None


def test_超長_整句整句放_放不下就停在句子邊界加刪節號():
    a, b, c = "甲" * 200, "乙" * 200, "丙" * 200
    got = collect_outcome.join_errors(_f(a, a, b, c))
    assert got == f"{a}（2 台）; {b}…" and len(got) <= 500


def test_超長_次數標記不會被切一半():
    a = "甲" * 497
    got = collect_outcome.join_errors(_f(*[a] * 21))
    assert len(got) == 500 and got.endswith("…（21 台）") and got.startswith("甲" * 400)


def test_超長_第一句放得下第二句放不下_不跳過去放後面的短句():
    a, b = "甲" * 490, "乙" * 20
    assert collect_outcome.join_errors(_f(a, b, "短")) == f"{a}…"


def test_剛好五百字_不加刪節號():
    a = "甲" * 500
    assert collect_outcome.join_errors(_f(a)) == a
    assert collect_outcome.join_errors(_f("甲" * 501)) == "甲" * 499 + "…"
    assert len(collect_outcome.join_errors(_f("甲" * 500, "乙"))) == 500     # 第一句剛好 500：仍要留一個字給「…」


WRITERS = {
    "account": (account_inventory.collect_accounts, "account_collect_runs", "個位址"),
    "service": (service_inventory.collect_services, "service_collect_runs", "台"),
    "software": (software_inventory.collect_software, "software_collect_runs", "台"),
}


@pytest.mark.parametrize("kind", list(WRITERS))
def test_三個寫入點存進資料庫的是去重後的一句(kind):
    fn, table, unit = WRITERS[kind]

    def runner(host, cmd):
        raise OSError("Connection timed out")

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        conn = db.get_connection(p)
        try:
            for i in range(1, 22):
                db.insert_hardware(conn, asset_serial=f"A-{i}", hostname=f"app{i}", ip=f"10.99.1.{i}", collect_ok=1)
                conn.execute("INSERT INTO scan_history (ip, scan_ok, open_ports, scan_time) "
                             "VALUES (?,1,'22','2026-07-21 10:00:00')", (f"10.99.1.{i}",))
            conn.commit()
            r = fn(conn, runner=runner)
            assert len(r["failed"]) == 21
            error = conn.execute(f"SELECT error FROM {table} WHERE id = ?", (r["run_id"],)).fetchone()["error"]
            assert error == f"{r['failed'][0]['error']}（21 {unit}）"
        finally:
            conn.close()
