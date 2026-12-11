"""把「卡在人工複核佇列、但其實證據夠強」的那批自動解掉。

## 這支在解什麼問題

2026-08-24 實查 221：`merge_review` 有 3333 筆 open，逐筆拆開後：

    2140  來源是 vCenter、帶著 vm_uuid，而對到的那台資產 vm_uuid 是空的
     610  一筆來源對到多個候選資產
     450  來源是 dynassets（沒有 vm_uuid 這種強識別碼可用）
     133  兩邊 vm_uuid 不同（衝突）

那 2140 筆卡住的原因，是 `identity.resolve()` 的第 1 關（強識別碼相符）比不到——
資產那邊 vm_uuid 還是空的，比什麼都比不到——於是掉到第 4 關「只剩弱識別碼」，
單一個弱識別碼不定案，判 ambiguous。**規則本身沒錯，但它漏了一種情況**：

    來源手上有身分證號，對面那台還沒填身分證號，而且沒有任何人跟這個號碼衝突。

這種情況合併不是冒險，合併正是在**把身分證號補上去**——補完以後，之後每次
vCenter 同步都能走第 1 關精準對上，不會再生出新的待審核。不補的話這個佇列
只會越長越大（治源頭 vs 擦地板）。

## 規則（六個條件全部成立才收，缺一不可）

1. 來源是 vCenter（對 VM 來說它是權威來源）
2. 來源帶 vm_uuid
3. 候選資產**剛好一個**
4. 候選資產的 vm_uuid 是**空的**（不是不同——不同是衝突，那要人看）
5. 弱識別碼至少一個相符（IP 或主機名），確認不是隨便挑一台來塞
6. **這個 vm_uuid 沒有被其他資產佔用**——少了這條會做出兩台資產同一個 uuid，
   下次 `resolve()` 走第 1 關就會撞上「對到多筆」，等於把問題推到未來放大

不符合的一律不碰，留在佇列裡給人看。`plan()` 只算不寫，寫入走 `apply()`。
"""
from __future__ import annotations

import json

import identity

VCENTER = "vcenter"


def _payload(row) -> dict:
    try:
        return json.loads(row["payload"])
    except Exception:  # noqa: BLE001 - 壞掉的 payload 就是不處理，不是讓整批掛掉
        return {}


def _candidate_ids(row) -> list[int]:
    try:
        cands = json.loads(row["candidates"])
    except Exception:  # noqa: BLE001
        return []
    out = []
    for c in cands:
        cid = c.get("id") if isinstance(c, dict) else c
        if isinstance(cid, int):
            out.append(cid)
    return out


def plan(conn) -> dict:
    """算出「可以自動解掉」的清單。**唯讀，不寫任何東西。**

    回 {"resolvable": [...], "skipped": {原因: 筆數}}。
    resolvable 每筆都帶足夠的證據欄位，讓人可以抽驗——只給數字不給依據的話，
    人沒辦法判斷這批能不能信。
    """
    rows = conn.execute(
        "SELECT m.id AS review_id, m.candidates, s.source, s.payload "
        "FROM merge_review m JOIN source_record s ON s.id = m.source_record_id "
        "WHERE m.status = 'open'"
    ).fetchall()

    hw = {
        r["id"]: r
        for r in conn.execute(
            "SELECT id, asset_serial, hostname, ip, vm_uuid FROM hardware"
        ).fetchall()
    }
    # 已經被佔用的 vm_uuid → 條件 6 用
    taken: dict[str, int] = {}
    for r in hw.values():
        u = identity._norm(r["vm_uuid"])
        if u:
            taken[u] = r["id"]

    resolvable: list[dict] = []
    skipped: dict[str, int] = {}
    # 同一個 uuid 可能出現在多筆待審核。要分清楚兩種完全不同的情況：
    #
    #   (a) 那幾筆指向**同一台**資產 → 是同一個決定被重複記了 N 次，不是衝突。
    #       vCenter 匯入跑過幾輪，每輪都對同一台生一筆待審核（實查 221：366 個
    #       uuid 共 1464 筆，每個平均 4 筆，資產編號、主機名、IP 全部一模一樣）。
    #       這種要一起解掉，不然清完還剩 3/4 卡在那裡，看起來像沒做事。
    #   (b) 那幾筆指向**不同台**資產 → 這才是真的說不清是哪一台，交給人。
    #
    # 第一版把 (a) 也當成衝突擋掉，1464 筆全被略過——乾跑才看出來。
    claimed: dict[str, set[int]] = {}

    def skip(why: str):
        skipped[why] = skipped.get(why, 0) + 1

    for row in rows:
        if row["source"] != VCENTER:
            skip("來源不是 vCenter（沒有夠強的識別碼）")
            continue
        ids = identity.extract(_payload(row))
        uuid = ids.get("vm_uuid")
        if not uuid:
            skip("來源沒帶 vm_uuid")
            continue
        cids = _candidate_ids(row)
        if len(cids) != 1:
            skip("候選不只一個，要先釐清是哪一台")
            continue
        cand = hw.get(cids[0])
        if cand is None:
            skip("候選資產已不存在")
            continue
        cand_uuid = identity._norm(cand["vm_uuid"])
        if cand_uuid == uuid:
            skip("候選已經是同一個 uuid（本來就該相符）")
            continue
        if cand_uuid:
            skip("兩邊 vm_uuid 不同＝衝突，一定要人看")
            continue
        agree = []
        if ids.get("ip") and identity._norm(cand["ip"]) == ids["ip"]:
            agree.append("ip")
        if ids.get("hostname") and identity._norm(cand["hostname"]) == ids["hostname"]:
            agree.append("hostname")
        if not agree:
            skip("連弱識別碼都對不上")
            continue
        if uuid in taken:
            skip("這個 vm_uuid 已經被別台資產佔用")
            continue
        claimed.setdefault(uuid, set()).add(cand["id"])
        resolvable.append({
            "review_id": row["review_id"],
            "hardware_id": cand["id"],
            "asset_serial": cand["asset_serial"],
            "asset_hostname": cand["hostname"],
            "asset_ip": cand["ip"],
            "source_hostname": ids.get("hostname"),
            "source_ip": ids.get("ip"),
            "vm_uuid": uuid,
            "matched_on": "+".join(agree),
            "rule": "vcenter_uuid_backfill",
        })

    # 最後一關：把「同一個 uuid 指向不同台資產」的整組退回人工。
    # 要等全部掃完才判得出來——只掃到一半時看起來都還只有一台。
    ambiguous = {u for u, ids_ in claimed.items() if len(ids_) > 1}
    if ambiguous:
        kept = []
        for r in resolvable:
            if r["vm_uuid"] in ambiguous:
                skip("同一個 vm_uuid 指向不同台資產，說不清是哪一台")
            else:
                kept.append(r)
        resolvable = kept

    # 「幾筆待審核」跟「幾個決定」是兩個數字，畫面上要分開講：
    # 3333 筆看起來像 3333 個判斷，實際上重複匯入讓同一個決定被記了好幾次。
    return {
        "resolvable": resolvable,
        "skipped": skipped,
        "total_open": len(rows),
        "distinct_assets": len({r["hardware_id"] for r in resolvable}),
    }


def apply(conn, username: str) -> dict:
    """把 plan() 算出來的那批真的寫進去。**寫入前一定重算一次 plan()**。

    不接受前端傳 id 清單，理由跟既有的批次合併一樣（見 api.batch_merge 的說明）：
    那等於把「要合併哪些」的決定權交給畫面，畫面算錯就把資料併到錯的機器上，
    而合併錯不會噴錯、很難發現、更難還原。

    只寫 vm_uuid 這一個欄位。業務欄位（用途、保管者、機房、盤點單位）一律不動——
    那些是人維護的，vCenter 不知道也無權覆蓋；連 os／is_vm 都不在這裡寫，
    這條規則的用途就只是「把身分證號補上去」，範圍越小越好回頭查。
    """
    from datetime import datetime

    out = plan(conn)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for r in out["resolvable"]:
        conn.execute(
            "UPDATE hardware SET vm_uuid = ?, updated_at = ? WHERE id = ? "
            # 再確認一次還是空的：plan() 到這裡之間若有別的流程填了值，就不該覆蓋
            "AND (vm_uuid IS NULL OR trim(vm_uuid) = '')",
            (r["vm_uuid"], now, r["hardware_id"]),
        )
        conn.execute(
            "UPDATE source_record SET resolved_status = 'matched', resolved_hardware_id = ?, "
            "resolved_rule = ?, resolved_confidence = ? "
            "WHERE id = (SELECT source_record_id FROM merge_review WHERE id = ?)",
            (r["hardware_id"], f"batch:{r['rule']}", 0.95, r["review_id"]),
        )
        conn.execute(
            "UPDATE merge_review SET status = 'merged', decided_by = ?, decided_at = ? "
            "WHERE id = ? AND status = 'open'",
            (username, now, r["review_id"]),
        )
    conn.commit()
    remaining = conn.execute(
        "SELECT COUNT(*) FROM merge_review WHERE status = 'open'"
    ).fetchone()[0]
    return {
        "merged": len(out["resolvable"]),
        "distinct_assets": out["distinct_assets"],
        "remaining_open": remaining,
        "rule": "vcenter_uuid_backfill",
    }

# ===== U25（2026-12-08）：待人工審核的佇列整理 =====
# 實查 221（公司 10/31 資料副本）：open 7,080 筆只對應 3,736 筆來源紀錄——
#   (1) 同一筆來源每次重匯都再排一次（1,664 筆排 2 次、810 筆排 3 次、20 筆排 4 次）；
#   (2) 1,610 筆來源後來重匯時已自動對上（resolved_status=matched），待審核卻沒關。
# 兩種都不是「判不準」，是佇列沒整理。源頭在 rvtools_import／dynassets_import 已改（見 queue_review、close_open）；
# 既有的積壓由這裡的 tidy_plan／tidy_apply 清（管理員在 9.1「待人工審核」按鈕執行，只改待審核的狀態，不動資產）。
TIDY_RULE = "queue_tidy"


def queue_review(conn, sr_id: int, reason: str, candidates_json: str) -> bool:
    """排一筆待審核；同一筆來源已經有 open 的就更新原因與候選，不再多排一筆。回 True＝新排一筆。"""
    ex = conn.execute("SELECT id FROM merge_review WHERE source_record_id = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
                      (sr_id,)).fetchone()
    if ex:
        conn.execute("UPDATE merge_review SET reason = ?, candidates = ? WHERE id = ?", (reason, candidates_json, ex[0]))
        return False
    conn.execute("INSERT INTO merge_review (source_record_id, reason, candidates, status) VALUES (?,?,?, 'open')",
                 (sr_id, reason, candidates_json))
    return True


def close_open(conn, sr_id, status: str) -> int:
    """重匯時這筆來源已經判定（對上或新建）：之前排的 open 待審核一起結案。回關掉幾筆。"""
    if not sr_id or status not in (identity.MATCHED, identity.NEW):
        return 0
    from datetime import datetime
    cur = conn.execute("UPDATE merge_review SET status = ?, decided_by = ?, decided_at = ?, decided_reason = ? "
                       "WHERE source_record_id = ? AND status = 'open'",
                       ("merged" if status == identity.MATCHED else "created", "系統",
                        datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "重匯已自動判定", sr_id))
    return cur.rowcount


def tidy_plan(conn) -> dict:
    """唯讀：算出可以整理掉的 open 待審核。
    stale＝來源已判定（matched／new 且有對到資產）→ 結案；dup＝同一筆來源排了好幾次 → 只留最新一筆，其他標 ignored。"""
    rows = conn.execute(
        "SELECT m.id, m.source_record_id AS sr, s.resolved_status AS st, s.resolved_hardware_id AS hw, "
        "h.id AS hw_ok, h.asset_serial, h.hostname, h.ip, m.reason "
        "FROM merge_review m JOIN source_record s ON s.id = m.source_record_id "
        "LEFT JOIN hardware h ON h.id = s.resolved_hardware_id WHERE m.status = 'open' ORDER BY m.id").fetchall()
    stale, by_sr, stale_sr = [], {}, {}
    for r in rows:
        if r["st"] in (identity.MATCHED, identity.NEW) and r["hw"] and r["hw_ok"]:   # 對到的資產要還在
            stale_sr.setdefault(r["sr"], []).append(r)
        else:
            by_sr.setdefault(r["sr"], []).append(r["id"])
    samples = []
    for sr, rs in stale_sr.items():
        last = rs[-1]
        stale.append({"review_id": last["id"], "status": "merged" if last["st"] == identity.MATCHED else "created", "sr": sr})
        stale += [{"review_id": x["id"], "status": "ignored", "sr": sr} for x in rs[:-1]]   # 同一來源排了好幾次：只最新一筆算結案
        if len(samples) < 10:
            samples.append({"asset_serial": last["asset_serial"], "hostname": last["hostname"], "ip": last["ip"],
                            "result": "已對上" if last["st"] == identity.MATCHED else "已新建", "reason": last["reason"]})
    dup = [i for ids in by_sr.values() for i in sorted(ids)[:-1]]
    # U28：候選資產全部已不存在（多半已併回）＝這筆待審核沒有東西可判，結案；下次重匯會重新判定
    gone, own = [], []
    keep_ids = {max(ids) for ids in by_sr.values()}
    hw = {r[0]: (r[1], r[2], r[3], r[4], r[5]) for r in conn.execute(
        "SELECT id, asset_serial, ip, hostname, mac, asset_status FROM hardware")}
    import lifecycle
    by_ip: dict = {}
    for hid, (serial, hip, _hn, _mac, st) in hw.items():                   # 同一個 IP 目前有幾筆現役資產
        if str(hip or "").strip() and (st or "").strip() not in lifecycle.RETIRED_STATUS:
            by_ip.setdefault(str(hip).strip(), set()).add(hid)
    for r in conn.execute("SELECT m.id, m.candidates, m.source_record_id AS sr, s.source, s.payload FROM merge_review m "
                          "JOIN source_record s ON s.id = m.source_record_id WHERE m.status = 'open'"):
        if r["id"] not in keep_ids:
            continue
        try:
            raw_c = [c.get("id") for c in json.loads(r["candidates"] or "[]") if isinstance(c, dict)]
            p = json.loads(r["payload"] or "{}")
        except (ValueError, TypeError):
            continue
        if any(i is None or not str(i).isdigit() for i in raw_c):           # 候選格式不對：不判，留給人看
            continue
        cids = [int(i) for i in raw_c]
        if cids and not any(i in hw for i in cids):
            gone.append({"review_id": r["id"], "sr": r["sr"], "payload": p if isinstance(p, dict) else {}})
            continue
        # U28：只有 IP 的動態資產紀錄，唯一候選就是它自己上次建的 DYN-<IP>（IP 相同、主機名空白）＝同一筆
        ip = str((p or {}).get("ip") or "").strip() if isinstance(p, dict) else ""
        if (r["source"] == "dynassets" and isinstance(p, dict) and ip and not p.get("hostname") and not p.get("mac")
                and len(cids) == 1 and cids[0] in hw):
            serial, hip, hname, hmac, _st = hw[cids[0]]
            # 檢核 12-09：那筆沒有 MAC（不是已經認得的某一台），而且這個 IP 目前只有它一筆現役資產（沒被配給別台正式資產）
            if (serial == f"DYN-{ip}" and str(hip or "").strip() == ip and not str(hname or "").strip()
                    and not str(hmac or "").strip() and by_ip.get(ip) == {cids[0]}):
                own.append({"review_id": r["id"], "sr": r["sr"], "hw": cids[0], "ip": ip, "serial": serial})
    # 裁判 12-09：「候選已不存在」先試算重新比對會對上哪一台，給畫面抽樣（只讀）
    import dyn_shell
    gone_samples = []
    for x in gone[:10]:
        try:
            m = dyn_shell.prefer_cia(conn, x["payload"], identity.resolve(conn, x["payload"]))
            to = hw.get(m.hardware_id, (None,))[0] if m.status == identity.MATCHED else None
        except Exception:  # noqa: BLE001 - 試算失敗：這筆標「重新比對失敗」，整理時也會留著
            to, m = None, None
        gone_samples.append({"hostname": x["payload"].get("hostname") or "", "ip": x["payload"].get("ip") or "",
                             "result": f"會對上 {to}" if to else "對不上，留給人看"})
    return {"total_open": len(rows), "stale": stale, "dup": dup, "gone": gone, "own": own,
            "own_samples": [{"ip": x["ip"], "asset_serial": x["serial"]} for x in own[:10]], "gone_samples": gone_samples,
            "keep": len(by_sr) - len(gone) - len(own),
            "matchable": len(stale) + len(dup) + len(gone) + len(own), "stale_samples": samples}


TIDY_KINDS = ("dup", "stale", "own", "gone")


def tidy_apply(conn, username: str, kinds=None) -> dict:
    """寫入前重算 tidy_plan。不動資產；「對到自己」與「重新比對對上」會把那筆來源紀錄改成已對上（rule＝tidy_…，查得到）。"""
    from datetime import datetime
    out = tidy_plan(conn)
    kinds = set(kinds or TIDY_KINDS)
    if kinds - set(TIDY_KINDS):
        raise ValueError(f"不認得的整理項目：{sorted(kinds - set(TIDY_KINDS))}")
    for k in TIDY_KINDS:                                       # 沒勾的那種這次不做
        if k not in kinds:
            out[k] = []
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    n_stale = n_dup = 0
    for x in out["stale"]:
        n_stale += conn.execute(
            "UPDATE merge_review SET status = ?, decided_by = ?, decided_at = ?, decided_reason = ? WHERE id = ? AND status = 'open' "
            "AND EXISTS (SELECT 1 FROM source_record s JOIN hardware h ON h.id = s.resolved_hardware_id "
            "WHERE s.id = merge_review.source_record_id AND s.resolved_status IN (?, ?))",
            (x["status"], username, now, "整理：來源已自動判定", x["review_id"], identity.MATCHED, identity.NEW)).rowcount
    for i in out["dup"]:
        n_dup += conn.execute(
            "UPDATE merge_review SET status = 'ignored', decided_by = ?, decided_at = ?, decided_reason = '整理：同一筆重複排隊' "
            "WHERE id = ? AND status = 'open' "
            "AND EXISTS (SELECT 1 FROM merge_review m2 WHERE m2.source_record_id = merge_review.source_record_id "
            "AND m2.status = 'open' AND m2.id > merge_review.id)",                     # 還有更新的一筆在排才標重複
            (username, now, i)).rowcount
    n_gone = n_own = 0
    for x in out["own"]:
        # 來源紀錄還是「判不準」才改（併發重匯或有人剛手動判過就不動）
        if conn.execute("UPDATE source_record SET resolved_status = ?, resolved_hardware_id = ?, resolved_rule = 'tidy_own_dyn_shell' "
                        "WHERE id = ? AND resolved_status = ?", (identity.MATCHED, x["hw"], x["sr"], identity.AMBIGUOUS)).rowcount:
            n_own += conn.execute(
                "UPDATE merge_review SET status = 'merged', decided_by = ?, decided_at = ?, decided_reason = ? WHERE id = ? AND status = 'open'",
                (username, now, f"整理：只有 IP 的紀錄對到自己建的 DYN-<IP>（hardware_id={x['hw']}）", x["review_id"])).rowcount
    # 候選已不存在（多半已併回別筆）：用現在的資產重新比對一次；對得上就配對，對不上就換成新的候選留給人看，不直接結案
    import dyn_shell
    for x in out["gone"]:
        try:
            m = dyn_shell.prefer_cia(conn, x["payload"], identity.resolve(conn, x["payload"]))
        except Exception:  # noqa: BLE001 - 重新比對失敗：這筆照舊留著給人看
            continue
        if m.status == identity.MATCHED and m.hardware_id:
            if conn.execute("UPDATE source_record SET resolved_status = ?, resolved_hardware_id = ?, resolved_rule = 'tidy_rematch' "
                            "WHERE id = ? AND resolved_status = ?", (identity.MATCHED, m.hardware_id, x["sr"], identity.AMBIGUOUS)).rowcount:
                n_gone += conn.execute(
                    "UPDATE merge_review SET status = 'merged', decided_by = ?, decided_at = ?, decided_reason = ? WHERE id = ? AND status = 'open'",
                    (username, now, f"整理：原候選已不存在，重新比對對上 hardware_id={m.hardware_id}", x["review_id"])).rowcount
        elif m.status == identity.AMBIGUOUS:
            conn.execute("UPDATE merge_review SET reason = ?, candidates = ? WHERE id = ? AND status = 'open'",
                         (m.reason, json.dumps(m.candidates, ensure_ascii=False), x["review_id"]))
    conn.commit()
    remaining = conn.execute("SELECT COUNT(*) FROM merge_review WHERE status = 'open'").fetchone()[0]
    return {"closed_stale": n_stale, "closed_dup": n_dup, "closed_gone": n_gone, "closed_own": n_own, "remaining_open": remaining, "rule": TIDY_RULE}
