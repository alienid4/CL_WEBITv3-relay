"""守門：畫面上「N 個／N 張」的按鈕，點進去落地頁列出的筆數必須等於 N（U140 X09、X14）。

起因（12-20 跨功能連結調查）：首頁「11 個來源沒更新」點進去只列 2 個；7.5 憑證三個「查看」全落在「符合 8 筆／共 8 筆」。
使用者看到數字就會信，點進去對不上＝這個畫面的數字整個不可信。

三組已涵蓋：
  X13  6.2「SAN／FlashSystem／HMC／VIOS N 台未收集」的「查看」：按鈕數字＝後端 header.uncollected（開關關＝total − collected），
       落地頁帶 un=1、用 utils/deviceScope.ts 的 isUncollected 篩列。本檔用同一支後端端點函式的回應對照；
       前端那一半（真的掛元件數列數）在 vitest tests/collectUncollected.spec.ts。
  X14  7.5 憑證「要你處理」三顆「查看」：條件寫法放在 frontend/utils/certTodoQuery.json（頁面與本測試共用一份），
       這裡用後端同一份篩選（certs.query_items）算落地筆數，對照頁面按鈕上的數字（certs.summary 的卡片）。
  X09  首頁「資料來源」：按鈕數字與展開表的列數由前端同一支函式算（utils/todayFocus.ts），那一半在 vitest
       tests/todaySourcesLanding.spec.ts；這裡只守「看哪一個」不能又被改回連到另一個清單不同的頁面。

其餘「按鈕數字＝落地筆數」候選（尚未寫守門，列在交回報告的建議清單）：2.1 三個「查看」、6.1 待納管／失敗／已納管、
7.2～7.4 的失敗／過期標籤、納管進度四個數字連結。
"""
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))

import certs  # noqa: E402
import db  # noqa: E402

FRONT = ROOT / "APP" / "asset-module" / "frontend"
UTC = timezone.utc
NOW = datetime(2026, 11, 1, 0, 0, 0, tzinfo=UTC)


def _mk(conn, name, expiry=None, **kw):
    body = {"name": name, "environment": "正式", "endpoint": kw.pop("endpoint", "192.0.2.1"), "mount_type": "F5", **kw}
    iid = certs.create_item(conn, body, "u", True)["id"]
    if expiry:
        certs.add_observation(conn, iid, {"not_after": expiry}, "u")
    return iid


@pytest.fixture()
def conn(tmp_path):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    # 已過期 2、7 天內 1、8–30 天 2（其中一張剛好 30 天整）、31–60 天 1、正常 1、沒到期日 2；另有一張停用的已過期（不算）
    _mk(c, "exp1.example.test", "2026-10-31 00:00:00+00:00", endpoint="192.0.2.11")
    _mk(c, "exp2.example.test", "2026-10-01 00:00:00+00:00", endpoint="192.0.2.12")
    _mk(c, "d7.example.test", "2026-11-05 00:00:00+00:00", endpoint="192.0.2.13")
    _mk(c, "d30a.example.test", "2026-11-20 00:00:00+00:00", endpoint="192.0.2.14")
    _mk(c, "d30b.example.test", "2026-12-01 00:00:00+00:00", endpoint="192.0.2.15")          # 剛好 30 天整
    _mk(c, "d60.example.test", "2026-12-20 00:00:00+00:00", endpoint="192.0.2.16")
    _mk(c, "ok.example.test", "2027-06-01 00:00:00+00:00", endpoint="192.0.2.17")
    _mk(c, "none1.example.test", None, endpoint="192.0.2.18")
    _mk(c, "none2.example.test", None, endpoint="192.0.2.19")
    off = _mk(c, "off.example.test", "2026-09-01 00:00:00+00:00", endpoint="192.0.2.20")
    certs.set_active(c, off, False, "u", "retired")
    yield c
    c.close()


def _button_counts(conn):
    """跟 pages/v2/certs/index.vue 的 todo 同一套算法：已過期＝卡片 expired；30 天內＝d7＋d30；沒到期日＝none。"""
    cards = {c["key"]: c["count"] for c in certs.summary(conn, NOW)["cards"]}
    return {"expired": cards["expired"], "d30": cards["d7"] + cards["d30"], "none": cards["none"]}


def test_X14_7點5三顆查看_落地筆數等於按鈕數字(conn):
    mapping = json.loads((FRONT / "utils" / "certTodoQuery.json").read_text(encoding="utf-8"))
    assert set(mapping) == {"expired", "d30", "none"}, "每顆按鈕都要有自己的篩選條件"
    want = _button_counts(conn)
    assert want == {"expired": 2, "d30": 3, "none": 2}, want         # 種子資料本身對不對（避免兩邊一起算錯）
    for k, params in mapping.items():
        res = certs.query_items(conn, dict(params), now=NOW, size=0)
        assert res["matched"] == want[k], f"「查看」{k}：按鈕寫 {want[k]}，落地頁符合 {res['matched']} 筆（條件 {params}）"
        assert res["matched"] < res["total"], f"「查看」{k} 沒有篩選到任何東西（符合＝全部 {res['total']} 筆）"


def test_X14_落地頁的篩選條件只有各自那一個_不夾別的(conn):
    mapping = json.loads((FRONT / "utils" / "certTodoQuery.json").read_text(encoding="utf-8"))
    for k, params in mapping.items():
        assert len(params) == 1 and all(isinstance(v, str) for v in params.values()), (k, params)


def test_X14_頁面查看按鈕走goTodo_不再先go再改tab():
    src = (FRONT / "pages" / "v2" / "certs" / "index.vue").read_text(encoding="utf-8")
    assert re.search(r'@click="goTodo\(t\.k\)"', src), "「查看」要呼叫 goTodo（條件與頁籤一次寫進網址）"
    assert not re.search(r'@click="[^"]*t\.go\(\)', src), "又退回舊寫法：兩次 router.replace，後一次拿舊網址蓋掉篩選（12-20 三顆查看全落在未篩選清單）"
    assert "certTodoQuery.json" in src, "頁面要讀同一份條件檔，不要在頁面裡另寫一份"


def test_X09_首頁看哪一個_就地展開同一份清單_不連到別頁():
    src = (FRONT / "pages" / "v2" / "index.vue").read_text(encoding="utf-8")
    i = src.index('data-testid="src-stale-open"')
    seg = src[max(0, i - 120): i + 120]
    assert "dailycheck" not in seg, "「看哪一個」不可再連到 1.5 每日檢查的資料來源頁籤（那邊是另一份只有 2 個來源的清單）"
    assert "showStale" in seg
    assert "sourceTableRows(" in src and "staleSourceCount(" in src, "按鈕數字與展開表要用 utils/todayFocus.ts 同一組函式"


def _uncollected_rows(body):
    """前端落地頁的挑列（utils/deviceScope.ts isUncollected；三層開著時預設範圍＝待處理）。"""
    rows = body["items"]
    if body.get("layers"):
        rows = [r for r in rows if r.get("layer") in ("in_use", "pending")]
    return [r for r in rows if not r.get("unlisted")
            and (not r["basis"]["collected_at"] if r.get("basis") else not r.get("collected"))]


@pytest.mark.parametrize("layers", ["1", "0"])
@pytest.mark.parametrize("kind", ["san", "flash", "hmc", "vios"])
def test_X13_6點2查看未收集_落地筆數等於按鈕數字(tmp_path, kind, layers):
    import device_reach
    import device_scope
    import lifecycle
    from routers import assets, flash, system, vios

    endpoint = {"san": assets.san_switches_endpoint, "flash": flash.flash_systems_endpoint,
                "hmc": system.hmc_consoles_endpoint, "vios": vios.vios_hosts_endpoint}[kind]
    model = {"san": "Brocade G620", "flash": "IBM FlashSystem 5300", "hmc": "IBM HMC 7063", "vios": "IBM VIOS"}[kind]
    table = {"san": "san_switch", "flash": "flash_system", "hmc": "hmc_console", "vios": "vios_host"}[kind]
    p = tmp_path / "x13.db"
    db.init_db(p)
    c = db.get_connection(p)
    try:
        for i in range(1, 6):
            db.insert_hardware(c, asset_serial=f"X13-{i}", hostname=f"{kind}-{i}", ip=f"10.99.1.{i}", device_model=model)
        for i in (1, 2):                                                    # 收過兩台
            c.execute(f"INSERT INTO {table} (ip, collected_at) VALUES (?, '2026-12-20 01:00:00')", (f"10.99.1.{i}",))
        # 不該混進按鈕數字或落地清單的三種：疑似沒在用（人工確認）、已退役、沒登記（手動輸入 IP 收失敗）
        db.insert_hardware(c, asset_serial="X13-6", hostname=f"{kind}-6", ip="10.99.1.6", device_model=model,
                           asset_status=sorted(lifecycle.RETIRED_STATUS)[0])
        c.commit()
        key = next(g["key"] for g in device_scope.build(c, kind)["active"] if "10.99.1.5" in g["ips"])
        assert device_scope.set_marks(c, kind, [key], "not_in_use", "測試", "u")["affected"] == 1
        device_reach.record_attempt(c, kind, "10.99.1.99", False, "timed out", "u")
        c.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                  (device_scope.SETTING_LAYERS, layers))
        c.commit()
        body = endpoint(scope="all", session=None, conn=c)
        assert bool(body.get("layers")) is (layers == "1")
        # 跟 pages/v2/collect.vue 的 leftOf 同一套算法
        button = body["header"]["uncollected"] if body.get("layers") else body["total"] - body["collected"]
        landing = sorted(r["ip"] for r in _uncollected_rows(body))
        # 三層開：只有 3、4（5 疑似沒在用、6 已退役、99 沒登記都不算）。三層關是舊清單口徑：沒有分層，5、6 照舊在清單與台數裡，99 不算
        want = ["10.99.1.3", "10.99.1.4"] + ([] if layers == "1" else ["10.99.1.5", "10.99.1.6"])
        assert landing == want
        assert button == len(want)
    finally:
        c.close()


def test_X13_四顆查看都帶只看未收集_四個頁籤都認得():
    src = (FRONT / "pages" / "v2" / "collect.vue").read_text(encoding="utf-8")
    assert len(re.findall(r"台未收集`, un: '1'", src)) == 4
    assert "t.un ? { un: t.un }" in src
    for name in ("San", "Flash", "Hmc", "Vios"):
        comp = (FRONT / "components" / "v2" / f"{name}.vue").read_text(encoding="utf-8")
        # 先編項次再篩（篩了「只看未收集」項次不重編）：篩的仍是 ds.pick 出來的那份
        assert "uncollectedOnly(ds.pick(items.value).map(" in comp and "__no: i + 1 })), un.value)" in comp, name
        assert "<DeviceUncollectedChip />" in comp, name
