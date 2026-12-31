"""U209：批次計算（分類盤點／EOS 總覽／月報）字典只讀一次、型號切詞記住結果，答案不可變。

標準答案＝關掉字典快取（每次都查庫）與每次重新切詞的舊行為。範例 IP 只用 10.99.x。
"""
import contextlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import eos  # noqa: E402
import monthly_report  # noqa: E402
import normalize  # noqa: E402
import system_report  # noqa: E402
from routers import vulns  # noqa: E402


def _seed(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    models = ["HPE DL360 Gen10", "Cisco", "WS-C2960X-24TDL", "HPE ProLiant DL380 Gen10 server", "客製型號甲", ""]
    oses = ["Windows Server 2012 R2", "RHEL 7", "舊系統甲", "AIX 7.2", "Windows Server 2019", ""]
    for i in range(36):
        db.insert_hardware(c, asset_serial=f"S-{i}", hostname=f"h{i}", ip=f"10.99.3.{i + 1}", os=oses[i % 6],
                           device_model=models[(i // 2) % 6], asset_status="使用中")
    c.execute("INSERT INTO normalize_alias (kind, raw_value, canonical) VALUES ('os','舊系統甲','Windows Server 2012 R2')")
    c.execute("INSERT INTO normalize_alias (kind, raw_value, canonical) VALUES (?,'客製型號甲','HPE ProLiant DL360 Gen9')",
              (normalize.KIND_MODEL,))
    c.execute("INSERT INTO normalize_canonical_override (kind, old_canonical, new_canonical) VALUES ('os',?,?)",
              (normalize.normalize_os("RHEL 7")["canonical"], "RHEL 7.9（人工更正）"))
    c.commit()
    return c


def _run(c):
    month = monthly_report.collect(c)
    month.pop("generated_at")
    return (system_report.classify_assets(c), vulns.eos_summary_data(c), month)


def test_字典快取開與關結果完全相同_而且查庫次數變少(tmp_path, monkeypatch):
    c = _seed(tmp_path)
    sql: list[str] = []
    c.set_trace_callback(lambda s: sql.append(s) if "normalize_" in s else None)
    after = _run(c)
    n_after = len(sql)
    sql.clear()
    monkeypatch.setattr(normalize, "lookup_cache", contextlib.nullcontext)
    before = _run(c)
    assert repr(after) == repr(before)
    assert n_after * 5 < len(sql), (n_after, len(sql))
    assert "RHEL 7.9（人工更正）" in repr(after), "人工更正要生效，否則這個比對沒有意義"
    assert "HPE ProLiant DL360 Gen9" in repr(after), "機型別名要生效，否則機型那條路沒有比到"


def test_改了字典下一次呼叫立刻看得到(tmp_path):
    c = _seed(tmp_path)
    first = repr(system_report.classify_assets(c))
    c.execute("UPDATE normalize_canonical_override SET new_canonical = 'RHEL 7.9（第二次更正）' WHERE kind = 'os'")
    c.commit()
    second = repr(system_report.classify_assets(c))
    assert first != second and "第二次更正" in second


def test_型號切詞跟重新計算相同():
    stop = eos._HW_STOPWORDS
    names = [e["name"] for e in eos._hw_entries()] + ["HPE DL360 Gen10", "Cisco Switch", "", "客製型號甲"]
    for name in names * 2:
        got = eos._hw_tokens(name)
        assert got == {w for w in re.findall(r"[a-z0-9]+", name.lower()) if w not in stop}
        assert isinstance(got, frozenset), "記住的結果是共用的，必須不可變，否則呼叫端一改就汙染之後每一次比對"
    for name in names:
        hit = eos.lookup_hardware_eos(name)
        assert hit == eos.lookup_hardware_eos(name)
