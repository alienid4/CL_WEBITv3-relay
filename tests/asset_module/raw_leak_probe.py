"""「原文外洩」守門共用的探測程式（不是測試檔）：建出完整資料庫結構、種標記、打全部 GET 路由。

一律用子行程跑（`python raw_leak_probe.py schema|leak <輸出.json> <暫存夾>`）：它會匯入全部後端模組、
建表、改模組開關、擋掉對外連線，放在測試行程裡做會污染別的測試。資料庫只寫在暫存夾。假資料。

「原文」＝目標主機、設備、第三方系統或程式例外帶回來的字。分類在 raw_columns.json。
"""
from __future__ import annotations

import ast
import importlib
import io
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1] / "APP" / "asset-module" / "backend"
RAW, NOT_RAW, FACT = "原文", "不是原文", "盤點事實"
MARK = re.compile(r"ZZRAW_([A-Za-z0-9_]+?)__([A-Za-z0-9_]+?)_ZZ")
_NUMERIC = ("INT", "REAL", "FLOA", "DOUB")
_PW = "probe-only-pass!9"  # 測試用假密碼


def mark(table: str, column: str) -> str:
    return f"ZZRAW_{table}__{column}_ZZ"


def load_declaration() -> dict[str, dict[str, str]]:
    """{表: {欄: 分類}}。同一欄宣告兩次直接報錯。"""
    out: dict[str, dict[str, str]] = {}
    for table, groups in json.loads((HERE / "raw_columns.json").read_text(encoding="utf-8")).items():
        cols = out.setdefault(table, {})
        for kind, names in groups.items():
            assert kind in (RAW, NOT_RAW, FACT), f"{table}: 不認得的分類 {kind}"
            for name in names:
                assert name not in cols, f"{table}.{name} 宣告了兩次"
                cols[name] = kind
    return out


def _sources():
    for path in sorted(BACKEND.rglob("*.py")):
        if "__pycache__" not in path.parts:
            yield path, path.read_text(encoding="utf-8-sig")


def _literal(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_literal(v) or "{}" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _literal(node.left), _literal(node.right)
        if a is not None or b is not None:
            return (a or "{}") + (b or "{}")
    return None


def _strings(source: str):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp)):
            text = _literal(node)
            if text:
                yield text


_CREATE = re.compile(r"CREATE TABLE(?: IF NOT EXISTS)?\s+([A-Za-z_]\w*)\s*\(", re.I)
_ALTER = re.compile(r"ALTER TABLE\s+([A-Za-z_]\w*)\s+ADD COLUMN\s+([A-Za-z_]\w*)", re.I)


def build_schema(db_path: Path) -> dict:
    """專案自己的 init_db，加上各模組自己的建表／補欄函式與原始碼裡的 CREATE TABLE。"""
    import db

    db.init_db(db_path)
    conn = db.get_connection(db_path)
    sources = list(_sources())
    for path, src in sources:
        if path.parent != BACKEND or not re.search(r"CREATE TABLE|ALTER TABLE", src):
            continue
        module = importlib.import_module(path.stem)
        for name in sorted(dir(module)):
            fn = getattr(module, name)
            if (re.match(r"_?(ensure|init)(_\w*)?$", name) and callable(fn)
                    and getattr(fn, "__module__", "") == path.stem):
                try:
                    fn(conn)
                    conn.commit()
                except Exception:  # noqa: BLE001 - 簽名不是 (conn) 的同名函式；漏建的表下面會抓到
                    conn.rollback()
    declared_tables, declared_alters = set(), set()
    for _, src in sources:
        for text in _strings(src):
            for m in _CREATE.finditer(text):
                declared_tables.add(m.group(1))
                for end in (i for i, ch in enumerate(text) if ch == ")" and i > m.end()):
                    try:
                        conn.execute(text[m.start():end + 1])
                        break
                    except sqlite3.OperationalError as exc:
                        if "already exists" in str(exc):
                            break
            declared_alters.update((m.group(1), m.group(2)) for m in _ALTER.finditer(text))
    conn.commit()
    tables = {}
    for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        tables[table] = [list(r) for r in conn.execute(f"PRAGMA table_info({table})")]
    conn.close()
    return {
        "tables": tables,
        # 文字型＝宣告型別不是數值的欄（含 TEXT、BLOB、沒寫型別、日期時間）
        "text_columns": {t: [c[1] for c in cols if not any(n in c[2].upper() for n in _NUMERIC)]
                         for t, cols in tables.items()},
        # 原始碼寫了、結構裡沒建出來的（代表上面建得不完整）
        "missing_tables": sorted(declared_tables - set(tables)),
        "missing_columns": sorted(f"{t}.{c}" for t, c in declared_alters
                                  if t in tables and c not in {x[1] for x in tables[t]}),
    }


# ───────────────────────── 以下只有 leak 用 ─────────────────────────

_LOOP = ("127.0.0.1", "::1", "localhost")


def _block_outside() -> None:
    real_connect, real_connect_ex, real_gai = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def check(address):
        if isinstance(address, tuple) and str(address[0]) not in _LOOP:
            raise OSError("守門探測：禁止對外連線")

    def connect(self, address):
        check(address)
        return real_connect(self, address)

    def connect_ex(self, address):
        check(address)
        return real_connect_ex(self, address)

    def gai(host, *a, **k):
        if host is not None and host not in _LOOP:
            raise socket.gaierror("守門探測：不查 DNS")
        return real_gai(host, *a, **k)

    def no_reverse(_ip):
        raise socket.herror("守門探測：不查 DNS")

    class NoProcess(subprocess.Popen):
        def __init__(self, *a, **k):  # noqa: D401
            raise OSError("守門探測：禁止子行程")

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    socket.getaddrinfo, socket.gethostbyaddr = gai, no_reverse
    subprocess.Popen = NoProcess


HOSTS = (("A-1", "10.99.2.1", "demo-h1"), ("A-2", "10.99.2.2", "demo-h2"), ("A-3", "10.99.2.3", "demo-h3"),
         ("DYN-1", "10.99.2.5", "demo-d1"), ("AUTO-1", "10.99.2.6", "demo-a1"), ("VC-1", "10.99.2.7", "demo-v1"))
#: 這幾張不做通用種子（登入用的帳號與 session、下面另外種的硬體）
_NO_GENERIC = {"users", "sessions", "hardware"}
_JSONISH = re.compile(r"(_json|^samples|^payload|^data|^snapshot)$")


def _generic_row(table, info, kinds, variant, now):
    ip, serial, host = (("10.99.2.1", "A-1", "demo-h1"), ("10.99.2.5", "DYN-1", "demo-d1"))[variant]
    row = {}
    for _, name, typ, notnull, default, pk in info:
        typ = typ.upper()
        numeric = any(n in typ for n in _NUMERIC)
        if pk and typ == "INTEGER" and name == "id":
            continue
        if kinds.get(name) == RAW:
            value = mark(table, name)
            if _JSONISH.search(name):
                value = json.dumps([value] if variant else
                                   {"message": value, "error": value, "note": value, "items": [value]})
            row[name] = value
        elif name in ("ip", "target_ip", "login_ip", "host_ip", "mgmt_ip"):
            row[name] = ip
        elif name == "asset_serial":
            row[name] = serial
        elif name in ("hostname", "host"):
            row[name] = host
        elif name in ("status", "state"):
            row[name] = "failed"
        elif name.endswith("_at") or name in ("ts", "at"):
            row[name] = now.strftime("%Y-%m-%d %H:%M:%S")
        elif name in ("day", "date"):
            row[name] = now.strftime("%Y-%m-%d")
        elif name == "ok":
            row[name] = 0
        elif name in ("active", "enabled", "opted_in", "current", "is_current") or name.endswith("_id"):
            row[name] = 1
        elif name == "platform":
            row[name] = "linux"
        elif name == "stage":
            row[name] = "connect"
        elif notnull and default is None:
            row[name] = 1 if numeric else ("{}" if name.endswith("_json") else "x" if variant == 0 else "y")
    return row


def _seed(conn, schema, declaration) -> list[str]:
    import auth
    import db

    now = datetime.now()
    at = now.strftime("%Y-%m-%d %H:%M:%S")
    for name, role in (("admin", "admin"), ("alice", "user"), ("vera", "viewer")):
        db.create_user(conn, name, auth.hash_password(_PW), role=role)
    for serial, ip, host in HOSTS:
        db.insert_hardware(conn, asset_serial=serial, hostname=host, ip=ip,
                           os="Red Hat Enterprise Linux 8", asset_status="使用中")
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("PRAGMA ignore_check_constraints=ON")
    # 硬體表：原文欄全種；A-2 收得到，其他連不上
    for column, kind in declaration.get("hardware", {}).items():
        if kind == RAW:
            conn.execute(f"UPDATE hardware SET {column} = ?", (mark("hardware", column),))
    conn.execute("UPDATE hardware SET collect_ok = 0, collect_checked_at = ?", (at,))
    conn.execute("UPDATE hardware SET collect_ok = 1 WHERE asset_serial = 'A-2'")
    failed = []
    # 下面三張要湊出「整輪／逐台」的關聯，通用種子湊不出來
    special = {"account_collect_runs", "account_collect_host"}
    for table, info in sorted(schema["tables"].items()):
        if table in _NO_GENERIC or table in special:
            continue
        kinds = declaration.get(table, {})
        for variant in (0, 1):
            row = _generic_row(table, info, kinds, variant, now)
            try:
                if row:
                    conn.execute(f"INSERT OR IGNORE INTO {table} ({','.join(row)}) "
                                 f"VALUES ({','.join('?' * len(row))})", list(row.values()))
                else:
                    conn.execute(f"INSERT OR IGNORE INTO {table} DEFAULT VALUES")
            except sqlite3.Error as exc:
                failed.append(f"{table}: {exc}")
    for run_id in (1, 2):
        conn.execute("INSERT INTO account_collect_runs (id, status, error, started_at, finished_at) VALUES (?,?,?,?,?)",
                     (run_id, "done", mark("account_collect_runs", "error"), at, at))
    # A-2 最近一次失敗、A-3 只有舊的成功
    for run_id, ip, serial, ok in ((1, "10.99.2.2", "A-2", 1), (1, "10.99.2.3", "A-3", 1), (2, "10.99.2.2", "A-2", 0)):
        conn.execute("INSERT INTO account_collect_host (run_id, ip, asset_serial, ok, error, collected_at) "
                     "VALUES (?,?,?,?,?,?)",
                     (run_id, ip, serial, ok, None if ok else mark("account_collect_host", "error"), at))
    _seed_devices(conn, schema, declaration, now)
    _seed_weekly(conn, at)
    conn.commit()
    return failed


def _seed_weekly(conn, at: str) -> None:
    """每週收集的狀態端點只看 trigger=weekly 的列與「上次沒跑」的原因，通用種子的 trigger 是 x／y 帶不出來。"""
    error = mark("collect_dispatch_run", "error")
    conn.execute("INSERT INTO collect_dispatch_run (trigger, triggered_by, status, error, started_at, finished_at, "
                 "target_count) VALUES ('weekly', '(每週排程)', 'failed', ?, ?, ?, 1)", (error, at, at))
    for key, value in (("dispatch_weekly_enabled", "1"), ("dispatch_weekly_last_refusal", json.dumps(
            {"at": at, "reason": f"這週開跑失敗：{error}", "kind": "failed", "source": "manual", "blockers": None}))):
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)", (key, value))


#: 設備清單與排程只列「資產上看得出是那種設備」或「設定裡點名」的位址，通用種子帶不出來
_DEVICES = (("san", "10.99.2.21", "SAN Switch"), ("hmc", "10.99.2.22", "HMC"),
            ("flash", "10.99.2.23", "FlashSystem"), ("vios", "10.99.2.24", "VIOS"))


def _seed_devices(conn, schema, declaration, now) -> None:
    import db
    import hmc_schedule
    import san_schedule

    for kind, ip, label in _DEVICES:
        db.insert_hardware(conn, asset_serial=f"D-{kind}", hostname=f"demo-{kind}", ip=ip, asset_name=label,
                           asset_status="使用中")
        for table in ("device_reach", "san_schedule_run", "hmc_schedule_run", "san_switch", "hmc_console",
                      "flash_system", "vios_host"):
            row = _generic_row(table, schema["tables"][table], declaration.get(table, {}), 0, now)
            row["ip"] = ip
            if "kind" in row or table == "device_reach":
                row["kind"] = kind
            conn.execute(f"INSERT OR REPLACE INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                         list(row.values()))
    for module, ip in ((san_schedule, "10.99.2.21"), (hmc_schedule, "10.99.2.22")):
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
                     (module.SETTING, json.dumps({"ips": [ip]})))


_PATH = {
    "asset_serial": ("A-1", "DYN-1"), "serial": ("A-1", "DYN-1"), "ip": ("10.99.2.1", "10.99.2.5"),
    "key": ("demo-h1", "demo-d1"), "host": ("demo-h1", "demo-d1"), "hostname": ("demo-h1",),
    "kind": ("service", "account", "software", "san", "hmc"), "source": ("dynassets",),
    "module_key": ("topology",), "node_id": ("hw:A-1",), "system_id": ("S-1",), "api_id": ("N-107",),
    "username": ("root",), "name": ("x",),
}
_SECTIONS = ("cia", "changes", "collect", "overview", "network", "software", "accounts", "security")
_BY_KEY = [{"key": "demo-h1"}, {"key": "demo-d1"}]
_EXTRA = {
    "/api/v2/machine/section": [{**k, "name": n} for n in _SECTIONS for k in _BY_KEY],
    "/api/v2/machine/sections": _BY_KEY, "/api/v2/machine": _BY_KEY, "/api/v2/machine/profile": _BY_KEY,
    "/api/adopt/preinfo": [{"ip": "10.99.2.1"}], "/api/onboard/progress": [{"ip": "10.99.2.1"}],
}


def _common_query() -> dict:
    now = datetime.now()
    return {"ip": "10.99.2.1", "asset_serial": "A-1", "serial": "A-1", "hostname": "demo-h1", "host": "demo-h1",
            "key": "demo-h1", "machine_key": "demo-h1", "run_id": "1", "id": "1", "job_id": "1", "batch_id": "1",
            "name": "x", "username": "root", "kind": "service", "day": now.strftime("%Y-%m-%d"),
            "date": now.strftime("%Y-%m-%d"), "month": now.strftime("%Y-%m"), "system": "x", "room": "x",
            "source": "x", "tab": "linux"}


def _urls(path: str) -> list[str]:
    out = [path]
    for token in re.findall(r"\{[^}]+\}", path):
        values = _PATH.get(token.strip("{}").split(":")[0], ("1",))
        out = [u.replace(token, v, 1) for u in out for v in values]
    return out


def _queries(path: str, operation: dict) -> list[dict]:
    if path in _EXTRA:
        return _EXTRA[path]
    common = _common_query()
    params = [p for p in operation.get("parameters", []) if p.get("in") == "query"]
    required = {p["name"]: common.get(p["name"], "1") for p in params if p.get("required")}
    full = {**required, **{p["name"]: common[p["name"]] for p in params if p["name"] in common}}
    return [required] if full == required else [required, full]


def _text(response) -> str:
    if response.content[:2] == b"PK":
        z = zipfile.ZipFile(io.BytesIO(response.content))
        return "".join(z.read(n).decode("utf-8", "ignore") for n in z.namelist())
    return response.content.decode("utf-8", "ignore")


def _body(response):
    if response.content[:2] != b"PK" and "json" in response.headers.get("content-type", ""):
        return response.json()
    return _text(response)


#: 端點自己換固定句的欄（raw_mask.guard；不在讀取層名單）：遮罩開與關的比對裡，這些欄換成固定句不算差異
ENDPOINT_HIDDEN = {
    "account_collect_host.error",
    "aix_path_collect.missing_json",
    "batch_onboard_run.error",
    "collect_account_probe.new_err",
    "collect_account_probe.old_err",
    "collect_attempt_log.detail_json",
    "collect_attempt_log.message",
    "collect_dispatch_result.message",
    "collect_dispatch_run.error",
    "collect_ssh_trace.samples",
    "collect_ssh_trace.transport_error",
    "config_audit_run.note",
    "config_audit_run.warning",
    "device_reach.attempt_message",
    "flash_system.last_message",
    "hardware.collect_error",
    "hmc_schedule_run.message",
    "host_iis.last_note",
    "onboard_audit.message",
    "onboard_audit.output",
    "onboard_paste_pending.reason",
    "san_fabric_switch.chassis_reason",
    "san_schedule_run.message",
    "scan_runs.error",
    "software.collect_error",
    "storage_collect_runs.message",
    "storage_devices.last_test_msg",
    "storage_health_batches.alert_msg",
    "storage_health_batches.health_msg",
    "storage_health_batches.message",
    "vios_host.last_message",
    "win_onboard_state.last_message",
}


def differences(off, on, masked: set[str], at: str = "$") -> list[str]:
    """遮罩關（off）與開（on）的回應差在哪。名單欄的標記變成空值不算；其他任何不同（含鍵名、筆數）都列出。"""
    if off == on:
        return []
    if isinstance(off, str) and on in (None, "", {}, [], "僅管理員可看") and {f"{t}.{c}" for t, c in MARK.findall(off)} & masked:
        return []
    if (isinstance(off, str) and isinstance(on, str) and "僅管理員可看" in on
            and {f"{t}.{c}" for t, c in MARK.findall(off)} & ENDPOINT_HIDDEN):
        return []
    if isinstance(off, dict) and isinstance(on, dict) and off.keys() == on.keys():
        return [d for k in off for d in differences(off[k], on[k], masked, f"{at}.{k}")]
    if isinstance(off, list) and isinstance(on, list) and len(off) == len(on):
        return [d for i, (a, b) in enumerate(zip(off, on)) for d in differences(a, b, masked, f"{at}[{i}]")]
    return [at]


#: 通用假資料裡要對得到種子的欄名
_BODY_LISTS = {"terms": ["demo-h1", "demo-d1", "10.99.2.1", "10.99.2.2"], "ips": ["10.99.2.1", "10.99.2.2"]}


def _fake(schema: dict, components: dict, name: str = "", depth: int = 0):
    """照 openapi 的請求格式湊一份通用假資料。"""
    if depth > 4:
        return None
    if "$ref" in schema:
        schema = components[schema["$ref"].rsplit("/", 1)[1]]
    for key in ("anyOf", "oneOf", "allOf"):
        if key in schema:
            options = [s for s in schema[key] if s.get("type") != "null"]
            return _fake(options[0], components, name, depth + 1) if options else None
    if name in _BODY_LISTS:
        return _BODY_LISTS[name]
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        if not schema.get("properties"):
            return {"hostname": "demo-h1"}
        return {k: _fake(v, components, k, depth + 1) for k, v in schema["properties"].items()}
    if kind == "array":
        return [_fake(schema.get("items", {}), components, name, depth + 1)]
    if kind in ("integer", "number"):
        return 1
    if kind == "boolean":
        return False
    return str(_common_query().get(name, "x"))


def scan_writes(api, client) -> dict:
    """所有非 GET 路由，用一般、唯讀各打一遍；回應裡出現遮罩名單欄的標記＝外洩。"""
    import raw_mask

    masked = {f"{t}.{c}" for t, cols in raw_mask.MASKED.items() for c in cols}
    document = api.app.openapi()
    spec, components = document["paths"], document.get("components", {}).get("schemas", {})
    routes = sorted({(r.path, m) for r in api.app.routes if hasattr(r, "dependant")
                     for m in (getattr(r, "methods", None) or ()) if m not in ("GET", "HEAD", "OPTIONS")},
                    key=lambda x: (x[0].startswith("/api/auth/"), x))     # 登出、改密碼放最後
    clients = {"一般": client("alice"), "唯讀": client("vera")}
    leaks, reached, denied = set(), set(), set()
    for path, method in routes:
        operation = spec.get(re.sub(r":\w+\}", "}", path), {}).get(method.lower(), {})
        content = operation.get("requestBody", {}).get("content", {})
        body = None
        if "application/json" in content:
            body = _fake(content["application/json"]["schema"], components)
        codes = []
        for url in _urls(path)[:1]:
            for who in clients:
                response = clients[who].request(method, url, params=_common_query(), json=body)
                if response.status_code == 401 and not path.startswith("/api/auth/"):
                    clients[who] = client("alice" if who == "一般" else "vera")
                    response = clients[who].request(method, url, params=_common_query(), json=body)
                codes.append(response.status_code)
                if response.status_code < 300:
                    reached.add((path, method))
                leaks |= {f"{who}|{method} {path}|{column}" for column in
                          {f"{t}.{c}" for t, c in MARK.findall(_text(response))} & masked}
        if codes and all(code == 403 for code in codes):
            denied.add((path, method))
    name = lambda items: sorted(f"{m} {p}" for p, m in items)
    return {"leaks": sorted(leaks), "routes": len(routes), "reached": name(reached), "denied": len(denied),
            "unreached": name(set(routes) - reached - denied)}


def scan(work: Path, prepare=None, compare: bool = False, writes: bool = False) -> dict:
    """回傳 {leaks: [身分|路由|表.欄], broken, mask_diffs, masked_seen, admin_missing, unreached, routes,
    raw_columns, seed_failed, seconds}。prepare(api)＝突變測試用：打路由前先動一下應用程式。
    compare＝只用唯讀帳號比對「遮罩開與關」（填 mask_diffs、masked_seen）；否則三種身分找外洩。兩件分開跑才不超時。"""
    started = time.monotonic()
    db_path = work / "probe.db"
    os.environ["ASSET_DB_PATH"] = str(db_path)
    os.environ.pop("WEBIT3_DISABLE_AUTH", None)
    _block_outside()
    import api
    import db
    import quiet_window
    from fastapi.testclient import TestClient

    declaration = load_declaration()
    schema = build_schema(db_path)
    conn = db.get_connection(db_path)
    seed_failed = _seed(conn, schema, declaration)
    conn.close()
    # 盤中靜默窗釘在週六（同 conftest），結果不隨跑的時間變
    quiet_window.set_clock(lambda: datetime(2026, 11, 7, 10, 0))
    # 預設關閉的模組全部打開：關著回 403 不等於安全
    for name in ("transfer_service", "storage_unity", "vrops_import", "whatsup_service", "ocp_api", "ad_ldap_sync"):
        module = importlib.import_module(name)
        module.module_enabled = lambda *a, **k: True

    def get_db():
        c = db.get_connection(db_path)
        try:
            yield c
        finally:
            c.close()

    api.app.dependency_overrides[api.get_db] = get_db
    import raw_mask

    switch = [True]                       # 比對用：不寫資料庫就能開關遮罩
    raw_mask.enabled = lambda conn: switch[0]
    masked = {f"{t}.{c}" for t, cols in raw_mask.MASKED.items() for c in cols}
    if prepare:
        prepare(api)

    def client(who):
        c = TestClient(api.app, raise_server_exceptions=False)
        r = c.post("/api/auth/login", json={"username": who, "password": _PW})
        assert r.status_code == 200, r.text
        c.headers["X-CSRF-Token"] = c.cookies.get("csrf_token") or ""
        return c

    if writes:
        return {**scan_writes(api, client), "seed_failed": seed_failed,
                "seconds": round(time.monotonic() - started, 1)}
    clients = {"管理員": client("admin"), "一般": client("alice"), "唯讀": client("vera")}
    spec = api.app.openapi()["paths"]
    routes = sorted({r.path for r in api.app.routes if "GET" in (getattr(r, "methods", None) or ())
                     and hasattr(r, "dependant")})
    leaks, admin_seen, reached = set(), set(), set()
    broken, mask_diffs, masked_seen = set(), set(), set()

    def viewer_diff(url, query, on):
        switch[0] = False
        off = clients["唯讀"].get(url, params=query)
        switch[0] = True
        if off.status_code != on.status_code:
            return off, [f"回應碼 {off.status_code}->{on.status_code}"]
        return off, differences(_body(off), _body(on), masked)

    for path in routes:
        operation = spec.get(re.sub(r":\w+\}", "}", path), {}).get("get", {})
        for url in _urls(path):
            for query in _queries(path, operation):
                if compare:
                    on = clients["唯讀"].get(url, params=query)
                    off, diff = viewer_diff(url, query, on)
                    if diff:        # 再打一次：排掉回應裡本來就每次不同的值（時間、耗時）
                        again = viewer_diff(url, query, clients["唯讀"].get(url, params=query))[1]
                        diff = sorted(set(diff) & set(again))
                    mask_diffs |= {f"GET {path}|{d}" for d in diff}
                    masked_seen |= {f"{t}.{c}" for t, c in MARK.findall(_text(off))} & masked
                    continue
                got = {who: c.get(url, params=query) for who, c in clients.items()}
                for who, response in got.items():
                    found = {f"{t}.{col}" for t, col in MARK.findall(_text(response))}
                    if who == "管理員":
                        admin_seen |= found
                        if response.status_code < 300:
                            reached.add(path)
                    else:
                        leaks |= {f"{who}|GET {path}|{column}" for column in found}
                        # 回 500 不算「沒漏」
                        if got["管理員"].status_code < 300 and response.status_code >= 500:
                            broken.add(f"{who}|GET {path}|{response.status_code}")
    raw = sorted(f"{t}.{c}" for t, cols in declaration.items() for c, kind in cols.items() if kind == RAW)
    return {"leaks": sorted(leaks), "broken": sorted(broken), "mask_diffs": sorted(mask_diffs),
            "masked_seen": sorted(masked_seen), "admin_missing": sorted(set(raw) - admin_seen),
            "unreached": sorted(set(routes) - reached), "routes": len(routes), "raw_columns": len(raw),
            "seed_failed": seed_failed, "seconds": round(time.monotonic() - started, 1)}


def run(mode: str, work: Path) -> dict:
    """測試用入口：開子行程跑，回傳解析後的結果。"""
    out = work / f"{mode}.json"
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    env.pop("ASSET_DB_PATH", None)
    done = subprocess.run([sys.executable, str(Path(__file__).resolve()), mode, str(out), str(work)],
                          env=env, capture_output=True, timeout=600)
    assert done.returncode == 0 and out.is_file(), done.stderr.decode("utf-8", "replace")[-4000:]
    return json.loads(out.read_text(encoding="utf-8"))


def main(argv: list[str]) -> None:
    mode, out, work = argv[0], Path(argv[1]), Path(argv[2])
    sys.path.insert(0, str(BACKEND))
    if mode == "schema":
        os.environ["ASSET_DB_PATH"] = str(work / "schema.db")
        result = build_schema(work / "schema.db")
    else:
        result = scan(work, compare=mode == "compare", writes=mode == "write")
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
