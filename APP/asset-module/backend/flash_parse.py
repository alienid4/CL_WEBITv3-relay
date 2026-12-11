"""IBM FlashSystem（Spectrum Virtualize CLI，例：FS5300）唯讀指令輸出解析（G1，2026-12-10）。

**這支只解析文字，不連任何設備、不碰網路。** 收集（SSH）在 flash_collector.py。

格式（ibm.com/docs STHGUJ_8.7.x，查閱日 2026-12-10）：
- 清單（concise）：第一行是表頭，之後一行一筆，欄位用 `-delim :` 的冒號分隔（尾端空欄也保留冒號）。
  **欄位一律以表頭為準、不寫死欄序**（不同韌體版本會多欄、換順序）。
- 單筆（detailed，例：`lssystem`、`lshost <id>`）：一行一個 `key:value`，只切第一個冒號（值裡可能有冒號）。
- 訊息：行首 `CMMVCnnnnE`＝錯誤、`CMMVCnnnnW`＝警告（例：權限不足 CMMVC5711E）。只認「行首」，資料列內文提到的不算。

⚠ 「沒收到／看不懂」絕不可當成「0 筆」（Antigravity 檢核 #1，2026-12-10）：
- 只有 CLI 訊息、第一行不是表頭、表頭缺必要欄、任何一列被跳過（欄位太少＝疑截斷、太多又併不回去）→ 這支指令算**解析失敗**，
  收集端保留上次結果、標「只收到一半」。
- 整段空白（連表頭都沒有）＝IBM CLI 的「沒有任何物件」，只對可以合法為空的指令算 0 筆（NONEMPTY 以外）。
- 值本來就帶冒號的欄位（iSCSI 名稱 iqn.…:…、IPv6）：一行切出比表頭多的欄位時，只有能**唯一**判定併回哪一欄才併，否則跳過並記問題。
"""
from __future__ import annotations

import re
import wwpn as _wwpn

#: 值裡可能帶冒號的欄位（concise 一行切出太多欄時，候選要併回的欄）
COLON_COLS = ("iscsi_name", "iscsi_alias", "console_IP", "IP_address", "IP_address_6", "description", "location",
              "event_id_text", "description_text")
#: 候選欄超過一個時，用「併回去之後的值長得像不像」挑唯一的一個（像的不只一個或都不像＝跳過該列）
COLON_VALID = {
    "iscsi_name": re.compile(r"^(iqn|eui|naa)\.", re.I),
    "IP_address_6": re.compile(r"^[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*$"),
    "console_IP": re.compile(r"^[0-9A-Fa-f.:\[\]]+$"),
}
#: 這幾支在正常的 FlashSystem 上不可能是空的：空輸出＝沒收到，不是 0 筆
NONEMPTY = ("lsnodecanister", "lsportfc")

_MSG_LINE = re.compile(r"^\s*CMMVC\d{4}[EWI]\b")
_ERR_LINE = re.compile(r"^\s*CMMVC\d{4}E\b.*$", re.M)
_WARN_LINE = re.compile(r"^\s*CMMVC\d{4}W\b.*$", re.M)
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_UNITS = {"B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3, "TB": 1024 ** 4, "PB": 1024 ** 5}
_CAP = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGTP]?B)?\s*$", re.I)


def cli_error(text: str | None) -> str | None:
    """輸出裡**行首**有 IBM CLI 錯誤碼（CMMVCnnnnE）就回那一行，沒有回 None。警告（…W）不算錯誤。"""
    m = _ERR_LINE.search(text or "")
    return m.group(0).strip() if m else None


def cli_warnings(text: str | None) -> list[str]:
    return [m.group(0).strip() for m in _WARN_LINE.finditer(text or "")]


def norm_wwpn(w) -> str | None:
    """WWPN 正規化：一律走全站一把尺 wwpn.norm_wwpn（U52③）。"""
    return _wwpn.norm_wwpn(w)


def cap_to_bytes(v) -> int | None:
    """容量字串 → bytes。IBM CLI 的 GB／TB 是 1024 進位（例 `300.00GB`、`4.00TB`）；純數字當 bytes；看不懂回 None。"""
    if v is None:
        return None
    m = _CAP.match(str(v))
    if not m:
        return None
    unit = (m.group(2) or "B").upper()
    return int(round(float(m.group(1)) * _UNITS.get(unit, 1)))


def parse_table(text: str | None) -> dict:
    """清單輸出 → {header, rows, problems, skipped（被跳過的列數）, empty（整段空白）, msg_only（只有 CLI 訊息）, bad_header}。"""
    raw = [ln.rstrip("\r") for ln in (text or "").splitlines() if ln.strip()]
    msgs = [ln for ln in raw if _MSG_LINE.match(ln)]
    lines = [ln for ln in raw if not _MSG_LINE.match(ln)]
    out = {"header": [], "rows": [], "problems": [], "skipped": 0, "empty": not raw, "msg_only": bool(msgs) and not lines,
           "bad_header": False}
    if out["msg_only"]:
        out["problems"].append("只有 CLI 訊息、沒有表格：" + msgs[0].strip()[:120])
    if not lines:
        return out
    hdr = [h.strip() for h in lines[0].split(":")]
    if len(hdr) < 2 or not all(_IDENT.fullmatch(h) for h in hdr):
        out["bad_header"] = True
        out["problems"].append(f"第一行不是表頭：{lines[0][:80]}")
        return out
    out["header"] = hdr
    cands = [i for i, h in enumerate(hdr) if h in COLON_COLS]
    for n, ln in enumerate(lines[1:], start=2):
        vals = ln.split(":")
        extra = len(vals) - len(hdr)
        if extra < 0:
            out["skipped"] += 1
            out["problems"].append(f"第 {n} 行欄位數 {len(vals)} 少於表頭 {len(hdr)}（疑截斷），跳過")
            continue
        if extra > 0:
            places = [(i, vals[:i] + [":".join(vals[i:i + extra + 1])] + vals[i + extra + 1:]) for i in cands]
            if len(places) > 1:
                places = [p for p in places if hdr[p[0]] in COLON_VALID and COLON_VALID[hdr[p[0]]].search(p[1][p[0]])]
            if len(places) != 1:
                out["skipped"] += 1
                out["problems"].append(f"第 {n} 行欄位數 {len(vals)} 多於表頭 {len(hdr)}，無法唯一判定併回哪一欄，跳過")
                continue
            vals = places[0][1]
        out["rows"].append({h: v.strip() for h, v in zip(hdr, vals)})
    return out


def parse_concise(text: str | None) -> tuple[list[dict], list[str]]:
    """相容用：只回 (rows, problems)。判斷「能不能用」請用 parse_table。"""
    t = parse_table(text)
    return t["rows"], t["problems"]


def parse_detail(text: str | None) -> list[tuple[str, str]]:
    """單筆輸出 → [(key, value)]（保留順序、允許同一個 key 出現多次，例：lshost 的多組 WWPN）。行首 CMMVC 訊息略過。"""
    out: list[tuple[str, str]] = []
    for ln in (text or "").splitlines():
        ln = ln.rstrip("\r")
        if not ln.strip() or _MSG_LINE.match(ln) or ":" not in ln:
            continue
        k, v = ln.split(":", 1)
        if _IDENT.fullmatch(k.strip()):
            out.append((k.strip(), v.strip()))
    return out


def parse_host_detail(text: str | None) -> dict:
    """`lshost -delim : <id>` → {欄位…, ports: [{wwpn, node_logged_in_count, state}], bad_wwpns: [...]}。
    每遇到一個 WWPN 就開一組，**緊接著**的 node_logged_in_count／state 屬於那一組；遇到其他欄位（iscsi_name、nqn、SAS_WWPN…）就結束這一組，
    混用 FC＋iSCSI 的主機，後面 iSCSI 埠的狀態不會蓋到 FC 埠上（檢核 #9）。"""
    host: dict = {"ports": [], "bad_wwpns": []}
    cur: dict | None = None
    for k, v in parse_detail(text):
        lk = k.lower()
        if k == "WWPN" or lk == "wwpn":
            w = norm_wwpn(v)
            if w is None:
                host["bad_wwpns"].append(v)
                cur = None
                continue
            cur = {"wwpn": w, "node_logged_in_count": None, "state": None}
            host["ports"].append(cur)
            continue
        if cur is not None and lk in ("node_logged_in_count", "state"):
            cur[lk] = v
            continue
        cur = None
        if lk not in host:
            host[lk] = v
    return host


def _int(v) -> int | None:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def build_inventory(outputs: dict[str, str], host_details: dict[str, str] | None = None) -> dict:
    """把各指令原文組成一份盤點結構（純解析）。outputs 的 key＝指令名（lssystem…）；沒收到的指令不放 key。

    回傳：system、nodes、ports、hosts（含 ports）、maps、vdisks、events、problems（逐指令問題）、
    parsed（**可以拿來整批換新**的指令；不在裡面的，收集端一律保留上次結果）。
    """
    host_details = host_details or {}
    problems: dict[str, list[str]] = {}
    parsed: set[str] = set()

    def note(cmd: str, msg: str) -> None:
        problems.setdefault(cmd, []).append(msg)

    def concise(cmd: str, need: tuple[str, ...]) -> list[dict]:
        if cmd not in outputs:
            return []
        t = parse_table(outputs[cmd])
        for p in t["problems"]:
            note(cmd, p)
        ok = not (t["msg_only"] or t["bad_header"] or t["skipped"])
        if t["empty"] and cmd in NONEMPTY:
            ok = False
            note(cmd, "沒有輸出（這支指令在 FlashSystem 上不會是空的），當作沒收到")
        if t["header"] and need and not all(c in t["header"] for c in need):
            ok = False
            note(cmd, f"表頭缺必要欄位：{'、'.join(c for c in need if c not in t['header'])}")
        if ok:
            parsed.add(cmd)
            return t["rows"]
        return []

    # ---- 系統 ----
    system: dict = {}
    if "lssystem" in outputs:
        kv = dict(parse_detail(outputs["lssystem"]))
        if kv.get("name") or kv.get("id"):
            parsed.add("lssystem")
            system = {"system_id": kv.get("id"), "name": kv.get("name"), "product_name": kv.get("product_name"),
                      "code_level": kv.get("code_level"), "location": kv.get("location"),
                      "total_capacity": kv.get("total_mdisk_capacity") or kv.get("physical_capacity"),
                      "used_capacity": kv.get("total_used_capacity") or kv.get("used_capacity")}
        else:
            note("lssystem", "看不到 id／name 欄位")

    # ---- 節點（控制器） ----
    nodes = []
    for r in concise("lsnodecanister", ("id", "name")):
        wwnn = norm_wwpn(r.get("WWNN"))
        if r.get("WWNN") and wwnn is None:
            note("lsnodecanister", f"控制器 {r.get('name')} 的 WWNN 不是 16 位十六進位：{r.get('WWNN')!r}，存空值")
        nodes.append({"node_id": r.get("id"), "name": r.get("name"), "status": r.get("status"), "wwnn": wwnn,
                      "io_group": r.get("IO_group_name"), "config_node": r.get("config_node"),
                      "enclosure_id": r.get("enclosure_id"), "canister_id": r.get("canister_id"),
                      "enclosure_serial": r.get("enclosure_serial_number"), "panel_name": r.get("panel_name"),
                      "hardware": r.get("hardware"), "site": r.get("site_name")})

    # ---- FC 埠（儲存端 WWPN） ----
    ports = []
    for r in concise("lsportfc", ("id", "WWPN")):
        w = norm_wwpn(r.get("WWPN"))
        if w is None:
            note("lsportfc", f"埠 {r.get('id')} 的 WWPN 不是 16 位十六進位：{r.get('WWPN')!r}，存空值")
        ports.append({"port_row_id": r.get("id"), "fc_io_port_id": r.get("fc_io_port_id"), "port_id": r.get("port_id"),
                      "type": r.get("type"), "port_speed": r.get("port_speed"), "node_id": r.get("node_id"),
                      "node_name": r.get("node_name"), "wwpn": w, "nportid": r.get("nportid"), "status": r.get("status"),
                      "attachment": r.get("attachment"), "cluster_use": r.get("cluster_use"),
                      "adapter_location": r.get("adapter_location"), "adapter_port_id": r.get("adapter_port_id")})

    # ---- 主機（＋每台的 WWPN，來自 lshost <id>） ----
    hosts = []
    for r in concise("lshost", ("id", "name")):
        hid = r.get("id")
        det = parse_host_detail(host_details.get(hid)) if hid in host_details else None
        detail_ok = det is not None and "name" in det
        if det is not None and det.get("bad_wwpns"):
            note("lshost_detail", f"主機 {r.get('name')} 有不是 16 位十六進位的 WWPN（已略過）：{'、'.join(det['bad_wwpns'])[:120]}")
        hosts.append({"host_id": hid, "name": r.get("name"), "status": r.get("status"), "port_count": _int(r.get("port_count")),
                      "iogrp_count": _int(r.get("iogrp_count")), "protocol": r.get("protocol"),
                      "host_type": (det or {}).get("type") if detail_ok else None, "host_cluster": r.get("host_cluster_name"),
                      "ports": (det or {}).get("ports", []) if detail_ok else [], "detail_ok": detail_ok})

    # ---- 容量與 UID（lsvdisk） ----
    vdisks = []
    for r in concise("lsvdisk", ("id", "name", "vdisk_UID")):
        vdisks.append({"vdisk_id": r.get("id"), "name": r.get("name"), "vdisk_uid": (r.get("vdisk_UID") or "").upper(),
                       "capacity_bytes": cap_to_bytes(r.get("capacity")), "capacity_text": r.get("capacity"),
                       "status": r.get("status"), "io_group": r.get("IO_group_name"), "pool": r.get("mdisk_grp_name"),
                       "vtype": r.get("type"), "rc_name": r.get("RC_name"), "rc_function": r.get("function")})
    vd_by_id = {v["vdisk_id"]: v for v in vdisks}

    # ---- 主機→vdisk 對照（lshostvdiskmap，不帶主機＝全部主機） ----
    maps = []
    for r in concise("lshostvdiskmap", ("id", "name", "vdisk_id", "vdisk_UID")):
        v = vd_by_id.get(r.get("vdisk_id")) or {}
        maps.append({"host_id": r.get("id"), "host_name": r.get("name"), "scsi_id": r.get("SCSI_id"),
                     "vdisk_id": r.get("vdisk_id"), "vdisk_name": r.get("vdisk_name"),
                     "vdisk_uid": (r.get("vdisk_UID") or "").upper(), "io_group": r.get("IO_group_name"),
                     "mapping_type": r.get("mapping_type"), "host_cluster": r.get("host_cluster_name"),
                     "capacity_bytes": v.get("capacity_bytes"), "capacity_text": v.get("capacity_text")})

    # ---- 未修復事件（lseventlog 預設只列未修復；可選） ----
    events = []
    for r in concise("lseventlog", ("sequence_number",)):
        events.append({"seq": r.get("sequence_number"), "last_time": r.get("last_timestamp"), "object": r.get("object_name"),
                       "status": r.get("status"), "fixed": r.get("fixed"), "error_code": r.get("error_code"),
                       "event_id": r.get("event_id"), "description": r.get("description")})

    # ---- G5：誰實際登入了哪個儲存埠（lsfabric；可選，沒收到＝不知道） ----
    fabric = []
    for r in concise("lsfabric", ("remote_wwpn", "local_wwpn", "state")):
        rw = norm_wwpn(r.get("remote_wwpn"))
        if not rw:
            continue
        fabric.append({"remote_wwpn": rw, "node_id": r.get("id"), "node_name": r.get("node_name"),
                       "local_wwpn": norm_wwpn(r.get("local_wwpn")), "local_port": r.get("local_port"),
                       "state": r.get("state"), "remote_name": r.get("name") or None, "remote_type": r.get("type")})

    serial = next((n["enclosure_serial"] for n in nodes if n.get("enclosure_serial")), None)
    return {"system": {**system, "serial": serial}, "nodes": nodes, "ports": ports, "hosts": hosts, "maps": maps,
            "vdisks": vdisks, "events": events, "fabric": fabric, "problems": problems, "parsed": sorted(parsed)}
