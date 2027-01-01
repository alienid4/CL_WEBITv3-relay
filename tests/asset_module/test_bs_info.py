"""U76 業務系統營運持續資訊：匯入（多分頁、合併儲存格）、人改不被沖、同步退場、孤兒、權限欄位、最短 RTO。

結構照 12-12 遠端看到的「資訊資產清冊_軟體類資產合併版本_1029核定」，值全部是假的。
"""
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import bs_info as bi  # noqa: E402
import db  # noqa: E402


@pytest.fixture()
def conn(tmp_path):
    path = tmp_path / "t.db"
    db.init_db(path)
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    for api in ("N-001", "N-002", "N-003"):
        c.execute("INSERT INTO business_system (api_id, name) VALUES (?,?)", (api, f"系統{api}"))
    c.execute("INSERT INTO hardware (asset_serial, api_id) VALUES ('S1', 'N-001')")
    c.commit()
    bi.ensure_tables(c)
    yield c
    c.close()


def _book(tmp_path, *, core=True, rto=True, full=True, drill=True, rto_n001="1小時", name="清冊.xlsx"):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "核心系統"
    if core:
        ws.append([None, None, "合併後\n權責部門", "合併後-群組名稱", "合併後\n系統編號", "合併後資產名稱", "核心系統判斷邏輯", "資產用途"])
        ws.append([None, None, "甲部", "S1-第一類系統軟體（核心）", "N-001", "甲", "交易、帳務", "甲用途"])
    else:
        ws.append(["說明"])
    if drill:
        d = wb.create_sheet("整併後營運持續演練計畫表_(1029)")
        d.append([None, "合併後\n權責部門", "合併後-群組名稱", "演練頻率", "合併後\n系統編號", "合併後資產名稱",
                  "2025下半年需進行演練之系統", "資產用途", "負責人", "最小服務水準", "原系統編號", "原資產名稱"])
        d.append([None, "甲部", "S1", "每年", "N-001", "甲", "配合市場會測演練", "", "", "V", "N-001", "甲"])
        d.append([None, "乙部", "S2", "每三年", "N-002", "乙", "", "", "", "", "N-002", "乙"])
        d.append([None, None, None, None, None, None, None, None, None, None, "N-099", "乙之二"])
        d.merge_cells("B3:B4")
        d.merge_cells("E3:E4")
    if rto:
        r = wb.create_sheet('核定後"核心系統"RTO檢視')
        r.append([None, None, None, None, None, None, None, "資訊處重要人員"])
        r.append(["流水號", "合併後系統\n編號", "合併後系統名稱", "系統編號", "軟體名稱", "請勾選", "核心系統狀態"])
        r.append(["序號", "系統編號", "軟體名稱", "系統編號", "軟體名稱", "最小服務水準", "核心系統", "保管者", "人員姓名",
                  "緊急連絡電話", "優先排定演練程度", "最大可容忍中斷時間(MTPD)", "復原時間目標(RTO)", "資料復原點目標(RPO)",
                  "系統中斷時的替代方案", "是否有AP本地備援", "是否有AP異地備援", "是否有DB本地備援", "是否有DB異地備援",
                  "AP備份", "AP上的檔案資料備份", "DB備份", "復原演練週期", "是否與期貨共用"])
        r.append([1, "N-001", "甲", "N-001", "甲主機", "V", "V", "甲部", "某", "x", "高: 關鍵", "1小時", rto_n001, "0.5小時",
                  "異地AA (DB:10.99.1.1)", "Y", "Y", "Y", "Y", "N", "N", "每日", "每年1次", ""])
        r.append([None, None, None, "N-005", "甲副", "", "合併後列為核心", "甲部", "某", "x", "高: 關鍵", "1小時", "30分鐘",
                  "0.5小時", "同地AS", "Y", "N", "N/A", "N/A", "每日", "每日", "N/A", "每2年1次", "Y"])
        r.merge_cells("A4:A5")
        r.merge_cells("B4:B5")
    if full:
        f = wb.create_sheet("核定版軟體清冊_(1029)")
        f.append(["合併後權責處別", "合併後\n權責部門", "合併後-群組名稱", "合併後\n系統編號", "合併後資產名稱",
                  "資產用途\n如為核心系統，應標示…", "合併後系統負責人", "原系統編號", "原資產名稱", "原系統負責人"])
        f.append(["資訊管理處", "甲部", "S1", "N-001", "甲", "交易用", "某", "N-001", "甲主機", "某"])
        f.append(["資訊管理處", "甲部", "S1", "N-001", "甲", "交易用", "某", "N-005", "甲副", "某"])
        f.append(["資訊管理處", "乙部", "S2", "N-002", "乙", "存客戶資料", "某", "N-002", "乙", "某"])
        f.append(["資訊管理處", "丙部", "S3", "N-404", "不存在", "x", "某", "N-404", "不存在", "某"])
    wb.create_sheet("系統分級定義").append(["軟體資訊資產分類說明"])
    p = tmp_path / name
    wb.save(p)
    return p


def _imp(conn, p, user="admin"):
    parsed = bi.parse_workbook(p)
    return bi.apply(conn, parsed, user, p.name, bi.file_sha256(p), batch_id=p.stem + "-b")


def test_四種分頁都認得_演練頁不會被當成清冊(conn, tmp_path):
    parsed = bi.parse_workbook(_book(tmp_path))
    assert {k: v[0] for k, v in parsed["sheets"].items()} == {
        "核心": "核心系統", "演練": "整併後營運持續演練計畫表_(1029)",
        "RTO": '核定後"核心系統"RTO檢視', "清冊": "核定版軟體清冊_(1029)"}


def test_匯入後系統與原系統都有資料_核心正本是核心分頁(conn, tmp_path):
    out = _imp(conn, _book(tmp_path))
    info = bi.system_info(conn, "N-001")
    assert info["system"]["is_core"]["value"] == "是"
    assert info["system"]["core_reason"]["value"] == "交易、帳務"
    assert info["system"]["drill_freq"]["value"] == "每年"
    o = {r["orig_id"]: r["cells"] for r in info["orig"]}
    assert set(o) == {"N-001", "N-005"}
    assert o["N-005"]["rto"]["value"] == "30分鐘" and o["N-005"]["orig_name"]["value"] == "甲副"
    assert o["N-001"]["purpose"]["value"] == "交易用"
    assert bi.system_info(conn, "N-002")["system"]["is_core"]["value"] == "否", "有核心分頁但不在名單＝否"
    assert out["not_in_table"] == ["N-404"], "對不上的不新建、具名回報"
    assert "N-002" in out["no_hosts"], "3.1 清單看不到的系統要列出來"


def test_合併儲存格只在範圍內補值(conn, tmp_path):
    parsed = bi.parse_workbook(_book(tmp_path))
    assert parsed["orig"][("N-001", "N-005")]["rto"] == "30分鐘", "RTO 頁 B4:B5 合併，第 5 列要沿用 N-001"


def test_人改不被再匯入沖掉_一樣了就退場(conn, tmp_path):
    _imp(conn, _book(tmp_path))
    bi.set_field(conn, "orig", "N-001", "N-001", "rto", "2小時", "amy", note="改架構")
    _imp(conn, _book(tmp_path, name="v2.xlsx"))
    c = {r["orig_id"]: r["cells"] for r in bi.system_info(conn, "N-001")["orig"]}["N-001"]["rto"]
    assert c["value"] == "2小時" and c["manual"] and c["import_value"] == "1小時"
    # 清冊改成跟人改的一樣 → 退場
    out = _imp(conn, _book(tmp_path, rto_n001="2小時", name="v3.xlsx"))
    assert out["manual_synced"] == 1
    c = {r["orig_id"]: r["cells"] for r in bi.system_info(conn, "N-001")["orig"]}["N-001"]["rto"]
    assert c["value"] == "2小時" and not c["manual"]


def test_清冊有新值又跟人改不同_預覽要列衝突(conn, tmp_path):
    _imp(conn, _book(tmp_path))
    bi.set_field(conn, "orig", "N-001", "N-001", "rto", "2小時", "amy", note="x")
    s = bi.plan(conn, bi.parse_workbook(_book(tmp_path, rto_n001="4小時", name="v2.xlsx")))["summary"]
    assert s["manual_conflicts"] == 1


def test_缺分頁的檔案不會沖掉那分頁的舊值(conn, tmp_path):
    _imp(conn, _book(tmp_path))
    out = _imp(conn, _book(tmp_path, rto=False, name="norto.xlsx"))
    assert "核心系統 RTO 檢視" in out["missing_sheets"]
    o = {r["orig_id"]: r["cells"] for r in bi.system_info(conn, "N-001")["orig"]}
    assert o["N-005"]["rto"]["value"] == "30分鐘"


def test_只有分級的舊檔_營運持續資訊整段跳過(conn, tmp_path):
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["項次", "系統類別", "APID", "系統別"])
    wb.active.append([1, "S1", "N-001", "甲"])
    p = tmp_path / "APID.xlsx"
    wb.save(p)
    out = _imp(conn, p)
    assert "skipped" in out


def test_孤兒人改_清冊那列不見了要標出來(conn, tmp_path):
    _imp(conn, _book(tmp_path))
    bi.set_field(conn, "orig", "N-002", "N-099", "rto", "8小時", "amy", note="x")   # 清冊沒有的原系統，人加的
    bi.set_field(conn, "orig", "N-001", "N-005", "rpo", "1小時", "amy", note="x")
    _imp(conn, _book(tmp_path, full=False, rto=False, name="v2.xlsx"))   # 沒命中清冊/RTO → 原系統列保留
    assert bi.plan(conn, bi.parse_workbook(_book(tmp_path, name="v3.xlsx")))["summary"]["manual_orphaned"] == 1


def test_清空就是還原_下拉值與變更說明要擋(conn, tmp_path):
    _imp(conn, _book(tmp_path))
    with pytest.raises(ValueError, match="變更說明"):
        bi.set_field(conn, "orig", "N-001", "N-001", "rto", "2小時", "amy")
    with pytest.raises(ValueError, match="只能選"):
        bi.set_field(conn, "orig", "N-001", "N-001", "ap_local_dr", "有", "amy")
    bi.set_field(conn, "orig", "N-001", "N-001", "ap_local_dr", "N", "amy")
    bi.set_field(conn, "orig", "N-001", "N-001", "ap_local_dr", "", "amy")
    c = {r["orig_id"]: r["cells"] for r in bi.system_info(conn, "N-001")["orig"]}["N-001"]["ap_local_dr"]
    assert c["value"] == "Y" and not c["manual"]
    acts = [a["action"] for a in bi.audit(conn, "N-001") if a["field"] == "ap_local_dr"]
    assert acts == ["revert", "set"]


def test_對照表沒有的系統不能掛資料(conn):
    with pytest.raises(ValueError, match="對照表沒有"):
        bi.set_field(conn, "sys", "N-404", "", "is_core", "是", "amy", note="x")


def test_最短RTO用分鐘比_不是字串比(conn, tmp_path):
    _imp(conn, _book(tmp_path, rto_n001="10小時"))
    s = bi.summary_by_system(conn)["N-001"]
    assert s["rto_min_text"] == "30分鐘" and s["rto_min_minutes"] == 30 and s["orig_count"] == 2
    assert bi.duration_minutes("2小時") < bi.duration_minutes("10小時")


def test_替代方案只給可編輯角色(conn, tmp_path):
    _imp(conn, _book(tmp_path))
    bi.set_field(conn, "orig", "N-001", "N-001", "alt_plan", "改走 B 機房", "amy")
    assert any(r["field"] == "中斷替代方案" for r in bi.pending_corrections(conn, can_see_restricted=True))
    assert not any(r["field"] == "中斷替代方案" for r in bi.pending_corrections(conn, can_see_restricted=False))


def test_匯入前快照與檔案雜湊有留(conn, tmp_path):
    p = _book(tmp_path)
    _imp(conn, p)
    _imp(conn, _book(tmp_path, name="v2.xlsx"))
    rows = conn.execute("SELECT filename, sha256, snapshot_json FROM bs_info_batch ORDER BY created_at, batch_id").fetchall()
    assert len(rows) == 2 and all(len(r["sha256"]) == 64 for r in rows)
    assert '"N-005"' in rows[1]["snapshot_json"] or '"N-005"' in rows[0]["snapshot_json"]


# ── API（匯入預覽／確認、人改、權限）──────────────────────────────────
ROLE_AWARE_TESTS = True
_PW = "s3cure-pass!"          # 測試用假密碼（不是真實憑證）


@pytest.fixture()
def web(tmp_path, monkeypatch):
    import api
    import auth
    from fastapi.testclient import TestClient
    monkeypatch.delenv(api.AUTH_DISABLED_ENV, raising=False)
    p = tmp_path / "w.db"
    db.init_db(p)

    def _get():
        c = db.get_connection(p)
        try:
            yield c
        finally:
            c.close()

    api.app.dependency_overrides[api.get_db] = _get
    c = db.get_connection(p)
    for name, role in (("admin", "admin"), ("alice", "user"), ("vera", "viewer")):
        db.create_user(c, name, auth.hash_password(_PW), role=role)
    for api_id in ("N-001", "N-002", "N-003"):
        c.execute("INSERT INTO business_system (api_id, name) VALUES (?,?)", (api_id, f"系統{api_id}"))
    c.execute("INSERT INTO hardware (asset_serial, api_id) VALUES ('S1', 'N-001')")
    c.commit()
    c.close()

    def client(name):
        t = TestClient(api.app)
        assert t.post("/api/auth/login", json={"username": name, "password": _PW}).status_code == 200
        return t

    def q(sql, *a):
        c2 = db.get_connection(p)
        try:
            return c2.execute(sql, a).fetchall()
        finally:
            c2.close()

    yield client, q
    api.app.dependency_overrides.clear()


def _up(t, path, **form):
    if form.pop("auto", False):
        sha = t.post("/api/business-systems/import-class", files={"file": (path.name, path.read_bytes(), "application/octet-stream")},
                     data={"preview": "true"}).json()["sha256"]
        form["sha256"] = sha
    return t.post("/api/business-systems/import-class",
                  files={"file": (path.name, path.read_bytes(), "application/octet-stream")}, data=form)


def test_API_預覽不寫入_確認要同一個檔(web, tmp_path):
    client, q = web
    t = client("admin")
    p = _book(tmp_path)
    r = _up(t, p, preview="true")
    assert r.status_code == 200, r.text
    pv = r.json()
    assert pv["preview"] is True and pv["bcp"]["systems"] >= 2 and pv["sha256"]
    assert q("SELECT COUNT(*) FROM bs_sys_info")[0][0] == 0, "預覽不可以寫入"
    assert q("SELECT COUNT(*) FROM business_system WHERE sys_class IS NOT NULL")[0][0] == 0, "預覽連分級都不能動"
    other = _book(tmp_path, rto_n001="9小時", name="other.xlsx")
    r2 = _up(t, other, sha256=pv["sha256"])
    assert r2.status_code == 409, "換了檔案不能用舊預覽確認"
    assert q("SELECT COUNT(*) FROM bs_sys_info")[0][0] == 0
    r3 = _up(t, p, sha256=pv["sha256"])
    assert r3.status_code == 200, r3.text
    assert q("SELECT COUNT(*) FROM bs_sys_info")[0][0] >= 2
    assert q("SELECT sha256 FROM bs_info_batch")[0][0] == pv["sha256"]


def test_API_人改只限管理員_一列一個交易(web, tmp_path):
    client, q = web
    a = client("admin")
    p = _book(tmp_path)
    assert _up(a, p, auto=True).status_code == 200
    body = {"level": "orig", "orig_id": "N-001", "fields": {"rto": "2小時"}, "note": "改架構"}
    assert client("alice").put("/api/business-systems/N-001/bcp", json=body).status_code == 403
    assert client("vera").put("/api/business-systems/N-001/bcp", json=body).status_code == 403
    # 一列裡一欄不合格（下拉沒有的值）＝整列不寫
    bad = {"level": "orig", "orig_id": "N-001", "fields": {"rto": "2小時", "ap_local_dr": "也許"}, "note": "x"}
    assert a.put("/api/business-systems/N-001/bcp", json=bad).status_code == 400
    assert q("SELECT COUNT(*) FROM bs_info_override")[0][0] == 0, "不可以留半套"
    r = a.put("/api/business-systems/N-001/bcp", json=body)
    assert r.status_code == 200, r.text
    cells = {o["orig_id"]: o["cells"] for o in r.json()["orig"]}["N-001"]
    assert cells["rto"]["value"] == "2小時" and cells["rto"]["manual"]
    # 看＝任何登入者都可以；匯出替代方案只給可編輯角色
    v = client("vera").get("/api/business-systems/N-001/bcp").json()
    assert v["can_edit"] is False and v["can_export_restricted"] is False and "alt_plan" in v["restricted_fields"]
    assert client("vera").get("/api/business-systems/N-001/bcp/audit").json()["rows"]


def test_API_3點1主表帶核心與最短RTO(web, tmp_path):
    client, _q = web
    a = client("admin")
    assert _up(a, _book(tmp_path), auto=True).status_code == 200
    rows = {r["api_id"]: r for r in a.get("/api/v2/systems").json()["rows"]}
    assert rows["N-001"]["is_core"] == "是" and rows["N-001"]["rto_min"] == "30分鐘"


def test_數字核對_核心與最短RTO等於下鑽(conn, tmp_path):
    import verify_numbers as vn
    _imp(conn, _book(tmp_path))
    bi.set_field(conn, "sys", "N-002", "", "is_core", "是", "amy", note="主管核定")
    before = vn.FAILS
    vn.check_bcp(conn)
    assert vn.FAILS == before, [r for r in vn.RESULTS if r["ok"] is False][-3:]


# ── 12-12 Antigravity 檢核修正 ──────────────────────────────────────
def _edit(p, sheet, cell, value):
    from openpyxl import load_workbook
    wb = load_workbook(p)
    wb[sheet][cell] = value
    wb.save(p)
    return p


def test_檢核1_核心分頁全對不上_擋下且舊資料保留(conn, tmp_path):
    _imp(conn, _book(tmp_path))
    p = _book(tmp_path, rto=False, full=False, drill=False, name="bad.xlsx")
    _edit(p, "核心系統", "E2", "N-777")
    with pytest.raises(ValueError):
        _imp(conn, p)
    conn.rollback()
    assert bi.system_info(conn, "N-001")["system"]["is_core"]["value"] == "是"


def test_檢核1_檔裡沒出現的系統不標否(conn, tmp_path):
    _imp(conn, _book(tmp_path))
    assert bi.system_info(conn, "N-003")["system"]["is_core"]["value"] == "", "不知道≠否"


def test_檢核2_欄位改名_那欄保留舊值並警告(conn, tmp_path):
    _imp(conn, _book(tmp_path))
    p2 = _edit(_book(tmp_path, name="v3.xlsx"), '核定後"核心系統"RTO檢視', "L3", "容忍時間")     # L＝MTPD 欄改名
    parsed = bi.parse_workbook(p2)
    assert any("MTPD" in w and "保留舊值" in w for w in parsed["warnings"])
    bi.apply(conn, parsed, "amy", p2.name, bi.file_sha256(p2), batch_id="v3")
    o = {r["orig_id"]: r["cells"] for r in bi.system_info(conn, "N-001")["orig"]}
    assert o["N-001"]["mtpd"]["value"] == "1小時", "找不到的欄不可以清空舊值"


def test_檢核3_RTO分頁讀不到系統編號_整頁略過(conn, tmp_path):
    p = _book(tmp_path)
    _edit(p, '核定後"核心系統"RTO檢視', "B3", "某某")
    _edit(p, '核定後"核心系統"RTO檢視', "D3", "某某")
    parsed = bi.parse_workbook(p)
    assert "RTO" not in parsed["sheets"]
    assert any("讀不到任何系統編號" in w for w in parsed["warnings"])


def test_檢核7_RTO怪字串不會炸():
    assert bi.duration_minutes("1.2.3小時") is None or isinstance(bi.duration_minutes("1.2.3小時"), float)
    assert bi.duration_minutes(".小時") is None
    assert bi.duration_minutes("0.5小時") == 30
    assert bi.duration_minutes("看情況") is None


def test_檢核11_原系統回到清冊_孤兒標記拿掉(conn, tmp_path):
    _imp(conn, _book(tmp_path))
    bi.set_field(conn, "orig", "N-001", "N-005", "rto", "4小時", "amy", note="x")
    p = _book(tmp_path, name="v2.xlsx")
    from openpyxl import load_workbook
    wb = load_workbook(p)
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if c.value == "N-005":
                    c.value = "N-006"
    wb.save(p)
    _imp(conn, p)
    st = conn.execute("SELECT status FROM bs_info_override WHERE orig_id='N-005'").fetchone()[0]
    assert st == "orphaned"
    _imp(conn, _book(tmp_path, name="v3.xlsx"))
    assert conn.execute("SELECT status FROM bs_info_override WHERE orig_id='N-005'").fetchone()[0] == "active"


def test_檢核12_只有人改的原系統_RTO也算進最短(conn, tmp_path):
    _imp(conn, _book(tmp_path))
    bi.set_field(conn, "orig", "N-002", "N-900", "rto", "10分鐘", "amy", note="新增原系統")
    assert bi.summary_by_system(conn)["N-002"]["rto_min_text"] == "10分鐘"


def test_檢核14_值沒變不要求說明也不留紀錄(conn, tmp_path):
    _imp(conn, _book(tmp_path))
    n = conn.execute("SELECT COUNT(*) FROM bs_info_audit").fetchone()[0]
    bi.set_field(conn, "orig", "N-001", "N-001", "rto", "1小時", "amy")     # 跟清冊一樣、沒說明
    assert conn.execute("SELECT COUNT(*) FROM bs_info_audit").fetchone()[0] == n


def test_啟動建表_讀取路徑不建表(tmp_path):
    path = tmp_path / "r.db"
    db.init_db(path)
    c = sqlite3.connect(str(path))
    c.row_factory = sqlite3.Row
    assert bi.ready(c), "裁判 12-12：表在啟動（init_db）建好"
    for t in bi._TABLES:
        c.execute(f"DROP TABLE {t}")
    assert bi.summary_by_system(c) == {} and bi.audit(c) == [] and bi.pending_corrections(c, True) == []
    assert not bi.ready(c), "舊庫沒表時 GET 不可以順手建表，只回空"
    c.close()


def test_API_含營運持續的檔_確認不帶預覽碼擋下(web, tmp_path):
    client, q = web
    r = _up(client("admin"), _book(tmp_path))
    assert r.status_code == 400 and "先預覽" in r.json()["detail"]
    assert q("SELECT COUNT(*) FROM business_system WHERE sys_class IS NOT NULL")[0][0] == 0
