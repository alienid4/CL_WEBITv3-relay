"""意見回饋（BUG 回報＋許願池，2.088.0）：狀態流程、權限、機密、我也要、截圖。"""
import base64
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import db  # noqa: E402
import feedback as fb  # noqa: E402

def _png(w=800, h=600):
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + w.to_bytes(4, "big") + h.to_bytes(4, "big") + b"\x08\x02\x00\x00\x00" + b"\x00" * 16


def _jpg(w=640, h=480):
    app0 = b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0\x00\x11\x08" + h.to_bytes(2, "big") + w.to_bytes(2, "big") + b"\x03" + b"\x00" * 9
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


PNG = _png()
JPG = _jpg()


@pytest.fixture()
def conn():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "t.db"
        db.init_db(p)
        c = db.get_connection(p)
        yield c
        c.close()


def _b64(b):
    return base64.b64encode(b).decode()


def test_提出_提出人自己算一票_處理紀錄有一筆(conn):
    r = fb.create(conn, "amy", False, {"kind": "bug", "title": "首頁數字不對", "body": "1.1 顯示 0", "page": "/v2", "app_version": "2.088.0"})
    assert r["code"] == f"F{r['id']}" and r["status"] == "new" and r["status_text"] == "新回報"
    assert r["votes"] == 1 and r["voted"] and r["page"] == "/v2"
    assert [h["action"] for h in r["history"]] == ["提出"]


def test_類型與標題必填(conn):
    with pytest.raises(ValueError):
        fb.create(conn, "amy", False, {"kind": "other", "title": "x"})
    with pytest.raises(ValueError):
        fb.create(conn, "amy", False, {"kind": "bug", "title": "  "})


def test_狀態不能跳_不處理類要理由_只有管理員(conn):
    w = fb.create(conn, "amy", False, {"kind": "wish", "title": "想要匯出 PDF"})
    with pytest.raises(fb.Forbidden):
        fb.handle(conn, w["id"], "amy", False, {"status": "reviewing"})
    with pytest.raises(fb.Conflict):
        fb.handle(conn, w["id"], "boss", True, {"status": "adopted"})            # 新提案不能直接採納，要先評估
    fb.handle(conn, w["id"], "boss", True, {"status": "reviewing"})
    with pytest.raises(ValueError):
        fb.handle(conn, w["id"], "boss", True, {"status": "rejected"})          # 不採納要理由
    r = fb.handle(conn, w["id"], "boss", True, {"status": "rejected", "reason": "跟 10.1 月報重複"})
    assert r["status_text"] == "不採納" and r["resolution"] == "跟 10.1 月報重複"
    assert r["history"][-1]["action"] == "評估中 → 不採納"


def test_許願完整流程_上線要版本號(conn):
    w = fb.create(conn, "amy", False, {"kind": "wish", "title": "x"})
    for s in ("reviewing", "adopted"):
        fb.handle(conn, w["id"], "boss", True, {"status": s})
    r = fb.handle(conn, w["id"], "boss", True, {"status": "planned", "planned_version": "2.090.0"})
    assert r["status_text"] == "排入版本（預計 2.090.0）"
    with pytest.raises(ValueError):
        fb.handle(conn, w["id"], "boss", True, {"status": "released"})
    with pytest.raises(ValueError):
        fb.handle(conn, w["id"], "boss", True, {"status": "released", "fixed_version": "abc"})
    r = fb.handle(conn, w["id"], "boss", True, {"status": "released", "fixed_version": "2.090.1"})
    assert r["status_text"] == "已上線（2.090.1）" and r["handled"] and r["next"] == []


def test_暫緩要未來的重新評估日(conn):
    w = fb.create(conn, "amy", False, {"kind": "wish", "title": "x"})
    fb.handle(conn, w["id"], "boss", True, {"status": "reviewing"})
    with pytest.raises(ValueError):
        fb.handle(conn, w["id"], "boss", True, {"status": "deferred", "reason": "等預算", "review_on": date.today().isoformat()})
    d = (date.today() + timedelta(days=30)).isoformat()
    r = fb.handle(conn, w["id"], "boss", True, {"status": "deferred", "reason": "等預算", "review_on": d})
    assert d in r["status_text"]


def test_提出人有新結果_看過歸零_管理員自己提的不算(conn):
    b = fb.create(conn, "amy", False, {"kind": "bug", "title": "x"})
    assert fb.summary(conn, "amy", False)["my_results"] == 0
    fb.handle(conn, b["id"], "boss", True, {"status": "doing"})
    assert fb.summary(conn, "amy", False)["my_results"] == 1
    fb.seen(conn, b["id"], "amy", False)
    assert fb.summary(conn, "amy", False)["my_results"] == 0
    own = fb.create(conn, "boss", True, {"kind": "bug", "title": "y"})
    fb.handle(conn, own["id"], "boss", True, {"status": "doing"})
    assert fb.summary(conn, "boss", True)["my_results"] == 0


def test_我也要_一人一票_提出人不能收回(conn):
    b = fb.create(conn, "amy", False, {"kind": "wish", "title": "x"})
    r = fb.vote(conn, b["id"], "bob", False, True)
    r = fb.vote(conn, b["id"], "bob", False, True)                 # 重複按不會變兩票
    assert r["votes"] == 2 and r["voters"] == ["amy", "bob"]
    r = fb.vote(conn, b["id"], "cat", False, True)
    assert r["popular"]
    r = fb.vote(conn, b["id"], "bob", False, False)
    assert r["votes"] == 2 and not r["voted"]
    with pytest.raises(fb.Conflict):
        fb.vote(conn, b["id"], "amy", False, False)


def test_機密_別人看不到也拿不到截圖_管理員看得到_不能改回(conn):
    b = fb.create(conn, "amy", False, {"kind": "bug", "title": "x", "confidential": True,
                                     "images": [{"section": "body", "filename": "a.png", "data": _b64(PNG)}]})
    assert fb.listing(conn, "bob", False)["items"] == []
    with pytest.raises(LookupError):
        fb.detail(conn, b["id"], "bob", False)
    with pytest.raises(LookupError):
        fb.image(conn, b["id"], 1, "bob", False)
    assert fb.image(conn, b["id"], 1, "amy", False) == (PNG, "image/png")
    r = fb.detail(conn, b["id"], "boss", True)
    assert r["voters"] is None and not r["can_mark_confidential"]
    fb.vote(conn, b["id"], "boss", True, True)
    assert all(h["actor"] == "（機密：不列名單）" for h in fb.detail(conn, b["id"], "amy", False)["history"] if h["action"] == "我也要")


def test_設為機密只有提出人或管理員(conn):
    b = fb.create(conn, "amy", False, {"kind": "bug", "title": "x"})
    with pytest.raises(fb.Forbidden):
        fb.mark_confidential(conn, b["id"], "bob", False)
    r = fb.mark_confidential(conn, b["id"], "amy", False)
    assert r["confidential"] and not r["can_mark_confidential"]


def test_截圖只收PNG_JPG看檔頭_張數與大小上限(conn):
    ok = fb.create(conn, "amy", False, {"kind": "wish", "title": "x", "images": [
        {"section": "body", "filename": "a.png", "data": "data:image/png;base64," + _b64(PNG)},
        {"section": "suggestion", "filename": "b.jpg", "data": _b64(JPG)}]})
    assert [(i["section"], i["position"]) for i in ok["image_list"]] == [("body", 1), ("suggestion", 2)]
    for bad in ([{"data": _b64(b"GIF89a" + b"\x00" * 10)}],                                   # 不是 PNG／JPG
                [{"data": "not-base64!!"}],
                [{"data": _b64(PNG)}] * 6,                                                     # 超過 5 張
                [{"data": _b64(PNG + b"\x00" * (fb.MAX_IMAGE_BYTES + 1))}],                     # 超過大小
                [{"data": _b64(_png(20000, 20000))}],                                          # 解析度超過上限
                [{"data": _b64(b"\x89PNG\r\n\x1a\n" + b"\x00" * 40)}]):                    # 檔頭對但讀不到寬高
        with pytest.raises(ValueError):
            fb.create(conn, "amy", False, {"kind": "wish", "title": "x", "images": bad})
    with pytest.raises(ValueError):                                                            # BUG 沒有「希望怎麼做」
        fb.create(conn, "amy", False, {"kind": "bug", "title": "x", "images": [{"section": "suggestion", "data": _b64(PNG)}]})


def test_留言與控制字元(conn):
    b = fb.create(conn, "amy", False, {"kind": "bug", "title": "x"})
    r = fb.comment(conn, b["id"], "bob", False, "我也遇到")
    assert r["comment_list"][0]["author"] == "bob" and r["comment_list"][0]["no"] == "C1"
    with pytest.raises(ValueError):
        fb.comment(conn, b["id"], "bob", False, "   ")
    with pytest.raises(ValueError):
        fb.comment(conn, b["id"], "bob", False, "a\x00b")


def test_頁籤數字與摘要同一份(conn):
    fb.create(conn, "amy", False, {"kind": "bug", "title": "a"})
    fb.create(conn, "amy", False, {"kind": "wish", "title": "b"})
    out = fb.listing(conn, "boss", True)
    assert out["new"] == {"bug": 1, "wish": 1, "total": 2}
    assert out["pending"] == sum(1 for i in out["items"] if i["pending"]) == 2
    assert fb.summary(conn, "amy", False)["pending"] is None          # 只有管理員看待處理數


def test_端點權限登記_提出留言我也要是viewer_處理是admin():
    import access_policy as ap
    assert ap.level_for("POST", "/api/v2/feedback") == "viewer"
    assert ap.level_for("POST", "/api/v2/feedback/{item_id}/vote") == "viewer"
    assert ap.level_for("POST", "/api/v2/feedback/{item_id}/comments") == "viewer"
    assert ap.level_for("PUT", "/api/v2/feedback/{item_id}") == "admin"


def test_前端_每頁右上角都能回報_帶入當下頁面():
    fe = ROOT / "APP" / "asset-module" / "frontend"
    lay = (fe / "layouts" / "v2.vue").read_text(encoding="utf-8")
    assert "<V2FeedbackNew />" in lay and "fb-new-page" in lay and "route.fullPath" in lay
    # 選單照使用者藍圖不加項目（test_v2_batch1 釘住）；入口放在每頁頂端「意見回饋」連結
    assert 'to="/v2/feedback"' in lay and "fb-list-link" in lay


def test_檢核修正_頁面只收站內路徑(conn):
    for bad in ("//evil.example/x", "/\\evil", "https://evil.example", "javascript:alert(1)"):
        assert fb.create(conn, "amy", False, {"kind": "bug", "title": "x", "page": bad})["page"] == ""
    assert fb.create(conn, "amy", False, {"kind": "bug", "title": "x", "page": "/v2/track?cat=spof"})["page"] == "/v2/track?cat=spof"


def test_檢核修正_待跟進含採納排版本與到期暫緩(conn):
    w = fb.create(conn, "amy", False, {"kind": "wish", "title": "x"})
    for st in ("reviewing", "adopted"):
        fb.handle(conn, w["id"], "boss", True, {"status": st})
    assert fb.detail(conn, w["id"], "boss", True)["pending"]
    fb.handle(conn, w["id"], "boss", True, {"status": "deferred", "reason": "等預算", "review_on": (date.today() + timedelta(days=3)).isoformat()})
    assert not fb.detail(conn, w["id"], "boss", True)["pending"]
    conn.execute("UPDATE feedback_item SET review_on = ? WHERE id = ?", (date.today().isoformat(), w["id"]))
    assert fb.detail(conn, w["id"], "boss", True)["pending"]          # 到了重新評估日又浮出來


def test_檢核修正_採納後可以退回_排版本後可改回採納(conn):
    w = fb.create(conn, "amy", False, {"kind": "wish", "title": "x"})
    for st in ("reviewing", "adopted", "planned"):
        fb.handle(conn, w["id"], "boss", True, {"status": st})
    fb.handle(conn, w["id"], "boss", True, {"status": "adopted"})
    r = fb.handle(conn, w["id"], "boss", True, {"status": "reviewing"})
    assert r["status"] == "reviewing"


def test_檢核修正_兩個管理員同時處理_後到的不覆蓋(conn, monkeypatch):
    b = fb.create(conn, "amy", False, {"kind": "bug", "title": "x"})
    stale = fb._get(conn, b["id"], "boss", True)
    fb.handle(conn, b["id"], "boss", True, {"status": "doing"})
    monkeypatch.setattr(fb, "_get", lambda *a, **k: stale)               # 模擬另一個管理員拿到的是舊狀態
    with pytest.raises(fb.Conflict):
        fb.handle(conn, b["id"], "boss2", True, {"status": "wontfix", "reason": "x"})


def test_檢核修正_別人留言提出人有新消息_管理員也能設機密(conn):
    b = fb.create(conn, "amy", False, {"kind": "bug", "title": "x"})
    fb.comment(conn, b["id"], "boss", True, "請補截圖")
    assert fb.summary(conn, "amy", False)["my_results"] == 1
    fb.comment(conn, b["id"], "amy", False, "已補")
    assert fb.detail(conn, b["id"], "boss", True)["can_mark_confidential"]
    assert fb.mark_confidential(conn, b["id"], "boss", True)["confidential"]


def test_檢核修正_一天上限(conn, monkeypatch):
    monkeypatch.setattr(fb, "DAILY_LIMIT", 2)
    fb.create(conn, "amy", False, {"kind": "bug", "title": "1"})
    fb.create(conn, "amy", False, {"kind": "bug", "title": "2"})
    with pytest.raises(ValueError):
        fb.create(conn, "amy", False, {"kind": "bug", "title": "3"})
    fb.create(conn, "bob", False, {"kind": "bug", "title": "別人不受影響"})


def test_檢核修正_連點我也要只記一次(conn):
    b = fb.create(conn, "amy", False, {"kind": "wish", "title": "x"})
    fb.vote(conn, b["id"], "bob", False, True)
    conn.execute("DELETE FROM feedback_event WHERE action = 'vote'")
    r = fb.vote(conn, b["id"], "bob", False, True)                        # 已投過再按：不再記紀錄
    assert [h for h in r["history"] if h["action"] == "我也要"] == []


def test_裁判3_頂端小數字用資料庫計數_跟清單頁同一口徑(conn):
    w = fb.create(conn, "amy", False, {"kind": "wish", "title": "x"})
    fb.create(conn, "amy", False, {"kind": "bug", "title": "y", "confidential": True})
    fb.create(conn, "bob", False, {"kind": "bug", "title": "z"})
    for st in ("reviewing", "adopted"):
        fb.handle(conn, w["id"], "boss", True, {"status": st})
    for who, admin in (("boss", True), ("amy", False), ("bob", False)):
        lst = fb.listing(conn, who, admin)
        assert fb.summary(conn, who, admin) == {k: lst[k] for k in ("new", "my_results", "pending")}, who
