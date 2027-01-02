"""OCP（OpenShift）叢集 API 唯讀收集（U86，2.113.0；設計 AI/OCP對策_叢集API唯讀收集_2026-12-15.md）。

## 為什麼這樣做

OCP 節點（RHCOS）**不納管**：不 SSH、不建帳號、不 oc debug、不裝 agent——擋 OCP 的既有邏輯完全不動
（collect_dispatch.STATUS_NOT_ONBOARDABLE、onboard_engine 的 rhcos／ostree fail-closed）。
要知道節點的實際版本與健康，比照 VMware 走平台 API：對每座叢集的 `https://api.<叢集>:6443` **只做 GET**：

  * /api/v1/nodes（limit／continue 分頁）：名稱、InternalIP、角色標籤、Ready、RHCOS 版本、kernel、kubelet、systemUUID、CPU／記憶體
  * /apis/config.openshift.io/v1/clusterversions/version：版本、最近一次更新狀態、Progressing／Available／Failing
  * /apis/config.openshift.io/v1/clusteroperators：Degraded=True 或 Available=False 的元件名

## 寫死的保護

1. **只有 GET**：送出請求的唯一函式 `_send` 一進來就檢查方法，不是 GET 直接丟錯；模組裡沒有任何別的送出路徑。
2. **TLS 一律驗證**：可貼公司自訂 CA（PEM，貼了就只信這張，不混系統信任清單）；**沒有**略過驗證的選項；API 網址只收 https://。
3. **權杖加密存放**（credential_store 同一把 Fernet 金鑰），任何 API 都不回傳權杖，只回「已設定」與人填的到期日；
   每次取用寫 credential_use_audit（名稱 ocp:<叢集>）。權杖到期前 14 天在狀態標出。
4. **每次請求都有逾時**（連線 5 秒、讀取 20 秒）＋**每座整輪總時限**（CLUSTER_BUDGET 秒）＋**回應大小上限**（MAX_BODY_BYTES，串流讀、
   超過就中止）；同一座連續兩次連不上、或 401／403 就停這座、標失敗，其他叢集照跑。
5. **收不到不清空**：快照表每座一列，這次沒拿到的部分保留上次的值，狀態標失敗／只收到一半；ok_at 只在三部分都讀到時刷新，
   過了 STALE_HOURS 沒有完整成功、或節點清單超過 NODES_STALE_HOURS 沒更新，標過期。
7. **網址防呆**：只收 https://；擋 link-local（169.254.0.0/16、fe80::/10，含雲端中繼資料位址）與 multicast（填的位址與
   實際解析出來的位址都看）；不吃環境變數的代理（trust_env=False）。不擋 127.0.0.1（測試機的假叢集 API 在本機），設定只有 admin 能改。
8. **讀取路徑不建表、不 commit**：建表只在 init_db 與寫入路徑（存設定、收集）；讀的時候表不存在＝待設定。
9. **一般登入者看得到的只有狀態與數字**：底層錯誤訊息、權杖到期日、執行明細（誰按的、每座原因）只給 admin（設定頁）。
6. **盤中靜默窗**：排程（每天一次，預設 18:30）守 `ocp_api_tick`；人工「立即收集」在窗內要二次確認、帶票證；「測試連線」走 manual_diag。

## 2.116.0（U89 第一階段）：叢集層盤點
同一輪再讀唯讀角色 webit3scan-readonly 有的十項（users、groups、identities、oauths、clusterroles、clusterrolebindings、
rolebindings、SCC、Operator subscriptions、machineconfigpools；路徑與解析在 ocp_inventory）。這十項 403／404＝**那一項**沒讀到
（不停整座、不當成沒有），整座標「只收到一半」並寫缺哪項、影響哪幾項；這十項不沿用上次的值（帳號清單用舊的會誤導）。
刻意不讀：secrets、pods、deployments、daemonsets、cronjobs、machineconfigs、routes（ALLOWED_PATHS 白名單擋，守門測試掃）。

狀態一律用全站六種用語：正常／過期／失敗／只收到一半／沒收到／待設定。
"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from datetime import date, datetime, timedelta
from urllib.parse import urlencode, urlsplit

import credential_store
import integration_http as ih
import ocp_inventory as oi
from db import get_setting, set_setting

MODULE_KEY = "ocp_api"
ENTRY = "ocp_api_tick"
KEY_PATH = credential_store.KEY_PATH_DEFAULT      # 測試會換成暫存路徑

K_ENABLED = "ocp_api_schedule_enabled"
K_RUN_AT = "ocp_api_run_at"
DEFAULT_RUN_AT = "18:30"

CONNECT_TIMEOUT = 5.0
READ_TIMEOUT = 20.0
PAGE_LIMIT = 500
MAX_PAGES = 40                 # 500 × 40＝兩萬個節點；超過就當分頁沒讀完（不假裝完整）
MAX_CONSEC_FAIL = 2            # 同一座連續幾次連不上就停這座
TOKEN_WARN_DAYS = 14
STALE_HOURS = 48               # 每天跑一次：兩天沒有「三部分都讀到」＝過期
NODES_STALE_HOURS = 26         # 節點清單（Ready 數、對帳的依據）超過 26 小時沒更新＝過期（每日排程留 2 小時餘裕）
CLUSTER_BUDGET = 120.0         # 每座叢集「核心三項」（節點、版本、元件）所有請求加起來最多幾秒；超過就停這座、標失敗
#: 2.116.0（U89 檢核 #9）叢集層盤點九項另給一段預算（不吃核心三項的）：大叢集 rolebindings 約一萬筆＝20 頁、每頁約 1～3 秒，
#: 九項合計估 60～120 秒，給 180 秒留餘裕；用完時「排在後面的」先沒讀（INV_PARTS 的順序就是優先順序），記成缺、不讓整座失敗。
#: 單座最壞 120＋180＝300 秒；每日 18:30 依序跑。
INV_BUDGET = 180.0
MAX_BODY_BYTES = 64 * 1024 * 1024   # 單一回應上限；串流讀，超過就中止（不整包讀進記憶體）
MAX_CIA_NAME = 100
MAX_CLUSTERS = 50
MAX_CA_BYTES = 64 * 1024

ST_OK, ST_STALE, ST_FAIL, ST_PART, ST_NEVER, ST_UNSET = "正常", "過期", "失敗", "只收到一半", "沒收到", "待設定"
STATUSES = (ST_OK, ST_STALE, ST_FAIL, ST_PART, ST_NEVER, ST_UNSET)

PART_LABELS = {"nodes": "節點清單（Ready 數、RHCOS 版本、對帳）", "version": "叢集版本（版本、升級中）",
               "operators": "叢集元件（異常元件數）"}

P_NODES = "/api/v1/nodes"
P_VERSION = "/apis/config.openshift.io/v1/clusterversions/version"
P_OPERATORS = "/apis/config.openshift.io/v1/clusteroperators"
#: 全模組只准 GET 這些路徑（核心三項＋叢集層盤點十項）；不在清單上的一律拒絕，不送出
ALLOWED_PATHS = frozenset((P_NODES, P_VERSION, P_OPERATORS, *oi.INV_PATHS.values()))

_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_TOKEN = re.compile(r"^[\x21-\x7e]{20,8192}$")      # 可列印 ASCII、不含空白
#: 分頁 continue 權杖：Kubernetes 給的是 base64 字串；超過長度或有別的字元＝不正常，停止翻頁（不把遠端給的字串原樣接進網址）
_CONT = re.compile(r"[A-Za-z0-9._~+/=-]{1,4096}")      # 一律 fullmatch（尾端換行也不放過）
_PARAM_KEYS = frozenset({"limit", "continue"})

SCHEMA = """
CREATE TABLE IF NOT EXISTS ocp_api_cluster (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,              -- 叢集名（例 demo-ocp-a）
    api_url TEXT NOT NULL,                  -- https://api.<叢集>.<網域>:6443
    cia_name TEXT NOT NULL DEFAULT '',      -- CIA 分群名稱（跟叢集名不同時填，例 CIA 寫成另一個名字）
    ca_pem TEXT NOT NULL DEFAULT '',        -- 自訂 CA（PEM，公開憑證，不是機密）
    token_enc TEXT,                         -- 權杖密文（Fernet，credential_store 同一把金鑰）
    token_expires TEXT,                     -- 人填的到期日 YYYY-MM-DD
    token_set_at TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT, updated_by TEXT,
    kubeadmin_removed_on TEXT,              -- OCP 管理員出具 kubeadmin 已移除的日期（YYYY-MM-DD；空＝沒出具）
    kubeadmin_note TEXT                     -- 出具文件說明（例 文件編號）
);
CREATE TABLE IF NOT EXISTS ocp_api_snapshot (
    cluster TEXT PRIMARY KEY,
    collected_at TEXT,                      -- 最近一次嘗試
    ok_at TEXT,                             -- 最近一次三部分都讀到的時間（判過期）
    status TEXT NOT NULL,                   -- 這次嘗試的結果：正常／只收到一半／失敗
    message TEXT,
    version TEXT, upgrading INTEGER, cv_state TEXT, cv_conditions TEXT,
    degraded_operators TEXT,                -- JSON 清單：[{"name", "why"}]
    nodes TEXT,                             -- JSON 清單（見 parse_node）
    nodes_ok INTEGER NOT NULL DEFAULT 0,    -- 這次嘗試有沒有讀完整份節點清單（「API 沒有」只在 1 時判）
    nodes_at TEXT, version_at TEXT, operators_at TEXT,
    missing TEXT,                           -- JSON：這次沒拿到的部分
    inventory TEXT,                         -- JSON：叢集層盤點十項（ocp_inventory.parse_*；這次沒讀到的項目不在裡面）
    inventory_at TEXT,                      -- 這份盤點是哪一次讀的
    inv_missing TEXT                        -- JSON：[{part, why}] 這次沒讀到的盤點項目
);
CREATE TABLE IF NOT EXISTS ocp_api_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL, finished_at TEXT,
    trigger TEXT NOT NULL, started_by TEXT,
    status TEXT NOT NULL,                   -- running / ok / partial / failed / skipped / paused
    message TEXT, detail TEXT               -- JSON：每座的結果（無權杖）
);
CREATE INDEX IF NOT EXISTS idx_ocp_api_runs_started ON ocp_api_runs(started_at);
CREATE TABLE IF NOT EXISTS ocp_api_config_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL, username TEXT, action TEXT, before TEXT, after TEXT    -- JSON（無權杖，只有 has_token）
);
"""

_run_lock = threading.Lock()


class OcpError(Exception):
    """這一段（一個端點）讀不到。訊息已去掉權杖，可以給人看。"""


class _Stop(Exception):
    """這一座不再送新的請求（連續連不上／401／403／盤中靜默／超過總時限）。"""


# ---------------------------------------------------------------- 基本
#: 2.116.0 新增的欄位：舊庫（2.113.0 建的表）補欄位，冪等
_ADD_COLS = {"ocp_api_snapshot": (("inventory", "TEXT"), ("inventory_at", "TEXT"), ("inv_missing", "TEXT")),
             "ocp_api_cluster": (("kubeadmin_removed_on", "TEXT"), ("kubeadmin_note", "TEXT"))}


def ensure_tables(conn) -> None:
    """只在 init_db 與寫入路徑（存設定、收集）呼叫；讀取路徑一律用 _has_tables 判斷，不建表、不 commit。"""
    conn.executescript(SCHEMA)
    for t, cols in _ADD_COLS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({t})")}
        for c, typ in cols:
            if c not in have:
                conn.execute(f"ALTER TABLE {t} ADD COLUMN {c} {typ}")
    conn.commit()


_TABLES = ("ocp_api_cluster", "ocp_api_snapshot", "ocp_api_runs", "ocp_api_config_audit")


def _has_tables(conn) -> bool:
    n = conn.execute(f"SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ({','.join('?' for _ in _TABLES)})",
                     _TABLES).fetchone()[0]
    return n == len(_TABLES)


def module_enabled(conn) -> bool:
    row = conn.execute("SELECT enabled FROM feature_flags WHERE module_key = ?", (MODULE_KEY,)).fetchone()
    return bool(row and row["enabled"])


def _now() -> datetime:
    import quiet_window as qw
    return qw.local_now()


def _stamp(t: datetime | None = None) -> str:
    return (t or _now()).strftime("%Y-%m-%d %H:%M:%S")


def _parse_ts(s: str | None) -> datetime | None:
    try:
        return datetime.strptime((s or "")[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _jl(s, default):
    try:
        v = json.loads(s) if s else default
    except ValueError:
        return default
    return v if isinstance(v, type(default)) else default


def _host(url: str) -> str:
    return urlsplit(url or "").hostname or ""


# ---------------------------------------------------------------- HTTP（只有 GET）
def _ssl_context(ca_pem: str) -> ssl.SSLContext:
    """一律驗證憑證與主機名。貼了 CA 就只信這張（cadata）；沒貼用系統信任清單。沒有關閉驗證的路。"""
    pem = (ca_pem or "").strip()
    ctx = ssl.create_default_context(cadata=pem) if pem else ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def _bad_ip(ip: str) -> bool:
    """link-local（含雲端中繼資料 169.254.169.254）與 multicast 一律不連。loopback／私有網段不擋（測試機假叢集在本機）。"""
    try:
        a = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_link_local or a.is_multicast


def check_url(url) -> str:
    """API 網址防呆（存設定與送出前都跑）：只收 https://主機[:埠]；主機若是 IP 不可是 link-local／multicast。"""
    if not isinstance(url, str):
        raise ih.ConfigError("API 網址要是文字")
    u = ih.normalize_base_url(url)
    parts = urlsplit(u)
    if parts.scheme != "https" or not u.startswith("https://") or not parts.hostname:
        raise ih.ConfigError("API 網址必須以 https:// 開頭")
    if _bad_ip(parts.hostname):
        raise ih.ConfigError("API 網址不可指向 link-local 或 multicast 位址")
    return u


def _resolve_guard(url: str) -> None:
    """送出前：主機名實際解析出來的位址也不可是 link-local／multicast（避免用 DNS 名繞過）。解析失敗交給連線本身報錯。"""
    host = urlsplit(url).hostname or ""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return  # 解析不到：下一步連線會報「連不上」，這裡不另外擋
    if any(_bad_ip(str(i[4][0])) for i in infos):
        raise ih.TransportError("API 位址解析到 link-local 或 multicast，拒絕連線")


def _httpx_send(method: str, url: str, *, headers: dict, ca_pem: str,
                connect_timeout: float, read_timeout: float, deadline: float | None = None) -> tuple[int, object]:
    """deadline：time.monotonic() 的截止點（每座總時限）；串流讀回應，超過 MAX_BODY_BYTES 或過了截止點就中止。"""
    if method != "GET":
        raise ValueError("OCP API 只允許 GET")
    import httpx

    import quiet_window as qw
    parts = urlsplit(url)
    if parts.scheme != "https" or not url.startswith("https://") or not parts.hostname:
        raise ih.TransportError("API 網址必須以 https:// 開頭")
    if parts.username or parts.password:
        raise ih.TransportError("API 網址不能夾帶帳號密碼")
    if _bad_ip(parts.hostname):
        raise ih.TransportError("API 網址不可指向 link-local 或 multicast 位址")
    qw.network_gate()           # AUD-02：真正送出之前的最後一道（盤中沒有人為授權的任務會在這裡停）
    _resolve_guard(url)
    try:
        verify = _ssl_context(ca_pem)
    except ssl.SSLError as exc:
        raise ih.TransportError("CA 憑證內容無法載入，請重新貼上 PEM") from exc
    timeout = httpx.Timeout(read_timeout, connect=connect_timeout)
    try:
        with httpx.Client(verify=verify, follow_redirects=False, timeout=timeout, trust_env=False) as c:
            with c.stream("GET", url, headers=headers) as r:
                code = r.status_code
                buf = bytearray()
                for chunk in r.iter_bytes():
                    buf += chunk
                    if len(buf) > MAX_BODY_BYTES:
                        raise ih.TransportError(f"回應超過 {MAX_BODY_BYTES // (1024 * 1024)}MB 上限，已中止")
                    if deadline is not None and time.monotonic() > deadline:
                        raise ih.TransportError(f"超過單座 {int(CLUSTER_BUDGET)} 秒總時限，已中止")
    except httpx.TimeoutException as exc:
        raise ih.TransportError("連線逾時，請確認網路與防火牆（6443）") from exc
    except httpx.ConnectError as exc:
        low = str(exc).lower()
        if "certificate" in low or "ssl" in low or "tls" in low:
            raise ih.TransportError("TLS 憑證驗證失敗，請確認 CA 憑證（本系統不提供略過驗證）") from exc
        raise ih.TransportError("連不上叢集 API，請確認網址、6443 埠與防火牆") from exc
    except httpx.HTTPError as exc:
        raise ih.TransportError(f"連線失敗（{type(exc).__name__}）") from exc
    try:
        body = json.loads(bytes(buf)) if buf else None
    except ValueError:
        body = None
    return code, body


#: 測試把這個換成假的：SEND(method, url, headers=, ca_pem=, connect_timeout=, read_timeout=, deadline=) -> (status, body)
SEND = _httpx_send


def _send(method: str, url: str, **kw) -> tuple[int, object]:
    """全模組唯一的送出點。方法不是 GET 一律拒絕（就算 SEND 被換掉也一樣）。"""
    if method != "GET":
        raise ValueError("OCP API 只允許 GET")
    return SEND("GET", url, **kw)


class _Client:
    """一座叢集的唯讀用戶端：記連續失敗次數，到了就停這座。"""

    def __init__(self, cfg: dict, token: str):
        self.base = cfg["api_url"].rstrip("/")
        self.ca = cfg.get("ca_pem") or ""
        self._token = token
        self.fails = 0
        self.stop: str | None = None
        self.paused = False
        self.calls = 0
        self.budget = CLUSTER_BUDGET
        self.phase = "單座"
        self.deadline = time.monotonic() + CLUSTER_BUDGET
        self.soft_budget = False

    def start_phase(self, phase: str, budget: float, soft: bool = False) -> None:
        """換一段時間預算（盤點九項另算，不吃核心三項的）。soft＝時間用完只讓那一項記缺，不停整座（複查 B #9）。"""
        self.phase, self.budget, self.soft_budget = phase, budget, soft
        self.deadline = time.monotonic() + budget

    def safe(self, text) -> str:
        return ih.scrub(text, [self._token])

    def get(self, path: str, params: dict | None = None, soft: bool = False) -> dict:
        """soft=True（叢集層盤點十項）：403／404 只算這一項沒讀到，不停整座。"""
        if path not in ALLOWED_PATHS:
            raise ValueError("OCP API 不在允許讀取的路徑清單")
        if params:
            if set(params) - _PARAM_KEYS:
                raise ValueError("OCP API 參數只准 limit 與 continue")
            if "limit" in params:
                lim = params["limit"]
                if not isinstance(lim, int) or isinstance(lim, bool) or not 1 <= lim <= PAGE_LIMIT:
                    raise ValueError("OCP API 參數 limit 不合格")
            if "continue" in params:
                cont = params["continue"]
                if not isinstance(cont, str) or not _CONT.fullmatch(cont):
                    raise ValueError("OCP API 參數 continue 不合格")
        if self.stop:
            raise _Stop(self.stop)
        left = self.deadline - time.monotonic()
        if left <= 0:
            if self.soft_budget:
                raise OcpError(f"超過{self.phase} {int(self.budget)} 秒時限，這項沒讀（核心三項照常）")
            self.stop = f"超過{self.phase} {int(self.budget)} 秒總時限，這座先停"
            raise OcpError(self.stop)
        url = self.base + path + (("?" + urlencode(params)) if params else "")
        self.calls += 1
        try:
            code, body = _send("GET", url, headers={"Authorization": "Bearer " + self._token, "Accept": "application/json"},
                               ca_pem=self.ca, connect_timeout=min(CONNECT_TIMEOUT, left), read_timeout=min(READ_TIMEOUT, left),
                               deadline=self.deadline)
        except ih.TransportError as exc:
            self.fails += 1
            msg = self.safe(exc)
            if self.fails >= MAX_CONSEC_FAIL:
                self.stop = f"連續 {self.fails} 次連不上，這座先停：{msg}"
            raise OcpError(msg) from None
        except Exception as exc:  # noqa: BLE001 - 盤中靜默擋下（QuietWindowBlocked）或其他底層錯：這座停，不拖別座
            import quiet_window as qw
            if isinstance(exc, qw.QuietWindowBlocked):
                self.stop = "盤中靜默，這座沒讀完（已標待補跑）"
                self.paused = True
                raise OcpError(self.stop) from None
            raise
        self.fails = 0
        if code == 401:
            self.stop = "權杖無效或已過期（401），請到設定頁更新權杖"
            raise OcpError(self.stop)
        if code == 403:
            if soft:
                raise OcpError("權限不足（403）：唯讀角色 webit3scan-readonly 沒有這一項的 get／list")
            self.stop = "權杖權限不足（403），請確認唯讀 ClusterRole 有 nodes／clusterversions／clusteroperators 的 get、list"
            raise OcpError(self.stop)
        if code == 404:
            if soft:
                raise OcpError("找不到（404）：這座沒有這項資源（沒裝或版本不同）")
            raise OcpError("找不到（404）：這座可能不是 OpenShift，或 API 網址填錯")
        if code != 200:
            raise OcpError(f"叢集 API 回 HTTP {code}")
        if not isinstance(body, dict):
            raise OcpError("回應不是 JSON 物件")
        return body


# ---------------------------------------------------------------- 解析
_ROLE_MAP = {"master": "Master", "control-plane": "Master", "infra": "Infra", "worker": "Worker"}


def _mem_gib(v) -> float | None:
    s = str(v or "").strip()
    m = re.match(r"^(\d+(?:\.\d+)?)(Ki|Mi|Gi|Ti|K|M|G|T)?$", s)
    if not m:
        return None
    n = float(m.group(1))
    mult = {"Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, None: 1}[m.group(2)]
    return round(n * mult / 1024 ** 3, 1)


def parse_node(item: dict) -> dict:
    md = item.get("metadata") or {}
    st = item.get("status") or {}
    labels = md.get("labels") or {}
    raw_roles = sorted({k.split("/", 1)[1] for k in labels
                        if isinstance(k, str) and k.startswith("node-role.kubernetes.io/") and k.split("/", 1)[1]})
    roles = sorted({_ROLE_MAP.get(r, r) for r in raw_roles})
    ip = next((a.get("address") for a in (st.get("addresses") or [])
               if isinstance(a, dict) and a.get("type") == "InternalIP"), "") or ""
    ready = None
    for c in st.get("conditions") or []:
        if isinstance(c, dict) and c.get("type") == "Ready":
            ready = c.get("status") == "True"
    ni = st.get("nodeInfo") or {}
    cap = st.get("capacity") or {}
    return {
        "name": str(md.get("name") or ""), "ip": str(ip), "roles": roles, "ready": ready,
        "os_image": str(ni.get("osImage") or ""), "kernel": str(ni.get("kernelVersion") or ""),
        "kubelet": str(ni.get("kubeletVersion") or ""), "system_uuid": str(ni.get("systemUUID") or ""),
        "cpu": str(cap.get("cpu") or ""), "memory": str(cap.get("memory") or ""), "memory_gib": _mem_gib(cap.get("memory")),
        "unschedulable": bool((item.get("spec") or {}).get("unschedulable")),
    }


def _cond(conds, typ: str) -> bool | None:
    for c in conds or []:
        if isinstance(c, dict) and c.get("type") == typ:
            return c.get("status") == "True"
    return None


def parse_clusterversion(body: dict) -> dict:
    st = body.get("status") or {}
    hist = st.get("history") or []
    conds = st.get("conditions") or []
    return {
        "version": str((st.get("desired") or {}).get("version") or ""),
        "cv_state": str((hist[0] or {}).get("state") or "") if hist and isinstance(hist[0], dict) else "",
        "progressing": _cond(conds, "Progressing"), "available": _cond(conds, "Available"), "failing": _cond(conds, "Failing"),
    }


def parse_operators(body: dict) -> list[dict]:
    out = []
    for it in body.get("items") or []:
        if not isinstance(it, dict):
            continue
        name = str((it.get("metadata") or {}).get("name") or "")
        conds = (it.get("status") or {}).get("conditions") or []
        why = []
        if _cond(conds, "Degraded") is True:
            why.append("Degraded")
        if _cond(conds, "Available") is False:
            why.append("不可用")
        if why:
            out.append({"name": name, "why": "、".join(why)})
    return sorted(out, key=lambda x: x["name"])


def fetch_list(cl: _Client, path: str, what: str, soft: bool = False, slim=None) -> tuple[list, int]:
    """清單類資源：limit／continue 分頁讀到底（節點與叢集層盤點同一套）。
    slim：每讀一頁就把每筆當場裁成只留要的欄位（回 None＝不留，但照樣計數），原始 JSON 不累積（2.116.0 檢核 #9）。
    回 (裁剪後的清單, 原始總筆數)。超過 MAX_PAGES、筆數上限、continue 權杖不合格／重複＝丟錯（當沒讀完整，不假裝完整）。"""
    out: list = []
    total = 0
    cont = ""
    seen: set[str] = set()
    for _ in range(MAX_PAGES):
        params: dict = {"limit": PAGE_LIMIT}
        if cont:
            params["continue"] = cont
        body = cl.get(path, params, soft=soft)
        page = body.get("items") or []
        cont_raw = (body.get("metadata") or {}).get("continue") if isinstance(body.get("metadata"), dict) else None
        body = None                                  # 這一頁的原始 JSON 用完就放掉
        for it in page:
            if not isinstance(it, dict):
                continue
            total += 1
            if total > oi.MAX_ITEMS:
                raise OcpError(f"{what}超過 {oi.MAX_ITEMS} 筆，當作沒讀完整")
            try:
                v = slim(it) if slim else it
            except oi.InvLimit as exc:
                raise OcpError(f"{what}：{exc}，當作沒讀完整") from None
            if v is not None:
                out.append(v)
        page = None
        if not cont_raw:
            return out, total
        if not isinstance(cont_raw, str) or not _CONT.fullmatch(cont_raw):
            raise OcpError(f"{what}分頁的 continue 權杖格式不合格（長度或字元），停止翻頁，當作沒讀完整")
        cont = cont_raw
        if cont in seen:
            raise OcpError(f"{what}分頁的 continue 重複出現（API 異常），當作沒讀完整")
        seen.add(cont)
    raise OcpError(f"{what}超過 {MAX_PAGES} 頁還沒讀完，當作沒讀完整")


def fetch_nodes(cl: _Client) -> list[dict]:
    """節點清單：limit／continue 分頁讀到底，每頁當場解析。"""
    return fetch_list(cl, P_NODES, "節點清單", slim=parse_node)[0]


def _inv_bytes(v) -> int:
    return len(json.dumps(v, ensure_ascii=False).encode("utf-8"))


def fetch_inventory(cl: _Client) -> tuple[dict, list[dict]]:
    """叢集層盤點九項（照 INV_PARTS 的優先順序讀）。回 (讀到的 {part: 裁剪後資料}, 沒讀到的 [{part, why}])。
    一項失敗不影響別項；單項超過大小上限、或加進來會超過總大小上限＝這項記缺（寫原因）；
    盤點時間預算用完或整座被停（401／連不上）之後，剩下的項目記「沒讀」。"""
    got: dict = {}
    missing: list[dict] = []
    keep: set[str] = {oi.ADMIN_ROLE}
    used = 0
    for part in oi.INV_PARTS:
        path = oi.INV_PATHS[part]
        label = oi.INV_LABEL[part][0]
        try:
            if part in oi.INV_SINGLE:
                val = oi.parse_oauth(cl.get(path, soft=True))
            else:
                slim = oi.binding_item(keep) if part in ("crb", "rb") else oi.ITEM_SLIM[part]
                items, total = fetch_list(cl, path, label, soft=True, slim=slim)
                val = oi.finish_part(part, items, total)
                if part == "clusterroles":
                    keep |= set(val["high"]) | set(val["scc_use"])
        except _Stop as exc:
            missing.append({"part": part, "why": f"沒讀（這座已停：{cl.safe(exc)}）"})
            continue
        except OcpError as exc:
            missing.append({"part": part, "why": cl.safe(exc)})
            continue
        except oi.InvLimit as exc:                     # 單筆物件（OAuth 等）超過上限：這項記缺，不截斷假裝完整
            missing.append({"part": part, "why": f"{exc}，當作沒讀完整"})
            continue
        size = _inv_bytes(val)
        if size > oi.MAX_PART_BYTES:
            missing.append({"part": part, "why": f"這項整理後 {size // 1024} KB，超過單項上限 {oi.MAX_PART_BYTES // 1024} KB，沒存"})
            continue
        if used + size > oi.MAX_INV_BYTES:
            missing.append({"part": part, "why": f"盤點總大小會超過上限 {oi.MAX_INV_BYTES // 1024} KB，這項（優先順序較後）沒存"})
            continue
        used += size
        got[part] = val
    return got, missing


def collect_one(cfg: dict, token: str) -> dict:
    """讀一座。回 {"parts": {nodes/version/operators: bool}, "nodes", "cv", "operators", "errors", "stopped", "calls"}。不寫庫。"""
    cl = _Client(cfg, token)
    out = {"parts": {"nodes": False, "version": False, "operators": False}, "nodes": None, "cv": None,
           "operators": None, "errors": [], "stopped": None, "paused": False}
    for part, fn in (("nodes", lambda: fetch_nodes(cl)), ("version", lambda: parse_clusterversion(cl.get(P_VERSION))),
                     ("operators", lambda: parse_operators(cl.get(P_OPERATORS)))):
        try:
            val = fn()
        except _Stop:
            continue
        except OcpError as exc:
            out["errors"].append(f"{PART_LABELS[part].split('（')[0]}：{cl.safe(exc)}")
            continue
        out["parts"][part] = True
        out["nodes" if part == "nodes" else "cv" if part == "version" else "operators"] = val
    if cl.stop and not cl.paused:
        out["inventory"], out["inv_missing"] = {}, [{"part": p, "why": f"沒讀（這座已停：{cl.safe(cl.stop)}）"} for p in oi.INV_PARTS]
    core_stop = cl.stop
    if not cl.stop and not cl.paused:
        cl.start_phase("盤點", INV_BUDGET, soft=True)
        out["inventory"], out["inv_missing"] = fetch_inventory(cl)
    # 盤點階段的逾時／中斷只讓那幾項記缺，不讓整座變「停止」（複查 B #9）；盤中靜默照舊整次暫停
    out["stopped"] = core_stop
    out["paused"] = cl.paused
    out["calls"] = cl.calls
    return out


# ---------------------------------------------------------------- 設定
def _cluster_rows(conn) -> list[dict]:
    """讀取路徑：表還沒建（升級前的庫）＝沒有任何叢集（待設定），不在這裡建表。"""
    if not _has_tables(conn):
        return []
    return [dict(r) for r in conn.execute("SELECT * FROM ocp_api_cluster ORDER BY name")]


def token_warn(expires: str | None, today: date | None = None) -> str:
    if not expires:
        return ""
    try:
        d = datetime.strptime(expires, "%Y-%m-%d").date()
    except ValueError:
        return ""
    left = (d - (today or _now().date())).days
    if left < 0:
        return f"權杖已過期（{expires}）"
    if left <= TOKEN_WARN_DAYS:
        return f"權杖 {left} 天後到期（{expires}）"
    return ""


def token_warn_public(expires: str | None) -> str:
    """給一般登入者看的版本：只講快到期／已到期，不帶日期（到期日只給 admin）。"""
    w = token_warn(expires)
    return "" if not w else ("權杖已到期" if w.startswith("權杖已過期") else "權杖快到期")


#: 給一般登入者看的狀態說明（底層錯誤訊息只給 admin，在設定頁看）
PUBLIC_MSG = {ST_OK: "最近一次收集成功", ST_STALE: "資料過期，最近沒有成功收集", ST_FAIL: "最近一次收集失敗（原因請管理員到設定頁看）",
              ST_PART: "最近一次只收到一部分", ST_NEVER: "還沒收集過", ST_UNSET: "尚未設定或已停用"}


def _public(r: dict) -> dict:
    return {"name": r["name"], "api_url": r["api_url"], "cia_name": r.get("cia_name") or "", "ca_pem": r.get("ca_pem") or "",
            "ca_set": bool((r.get("ca_pem") or "").strip()), "enabled": bool(r.get("enabled")),
            "has_token": bool(r.get("token_enc")),            # 只告知有沒有設，永不回傳內容
            "token_expires": r.get("token_expires") or "", "token_set_at": r.get("token_set_at") or "",
            "token_warn": token_warn(r.get("token_expires")) if r.get("token_enc") else "",
            "updated_at": r.get("updated_at") or "", "updated_by": r.get("updated_by") or "",
            "kubeadmin_removed_on": r.get("kubeadmin_removed_on") or "", "kubeadmin_note": r.get("kubeadmin_note") or ""}


def configured(r: dict) -> bool:
    return bool(r.get("api_url") and r.get("token_enc"))


def get_config(conn) -> dict:
    snaps = {r["cluster"]: r["version"] for r in conn.execute("SELECT cluster, version FROM ocp_api_snapshot")} if _has_tables(conn) else {}
    rows = _cluster_rows(conn)
    return {"enabled": get_setting(conn, K_ENABLED, "0") == "1",
            "run_at": get_setting(conn, K_RUN_AT, DEFAULT_RUN_AT) or DEFAULT_RUN_AT,
            "clusters": [_public(r) for r in rows],
            # 版本生命週期（EOS）：已設定的＋實測看到還沒設定的小版（日期空白＝待設定）；ref_* 只是 EOS 對照表的參考值
            "eos": oi.eos_rows_for_settings(conn, [snaps.get(r["name"]) or "" for r in rows])}


def config_audit(conn, limit: int = 30) -> list[dict]:
    if not _has_tables(conn):
        return []
    out = []
    for r in conn.execute("SELECT * FROM ocp_api_config_audit ORDER BY id DESC LIMIT ?", (limit,)):
        out.append({"id": r["id"], "at": r["at"], "username": r["username"], "action": r["action"]})
    return out


def _in_quiet(conn, hhmm: str) -> bool:
    import quiet_window as qw
    cfg = qw.get_config(conn)
    t = datetime.strptime(hhmm, "%H:%M").time()
    return bool(cfg["enabled"]) and cfg["start"] <= t < cfg["end"]


def _check_ca(pem) -> str:
    if not isinstance(pem, str):
        raise ih.ConfigError("CA 憑證要是文字（PEM）")
    p = pem.strip()
    if not p:
        return ""
    if len(p.encode("utf-8")) > MAX_CA_BYTES:
        raise ih.ConfigError("CA 憑證太長（上限 64KB）")
    if "-----BEGIN CERTIFICATE-----" not in p:
        raise ih.ConfigError("CA 憑證要貼 PEM 格式（-----BEGIN CERTIFICATE----- 開頭）")
    try:
        ssl.create_default_context(cadata=p)
    except (ssl.SSLError, ValueError):
        raise ih.ConfigError("CA 憑證內容無法載入，請確認是完整的 PEM") from None
    return p + "\n"


def _check_date(v, what: str = "權杖到期日") -> str:
    if v in (None, ""):
        return ""
    if not isinstance(v, str):
        raise ih.ConfigError(f"{what}格式要是 YYYY-MM-DD")
    try:
        return datetime.strptime(v.strip(), "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise ih.ConfigError(f"{what}格式要是 YYYY-MM-DD") from None


def _check_bool(v, what: str) -> bool:
    if not isinstance(v, bool):
        raise ih.ConfigError(f"{what}要是是／否")
    return v


_CLUSTER_KEYS = {"name", "api_url", "cia_name", "ca_pem", "enabled", "token", "clear_token", "token_expires",
                 "kubeadmin_removed_on", "kubeadmin_note"}
_TOP_KEYS = {"enabled", "run_at", "clusters", "eos"}


def _validate(conn, body) -> tuple[bool, str, list[dict]]:
    """驗證整份設定。錯誤訊息一律固定文字＋叢集名（叢集名不是機密），**絕不帶權杖**。"""
    if not isinstance(body, dict):
        raise ih.ConfigError("內容要是 JSON 物件")
    if any(k in body for k in ("username", "password", "secret")) or set(body) - _TOP_KEYS:
        raise ih.ConfigError("有不認得的欄位")
    en = _check_bool(body.get("enabled", False), "每日收集")
    ra = body.get("run_at", DEFAULT_RUN_AT)
    if not isinstance(ra, str) or not _HHMM.match(ra.strip() or DEFAULT_RUN_AT):
        raise ih.ConfigError("收集時間格式要是 HH:MM（例：18:30）")
    ra = ra.strip() or DEFAULT_RUN_AT
    if _in_quiet(conn, ra):
        raise ih.ConfigError("收集時間落在盤中靜默時段內，請改到開盤前或收盤後")
    cls = body.get("clusters", [])
    if not isinstance(cls, list):
        raise ih.ConfigError("叢集清單格式不對")
    if len(cls) > MAX_CLUSTERS:
        raise ih.ConfigError(f"叢集最多 {MAX_CLUSTERS} 座")
    seen, out = set(), []
    for i, c in enumerate(cls, 1):
        if not isinstance(c, dict) or set(c) - _CLUSTER_KEYS:
            raise ih.ConfigError(f"第 {i} 座的欄位不對")
        name = c.get("name")
        if not isinstance(name, str) or not _NAME.match(name.strip().lower()):
            raise ih.ConfigError(f"第 {i} 座的叢集名只能用英文小寫、數字、減號（最多 63 字）")
        name = name.strip().lower()
        if name in seen:
            raise ih.ConfigError(f"叢集名 {name} 重複")
        seen.add(name)
        try:
            url = check_url(c.get("api_url"))
        except ih.ConfigError as exc:
            raise ih.ConfigError(f"{name}：{exc}") from None
        cia = c.get("cia_name", "") or ""
        if not isinstance(cia, str) or len(cia.strip()) > MAX_CIA_NAME or _CTRL.search(cia):
            raise ih.ConfigError(f"{name}：CIA 分群名要是文字、最多 {MAX_CIA_NAME} 字、不可有控制字元")
        cia = cia.strip()
        try:
            ca = _check_ca(c.get("ca_pem", "") or "")
            exp = _check_date(c.get("token_expires", ""))
            kr = _check_date(c.get("kubeadmin_removed_on", ""), "kubeadmin 移除證明日期")
        except ih.ConfigError as exc:
            raise ih.ConfigError(f"{name}：{exc}") from None
        kn = c.get("kubeadmin_note", "") or ""
        if not isinstance(kn, str) or len(kn.strip()) > MAX_CIA_NAME or _CTRL.search(kn):
            raise ih.ConfigError(f"{name}：kubeadmin 證明說明要是文字、最多 {MAX_CIA_NAME} 字、不可有控制字元")
        kn = kn.strip()
        if kn and not kr:
            raise ih.ConfigError(f"{name}：填了 kubeadmin 證明說明，也要填出具日期")
        if kr and not kn:
            raise ih.ConfigError(f"{name}：kubeadmin 移除證明要寫依據（例 文件編號），不能只填日期")
        if kr and kr > _now().strftime("%Y-%m-%d"):
            raise ih.ConfigError(f"{name}：kubeadmin 移除證明日期不能是未來的日期")
        cen = _check_bool(c.get("enabled", True), f"{name} 的啟用")
        clear = _check_bool(c.get("clear_token", False), f"{name} 的作廢權杖")
        tok = c.get("token")
        if tok is not None and not isinstance(tok, str):
            raise ih.ConfigError(f"{name}：權杖格式不對")
        tok = (tok or "").strip()
        if tok and not _TOKEN.match(tok):
            raise ih.ConfigError(f"{name}：權杖格式不對（不可有空白、長度 20 字以上）")
        if tok and clear:
            raise ih.ConfigError(f"{name}：不能同時填新權杖又作廢")
        out.append({"name": name, "api_url": url, "cia_name": cia, "ca_pem": ca, "enabled": cen,
                    "token": tok, "clear_token": clear, "token_expires": exp, "kubeadmin_removed_on": kr, "kubeadmin_note": kn})
    owner: dict[str, str] = {}
    for it in out:                     # 兩座 API 叢集對到同一個 CIA 分群，實測會互蓋：存檔就擋
        tgt = (it["cia_name"] or it["name"]).lower()
        if tgt in owner:
            raise ih.ConfigError(f"{owner[tgt]} 跟 {it['name']} 都對到 CIA 分群「{it['cia_name'] or it['name']}」，"
                                 "一個 CIA 分群只能對一座叢集，請改其中一座的 CIA 分群名")
        owner[tgt] = it["name"]
    eos_new = oi.validate_eos(body["eos"]) if "eos" in body else None      # 沒帶＝不變（舊畫面相容）
    return en, ra, out, eos_new


def save_config(conn, body, actor: str | None) -> dict:
    """整份取代叢集清單（清單上沒有的叢集設定移除，快照保留）。權杖：留空＝不變、填了＝換新、clear_token＝作廢。
    同一個交易寫設定稽核（改前改後，無權杖）＋操作紀錄。"""
    en, ra, items, eos_new = _validate(conn, body)
    ensure_tables(conn)
    old = {r["name"]: r for r in _cluster_rows(conn)}
    now = _stamp()
    final_has = {}
    for it in items:
        o = old.get(it["name"])
        has = bool(it["token"]) or (bool(o and o.get("token_enc")) and not it["clear_token"])
        final_has[it["name"]] = has
    if en and not any(final_has[it["name"]] and it["enabled"] for it in items):
        raise ih.ConfigError("要啟用每日收集，請至少設定一座有權杖、已啟用的叢集")
    before = {"enabled": get_setting(conn, K_ENABLED, "0") == "1", "run_at": get_setting(conn, K_RUN_AT, DEFAULT_RUN_AT) or DEFAULT_RUN_AT,
              "clusters": [_public(r) | {"ca_pem": bool(r.get("ca_pem"))} for r in old.values()]}
    changes: list[str] = []
    try:
        for name in sorted(set(old) - {it["name"] for it in items}):
            conn.execute("DELETE FROM ocp_api_cluster WHERE name = ?", (name,))
            changes.append(f"移除 {name}")
        for it in items:
            o = old.get(it["name"])
            if it["token"]:
                enc, set_at, tchg = credential_store.encrypt_text(it["token"], KEY_PATH), now, "權杖更新"
            elif it["clear_token"]:
                enc, set_at, tchg = None, None, ("權杖作廢" if o and o.get("token_enc") else "")
            else:
                enc, set_at, tchg = (o or {}).get("token_enc"), (o or {}).get("token_set_at"), ""
            if o is None:
                conn.execute("INSERT INTO ocp_api_cluster (name, api_url, cia_name, ca_pem, token_enc, token_expires, token_set_at, "
                             "enabled, updated_at, updated_by, kubeadmin_removed_on, kubeadmin_note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                             (it["name"], it["api_url"], it["cia_name"], it["ca_pem"], enc, it["token_expires"] or None, set_at,
                              1 if it["enabled"] else 0, now, actor, it["kubeadmin_removed_on"] or None, it["kubeadmin_note"] or None))
                changes.append(f"新增 {it['name']}" + (f"（{tchg}）" if tchg else ""))
                continue
            diff = [lbl for k, lbl in (("api_url", "網址"), ("cia_name", "CIA 分群名"), ("ca_pem", "CA"), ("token_expires", "到期日"),
                                       ("kubeadmin_removed_on", "kubeadmin 移除證明日期"), ("kubeadmin_note", "kubeadmin 證明說明"))
                    if (o.get(k) or "") != (it[k] or "")]
            if bool(o.get("enabled")) != it["enabled"]:
                diff.append("啟用" if it["enabled"] else "停用")
            if tchg:
                diff.append(tchg)
            if diff:
                conn.execute("UPDATE ocp_api_cluster SET api_url=?, cia_name=?, ca_pem=?, token_enc=?, token_expires=?, token_set_at=?, "
                             "enabled=?, updated_at=?, updated_by=?, kubeadmin_removed_on=?, kubeadmin_note=? WHERE name=?",
                             (it["api_url"], it["cia_name"], it["ca_pem"], enc, it["token_expires"] or None, set_at,
                              1 if it["enabled"] else 0, now, actor, it["kubeadmin_removed_on"] or None, it["kubeadmin_note"] or None,
                              it["name"]))
                changes.append(f"{it['name']}：" + "、".join(diff))
        if before["enabled"] != en:
            changes.append("每日收集 " + ("開" if en else "關"))
        if before["run_at"] != ra:
            changes.append(f"收集時間 {before['run_at']} → {ra}")
        if eos_new is not None:
            eos_old = oi.eos_settings(conn)
            if eos_old != eos_new:
                ch = [f"{v} {(eos_old.get(v) or {}).get('date') or '待設定'} → {(eos_new.get(v) or {}).get('date') or '待設定'}"
                      for v in sorted(set(eos_old) | set(eos_new)) if eos_old.get(v) != eos_new.get(v)]
                changes.append("OCP 版本 EOS：" + "、".join(ch))
                before["eos"] = eos_old
            set_setting(conn, oi.K_EOS, json.dumps(eos_new, ensure_ascii=False, sort_keys=True), commit=False)
        set_setting(conn, K_ENABLED, "1" if en else "0", commit=False)
        set_setting(conn, K_RUN_AT, ra, commit=False)
        if changes:
            after = {"enabled": en, "run_at": ra,
                     "clusters": [{"name": it["name"], "api_url": it["api_url"], "cia_name": it["cia_name"], "ca_pem": bool(it["ca_pem"]),
                                   "enabled": it["enabled"], "has_token": final_has[it["name"]], "token_expires": it["token_expires"],
                                   "kubeadmin_removed_on": it["kubeadmin_removed_on"], "kubeadmin_note": it["kubeadmin_note"]}
                                  for it in items]}
            if eos_new is not None:
                after["eos"] = eos_new
            action = ("OCP API 設定變更｜" + "；".join(changes))[:900]
            conn.execute("INSERT INTO ocp_api_config_audit (at, username, action, before, after) VALUES (?,?,?,?,?)",
                         (now, actor, action, json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False)))
            import activity
            activity.log(conn, username=actor, ip=None, method="PUT", path="/api/integrations/ocp", status=200,
                         action=action, commit=False)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return get_config(conn)


class _NoToken(Exception):
    """權杖沒設或解不開（已寫一筆失敗的使用稽核）。"""


def _with_token(conn, r: dict, purpose: str, fn):
    """**全模組唯一解密權杖的地方**：解密 → fn(token) → 不論成敗都寫一筆 credential_use_audit（ocp:<叢集>）。
    fn 回 (result, ok, 稽核訊息)；fn 丟例外也照寫一筆失敗稽核（訊息去掉權杖）再往上丟。解不開丟 _NoToken。"""
    cred, target = "ocp:" + r["name"], _host(r.get("api_url") or "")
    tok = credential_store.decrypt_text(r.get("token_enc"), KEY_PATH) if r.get("token_enc") else None
    if not tok:
        credential_store.audit_use(conn, cred, target, False, f"{purpose}：取不到權杖（未設定或金鑰檔已更換）")
        raise _NoToken()
    try:
        result, ok, msg = fn(tok)
    except Exception as exc:  # noqa: BLE001 - 先留稽核再往上丟（訊息去掉權杖）
        credential_store.audit_use(conn, cred, target, False, f"{purpose}：中斷（{type(exc).__name__}）")
        raise
    credential_store.audit_use(conn, cred, target, ok, f"{purpose}：{ih.scrub(msg, [tok])}")
    return result


# ---------------------------------------------------------------- 連線測試（不寫快照）
def check_connection(conn, name: str) -> dict:
    """讀叢集版本＋節點第一頁（limit=1）。只寫憑證使用稽核，不寫快照。任何錯誤都收成固定格式訊息（去掉權杖）。"""
    r = next((x for x in _cluster_rows(conn) if x["name"] == (name or "").strip().lower()), None)
    if r is None:
        return {"ok": False, "message": "找不到這座叢集的設定，請先儲存"}
    if not r["api_url"]:
        return {"ok": False, "message": "尚未設定 API 網址"}

    def _try(tok):
        cl = _Client(r, tok)
        try:
            cv = parse_clusterversion(cl.get(P_VERSION))
            nb = cl.get(P_NODES, {"limit": 1})
        except (OcpError, _Stop) as exc:
            m = cl.safe(exc)
            return {"ok": False, "message": m}, False, "連線測試失敗：" + m
        except Exception as exc:  # noqa: BLE001 - 沒預期到的錯：不讓 500 帶出細節，訊息只留錯誤類別
            m = f"連線測試中斷（{type(exc).__name__}）"
            return {"ok": False, "message": m}, False, m
        n1 = len(nb.get("items") or [])
        return ({"ok": True, "message": f"連線成功：OpenShift {cv['version'] or '（版本未回報）'}；節點清單可讀（第一頁 {n1} 筆）"},
                True, "連線測試成功")

    try:
        out = _with_token(conn, r, "OCP 連線測試", _try)
    except _NoToken:
        return {"ok": False, "message": "尚未設定權杖，或權杖解不開（金鑰檔換過），請重新貼上"}
    warn = token_warn(r.get("token_expires"))
    return {**out, **({"warning": warn} if warn and out["ok"] else {})}


# ---------------------------------------------------------------- 收集
def _save_snapshot(conn, name: str, res: dict, now: str) -> tuple[str, str]:
    prev = conn.execute("SELECT * FROM ocp_api_snapshot WHERE cluster = ?", (name,)).fetchone()
    prev = dict(prev) if prev else {}
    parts = res["parts"]
    got = [k for k, v in parts.items() if v]
    inv_got = res.get("inventory") or {}
    inv_miss = res.get("inv_missing") if res.get("inv_missing") is not None else [{"part": p, "why": "沒讀"} for p in oi.INV_PARTS]
    core_ok = len(got) == len(parts)
    status = (ST_OK if not inv_miss else ST_PART) if core_ok else (ST_FAIL if not got and not inv_got else ST_PART)
    missing = [k for k, v in parts.items() if not v]
    if status == ST_OK:
        msg = f"讀到 {len(res['nodes'] or [])} 個節點"
    elif status == ST_PART:
        bits = []
        if missing:
            bits.append("缺：" + "、".join(PART_LABELS[k] for k in missing) + "（這幾項沿用上次的值）")
        if inv_miss and (got or inv_got):
            bits.append("盤點缺：" + "、".join(f"{oi.INV_LABEL[m['part']][0]}→影響{oi.INV_LABEL[m['part']][1]}" for m in inv_miss[:4])
                        + (f" 等 {len(inv_miss)} 項" if len(inv_miss) > 4 else ""))
        msg = "；".join(bits) or "只收到一半"
    else:
        keep = f"，保留 {prev['ok_at']} 的資料" if prev.get("ok_at") else ""
        msg = "這次沒讀到任何資料" + keep
    if res["errors"]:
        msg += "｜" + "；".join(res["errors"][:3])
    if res.get("stopped") and res["stopped"] not in msg:
        msg += "｜" + res["stopped"]
    cv = res["cv"] if parts["version"] else None
    row = {
        "cluster": name, "collected_at": now, "ok_at": now if status == ST_OK else prev.get("ok_at"), "status": status, "message": msg[:900],
        "version": cv["version"] if cv else prev.get("version"),
        "upgrading": (1 if cv["progressing"] else 0) if cv else prev.get("upgrading"),
        "cv_state": cv["cv_state"] if cv else prev.get("cv_state"),
        "cv_conditions": json.dumps({k: cv[k] for k in ("progressing", "available", "failing")}) if cv else prev.get("cv_conditions"),
        "degraded_operators": json.dumps(res["operators"], ensure_ascii=False) if parts["operators"] else prev.get("degraded_operators"),
        "nodes": json.dumps(res["nodes"], ensure_ascii=False) if parts["nodes"] else prev.get("nodes"),
        "nodes_ok": 1 if parts["nodes"] else 0,
        "nodes_at": now if parts["nodes"] else prev.get("nodes_at"),
        "version_at": now if parts["version"] else prev.get("version_at"),
        "operators_at": now if parts["operators"] else prev.get("operators_at"),
        "missing": json.dumps(missing),
        # 叢集層盤點：不沿用上次（舊的帳號清單會誤導）；這次沒讀到的項目＝不知道
        "inventory": json.dumps(inv_got, ensure_ascii=False),
        "inventory_at": now if inv_got else None,
        "inv_missing": json.dumps(inv_miss, ensure_ascii=False),
    }
    cols = list(row)
    conn.execute(f"INSERT INTO ocp_api_snapshot ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)}) "
                 f"ON CONFLICT(cluster) DO UPDATE SET {','.join(f'{c}=excluded.{c}' for c in cols if c != 'cluster')}",
                 [row[c] for c in cols])
    conn.commit()
    return status, msg


def _start_run(conn, trigger: str, user: str | None) -> int:
    cur = conn.execute("INSERT INTO ocp_api_runs (started_at, trigger, started_by, status) VALUES (?,?,?, 'running')",
                       (_stamp(), trigger, user))
    conn.commit()
    return cur.lastrowid


def _finish_run(conn, run_id: int, status: str, message: str, detail: list[dict]) -> None:
    conn.execute("UPDATE ocp_api_runs SET finished_at=?, status=?, message=?, detail=? WHERE id=?",
                 (_stamp(), status, message[:500], json.dumps(detail, ensure_ascii=False), run_id))
    conn.commit()


@__import__("quiet_window").guarded("ocp_api_tick")
def run_collect(conn, trigger: str = "manual", user: str | None = None) -> dict:
    """每座叢集讀一次、寫快照。一座失敗（含寫庫失敗）不影響別座。同一時間只跑一次。"""
    import quiet_window as qw
    ensure_tables(conn)
    if not _run_lock.acquire(blocking=False):
        return {"run_id": None, "status": "busy", "message": "已有一次收集正在進行，請稍後再試"}
    run_id = None
    detail: list[dict] = []
    try:
        run_id = _start_run(conn, trigger, user)
        rows = [r for r in _cluster_rows(conn) if r["enabled"]]
        paused = False
        for r in rows:
            if not configured(r):
                detail.append({"cluster": r["name"], "status": ST_UNSET, "message": "沒有 API 網址或權杖，略過"})
                continue
            if paused or not qw.checkpoint(conn, ENTRY):
                paused = True
                detail.append({"cluster": r["name"], "status": "暫停", "message": "盤中靜默，這座沒讀（已標待補跑）"})
                continue
            detail.append(_collect_cluster(conn, r, trigger))
            if detail[-1]["status"] == "暫停":
                paused = True
        tried = [d for d in detail if d["status"] in (ST_OK, ST_PART, ST_FAIL)]
        if paused:
            status = "paused"
        elif not tried:
            status = "skipped"
        elif all(d["status"] == ST_OK for d in tried):
            status = "ok"
        elif any(d["status"] in (ST_OK, ST_PART) for d in tried):
            status = "partial"
        else:
            status = "failed"
        cnt = {s: sum(1 for d in detail if d["status"] == s) for s in (ST_OK, ST_PART, ST_FAIL, ST_UNSET)}
        msg = (f"{len(tried)} 座讀取：正常 {cnt[ST_OK]}、只收到一半 {cnt[ST_PART]}、失敗 {cnt[ST_FAIL]}"
               + (f"；待設定 {cnt[ST_UNSET]} 座略過" if cnt[ST_UNSET] else "") + ("；盤中靜默，部分沒讀（窗外補跑）" if paused else ""))
        if not rows:
            msg = "沒有已啟用的叢集"
        _finish_run(conn, run_id, status, msg, detail)
        import activity
        activity.log(conn, username=user, ip=None, method="RUN", path="/api/integrations/ocp/run", status=200,
                     action=f"OCP API 收集（{'手動' if trigger == 'manual' else '排程'}）｜{msg}"[:900])
        return {"run_id": run_id, "status": status, "message": msg, "clusters": detail}
    except Exception as exc:  # noqa: BLE001 - 記進紀錄再丟，絕不讓 running 卡死
        if run_id is not None:
            _finish_run(conn, run_id, "failed", f"收集中斷：{type(exc).__name__}", detail)
        raise
    finally:
        _run_lock.release()


def _collect_cluster(conn, r: dict, trigger: str) -> dict:
    """讀一座＋寫快照＋稽核，全部包在這座自己的 try 裡：寫庫失敗（例如鎖住）也只算這座失敗。
    盤中靜默在讀到一半時擋下＝「暫停」：不寫快照（保留上次），整次記 paused，窗外補跑。"""
    name = r["name"]

    def _go(tok):
        try:
            res = collect_one(r, tok)
        except Exception as exc:  # noqa: BLE001 - 沒預期到的錯：只算這座失敗；訊息只留錯誤類別與去掉權杖的內容
            res = {"parts": {"nodes": False, "version": False, "operators": False}, "nodes": None, "cv": None,
                   "operators": None, "errors": [f"讀取中斷（{type(exc).__name__}）：{ih.scrub(exc, [tok])}"], "stopped": None,
                   "paused": False}
        if res.get("paused"):
            return {"cluster": name, "status": "暫停", "message": "盤中靜默，這座沒讀完（保留上次資料，窗外補跑）"}, True, "盤中靜默暫停"
        st, msg = _save_snapshot(conn, name, res, _stamp())
        return {"cluster": name, "status": st, "message": msg}, st != ST_FAIL, f"OCP API 收集（{trigger}）：{st}"

    try:
        return _with_token(conn, r, f"OCP API 收集（{trigger}）", _go)
    except _NoToken:
        res = {"parts": {"nodes": False, "version": False, "operators": False}, "nodes": None, "cv": None, "operators": None,
               "errors": ["權杖解不開（金鑰檔換過），請重新貼上"], "stopped": None}
        try:
            st, msg = _save_snapshot(conn, name, res, _stamp())
        except Exception as exc:  # noqa: BLE001 - 寫快照失敗：照實寫進這次的明細，不拖垮別座
            conn.rollback()
            st, msg = ST_FAIL, f"權杖解不開，且快照寫入失敗（{type(exc).__name__}）"
        return {"cluster": name, "status": st, "message": msg}
    except Exception as exc:  # noqa: BLE001 - 這座寫庫／稽核失敗：回滾這座、記明細，繼續下一座
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001 - 回滾本身失敗也只能記下來，不再往上丟
            pass  # 沒有可回滾的交易或連線已壞：下一座會自己再試，明細已記錯誤類別
        return {"cluster": name, "status": ST_FAIL, "message": f"這座處理中斷（{type(exc).__name__}）"}


def list_runs(conn, limit: int = 50) -> list[dict]:
    if not _has_tables(conn):
        return []
    out = []
    for r in conn.execute("SELECT * FROM ocp_api_runs ORDER BY id DESC LIMIT ?", (limit,)):
        d = dict(r)
        d["detail"] = _jl(d.get("detail"), [])
        out.append(d)
    return out


# ---------------------------------------------------------------- 排程（每天一次、盤後，預設關）
def _due(conn) -> tuple[bool, str]:
    now = _now()
    ra = get_setting(conn, K_RUN_AT, DEFAULT_RUN_AT) or DEFAULT_RUN_AT
    if not _HHMM.match(ra):
        ra = DEFAULT_RUN_AT
    at = now.replace(hour=int(ra[:2]), minute=int(ra[3:]), second=0, microsecond=0)
    if now < at:
        return False, "not_due"
    if not _has_tables(conn):
        return True, "due"          # 表還沒建：run_collect（寫入路徑）會建
    if conn.execute("SELECT 1 FROM ocp_api_runs WHERE started_at >= ? AND status <> 'paused' LIMIT 1", (_stamp(at),)).fetchone():
        return False, "done_today"
    return True, "due"


def _should_run(conn) -> tuple[bool, str]:
    if not module_enabled(conn) or get_setting(conn, K_ENABLED, "0") != "1":
        return False, "disabled"
    return _due(conn)


def tick(conn) -> dict:
    """排程器每輪呼叫：模組＋每日收集開著＋今天到點還沒跑過才跑；盤中靜默窗內延後（窗外補）。"""
    ok, why = _should_run(conn)
    if not ok:
        return {"status": why}
    import quiet_window as qw
    if qw.defer_if_quiet(conn, "ocp_api_tick"):            # 確實到期才守門；盤中不自動連叢集 API
        qw.pending_mark(conn, "ocp_api_tick", "OCP API 收集到期時在盤中靜默，延後")
        return {"status": "deferred_quiet_window"}
    out = run_collect(conn, "schedule", None)
    if isinstance(out, dict) and out.get("status") in ("ok", "partial", "skipped"):
        qw.pending_finish(conn, "ocp_api_tick", True, detail="已依排程執行")
    return out


def catchup(conn) -> dict:
    """盤中被延後的補跑：跟 tick 同一個判斷。"""
    ok, why = _should_run(conn)
    if not ok:
        return {"status": "not_needed", "message": why}
    out = run_collect(conn, "schedule", None)
    st = out.get("status") if isinstance(out, dict) else None
    if st in ("ok", "partial", "skipped"):
        return {"status": "ok"}
    if st == "failed":
        return {"status": "failed", "message": out.get("message", "")}
    return {"refused": True, "status": st}


# ---------------------------------------------------------------- 讀取（畫面用；不建表、不 commit）
def _age_over(ts: str | None, hours: float, now: datetime) -> bool:
    t = _parse_ts(ts)
    return t is not None and now - t > timedelta(hours=hours)


def nodes_fresh(snap: dict | None, now: datetime | None = None) -> bool:
    """節點清單（Ready 數、對帳的依據）是不是新的：有讀過、而且沒超過 NODES_STALE_HOURS。"""
    s = snap or {}
    return bool(s.get("nodes_at")) and not _age_over(s.get("nodes_at"), NODES_STALE_HOURS, now or _now())


def _effective(r: dict, snap: dict | None, now: datetime) -> tuple[str, str]:
    if not r.get("enabled"):
        return ST_UNSET, "已停用收集"
    if not configured(r):
        return ST_UNSET, "沒有 API 網址或權杖"
    if not snap:
        return ST_NEVER, "還沒收集過"
    st = snap.get("status") or ST_FAIL
    if st in (ST_OK, ST_PART):
        if _age_over(snap.get("nodes_at"), NODES_STALE_HOURS, now):
            return ST_STALE, f"節點清單是 {snap.get('nodes_at')} 的資料，超過 {NODES_STALE_HOURS} 小時沒更新"
        if _age_over(snap.get("ok_at"), STALE_HOURS, now) or _age_over(snap.get("collected_at"), STALE_HOURS, now):
            return ST_STALE, f"超過 {STALE_HOURS} 小時沒有三項都讀到（上次完整成功 {snap.get('ok_at') or '—'}）"
    return st, snap.get("message") or ""


def _public_why(why) -> str:
    """盤點某一項沒讀到的原因：一般登入者只看分類（不帶底層錯誤訊息與狀態碼）。"""
    w = str(why or "")
    if "403" in w:
        return "唯讀角色沒有這一項的權限"
    if "404" in w:
        return "這座沒有這項資源"
    if "已停" in w:
        return "這座這次沒讀完"
    return "沒讀到"


_JCACHE: dict = {}
_JCACHE_MAX = 256
_JLOCK = threading.Lock()          # FastAPI 同步路由是多執行緒：讀、寫、驅逐都在鎖內（2.116.0 複查 B）


def _ro(*_a, **_k):
    raise TypeError("OCP 快照快取是唯讀的，要改請先複製（dict(x)／list(x)）")


class _FrozenDict(dict):
    """快取共用的唯讀 dict：原地修改一律丟 TypeError。isinstance(dict)、json.dumps 照常；pickle／deepcopy 變回一般 dict。"""
    __slots__ = ()
    __setitem__ = __delitem__ = update = pop = popitem = clear = setdefault = __ior__ = _ro

    def __reduce_ex__(self, _p):
        return (dict, (dict(self),))


class _FrozenList(list):
    __slots__ = ()
    __setitem__ = __delitem__ = append = extend = insert = pop = remove = clear = sort = reverse = __iadd__ = __imul__ = _ro

    def __reduce_ex__(self, _p):
        return (list, (list(self),))


def _freeze(v):
    if isinstance(v, dict):
        return _FrozenDict((k, _freeze(x)) for k, x in v.items())
    if isinstance(v, list):
        return _FrozenList(_freeze(x) for x in v)
    return v


def _dbkey(conn) -> str:
    try:
        return str(conn.execute("PRAGMA database_list").fetchone()[2] or id(conn))
    except Exception:  # noqa: BLE001 - 拿不到檔名就用連線本身當鍵（只影響快取命中率，不影響結果）
        return str(id(conn))


#: 快取可以讀的大欄（固定字串，不接外部輸入）
_BIG_SRC = {"nodes": "nodes", "inventory": "inventory", "subs": "json_extract(inventory, '$.subscriptions')"}


def _cached(conn, dbk: str, cluster: str, col: str, stamp, ver, default, build=None, src: str | None = None):
    """快照大欄依（庫、叢集、欄、快照時間、版本標記）快取（2.116.0 檢核 #11、複查 B、第三輪）：
    - 鍵只用小欄（時間戳、inv_missing 原文），**不碰大欄**；命中時完全不讀 nodes／inventory，沒命中才單獨讀那一座那一欄；
    - ver 是空的＝這一欄沒有資料，直接回預設；
    - 回傳的是唯讀結構（_FrozenDict／_FrozenList），呼叫端原地修改會丟 TypeError，不會汙染別的請求；
    - 讀、寫、驅逐都在鎖內；滿了丟最舊的。"""
    if not ver:
        return default
    k = (dbk, cluster, col, stamp, ver)
    with _JLOCK:
        v = _JCACHE.get(k)
    if v is not None:
        return v
    expr = _BIG_SRC[src or col]
    row = conn.execute(f"SELECT {expr} AS v FROM ocp_api_snapshot WHERE cluster = ?", (cluster,)).fetchone()
    raw = row["v"] if row is not None else None
    if raw is None:
        return default
    v = _jl(raw, default if default is not None else [])      # nodes／subs 是清單、inventory 是物件；型別不對回預設
    v = _freeze(build(v) if build else v)
    with _JLOCK:
        while len(_JCACHE) >= _JCACHE_MAX:
            _JCACHE.pop(next(iter(_JCACHE)), None)
        _JCACHE[k] = v
    return v


#: 快照讀取時只拿小欄，完全不碰 nodes／inventory（要的時候 _cached 才讀那一座那一欄）。
#: 舊快照判斷用 inv_missing IS NULL：2.116.0 起每次收集一定寫 inv_missing（沒缺也寫 []），之前的快照沒有這一欄。
_SNAP_LIGHT = ("cluster, collected_at, ok_at, status, message, version, upgrading, cv_state, cv_conditions, degraded_operators, "
               "nodes_ok, nodes_at, version_at, operators_at, missing, inventory_at, inv_missing, (inv_missing IS NULL) AS inv_null")


def _snaps(conn, cols: str, only: str | None = None) -> dict[str, dict]:
    if only is not None:
        return {r["cluster"]: dict(r) for r in conn.execute(f"SELECT {cols} FROM ocp_api_snapshot WHERE cluster = ?", (only,))}
    return {r["cluster"]: dict(r) for r in conn.execute(f"SELECT {cols} FROM ocp_api_snapshot")}


def _status_of(r: dict, s: dict | None, now: datetime) -> tuple[str, str, bool]:
    """跟 latest 同一套：_effective，再加「舊快照沒有盤點＝正常降成只收到一半」。回 (狀態, 說明, 是不是舊快照)。"""
    st, msg = _effective(r, s, now)
    old_inv = bool(s) and bool(s.get("inv_null"))
    if old_inv and st == ST_OK:
        st, msg = ST_PART, f"只收到一半（{oi.NOT_READ_YET}）"
    return st, msg, old_inv


def latest(conn, admin: bool = True, inventory: bool = False, only: str | None = None) -> dict:
    """每座叢集的實測摘要（含節點）。只列設定上還在的叢集（設定移除的那座，舊快照留在表裡但不顯示、不計數）。
    admin=False（一般登入者、架構頁）：說明改成固定的狀態字、權杖只講快到期／已到期，不帶底層錯誤與日期，
    也不帶 kubeadmin 移除證明（日期、依據只給管理員）。
    inventory=True 才帶整份叢集層盤點（3-7、3.2 要；漏斗、摘要、軟體搜尋不要）。only＝只算這一座。大欄依快照時間快取。
    舊快照（2.116.0 以前收的，inventory 欄是 NULL）：九項全部當缺，「正常」降成「只收到一半（尚未讀過盤點項目）」。"""
    if not _has_tables(conn):
        return {"clusters": [], "counts": {k: 0 for k in STATUSES}}
    now = _now()
    dbk = _dbkey(conn)
    snaps = _snaps(conn, _SNAP_LIGHT, only)
    out = []
    for r in _cluster_rows(conn):
        name = r["name"]
        if only is not None and name != only:
            continue
        s = snaps.get(name)
        st, msg, old_inv = _status_of(r, s, now)
        nodes = _cached(conn, dbk, name, "nodes", (s or {}).get("nodes_at"), (s or {}).get("nodes_at"), []) if s else []
        degraded = _jl((s or {}).get("degraded_operators"), [])
        has_tok = bool(r.get("token_enc"))
        out.append({
            "name": name, "cia_name": (r.get("cia_name") or "") or name, "configured": configured(r),
            "status": st, "message": msg if admin else PUBLIC_MSG[st], "collected_at": (s or {}).get("collected_at"),
            "ok_at": (s or {}).get("ok_at"),
            "version": (s or {}).get("version") or "", "upgrading": bool((s or {}).get("upgrading")),
            "cv_state": (s or {}).get("cv_state") or "", "cv_conditions": _jl((s or {}).get("cv_conditions"), {}),
            "degraded_operators": degraded, "degraded_count": len(degraded),
            "nodes": nodes, "nodes_total": len(nodes), "nodes_ready": sum(1 for n in nodes if n.get("ready") is True),
            "nodes_ok": bool((s or {}).get("nodes_ok")), "nodes_at": (s or {}).get("nodes_at"), "nodes_fresh": nodes_fresh(s, now),
            "missing": [PART_LABELS.get(k, k) for k in _jl((s or {}).get("missing"), [])],
            "token_warn": (token_warn(r.get("token_expires")) if admin else token_warn_public(r.get("token_expires"))) if has_tok else "",
            # 2.116.0 叢集層盤點（ocp_inventory 判讀）；沒收過＝inventory 空、inv_missing 全部
            "inventory": (_cached(conn, dbk, name, "inventory", (s or {}).get("collected_at"), s.get("inv_missing"), {})
                          if (inventory and s and not old_inv) else {}),
            "inventory_at": (s or {}).get("inventory_at"),
            "inv_missing": ([{"part": p, "why": oi.NOT_READ_YET} for p in oi.INV_PARTS] if old_inv else
                            [m if admin else {"part": m.get("part"), "why": _public_why(m.get("why"))}
                             for m in _jl((s or {}).get("inv_missing"), []) if isinstance(m, dict)]
                            if s else [{"part": p, "why": "還沒收集過"} for p in oi.INV_PARTS]),
            "kubeadmin_removed_on": (r.get("kubeadmin_removed_on") or "") if admin else "",
            "kubeadmin_note": (r.get("kubeadmin_note") or "") if admin else "",
        })
        out[-1]["missing"] = out[-1]["missing"] + [oi.INV_LABEL[m["part"]][0] for m in out[-1]["inv_missing"]
                                                   if s and isinstance(m, dict) and m.get("part") in oi.INV_LABEL]
    counts = {k: sum(1 for c in out if c["status"] == k) for k in STATUSES}
    return {"clusters": out, "counts": counts}


def kubeadmin_evidence(conn) -> dict[str, tuple[str, str]]:
    """{叢集: (移除證明日期, 依據)}——給伺服器端判讀用（一般登入者的畫面只拿到判讀後的「已確認／待確認」）。"""
    return {r["name"]: (r.get("kubeadmin_removed_on") or "", r.get("kubeadmin_note") or "") for r in _cluster_rows(conn)}


def nodes_view(conn) -> dict:
    """漏斗 API 掌握用：每座**設定過**的叢集（含停用、未設權杖）都列出，給 IP 集合、短主機名集合：
    - active：啟用且有網址與權杖；只有 active 的才可能 fresh、才計數（停用的不算掌握，複查 B）
    - has_nodes：快照裡有沒有讀到過節點清單（沒有＝這座有哪些短名不知道，短名全域唯一就判不了，複查 A #7）
    - fresh：active、節點清單這次有讀到（nodes_ok）而且沒過期（26 小時）
    狀態跟 latest 同一套（舊快照沒有盤點＝只收到一半）。不讀整份盤點；IP／短名集合依節點清單時間快取。"""
    if not _has_tables(conn):
        return {"clusters": [], "counts": {k: 0 for k in STATUSES}}
    now = _now()
    dbk = _dbkey(conn)
    snaps = _snaps(conn, _SNAP_LIGHT)

    def _idx(nodes):
        nodes = nodes if isinstance(nodes, list) else []
        ips = frozenset(str(n["ip"]).strip() for n in nodes if isinstance(n, dict) and n.get("ip"))
        names = frozenset(x for x in ((n.get("name") or "").strip().lower().split(".")[0] for n in nodes if isinstance(n, dict)) if x)
        return {"ips": ips, "names": names}
    out = []
    for r in _cluster_rows(conn):
        s = snaps.get(r["name"])
        st, _msg, _old = _status_of(r, s, now)
        active = bool(r.get("enabled")) and configured(r)
        idx = (_cached(conn, dbk, r["name"], "nodes_idx", s.get("nodes_at"), s.get("nodes_at"), None, build=_idx, src="nodes")
               if s and s.get("nodes_at") else None)
        has_nodes = idx is not None
        idx = idx or {"ips": frozenset(), "names": frozenset()}
        out.append({"name": r["name"], "cia": (r.get("cia_name") or "").strip() or r["name"], "status": st, "nodes_at": (s or {}).get("nodes_at"),
                    "active": active, "has_nodes": has_nodes,
                    "fresh": active and bool(s) and bool(s.get("nodes_ok")) and nodes_fresh(s, now), "ips": idx["ips"], "names": idx["names"]})
    act = [c for c in out if c["active"]]
    return {"clusters": out, "counts": {k: sum(1 for c in act if c["status"] == k) for k in STATUSES}}


def subscriptions_view(conn) -> list[dict]:
    """7.3 搜尋 Operator 用的輕量檢視（複查 A #11）：每座啟用的叢集只取盤點裡的 subscriptions——由 SQLite json_extract 取出那一段，
    不反序列化整份盤點；依快照時間快取。舊快照、沒讀到 subscriptions 的回 subs＝None。"""
    if not _has_tables(conn):
        return []
    now = _now()
    dbk = _dbkey(conn)
    snaps = _snaps(conn, _SNAP_LIGHT)
    out = []
    for r in _cluster_rows(conn):
        s = snaps.get(r["name"])
        st, _msg, old_inv = _status_of(r, s, now)
        if not (r.get("enabled") and configured(r)) or st == ST_UNSET or not s or old_inv:   # 比照 nodes_view：停用、沒設定的不查
            continue
        miss = {m.get("part") for m in _jl(s.get("inv_missing"), []) if isinstance(m, dict)}
        subs = None if "subscriptions" in miss else _cached(conn, dbk, r["name"], "subs", s.get("collected_at"), s.get("inv_missing"), None)
        out.append({"name": r["name"], "cia_name": (r.get("cia_name") or "") or r["name"], "status": st,
                    "subs": subs if isinstance(subs, list) else None})
    return out


def summary_view(conn, admin: bool = True) -> dict:
    """/latest 與設定頁：不帶整份節點清單（那個在架構頁），只給狀態與數字。執行明細（誰按的、每座原因）只給 admin。"""
    d = latest(conn, admin)
    runs = list_runs(conn, 20)
    if not admin:
        runs = [{k: r[k] for k in ("id", "started_at", "finished_at", "trigger", "status")} for r in runs]
    return {"clusters": [{k: v for k, v in c.items() if k not in ("nodes", "inventory")} for c in d["clusters"]], "counts": d["counts"],
            "last_run": runs[0] if runs else None, "runs": [{**r, "__no": r["id"]} for r in runs]}


# ---------------------------------------------------------------- 對帳（架構頁）：同一把尺 system_stats.machine_key
PEND_UNREG, PEND_MISSING, PEND_MOVED, PEND_NOTOCP, PEND_DUP = "未登記", "API 沒有", "分群不同", "已登記但未判為 OCP 節點", "API 節點撞名"
PEND_KINDS = (PEND_UNREG, PEND_MISSING, PEND_MOVED, PEND_NOTOCP, PEND_DUP)


def can_compare_missing(c: dict) -> bool:
    """「API 沒有」只在最近一次真的讀完整份節點清單、清單還新、而且不是過期／失敗／待設定時才判（沒讀到≠沒有）。"""
    return bool(c.get("nodes_ok")) and bool(c.get("nodes_fresh")) and c.get("status") in (ST_OK, ST_PART)


def node_key(n: dict) -> str:
    """API 節點的「同一台」鍵：跟資產同一把尺（system_stats.machine_key），API 沒有序號。"""
    import system_stats as ss
    return ss.machine_key(n.get("name"), n.get("ip"), None)


def attach_measured(conn, topo: dict) -> None:
    """把 API 實測掛到 arch.ocp_topology 的結果上（就地加欄位，不改 CIA 人填欄位）。架構頁所有登入者都看得到 → 用一般版說明。
    叢集對 CIA 分群：設定的 CIA 分群名（沒填＝叢集名）不分大小寫相等（設定存檔時已擋兩座對到同一分群）。
    節點對資產：system_stats.machine_key，**每座叢集只在自己對到的 CIA 分群裡找**；同一座 API 兩個節點撞同一把鍵＝「API 節點撞名」，
    兩個都不掛實測（不默默覆蓋）。待設定（停用／沒權杖）的叢集只列狀態，不出待確認。"""
    import system_stats as ss

    if not module_enabled(conn):
        topo["api"] = {"enabled": False}
        return
    data = latest(conn, admin=False, inventory=True)
    by_name = {c["cluster"].lower(): c for c in topo["clusters"] if c["cluster"] != "未分群"}

    def live_key(n):
        return ss.machine_key(n.get("hostname"), n.get("ip"), n.get("asset_serial"))

    gidx: dict[str, list[tuple[dict, dict]]] = {}
    for c in topo["clusters"]:
        for n in c["nodes"]:
            if n.get("stage") != "retired":
                gidx.setdefault(live_key(n), []).append((c, n))
    hw_keys: dict[str, str] | None = None

    def hw():
        nonlocal hw_keys
        if hw_keys is None:
            hw_keys = {}
            for r in conn.execute("SELECT asset_serial, hostname, ip, asset_status FROM hardware"):
                if ss.is_retired_row(r):       # 退役＝備查，不算「已登記」
                    continue
                hw_keys.setdefault(ss.machine_key(r["hostname"], r["ip"], r["asset_serial"]), r["asset_serial"])
        return hw_keys

    pending: list[dict] = []
    measured_list, unmatched = [], []
    eos_set = oi.eos_settings(conn)
    for a in data["clusters"]:
        c = by_name.get((a["cia_name"] or a["name"]).lower())
        m = {k: a[k] for k in ("name", "status", "message", "collected_at", "ok_at", "version", "upgrading", "cv_state",
                               "degraded_operators", "degraded_count", "nodes_total", "nodes_ready", "nodes_ok", "nodes_at",
                               "nodes_fresh", "missing", "token_warn", "inventory_at")}
        # 2.116.0：版本生命週期用 API 實測版本（人填的 CIA 版本只參考）；已裝 Operator（Subscription）
        m["eos"] = oi.eos_for(a["version"] if a["status"] != ST_UNSET else "", eos_set)
        m["operators"] = oi.operators_of(a["inventory"], a["inv_missing"]) if a["status"] != ST_UNSET else \
            {"n": None, "rows": [], "why": ST_UNSET}
        m["mcp"] = (a["inventory"] or {}).get("mcp") if a["status"] != ST_UNSET else None
        m["cia_cluster"] = c["cluster"] if c else None
        measured_list.append(m)
        if c is None:
            unmatched.append(m)
        else:
            c["measured"] = m
        if a["status"] == ST_UNSET:
            continue
        cidx: dict[str, list[dict]] = {}
        for n in (c["nodes"] if c else []):
            if n.get("stage") != "retired":
                cidx.setdefault(live_key(n), []).append(n)
        keys = [node_key(an) for an in a["nodes"]]
        mult: dict[str, int] = {}
        for k in keys:
            mult[k] = mult.get(k, 0) + 1
        for an, mk in zip(a["nodes"], keys):
            base = {"api_cluster": a["name"], "cia_cluster": c["cluster"] if c else None, "hostname": an.get("name"), "ip": an.get("ip"),
                    "ready": an.get("ready"), "os_image": an.get("os_image"), "nodes_at": a["nodes_at"]}
            if mult[mk] > 1:
                hit = (cidx.get(mk) or [None])[0]
                pending.append({**base, "kind": PEND_DUP, "asset_serial": (hit or {}).get("asset_serial"),
                                "detail": f"這座 API 有 {mult[mk]} 個節點算成同一台（主機名或 IP 相同），實測不掛"})
                continue
            hits = cidx.get(mk)
            if hits:
                mv = {"name": an.get("name"), "ready": an.get("ready"), "os_image": an.get("os_image"), "kernel": an.get("kernel"),
                      "kubelet": an.get("kubelet"), "roles": an.get("roles"), "cluster": a["name"], "status": a["status"],
                      "nodes_at": a["nodes_at"], "nodes_fresh": a["nodes_fresh"]}
                for hn in hits:
                    hn["measured"] = mv
                continue
            other = [hc for hc, _ in gidx.get(mk) or []]
            if other:
                pending.append({**base, "kind": PEND_MOVED, "asset_serial": (gidx[mk][0][1]).get("asset_serial"),
                                "detail": "CIA 分在 " + "、".join(sorted({hc["cluster"] for hc in other}))})
                continue
            sn = hw().get(mk)
            pending.append({**base, "kind": PEND_NOTOCP if sn else PEND_UNREG, "asset_serial": sn})
        if c is not None and can_compare_missing(a):
            kset = set(keys)
            for n in c["nodes"]:
                if n.get("stage") != "retired" and live_key(n) not in kset:
                    pending.append({"api_cluster": a["name"], "cia_cluster": c["cluster"], "hostname": n.get("hostname"), "ip": n.get("ip"),
                                    "asset_serial": n.get("asset_serial"), "kind": PEND_MISSING, "ready": None, "os_image": "",
                                    "nodes_at": a["nodes_at"]})
    for i, p in enumerate(pending, 1):
        p["__no"] = i
    topo["api"] = {
        "enabled": True, "clusters": measured_list, "unmatched_clusters": unmatched, "pending": pending,
        "counts": data["counts"],
        "pending_by_kind": {k: sum(1 for p in pending if p["kind"] == k) for k in PEND_KINDS},
        "cia_without_api": sorted(c["cluster"] for c in by_name.values() if "measured" not in c),
    }
