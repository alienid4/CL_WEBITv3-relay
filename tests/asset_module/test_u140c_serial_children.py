"""U140 W-C（2026-12-21，危險區 D4）：空殼併回要搬「所有」掛序號的子表、舊殘留可補搬、孤兒只列不改。

釘住的事（每一條都做過突變抽查：把修法改壞，這裡必須轉紅）：
1. 併回掃描所有帶 asset_serial 欄位的表（不是寫死 3 張）；新增的、沒人登記的表也會被搬。
2. 新增帶序號欄位的表／欄位沒進 serial_children 名單 → 轉紅（逼人當場決定要不要搬）。
3. 搬遷只改 asset_serial 一欄、各表總筆數不變；唯一鍵衝突不覆蓋、不刪、回報筆數；還原後逐列回到原樣。
4. 補搬（serial_relink）：dry-run 不改資料、實跑可還原、dyn_shell.restore 會把補搬列一併搬回空殼。
5. 孤兒清單（orphan_report）只讀：原始碼沒有寫入語句、跑完資料庫總變動數為 0；RVTools 沒人讀的分頁名單兩個方向都釘死。
6. 弱點匯入走 machine_key：同 IP 兩台不亂挑、現役優先、對不到有原因分類；機器頁服務搜尋用穩定鍵。
"""
import hashlib
import io
import re
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"
sys.path.insert(0, str(BACKEND))

import db  # noqa: E402
import dyn_shell  # noqa: E402
import machine_identity  # noqa: E402
import orphan_report  # noqa: E402
import serial_children  # noqa: E402
import serial_relink  # noqa: E402
import vuln_import  # noqa: E402

IP = "10.99.4.12"
HOST = "exsvr165-012t"
MAC = "00:50:56:ba:fe:76"
SHELL = f"DYN-{MAC}"
CIA = "HW-00012109"


_TEMPLATE: dict = {}


def _template() -> Path:
    """init_db 約 2.5 秒；整個檔案只建一次範本，每個測試複製一份（資料庫檔本身沒有路徑相依）。"""
    if "p" not in _TEMPLATE:
        d = tempfile.mkdtemp(prefix="u140c_tpl_")
        p = Path(d) / "tpl.db"
        db.init_db(p)
        conn = db.get_connection(p)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
        _TEMPLATE["p"] = p
    return _TEMPLATE["p"]


def _conn(tmp):
    import shutil

    p = Path(tmp) / "t.db"
    shutil.copy(_template(), p)
    c = db.get_connection(p)
    machine_identity.refresh(c)
    c.commit()
    return c


def _ins(c, table, **vals):
    """插一列：沒給的 NOT NULL 又沒預設值的欄位，TEXT 補 'x'、數字補 0（只為了測搬遷，內容不重要）。"""
    row = dict(vals)
    for _cid, name, typ, notnull, dflt, pk in c.execute(f'PRAGMA table_info("{table}")').fetchall():
        if name in row or (pk and (typ or "").upper() == "INTEGER") or dflt is not None or not notnull:
            continue
        row[name] = 0 if (typ or "").upper() in ("INTEGER", "REAL", "NUMERIC") else "x"
    cols = ",".join(f'"{k}"' for k in row)
    c.execute(f'INSERT INTO "{table}" ({cols}) VALUES ({",".join("?" for _ in row)})', list(row.values()))


def _seed_pair(c, with_children=True):
    db.insert_hardware(c, asset_serial=CIA, hostname=HOST, ip=IP, asset_name="證券阿發", asset_purpose="阿發 AP 測試",
                       api_id="N-113", environment="測試", asset_status="使用中", os="Red Hat Enterprise Linux 8.10")
    db.insert_hardware(c, asset_serial=SHELL, hostname=HOST, ip=IP, mac=MAC, is_vm=1, os="RedHat 8.10",
                       remark="來源=dynassets存活掃描")
    sid = c.execute("SELECT id FROM hardware WHERE asset_serial = ?", (SHELL,)).fetchone()[0]
    c.execute("INSERT INTO source_record (source, source_key, payload, resolved_status, resolved_hardware_id, collected_at) "
              "VALUES ('dynassets', ?, ?, 'matched', ?, '2026-10-17 10:00')",
              (IP, f'{{"ip": "{IP}", "hostname": "{HOST}", "mac": "{MAC}"}}', sid))
    if with_children:
        vuln_import._ensure(c)
        c.execute("CREATE TABLE IF NOT EXISTS zz_new_child (id INTEGER PRIMARY KEY, asset_serial TEXT, note TEXT)")
        _ins(c, "vuln_finding", batch_id=1, asset_serial=SHELL, host=IP, name="v1")
        _ins(c, "vuln_finding", batch_id=1, asset_serial=SHELL, host=IP, name="v2")
        _ins(c, "collect_dispatch_result", ip=IP, asset_serial=SHELL, status="collected")
        _ins(c, "host_package", ip=IP, asset_serial=SHELL, name="bash", version="5")
        _ins(c, "host_service", ip=IP, asset_serial=SHELL, port=22, proto="tcp", bind_addr="0.0.0.0")
        _ins(c, "asset_nic", asset_serial=SHELL, nic_name="eth0")            # 正本也有 eth0 → 唯一鍵衝突
        _ins(c, "asset_nic", asset_serial=SHELL, nic_name="eth1")            # 只有空殼有 → 搬得動
        _ins(c, "asset_nic", asset_serial=CIA, nic_name="eth0")
        _ins(c, "host_spec", asset_serial=SHELL, ip=IP)                      # 一台一列（主鍵）：正本已有 → 衝突
        _ins(c, "host_spec", asset_serial=CIA, ip=IP)
        _ins(c, "package_change", asset_serial=SHELL)
        _ins(c, "account_finding", ip=IP, asset_serial=SHELL, username="u", rule_id="R1")
        _ins(c, "zz_new_child", asset_serial=SHELL, note="沒有任何名單提到我")
        _ins(c, "zz_new_child", asset_serial=CIA, note="正本自己的")
    c.commit()


#: 併回本身會改的表（空殼搬進合併紀錄、推算表重建），不在「子表」對帳範圍
_MACHINERY = {"hardware", "hardware_merged", "shell_merge_audit", "ci_node", "lifecycle_migration_log"}


def _fingerprint(c, tables=None):
    out = {}
    for t in tables or [x for x in serial_children.serial_tables(c) if x not in _MACHINERY]:
        h = hashlib.sha256()
        n = 0
        for rid, s in c.execute(f'SELECT rowid, asset_serial FROM "{t}" ORDER BY rowid'):
            h.update(f"{rid}|{s}\n".encode())
            n += 1
        out[t] = (n, h.hexdigest())
    return out


def _count(c, table, serial):
    return c.execute(f'SELECT COUNT(*) FROM "{table}" WHERE asset_serial = ?', (serial,)).fetchone()[0]


# ====================================================================== 1. 掃描全部、不寫死
def test_併回搬所有帶序號的子表_包含沒人登記過的新表():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            before = _fingerprint(c)
            r = dyn_shell.auto_merge(c)
            assert [m["shell_serial"] for m in r["merged"]] == [SHELL], r
            m = r["merged"][0]
            # 舊做法只搬 host_package／host_service／host_account；現在連弱點、分流紀錄、套件異動、網卡、
            # 還有「沒有任何名單提到」的新表 zz_new_child 都跟過去
            assert m["moved"]["vuln_finding"] == 2
            assert m["moved"]["collect_dispatch_result"] == 1
            assert m["moved"]["package_change"] == 1
            assert m["moved"]["asset_nic"] == 1 and m["moved"]["zz_new_child"] == 1
            assert _count(c, "vuln_finding", CIA) == 2 and _count(c, "vuln_finding", SHELL) == 0
            assert _count(c, "zz_new_child", CIA) == 2 and _count(c, "zz_new_child", SHELL) == 0
            # 只改序號欄：每張表總筆數不變
            after = _fingerprint(c)
            assert {t: v[0] for t, v in before.items()} == {t: v[0] for t, v in after.items()}
        finally:
            c.close()


def test_衝突的列不覆蓋不刪_留在空殼序號並回報():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            r = dyn_shell.auto_merge(c)["merged"][0]
            assert r["conflicts"] == {"asset_nic": 1, "host_spec": 1}, r["conflicts"]
            assert _count(c, "host_spec", CIA) == 1 and _count(c, "host_spec", SHELL) == 1     # 正本那列沒被碰
            assert _count(c, "asset_nic", CIA) == 2        # eth0（原本就有）＋eth1（搬來的）
            assert _count(c, "asset_nic", SHELL) == 1      # 衝突的 eth0 留在原處
        finally:
            c.close()


def test_account_finding暫不搬_等拍板_但拿掉HOLD就會搬(monkeypatch):
    # 名單不能偷偷增減：覆寫／豁免／放行／待處理佇列／告警類（搬了會改台數、待處理、權限、帳務數字）一律先不搬
    assert set(serial_children.HOLD_FOR_DECISION) == {
        "account_finding", "count_role_override", "onboard_exempt", "golive_run_lock", "golive_run_unlock",
        "golive_check", "provision_request", "win_onboard_state", "ocp_cluster_override", "rack_position_override",
        "cia_pending_change", "onboard_paste_pending", "inv_task_row", "collect_account_probe", "alert_event",
        "ft_job_host", "golive_run_job", "hk_scan", "checklist_item", "baseline_drift"}
    for t in ("count_role_override", "onboard_exempt", "golive_run_lock", "golive_run_unlock", "provision_request",
              "os_type_override"):                   # 審查 1 輪點名：與 os_type_override 同待遇（不搬）
        assert t in serial_children.HOLD_FOR_DECISION or t in serial_children.EXEMPT
        assert t not in serial_children.MOVE_EXPECTED
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            assert "account_finding" not in serial_children.discover(c)
            dyn_shell.auto_merge(c)
            assert _count(c, "account_finding", SHELL) == 1 and _count(c, "account_finding", CIA) == 0
        finally:
            c.close()
    monkeypatch.setattr(serial_children, "HOLD_FOR_DECISION", {})
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            assert "account_finding" in serial_children.discover(c)
            dyn_shell.auto_merge(c)
            assert _count(c, "account_finding", CIA) == 1 and _count(c, "account_finding", SHELL) == 0
        finally:
            c.close()


def test_還原把子表逐列退回原樣():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            before = _fingerprint(c)
            dyn_shell.auto_merge(c)
            assert _fingerprint(c) != before
            dyn_shell.restore(c, dyn_shell.history(c)[0]["id"], "tester")
            assert _fingerprint(c) == before                  # 每張表（筆數＋每列 rowid／序號）完全回到併回前
        finally:
            c.close()


def test_模擬核對包含子表總筆數不變():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            sim = dyn_shell.simulate(c)
            assert sim["merged"] == 1 and sim["child_table_diff"] == {} and dyn_shell.simulate_problems(sim) == []
            sim["child_table_diff"] = {"vuln_finding": (2, 1)}
            assert any("子表總筆數" in p for p in dyn_shell.simulate_problems(sim))
        finally:
            c.close()


# ====================================================================== 2. 名單完整性（新表沒登記就紅）
def _all_known_serial_tables(c):
    return serial_children.unregistered(c, serial_children.lazily_created_tables(BACKEND))


def test_資料庫與各模組懶建的表_每張帶序號欄位的表都已決定併回要不要搬():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            u = _all_known_serial_tables(c)
            assert u["asset_serial_tables"] == [], (
                f"這些表有 asset_serial 欄位卻沒登記到 serial_children（MOVE_EXPECTED／EXEMPT／FK_BLOCK／HOLD_FOR_DECISION）："
                f"{u['asset_serial_tables']}——併回時要不要搬由人決定，請登記並補測試")
            assert u["other_serial_columns"] == [], (
                f"欄名含 serial 的欄位沒登記到 serial_children.OTHER_SERIAL_COLUMNS：{u['other_serial_columns']}")
        finally:
            c.close()


def test_新增帶序號欄位的表沒登記_守門轉紅():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            assert _all_known_serial_tables(c)["asset_serial_tables"] == []
            c.execute("CREATE TABLE zz_brand_new (id INTEGER PRIMARY KEY, asset_serial TEXT)")
            c.execute("CREATE TABLE zz_other (id INTEGER PRIMARY KEY, hw_serial_x TEXT)")
            u = serial_children.unregistered(c)
            assert u["asset_serial_tables"] == ["zz_brand_new"]
            assert u["other_serial_columns"] == [("zz_other", "hw_serial_x")]
        finally:
            c.close()


def test_登記名單裡沒有已經不存在的表():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            exist = set(serial_children.list_tables(c)) | set(serial_children.lazily_created_tables(BACKEND))
            reg = (set(serial_children.MOVE_EXPECTED) | set(serial_children.EXEMPT) | set(serial_children.FK_BLOCK)
                   | set(serial_children.HOLD_FOR_DECISION))
            # shell_merge_audit／hardware_merged／lifecycle_migration_log 由各模組在需要時才建
            assert sorted(t for t in reg if t not in exist) == [], "名單裡有已經不存在的表名（改名或刪除了？）"
        finally:
            c.close()


def test_搬遷名單與登記名單一致_FK表和暫不搬的不在搬遷範圍():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            d = set(serial_children.discover(c))
            assert d <= set(serial_children.MOVE_EXPECTED)
            assert not d & (set(serial_children.EXEMPT) | set(serial_children.FK_BLOCK) | set(serial_children.HOLD_FOR_DECISION))
            assert {"vuln_finding", "collect_dispatch_result", "asset_nic", "package_change"} - d == {"vuln_finding"}  # vuln 是懶建表
        finally:
            c.close()


# ====================================================================== 3. 補搬（既有殘留）
def _make_legacy_orphans(c):
    """併回後，把子表列改回空殼序號——模擬舊程式只搬 3 張表留下的孤兒。"""
    for t in ("vuln_finding", "collect_dispatch_result", "package_change", "zz_new_child"):
        c.execute(f'UPDATE "{t}" SET asset_serial = ? WHERE rowid IN (SELECT rowid FROM "{t}" WHERE asset_serial = ? '
                  "AND rowid = (SELECT MIN(rowid) FROM \"" + t + "\" WHERE asset_serial = ?))", (SHELL, CIA, CIA))
    c.commit()


def test_補搬_dry_run不改資料_實跑搬走_還原後逐列回到原樣():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            dyn_shell.auto_merge(c)                 # 空殼併走（目前是新程式，子表都跟過去了）
            _make_legacy_orphans(c)                 # 人工造出舊殘留：幾列又掛回已不存在的空殼序號
            before = _fingerprint(c)
            orphans = serial_relink.orphan_counts(c)
            assert orphans and "zz_new_child" in orphans

            rep = serial_relink.plan(c)             # dry-run
            assert rep["dry_run"] and rep["total_moved"] > 0 and rep["run_id"] is None
            assert _fingerprint(c) == before and serial_relink.orphan_counts(c) == orphans     # 一列都沒動
            assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='serial_relink_run'").fetchone() \
                or c.execute("SELECT COUNT(*) FROM serial_relink_run").fetchone()[0] == 0       # 連紀錄都沒留

            rep = serial_relink.apply(c, "tester")
            assert rep["table_counts_unchanged"] and rep["total_moved"] >= 1
            left = serial_relink.orphan_counts(c)
            assert set(left) <= {"asset_nic", "host_spec"}, left       # 只剩正本已有同鍵的衝突列
            assert {t: v[0] for t, v in _fingerprint(c).items()} == {t: v[0] for t, v in before.items()}

            rv = serial_relink.revert(c, rep["run_id"], "tester")
            assert rv["not_reverted"] == 0 and rv["remaining"] == 0
            assert _fingerprint(c) == before and serial_relink.orphan_counts(c) == orphans
        finally:
            c.close()


def test_補搬_不搬暫不搬與刻意不搬的表():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            dyn_shell.auto_merge(c)
            import os_override

            os_override._ensure(c)
            _ins(c, "os_type_override", asset_serial=SHELL, os_type="x")
            c.commit()
            fp0 = _fingerprint(c, ["account_finding", "os_type_override"])
            serial_relink.apply(c, "tester")
            assert _fingerprint(c, ["account_finding", "os_type_override"]) == fp0
        finally:
            c.close()


def test_還原某次併回時_補搬到正本的列一起搬回空殼():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            dyn_shell.auto_merge(c)
            _make_legacy_orphans(c)
            serial_relink.apply(c, "tester")
            assert _count(c, "vuln_finding", CIA) == 2
            dyn_shell.restore(c, dyn_shell.history(c)[0]["id"], "tester")
            assert _count(c, "vuln_finding", SHELL) == 2 and _count(c, "vuln_finding", CIA) == 0
            assert _count(c, "zz_new_child", SHELL) == 1
        finally:
            c.close()


def test_補搬_任何一步不符就整個回滾(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            dyn_shell.auto_merge(c)
            _make_legacy_orphans(c)
            before = _fingerprint(c)
            orig = serial_children.move_rows

            def liar(conn, table, rowids, old, new):
                n, bad = orig(conn, table, rowids, old, new)
                return n + 1, bad               # 謊報搬了一列 → 讀回確認必須抓到

            monkeypatch.setattr(serial_children, "move_rows", liar)
            with pytest.raises(RuntimeError):
                serial_relink.apply(c, "tester")
            assert _fingerprint(c) == before    # 整個回滾
            # 連紀錄表（在同一個交易裡建的）也一起回滾了：沒有任何補搬紀錄留下
            assert not c.execute("SELECT 1 FROM sqlite_master WHERE name = 'serial_relink_log'").fetchone()
        finally:
            c.close()


# ====================================================================== 4. 孤兒清單只讀
def test_孤兒清單模組沒有任何寫入語句():
    src = (BACKEND / "orphan_report.py").read_text(encoding="utf-8")
    # 只看字串字面值裡的 SQL（docstring 可以講「INSERT／UPDATE／DELETE」這幾個字）
    code = re.sub(r'"""[\s\S]*?"""', "", src)
    for kw in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "REPLACE", "VACUUM"):
        assert not re.search(rf'["\'][^"\'\n]*\b{kw}\b[^"\'\n]*["\']', code), f"orphan_report 不可以有 {kw} 語句（只列不改）"


def test_孤兒清單跑完資料庫一個字都沒變():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            dyn_shell.auto_merge(c)
            _make_legacy_orphans(c)
            _ins(c, "source_record", source="vcenter_extra:vNetwork", source_key="a#0", payload="{}", resolved_status="extra")
            c.commit()
            before, fp = c.total_changes, _fingerprint(c)
            rep = orphan_report.all_orphans(c)
            assert c.total_changes == before and _fingerprint(c) == fp
            so = rep["serial_orphans"]
            assert so["tables"]["vuln_finding"]["rows"] == 1 and so["tables"]["vuln_finding"]["relinkable_rows"] == 1
            assert so["tables"]["vuln_finding"]["policy"] == "move"
            assert so["tables"]["account_finding"]["policy"] == "hold"
            assert rep["rvtools_unread"]["sheets"]["vNetwork"]["rows"] == 1
        finally:
            c.close()


def test_RVTools沒人讀的分頁名單兩個方向都釘死():
    """靜態掃描後端原始碼：EXTRA_SHEETS 裡每個分頁，有沒有「寫了引號的分頁名」出現在寫入／展示以外的模組。
    沒有讀者的必須都在 orphan_report.RVTOOLS_UNREAD（新增沒讀者的分頁要登記）；
    在名單裡的若開始有人讀了也要移出名單（名單只能縮）。"""
    import rvtools_import

    skip = {"rvtools_import.py", "vrops_mapper.py", "vrops_import.py", "verify_numbers.py", "orphan_report.py"}
    texts = {p.name: p.read_text(encoding="utf-8", errors="replace") for p in BACKEND.glob("*.py") if p.name not in skip}
    unread = []
    for sh in rvtools_import.EXTRA_SHEETS:
        pat = re.compile(rf"[\"']{re.escape(sh)}[\"']|extra:{re.escape(sh)}\b")
        if not any(pat.search(t) for t in texts.values()):
            unread.append(sh)
    # vLicense／vFolder 現在只存不用，也一併要在名單或有讀者
    assert sorted(unread) == sorted(orphan_report.RVTOOLS_UNREAD), (
        f"沒有讀者的 RVTools 分頁：{sorted(unread)}；orphan_report.RVTOOLS_UNREAD：{sorted(orphan_report.RVTOOLS_UNREAD)}")


def test_孤兒清單_OS與CIA登記不同分類():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            db.insert_hardware(c, asset_serial="HW-1", hostname="a", ip="10.99.9.1", os="RedHat 9.4",
                               os_cia="Red Hat Enterprise Linux 9.4 (Plow)")
            db.insert_hardware(c, asset_serial="HW-2", hostname="b", ip="10.99.9.2", os="Windows Server 2019",
                               os_cia="Red Hat Enterprise Linux 8.10")
            db.insert_hardware(c, asset_serial="HW-3", hostname="c", ip="10.99.9.3", os="RedHat 9.4", os_cia="RedHat 9.4")
            c.commit()
            r = orphan_report.os_mismatch(c)
            kinds = {i["asset_serial"]: i["kind"] for i in r["items"]}
            assert r["total"] == 2 and kinds == {"HW-1": "wording_only", "HW-2": "different"}
        finally:
            c.close()


# ====================================================================== 5. 弱點匯入走 machine_key
HEAD = ["Plugin ID", "Severity", "Host", "Protocol", "Port", "Name", "修補期限", "負責單位", "負責人", "結案狀態", "結案日期"]


def _xlsx(hosts):
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "1-系統弱點掃描弱點"
    ws.append(HEAD)
    for i, h in enumerate(hosts):
        ws.append([1000 + i, "High", h, "tcp", 443, f"弱點{i}", "2026-10-01", "資訊部", "張三", "未結案", None])
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def _vconn(tmp):
    c = _conn(tmp)
    db.insert_hardware(c, asset_serial="HW-1", hostname="SRV-A", ip="10.99.1.1", os="RHEL 9", asset_status="使用中")
    db.insert_hardware(c, asset_serial="HW-2", hostname="srv-b", ip="10.99.1.2", asset_status="使用中")
    c.commit()
    return c


def test_弱點對照_IP走machine_key_對到同一台才掛(tmp_path):
    c = _vconn(tmp_path)
    r = vuln_import.import_workbook(c, _xlsx(["10.99.1.1", "srv-a.example.com", "SRV-B"]), "w.xlsx", "t")
    assert r["matched"] == 3 and r["unmatched"] == 0
    rows = {x["host"]: x for x in map(dict, c.execute("SELECT host, asset_serial, match_by FROM vuln_finding"))}
    assert rows["10.99.1.1"]["asset_serial"] == "HW-1" and rows["10.99.1.1"]["match_by"] == "ip"
    assert rows["srv-a.example.com"]["asset_serial"] == "HW-1" and rows["srv-a.example.com"]["match_by"] == "hostname"
    assert rows["SRV-B"]["asset_serial"] == "HW-2"


def test_弱點對照_同IP對到兩台不同機器_不亂挑_寫原因(tmp_path):
    c = _vconn(tmp_path)
    db.insert_hardware(c, asset_serial="HW-9", hostname="other-host", ip="10.99.1.1", asset_status="使用中")
    c.commit()
    r = vuln_import.import_workbook(c, _xlsx(["10.99.1.1", "10.99.1.2"]), "w.xlsx", "t")
    assert r["matched"] == 1 and r["unmatched"] == 1                         # 只有 .2 對得到；.1 是兩台共用，不挑
    assert r["unmatched_reasons"] == {"ip_multi_machine": {"rows": 1, "hosts": 1}}
    u = vuln_import.unmatched_hosts(c)[0]
    assert u["host"] == "10.99.1.1" and u["reason"] == "ip_multi_machine" and "2 台以上" in u["reason_label"]


def test_弱點對照_同IP現役與退役_要現役那台(tmp_path):
    c = _vconn(tmp_path)
    db.insert_hardware(c, asset_serial="HW-OLD", hostname="old-box", ip="10.99.1.1", asset_status="停用")
    c.commit()
    vuln_import.import_workbook(c, _xlsx(["10.99.1.1"]), "w.xlsx", "t")
    assert c.execute("SELECT asset_serial FROM vuln_finding").fetchone()[0] == "HW-1"


def test_弱點對照_同一台多筆登記_掛代表序號_by_asset看得到(tmp_path):
    c = _vconn(tmp_path)
    db.insert_hardware(c, asset_serial="HW-1B", hostname="SRV-A", ip="10.99.1.1", asset_purpose="第二個服務")
    c.commit()
    r = vuln_import.import_workbook(c, _xlsx(["10.99.1.1"]), "w.xlsx", "t")
    assert r["matched"] == 1
    for s in ("HW-1", "HW-1B"):                         # 同一台的任一筆登記都看得到
        assert len(vuln_import.by_asset(c, s)["open"]) == 1


def test_弱點by_asset_補看已併走的舊序號(tmp_path):
    c = _vconn(tmp_path)
    vuln_import.import_workbook(c, _xlsx(["10.99.1.1"]), "w.xlsx", "t")
    c.execute("UPDATE vuln_finding SET asset_serial = 'DYN-gone'")          # 舊殘留：掛在已併走的空殼序號
    import lifecycle

    lifecycle.ensure(c)
    c.execute("INSERT INTO hardware_merged (asset_serial, merged_into, merged_at, reason, row_json) "
              "VALUES ('DYN-gone', 'HW-1', '2026-12-01', 't', '{}')")
    c.commit()
    assert len(vuln_import.by_asset(c, "HW-1")["open"]) == 1


def test_弱點對不到的原因分類(tmp_path):
    c = _vconn(tmp_path)
    import lifecycle

    lifecycle.ensure(c)
    c.execute("INSERT INTO hardware_merged (asset_serial, merged_into, merged_at, reason, row_json) VALUES "
              "('DYN-x', 'HW-1', '2026-12-01', 't', '{\"ip\": \"10.99.7.7\", \"hostname\": \"gone-name\"}')")
    c.execute("INSERT INTO asset_nic (asset_serial, nic_name, ip, ips) VALUES ('HW-1', 'eth1', '10.99.6.6', '10.99.6.6,10.99.6.7')")
    c.commit()
    hosts = ["", "http://10.99.1.1:8080/", "新樹精靈AP", "10.99.5.5", "ghost.example.com", "10.99.7.7", "gone-name", "10.99.6.7"]
    idx, ex = vuln_import._asset_index(c), vuln_import._extras(c)
    got = {h: vuln_import._why_unmatched(h, idx, ex) for h in hosts}
    assert got == {"": "empty", "http://10.99.1.1:8080/": "not_host", "新樹精靈AP": "not_host", "10.99.5.5": "ip_not_found",
                   "ghost.example.com": "name_not_found", "10.99.7.7": "ip_only_in_merged",
                   "gone-name": "name_only_in_merged", "10.99.6.7": "ip_only_in_nic"}
    assert set(got.values()) <= set(vuln_import.UNMATCH_LABELS)             # 每一類都有給人看的說明


# ====================================================================== 6. 機器頁服務搜尋用穩定鍵
def test_服務搜尋_序號已併走仍連得到正本(tmp_path):
    import v2_views

    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            dyn_shell.auto_merge(c)                                       # 空殼序號已不在 hardware
            c.execute("UPDATE host_service SET asset_serial = ?", (SHELL,))   # 舊殘留：服務列仍掛已併走的空殼序號
            c.commit()
            rows = v2_views.search_services(c, "22")
            assert len(rows) == 1
            assert rows[0]["hostname"] == HOST and rows[0]["key"] != SHELL and rows[0]["key"] != IP     # 不是 IP、不是死序號
            m = v2_views.machine(c, rows[0]["key"])                       # 點進去真的是這台
            assert m["mode"] == "machine" and m["name"] == HOST
        finally:
            c.close()


def test_服務搜尋_序號查無_退回用IP對現役唯一一台():
    import v2_views

    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            db.insert_hardware(c, asset_serial="HW-1", hostname="srv-a", ip="10.99.2.2", asset_status="使用中")
            _ins(c, "host_service", ip="10.99.2.2", asset_serial="DYN-never-existed", port=1521, proto="tcp",
                 bind_addr="0.0.0.0", service_guess="Oracle Listener")
            _ins(c, "host_service", ip="10.99.8.8", asset_serial=None, port=1521, proto="tcp", bind_addr="0.0.0.0")
            c.commit()
            rows = {r["ip"]: r for r in v2_views.search_services(c, "1521")}
            assert rows["10.99.2.2"]["hostname"] == "srv-a"
            assert rows["10.99.8.8"]["key"] == "10.99.8.8" and rows["10.99.8.8"]["hostname"] == "10.99.8.8"   # 查不到才放棄
        finally:
            c.close()


# ====================================================================== 7. verify_numbers 新增的檢查
def test_數字核對的子表序號檢查_有殘留警告_沒有就過():
    import verify_numbers

    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            dyn_shell.auto_merge(c)
            assert verify_numbers.check_serial_children(c) == []
            _make_legacy_orphans(c)
            bad = verify_numbers.check_serial_children(c)
            assert any("等著補搬" in b for b in bad)
        finally:
            c.close()


# ====================================================================== 審查 1 輪退回後補的測試（2026-12-21）
def test_H1_弱點代表序號現役優先_退役登記序號較小也不選(tmp_path):
    """同主機名、同 IP 兩筆登記（machine_key 相同）：退役那筆序號較小——代表序號仍必須是現役那筆，
    否則 expand_to_machines（退役與現役分開）展開後現役機器頁看不到這筆弱點。"""
    import manage_state

    c = _conn(tmp_path)
    db.insert_hardware(c, asset_serial="HW-0001", hostname="srv-x", ip="10.99.3.3", asset_status="停用")
    db.insert_hardware(c, asset_serial="HW-0002", hostname="srv-x", ip="10.99.3.3", asset_status="使用中")
    c.commit()
    idx = vuln_import._asset_index(c)
    assert list(idx["rep"].values()) == ["HW-0002"]
    r = vuln_import.import_workbook(c, _xlsx(["10.99.3.3", "srv-x"]), "w.xlsx", "t")
    assert r["matched"] == 2
    assert {x[0] for x in c.execute("SELECT asset_serial FROM vuln_finding")} == {"HW-0002"}
    # 現役機器頁（by_asset 以現役序號查）看得到；退役那筆不是同一台，只備查
    assert len(vuln_import.by_asset(c, "HW-0002")["open"]) == 2
    assert manage_state.expand_to_machines(c, ["HW-0002"]) == ["HW-0002"]


def test_H1_全部退役時代表序號仍固定可預期(tmp_path):
    c = _conn(tmp_path)
    db.insert_hardware(c, asset_serial="HW-0009", hostname="gone-x", ip="10.99.3.4", asset_status="停用")
    db.insert_hardware(c, asset_serial="HW-0008", hostname="gone-x", ip="10.99.3.4", asset_status="停用")
    c.commit()
    assert list(vuln_import._asset_index(c)["rep"].values()) == ["HW-0008"]


def test_M2_對不到原因是現在重算_清冊後來補登了就不能再說IP不在清冊(tmp_path):
    c = _vconn(tmp_path)
    r = vuln_import.import_workbook(c, _xlsx(["10.99.1.9", "late-host"]), "w.xlsx", "t")
    assert r["unmatched"] == 2
    assert {u["reason"] for u in vuln_import.unmatched_hosts(c)} == {"ip_not_found", "name_not_found"}
    db.insert_hardware(c, asset_serial="HW-LATE", hostname="late-host", ip="10.99.1.9", asset_status="使用中")
    c.commit()                                           # 匯入之後清冊才補登
    got = {u["host"]: u for u in vuln_import.unmatched_hosts(c)}
    assert {u["reason"] for u in got.values()} == {"now_matchable"}
    assert "重新對照" in got["10.99.1.9"]["reason_label"]
    assert "now_matchable" in vuln_import.UNMATCH_LABELS


def _seed_residue_row(c):
    """併回之後才冒出來的殘留列（不在併回快照的 rowid 裡）：模擬舊程式或匯入在空殼被併走後又寫入空殼序號。"""
    _ins(c, "vuln_finding", batch_id=1, asset_serial=SHELL, host=IP, name="late-row")
    c.commit()


def test_M4a_還原時殘留列只有revert_for_shell才搬得回(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            dyn_shell.auto_merge(c)
            _seed_residue_row(c)
            serial_relink.apply(c, "tester")              # 殘留列搬到正本（補搬）
            rid = c.execute("SELECT rowid FROM vuln_finding WHERE name = 'late-row'").fetchone()[0]
            snap = __import__("json").loads(c.execute("SELECT snapshot FROM shell_merge_audit").fetchone()[0])
            assert rid not in snap["tables"].get("vuln_finding", [])        # 前提：它不在併回快照裡
            assert c.execute("SELECT asset_serial FROM vuln_finding WHERE rowid = ?", (rid,)).fetchone()[0] == CIA
            dyn_shell.restore(c, dyn_shell.history(c)[0]["id"], "tester")
            assert c.execute("SELECT asset_serial FROM vuln_finding WHERE rowid = ?", (rid,)).fetchone()[0] == SHELL
        finally:
            c.close()


def test_M4a_拿掉revert_for_shell這行_上面的測試必須紅(monkeypatch):
    """反向確認：把 revert_for_shell 換成什麼都不做，殘留列留在正本——證明上面的測試真的在守這一行。"""
    monkeypatch.setattr(serial_relink, "revert_for_shell", lambda conn, serial: {"reverted": 0, "not_reverted": 0, "tables": {}})
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            dyn_shell.auto_merge(c)
            _seed_residue_row(c)
            serial_relink.apply(c, "tester")
            dyn_shell.restore(c, dyn_shell.history(c)[0]["id"], "tester")
            assert c.execute("SELECT asset_serial FROM vuln_finding WHERE name = 'late-row'").fetchone()[0] == CIA
        finally:
            c.close()


def test_M4b_併回讀回確認_搬遷少報多報一列_整個回滾並報錯(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            before = _fingerprint(c)
            hw0 = c.execute("SELECT COUNT(*) FROM hardware").fetchone()[0]
            orig = serial_children.move_rows

            def liar(conn, table, rowids, old, new):
                n, bad = orig(conn, table, rowids, old, new)
                return (n + 1 if table == "vuln_finding" else n), bad

            monkeypatch.setattr(serial_children, "move_rows", liar)
            with pytest.raises(RuntimeError, match="讀回確認不符"):
                dyn_shell.apply(c, [{"shell_serial": SHELL, "target_serial": CIA}], "tester")
            assert _fingerprint(c) == before                                  # 子表一列沒動
            assert c.execute("SELECT COUNT(*) FROM hardware").fetchone()[0] == hw0     # 空殼還在 hardware
            assert c.execute("SELECT COUNT(*) FROM shell_merge_audit").fetchone()[0] == 0
        finally:
            c.close()


def test_M3_還原讀回確認_搬不回去或數量不符_整個回滾並報錯(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            dyn_shell.auto_merge(c)
            aid = dyn_shell.history(c)[0]["id"]
            merged_fp = _fingerprint(c)
            orig = serial_children.move_rows

            def liar(conn, table, rowids, old, new):
                n, bad = orig(conn, table, rowids, old, new)
                return (n + 1 if table == "vuln_finding" else n), bad

            monkeypatch.setattr(serial_children, "move_rows", liar)
            with pytest.raises(RuntimeError, match="還原讀回確認不符"):
                dyn_shell.restore(c, aid, "tester")
            assert _fingerprint(c) == merged_fp                                # 回滾：還在併回後的狀態
            assert c.execute("SELECT restored_at FROM shell_merge_audit WHERE id = ?", (aid,)).fetchone()[0] is None
            assert not c.execute("SELECT 1 FROM hardware WHERE asset_serial = ?", (SHELL,)).fetchone()   # 空殼沒被放回
            monkeypatch.setattr(serial_children, "move_rows", orig)
            dyn_shell.restore(c, aid, "tester")                                # 故障排除後可以正常還原
            assert _count(c, "vuln_finding", SHELL) == 2
        finally:
            c.close()


def test_M3_還原時空殼序號下已有同鍵的列_報錯回滾不默默留在正本():
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            dyn_shell.auto_merge(c)
            aid = dyn_shell.history(c)[0]["id"]
            _ins(c, "asset_nic", asset_serial=SHELL, nic_name="eth1")        # 併回後，空殼序號下又冒出和搬走那列同鍵的列
            c.commit()
            merged_fp = _fingerprint(c)
            with pytest.raises(RuntimeError, match="搬不回去"):
                dyn_shell.restore(c, aid, "tester")
            assert _fingerprint(c) == merged_fp
        finally:
            c.close()


def test_M4c_併回讀回確認的空殼那一半_只有空殼多一列也必須回滾(monkeypatch):
    """只讓「空殼序號剩的列數」不符、正本那一邊完全正確：拿掉 a_s 那半條件就抓不到。"""
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            before = _fingerprint(c)
            orig = serial_children.move_rows

            def extra_on_shell(conn, table, rowids, old, new):
                r = orig(conn, table, rowids, old, new)          # 真的搬、回報也正確
                if table == "vuln_finding":
                    _ins(conn, "vuln_finding", batch_id=1, asset_serial=old, host=IP, name="stray")   # 空殼底下多冒一列
                return r

            monkeypatch.setattr(serial_children, "move_rows", extra_on_shell)
            with pytest.raises(RuntimeError, match="讀回確認不符"):
                dyn_shell.apply(c, [{"shell_serial": SHELL, "target_serial": CIA}], "tester")
            assert _fingerprint(c) == before      # 程式自己要回滾；測試不替它補 rollback
        finally:
            c.close()


def test_M4d_還原讀回確認的正本那一半_只有正本多一列也必須回滾(monkeypatch):
    """只讓「正本序號剩的列數」不符、空殼那一邊完全正確：拿掉 a_t 那半條件就抓不到。"""
    with tempfile.TemporaryDirectory() as tmp:
        c = _conn(tmp)
        try:
            _seed_pair(c)
            dyn_shell.auto_merge(c)
            aid = dyn_shell.history(c)[0]["id"]
            merged_fp = _fingerprint(c)
            orig = serial_relink.revert_for_shell

            def extra_on_target(conn, serial):
                r = orig(conn, serial)
                _ins(conn, "vuln_finding", batch_id=1, asset_serial=CIA, host=IP, name="stray")    # 正本底下多冒一列
                return r

            monkeypatch.setattr(serial_relink, "revert_for_shell", extra_on_target)
            with pytest.raises(RuntimeError, match="還原讀回確認不符"):
                dyn_shell.restore(c, aid, "tester")
            assert _fingerprint(c) == merged_fp
            assert c.execute("SELECT restored_at FROM shell_merge_audit WHERE id = ?", (aid,)).fetchone()[0] is None
        finally:
            c.close()
