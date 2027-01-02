"""2.118.0（W-U100）選單項目顯示／隱藏＋指定首頁：/api/v2/nav-visibility。
讀＝登入即可、寫＝管理員；存在獨立的 app_settings.nav_v2_visibility（不放進 nav_layout_v2，回到預設／匯入不會洗掉）；
三條存檔檢查（不可藏系統設定、一般使用者除系統設定外至少剩一頁、首頁要看得到）；操作紀錄記「網址＋編號名稱」。
前端的過濾、路由守門、動態落地頁見 frontend/tests/navVisibility.spec.ts。"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import api  # noqa: E402
import db  # noqa: E402
import nav_prefs  # noqa: E402
from fastapi import HTTPException  # noqa: E402

ADMIN = {"username": "admin"}
USER = {"username": "alice"}
FE = ROOT / "APP" / "asset-module" / "frontend"
CAT = [
    {"to": "/v2", "no": "1.1", "label": "今日概況"},
    {"to": "/v2/changes", "no": "1.2", "label": "異動與異常"},
    {"to": "/v2/hosts", "no": "2.1", "label": "主機查詢"},
    {"to": "/v2/forecast", "no": "1.7", "label": "趨勢預警（影子）", "admin": True},
    {"to": "/v2/settings", "no": "⚙", "label": "系統設定"},
    {"to": "/v2/devkit", "no": "🛠", "label": "開發協作", "admin": True},
]


def _conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    return db.get_connection(p)


def _setting(c, key):
    r = c.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return json.loads(r[0]) if r and r[0] else None


def _put(c, hidden, home=None, session=ADMIN, catalog=CAT):
    return api.nav_v2_visibility_put(api.NavV2VisibilityBody(hidden=hidden, home=home, catalog=catalog), session=session, conn=c)


def test_預設全部顯示_一般人讀得到_只有管理員能改(tmp_path):
    c = _conn(tmp_path)
    r = api.nav_v2_visibility_get(session=USER, conn=c)
    assert r["hidden"] == [] and r["home"] is None and r["can_edit"] is False and r["locked"] == ["/v2/settings"]
    assert api.nav_v2_visibility_get(session=ADMIN, conn=c)["can_edit"] is True
    with pytest.raises(HTTPException) as e:
        _put(c, ["/v2"], session=USER)
    assert e.value.status_code == 403
    assert _setting(c, nav_prefs.V2_VIS_KEY) is None, "被擋下來不可以留下任何設定"


def test_存讀_一般人讀到同一份_操作紀錄記網址加名稱(tmp_path):
    c = _conn(tmp_path)
    r = _put(c, ["/v2", "/v2/devkit"], home="/v2/hosts")
    assert r["hidden"] == ["/v2", "/v2/devkit"] and r["home"] == "/v2/hosts" and r["updated_by"] == "admin"
    got = api.nav_v2_visibility_get(session=USER, conn=c)
    assert got["hidden"] == ["/v2", "/v2/devkit"] and got["home"] == "/v2/hosts"
    act = c.execute("SELECT action FROM activity_log WHERE path = '/api/v2/nav-visibility' ORDER BY id DESC").fetchone()[0]
    assert "隱藏" in act and "/v2（1.1 今日概況）" in act and "/v2/devkit（🛠 開發協作）" in act
    assert "首頁" in act and "/v2/hosts（2.1 主機查詢）" in act
    # 放回一項：紀錄寫「放回」＋鍵值名稱
    _put(c, ["/v2/devkit"], home="/v2/hosts")
    act = c.execute("SELECT action FROM activity_log WHERE path = '/api/v2/nav-visibility' ORDER BY id DESC").fetchone()[0]
    assert "放回：/v2（1.1 今日概況）" in act


def test_獨立設定鍵_選單排列回到預設不會洗掉隱藏清單(tmp_path):
    c = _conn(tmp_path)
    _put(c, ["/v2"])
    api.nav_v2_layout_put(api.NavV2LayoutBody(layout=[{"no": "1", "items": ["/v2/changes", "/v2"]}]), session=ADMIN, conn=c)
    api.nav_v2_layout_reset(session=ADMIN, conn=c)
    assert _setting(c, nav_prefs.V2_VIS_KEY)["hidden"] == ["/v2"]
    assert nav_prefs.V2_VIS_KEY != nav_prefs.V2_LAYOUT_KEY


def test_檢查一_系統設定不可藏(tmp_path):
    c = _conn(tmp_path)
    with pytest.raises(HTTPException) as e:
        _put(c, ["/v2/settings"])
    assert e.value.status_code == 400 and "系統設定" in e.value.detail
    assert _setting(c, nav_prefs.V2_VIS_KEY) is None


def test_檢查二_一般使用者除系統設定外至少剩一頁(tmp_path):
    c = _conn(tmp_path)
    # 藏掉所有一般人看得到的頁，只剩管理員頁與系統設定 → 擋
    with pytest.raises(HTTPException) as e:
        _put(c, ["/v2", "/v2/changes", "/v2/hosts"])
    assert e.value.status_code == 400 and "至少要留一頁" in e.value.detail
    assert _setting(c, nav_prefs.V2_VIS_KEY) is None
    # 留一頁就可以
    assert _put(c, ["/v2", "/v2/changes"])["hidden"] == ["/v2", "/v2/changes"]


@pytest.mark.parametrize("home", ["/v2", "/v2/devkit", "/v2/nope"])
def test_檢查三_首頁要選一般使用者看得到的頁(tmp_path, home):
    c = _conn(tmp_path)
    with pytest.raises(HTTPException) as e:
        _put(c, ["/v2"], home=home)          # 被藏的、只給管理員的、不認得的都不行
    assert e.value.status_code == 400 and "首頁" in e.value.detail
    assert _setting(c, nav_prefs.V2_VIS_KEY) is None


@pytest.mark.parametrize("hidden,catalog", [
    (["/v2/nope"], CAT),                    # 不在目前程式選單裡
    (["javascript:alert(1)"], CAT),
    (["/v2?x=1"], CAT),
    ("不是清單", CAT),
    (["/v2"], []),                          # 沒帶項目清單＝沒辦法檢查，不准存
])
def test_形狀不對一律400_不留半套(tmp_path, hidden, catalog):
    c = _conn(tmp_path)
    with pytest.raises(HTTPException) as e:
        api.nav_v2_visibility_put(api.NavV2VisibilityBody.model_construct(hidden=hidden, home=None, catalog=catalog), session=ADMIN, conn=c)
    assert e.value.status_code == 400
    assert _setting(c, nav_prefs.V2_VIS_KEY) is None


@pytest.mark.parametrize("raw", [
    "[1, 2]",                                  # 不是 dict
    '"str"',                                   # 不是 dict
    "{壞掉的 json",                             # 不是合法 JSON
    '{"hidden": "/v2"}',                       # hidden 不是 list
    '{"hidden": [1, "/v2"]}',                  # 元素不是字串
    '{"hidden": [], "home": 5}',               # home 不是字串
])
def test_R1_設定值損壞_讀回200全部顯示_標corrupted_PUT覆蓋修復(tmp_path, raw):
    """2.118.0 R1（審查必修 2）：損壞不可以 500（管理員從畫面救不回）；當空設定（全部顯示）＋corrupted，存一次就修好。"""
    c = _conn(tmp_path)
    c.execute("INSERT INTO app_settings (key, value) VALUES (?, ?)", (nav_prefs.V2_VIS_KEY, raw))
    c.commit()
    for who in (USER, ADMIN):
        r = api.nav_v2_visibility_get(session=who, conn=c)
        assert r["hidden"] == [] and r["home"] is None and r["corrupted"] is True
    w = _put(c, ["/v2"], home="/v2/hosts")
    assert w["hidden"] == ["/v2"] and w["corrupted"] is False
    r = api.nav_v2_visibility_get(session=USER, conn=c)
    assert r["corrupted"] is False and r["hidden"] == ["/v2"] and r["home"] == "/v2/hosts"
    act = c.execute("SELECT action FROM activity_log WHERE path = '/api/v2/nav-visibility' ORDER BY id DESC").fetchone()[0]
    assert "覆蓋修復損壞的設定" in act


def test_R1_正常設定不算損壞(tmp_path):
    c = _conn(tmp_path)
    assert api.nav_v2_visibility_get(session=USER, conn=c)["corrupted"] is False      # 沒設過
    _put(c, ["/v2"])
    assert api.nav_v2_visibility_get(session=USER, conn=c)["corrupted"] is False
    act = c.execute("SELECT action FROM activity_log WHERE path = '/api/v2/nav-visibility' ORDER BY id DESC").fetchone()[0]
    assert "修復" not in act


def test_權限表登記():
    import access_policy
    assert access_policy.level_for("PUT", "/api/v2/nav-visibility") == "admin"
    assert access_policy.level_for("GET", "/api/v2/nav-visibility") == "viewer"


def test_程式裡沒有寫死要藏的頁():
    """隱藏名單只能是設定：前端 V2_NAV 不可以帶 hidden 欄位，後端預設是空清單。"""
    nav = (FE / "composables" / "useNavV2.ts").read_text(encoding="utf-8")
    assert "hidden:" not in nav
    src = Path(nav_prefs.__file__).read_text(encoding="utf-8")
    assert "V2_VIS_LOCKED = (\"/v2/settings\",)" in src


def test_畫面接上_放在功能開關頁_選單管理只留連結():
    pv = (FE / "components" / "v2" / "PageVisibility.vue").read_text(encoding="utf-8")
    for s in ("/api/v2/nav-visibility", "只藏入口，不是權限控管；要真的停用請用功能開關", "整組隱藏", "整組顯示", "只影響這一台", "頁面（只藏入口）"):
        assert s in pv, s
    # 「目前全部顯示」是設定損壞時的狀態說明（R1 必修 2），不是按鈕；除此之外不可以有「全部顯示」
    assert "全部顯示" not in pv.replace("頁面設定損壞，目前全部顯示", ""), "不要「全部顯示」一鍵（Antigravity 1b）：改成勾選後批次放回"
    mods = (FE / "components" / "v2" / "Modules.vue").read_text(encoding="utf-8")
    assert "<V2PageVisibility />" in mods and "模組（停用功能）" in mods
    ed = (FE / "components" / "v2" / "NavEditor.vue").read_text(encoding="utf-8")
    assert "要隱藏頁面 →" in ed and "method: 'PUT', body: { hidden" not in ed
