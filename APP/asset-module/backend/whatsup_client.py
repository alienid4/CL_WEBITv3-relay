"""WhatsUp Gold REST API 用戶端（唯讀）。

登入：POST /api/v1/token（OAuth2 password grant）→ `Authorization: Bearer <access_token>`。
讀取：裝置清單（overview）、群組裝置（card，補群組名稱）、單台狀態（補有問題的監視項目與起始時間）。
全程只讀，不改 WhatsUp 的任何設定。硬體告警一律以 WhatsUp 為準，本系統不另外掃硬體。
"""
from __future__ import annotations

import integration_http as ih
import whatsup_constants as C


class WhatsupError(Exception):
    """WhatsUp Gold 回報的錯誤或不認得的回應。訊息已清掉機密。"""


def pick(d: dict, keys: tuple[str, ...]):
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return v
    return None


MONITOR_LIMIT = 100          # 單台監控明細一次最多拿幾筆（＝wug_alert.MAX_MONITORS）；拿滿代表可能還有，呼叫端當「明細不完整」


class WhatsupClient:
    def __init__(self, base_url: str, username: str, password: str, transport: ih.Transport,
                 timeout: float = ih.DEFAULT_TIMEOUT):
        self.base = ih.normalize_base_url(base_url)
        self._user, self._pw = username, password
        self._t = transport
        self._timeout = timeout
        self._token: str | None = None

    def _secrets(self) -> list[str]:
        return [self._pw, self._token or ""]

    def _fail(self, what: str, res: ih.HttpResult) -> WhatsupError:
        msg = ""
        if isinstance(res.body, dict):
            msg = str(res.body.get("error_description") or res.body.get("error") or res.body.get("message") or "")
        return WhatsupError(f"{what}失敗（HTTP {res.status}）{('：' + ih.scrub(msg, self._secrets())) if msg else ''}")

    def acquire_token(self) -> None:
        try:
            res = self._t.request("POST", self.base + C.TOKEN_PATH, headers={"Accept": "application/json"},
                                  form={"grant_type": "password", "username": self._user, "password": self._pw},
                                  timeout=self._timeout)
        except ih.TransportError as exc:
            raise WhatsupError(ih.scrub(exc, self._secrets())) from exc
        if res.status in (400, 401, 403):
            raise WhatsupError("登入失敗：帳號或密碼不正確")
        if res.status != 200 or not isinstance(res.body, dict) or not res.body.get("access_token"):
            raise self._fail("登入", res)
        self._token = str(res.body["access_token"])

    def _get(self, path: str, params: dict | None = None, retry: bool = True) -> ih.HttpResult:
        if self._token is None:
            self.acquire_token()
        try:
            res = self._t.request("GET", self.base + path, headers={"Authorization": f"Bearer {self._token}", "Accept": "application/json"},
                                  params=params, timeout=self._timeout)
        except ih.TransportError as exc:
            raise WhatsupError(ih.scrub(exc, self._secrets())) from exc
        if res.status == 401 and retry:
            self._token = None
            self.acquire_token()
            return self._get(path, params, retry=False)
        return res

    def _pages(self, path: str, base_params: dict, what: str) -> list[dict]:
        """依 paging.nextPageId 翻頁；任何一頁失敗就丟錯（不回半份清單假裝完整）。"""
        out: list[dict] = []
        page_id = None
        for _ in range(C.MAX_PAGES):
            params = {**base_params, "limit": C.PAGE_LIMIT}
            if page_id:
                params["pageId"] = page_id
            res = self._get(path, params)
            if res.status != 200 or not isinstance(res.body, dict):
                raise self._fail(f"讀取{what}", res)
            data = res.body.get("data") or {}
            items = data.get("devices") if isinstance(data, dict) else None
            out.extend(d for d in (items or []) if isinstance(d, dict))
            page_id = (res.body.get("paging") or {}).get("nextPageId")
            if not page_id:
                return out
        raise WhatsupError(f"讀取{what}：分頁超過 {C.MAX_PAGES} 頁，疑似分頁資訊異常，已中止")

    def devices_overview(self) -> list[dict]:
        return self._pages(C.DEVICES_OVERVIEW_PATH, dict(C.DEVICES_OVERVIEW_PARAMS), "裝置清單")

    def group_devices(self) -> list[dict]:
        return self._pages(C.GROUP_DEVICES_PATH, dict(C.GROUP_DEVICES_PARAMS), "群組裝置")

    def group_status(self) -> dict:
        """群組 -1（全部裝置）的狀態總數：totalDevices、stateSummaries（已實測，0.76 秒）。"""
        res = self._get(C.GROUP_STATUS_PATH)
        if res.status != 200 or not isinstance(res.body, dict):
            raise self._fail("讀取群組狀態", res)
        data = res.body.get("data")
        return data if isinstance(data, dict) else {}

    def device_monitors(self, device_id: str) -> list[dict]:
        """一台裝置每個監控項目的狀態（view=status，已實測）。回應形狀跟中繼收集腳本 Read-Monitors 同樣兩種都收。"""
        res = self._get(C.DEVICE_MONITORS_STATUS_PATH.format(id=device_id), {"view": "status", "limit": MONITOR_LIMIT})
        if res.status != 200 or not isinstance(res.body, dict):
            raise self._fail("讀取監控項目", res)
        data = res.body.get("data")
        if data is None or data == {}:
            return []                     # 合法：這台沒有監控項目
        if isinstance(data, list):
            return [m for m in data if isinstance(m, dict)]
        if isinstance(data, dict):
            for k in ("monitors", "activeMonitors", "items"):
                if isinstance(data.get(k), list):
                    return [m for m in data[k] if isinstance(m, dict)]
        raise WhatsupError("讀取監控項目：回應裡沒有監控清單")

    def device_status(self, device_id: str) -> dict:
        res = self._get(C.DEVICE_STATUS_PATH.format(id=device_id))
        if res.status != 200 or not isinstance(res.body, dict):
            raise self._fail("讀取裝置狀態", res)
        data = res.body.get("data")
        return data if isinstance(data, dict) else res.body
