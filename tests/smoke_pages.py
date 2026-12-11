#!/usr/bin/env python3
"""部署後冒煙測試：登入後把每一頁都打一次，看有沒有頁面壞掉。

**為什麼需要這支**（2026-08-15 使用者問「改 A 死 B 怎麼預防」時做的）：
後端有 490 個自動測試，改壞了會立刻紅燈；但**前端一個測試都沒有**，而
`nuxt build` 通過不代表頁面打得開——Vue 樣板是執行期才解析變數的。

今天就發生一次：把 vCenter 那塊從系統設定搬走之後，設定頁還留著 `vc.enabled`、
`vcHealth.status` 這些已經不存在的參考。build 一路綠燈，但實際打開設定頁會炸。
那次是靠人工 grep 抓到的——靠紀律不靠工具，遲早會漏。

**這支抓得到什麼、抓不到什麼**（講清楚，免得誤以為有它就安全）：
  抓得到：SSR 期間丟例外的頁面（存取 undefined 的屬性、composable 用錯…）→ 5xx
  抓不到：畫面渲染出來但內容是空的、按鈕點下去才壞、樣式跑版
所以它是**下限**不是保證：能過不代表沒問題，不能過就一定有問題。

用法：
    python tests/smoke_pages.py --base http://YOUR_SERVER_IP:3000 \\
        --api http://YOUR_SERVER_IP:8000 --user admin --password '...'
**一定要帶帳密**：沒帶的話每一頁都會被導去 /login，等於什麼都沒驗到，所以判失敗。

實測驗證過它真的有效（2026-08-15）：在 drift.vue 的樣板植入
`{{ removedObject.status }}`（重現當天 vCenter 搬移後留下的殘存參考），
`nuxt build` 回報 **0 個錯誤**，這支回報 **/drift HTTP 500**。
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar

# 要巡的頁面。**新增頁面時要記得加進來**——漏了就等於那頁沒有任何防護。
# 帶參數的動態頁（/assets/{serial}）用一個已知存在的值，找不到就跳過，
# 不要因為測試資料不同就整包紅燈。
# 設計上就會轉走的頁（不是登入失效）：pages/index.vue 以 definePageMeta({ redirect: '/v2' }) 把首頁導到 2.x 首頁。
INTENDED_REDIRECTS = {"/"}

STATIC_PAGES = [
    "/", "/incident", "/rack-diagram", "/issues", "/scan-results", "/assets", "/assets/new",
    "/documents", "/segments", "/data-quality", "/import", "/adopt", "/pipeline",
    "/collect-account",
    "/golive", "/drift", "/accounts", "/account-matrix", "/account-ops",
    "/services", "/eos", "/topology", "/settings",
    # 2026-09-20 教訓：新頁沒加進這份清單＝那頁完全沒有防護。
    # 當天 /reports/scan-gaps 的標註面板把第二個 <tr> 寫在 v-for 外面，
    # pytest 全綠、nuxt build 也綠，公司打開卻整頁空白（console 連噴
    # Cannot read properties of undefined）。這支就是專門擋這種的，它卻沒被叫到。
    "/number-check", "/reports/scan-gaps", "/reports/host-sources",
    "/reports/system-group", "/reports/physical-distribution", "/reports/system-overview",
    "/reports/business-systems", "/reports/classify", "/reports/monthly",
    "/hosts", "/software", "/relocation", "/batch-onboard", "/san", "/hmc",
    "/anomalies", "/distribution", "/features", "/blast",
    # 2026-09-21：/architecture 一直不在清單裡，所以它白頁過兩次都沒被擋下來。
    # /ocp 是它的第二＋三層（版本／風險／逐台狀態），一起顧。
    "/architecture", "/ocp",
    "/patch",
    "/corrections",           # 3-15 系統校正清單（2026-10-21 補）
    "/config-audit",          # 9-2 組態檢核（B-15）
    "/scan-shells",           # 掃描空殼併回（2026-10-16）
    "/machine-key",           # Q79 2026-10-16
    "/count-bridge",          # 7 對帳橋（2026-10-26）
    "/health-check",          # 9-3 主機自我檢查——一直漏在清單外，補上
    "/blast?view=map",        # 4-2 系統主機部署圖頁簽（2026-10-22，跟 4-1 共用 SystemMap）
    "/datacenter",            # 4-5 機房架構圖（2026-10-22）
    "/storage",               # 4-6 儲存容量（2026-10-22）
    "/model-specs",           # 型號規格表（2026-10-22）
    "/changes", "/oncall",    # 每日變化報告、值班一頁卡（v1.500.0）
    "/risk", "/contacts",     # 設備風險、聯絡資訊（v1.499.0）
    "/data-fix", "/lifecycle",  # 補登分派、新設備生命週期（v1.499.1）
    "/print/rack-sheet?room=x",   # A4 盤點表（列印頁，沒有這個機房也要 200 不是 500）
    "/print/labels?room=x",       # 標籤貼紙
    # 分頁是 client 端切換的，但 ?tab= 進來時 SSR 就會渲染那一塊，
    # 所以帶參數巡才真的有巡到「寄信設定」那一頁的內容（B-19）。
    "/settings?tab=mail",
]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不要跟著轉址走。

    第一版沒擋，urllib 預設會自動跟著 302 跑到 /login 拿到 200，於是整份報告
    「19 頁全綠」——但那 19 個 200 全部是同一個登入頁，一頁都沒真的渲染到。
    測試自己給假綠燈比沒有測試更危險，所以這裡明確擋掉，讓轉址如實顯示成 302。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(CookieJar()), _NoRedirect
    )


def login(opener, api: str, user: str, password: str) -> str:
    """登入並回傳可直接帶著走的 Cookie 標頭字串。

    回傳字串而不是靠 cookie jar 自動帶：session cookie 綁在 API 的網域上，
    前端如果是另一個主機/埠（開發時很常見），jar 就不會把它帶過去，
    結果每一頁都被導去登入頁——測試看起來全紅，其實只是 cookie 沒送到。
    """
    body = json.dumps({"username": user, "password": password}).encode()
    req = urllib.request.Request(
        f"{api}/api/auth/login", data=body,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    try:
        with opener.open(req, timeout=20) as r:
            if r.status != 200:
                return ""
            jar = next(h for h in opener.handlers
                       if isinstance(h, urllib.request.HTTPCookieProcessor)).cookiejar
            return "; ".join(f"{c.name}={c.value}" for c in jar)
    except urllib.error.HTTPError as e:
        print(f"  登入失敗：HTTP {e.code}")
        return ""
    except OSError as e:
        print(f"  登入失敗：{e}")
        return ""


# [B-20] 有些頁不是「回 200 就好」：
#   ・/patch 的內容必須是**包裝頁**（Nuxt 那一頁），不是被 public/ 底下的靜態檔蓋掉
#     （2026-09-21 在 221 踩到：public/patch/ 蓋掉路由 → 工具的相對路徑腳本全部 404）
#   ・包裝頁要載得動的靜態資源，自己也要回 200
MUST_CONTAIN = {
    "/patch": ("/patch-app/index.html",),      # iframe 指向靜態包＝包裝頁真的有渲染
    "/v2/patch": ("/patch-app/index.html",),   # 舊 /patch 導到這裡，跟過去也要驗內容
}
MUST_LOAD = ["/patch-app/index.html", "/patch-app/js/store.js", "/patch-app/js/main.js"]

# 資產詳細頁的分頁（/assets/{serial}?tab=…）：SSR 會渲染那一個分頁的元件。序號從 API 現查一筆
# （先找 Windows，沒有就任一台）；查不到就跳過、印出原因，不因測試資料不同而整包紅燈。
# 2026-10-21：排程分頁（Windows 排程的重點欄位＋點列展開）加進來。
ASSET_TABS = ["schedule"]


def asset_tab_pages(opener, api: str | None, cookie: str) -> list[str]:
    if not (api and cookie):
        return []
    for qs in ("platform=windows&limit=1", "limit=1"):
        req = urllib.request.Request(f"{api.rstrip('/')}/api/assets?{qs}", headers={"Cookie": cookie})
        try:
            with opener.open(req, timeout=30) as r:
                rows = json.loads(r.read().decode("utf-8", "ignore") or "[]")
        except (OSError, ValueError) as e:
            print(f"  資產分頁跳過：查不到資產序號（{e}）")
            return []
        if isinstance(rows, list) and rows and rows[0].get("asset_serial"):
            serial = urllib.parse.quote(str(rows[0]["asset_serial"]), safe="")
            return [f"/assets/{serial}?tab={t}" for t in ASSET_TABS]
    print("  資產分頁跳過：資料庫裡沒有資產")
    return []


def v2_target(base: str, location: str) -> str | None:
    """導轉目的地是同一台的 /v2/ 頁（不是登入頁）就回它的「路徑＋查詢」，否則 None。"""
    if not location:
        return None
    loc = urllib.parse.urlsplit(urllib.parse.urljoin(base.rstrip("/") + "/", location))
    own = urllib.parse.urlsplit(base)
    if (loc.scheme, loc.netloc) != (own.scheme, own.netloc):
        return None
    if not loc.path.startswith("/v2/") or "login" in loc.path.lower():
        return None
    if "disabled" in urllib.parse.parse_qs(loc.query):   # 功能被關掉的導轉＝原頁沒渲染，不算 OK
        return None
    return loc.path + (f"?{loc.query}" if loc.query else "")


def check(opener, base: str, path: str, cookie: str = "") -> tuple[str, int, str]:
    headers = {"Cookie": cookie} if cookie else {}
    req = urllib.request.Request(base + path, method="GET", headers=headers)
    try:
        with opener.open(req, timeout=30) as r:
            body = ""
            need = MUST_CONTAIN.get(path)
            if need:
                body = r.read(400_000).decode("utf-8", "ignore")
                missing = [s for s in need if s not in body]
                if missing:
                    # 用 599 這個「不是真的 HTTP 狀態」標示：回了 200 但內容不對
                    return path, 599, "頁面回 200 但內容不對，少了：" + "、".join(missing)
            return path, r.status, ""
    except urllib.error.HTTPError as e:
        # 5xx＝頁面渲染時炸了，這就是要抓的東西；3xx 是被擋在登入外（沒真的渲染）——或舊網址導到 V2（detail＝導去哪）
        if 300 <= e.code < 400:
            return path, e.code, e.headers.get("Location") or ""
        detail = ""
        try:
            detail = e.read(400).decode("utf-8", "ignore").replace("\n", " ")[:200]
        except Exception:  # noqa: BLE001 - 讀不到內文不影響判定
            pass
        return path, e.code, detail
    except OSError as e:
        return path, 0, str(e)


def main() -> int:
    # Windows 主控台預設 cp950，印 ✔/✘ 會直接丟 UnicodeEncodeError——
    # 測試自己因為輸出編碼而崩潰，會被誤讀成「測試環境有問題」而不是「頁面壞了」。
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001 - 不支援就算了，不值得為此中斷
        pass

    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True, help="前端網址，例：http://YOUR_SERVER_IP:3000")
    ap.add_argument("--api", help="後端網址（要登入才給）")
    ap.add_argument("--user")
    ap.add_argument("--password")
    # 部署腳本用：直接給已知可用的 session cookie（221 有 /opt/webit3/.verify_token），
    # 不必在腳本裡塞密碼。沒有帳密也沒有 token 就照舊判失敗（避免假綠燈）。
    ap.add_argument("--token", help="session_token（免帳密，部署後驗證用）")
    args = ap.parse_args()

    opener = _opener()
    cookie = ""
    if args.token:
        cookie = args.token.strip()
        # 2.072.0：deploy.sh 傳進來的是 token 值本身，要組成「session_token=值」——以前少了名稱，
        # 221 一直是登入停用才沒被發現；12-01 恢復登入後 63 頁全被導去登入頁
        if "=" not in cookie:
            cookie = f"session_token={cookie}"
        print("使用 session token（免登入）")
    elif args.api and args.user and args.password:
        cookie = login(opener, args.api, args.user, args.password)
        print(f"登入 {args.user}：{'成功' if cookie else '失敗'}")
    logged_in = bool(cookie)

    bad, redirected = [], []
    pages = STATIC_PAGES + asset_tab_pages(opener, args.api, cookie)
    for path in pages:
        p, code, detail = check(opener, args.base.rstrip("/"), path, cookie)
        mark = "ok "
        if code >= 500 or code == 0:
            mark = "壞 "
            bad.append((p, code, detail))
        elif code in (301, 302, 303, 307, 308) and p in INTENDED_REDIRECTS:
            mark = "ok→"
        elif code in (301, 302, 303, 307, 308) and (v2 := v2_target(args.base, detail)):
            # 2.058.20：V2 翻新後舊網址導到 /v2/ 對應頁＝刻意的；跟過去，那一頁要真的打得開才算 OK
            _, c2, d2 = check(opener, args.base.rstrip("/"), v2, cookie)
            if 200 <= c2 < 300:
                mark = "ok→"
                p = f"{p} → {v2}"
            elif c2 >= 500 or c2 == 0:
                mark = "壞 "
                bad.append((f"{p} → {v2}", c2, d2))
            else:
                mark = "轉 "
                redirected.append(f"{p} → {v2}")
        elif code in (301, 302, 303, 307, 308):
            mark = "轉 "
            redirected.append(p)
        print(f"  {mark} {code:>3}  {p}")

    # [B-20] 包裝頁要用到的靜態資源自己也要能載（相對路徑被解析錯會全部 404）
    for path in MUST_LOAD:
        p, code, detail = check(opener, args.base.rstrip("/"), path, cookie)
        mark = "ok " if 200 <= code < 300 else "壞 "
        if not (200 <= code < 300):
            bad.append((p, code, detail or "靜態資源載不到"))
        print(f"  {mark} {code:>3}  {p}")

    print()
    if bad:
        print(f"✘ {len(bad)} 頁壞掉：")
        for p, code, detail in bad:
            print(f"    {p}  HTTP {code}  {detail}")
        return 1

    if redirected:
        # 被導去登入＝那一頁根本沒渲染。帶了帳密還被導轉更嚴重（登入沒生效），
        # 這種情況一定要算失敗，否則整份報告會是空心的綠燈。
        print(f"✘ {len(redirected)} 頁被導轉（沒有真的渲染到）：{', '.join(redirected)}")
        if logged_in:
            print("   已登入卻仍被導轉，登入狀態可能沒帶進請求。")
        else:
            print("   沒帶 --user/--password，等於什麼都沒驗到。")
        return 1

    print(f"✔ {len(pages)} 頁都有渲染出來且沒有 5xx"
          f"{'（已登入）' if logged_in else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
