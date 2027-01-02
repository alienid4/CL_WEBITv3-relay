"""收集記帳的單一出口：「這台收集成功嗎」「這一輪算成功、只收到一半、還是失敗」（U140 W-U140-A）。

為什麼有這支（2026-12-21 U140 報告 X03／X04）：
  · 規格收集：422 列中 307 列 CPU、核心、記憶體、型號、序號、儲存全空，卻記成功、
    還蓋掉舊資料。原因是 `_any_spec` 把「一定存在的 spec_json」當成「有收到規格」的證據。
  · 帳號／服務／軟體三張 run 表：最新一輪 247 台失敗 246 台，狀態卻是 ok，
    因為判斷式是「failed 且沒有任何一台成功才算失敗」，只要有一台成功就整輪 ok。
    使用者據此會以為「都收到了」。

三種狀態（使用者與主管已定，**不設比例門檻**）：
  · 全部成功             → ok（成功）
  · 有成功也有失敗       → partial（只收到一半，並寫「成功 x／共 y」）
  · 一台都沒成功、有失敗 → failed（失敗）
  · 一台都沒試到（成功 0、失敗 0）→ empty（沒收到）。**不算有資料**，讀端一律略過它，
    否則「這輪什麼都沒收」會把稽核洗成 0（審查 2026-12-21：高風險 3→0）
  · 有排進目標卻沒試到的（盤中靜默窗中途停止）→ 最多 partial，並寫「另 N 台沒收到（盤中暫停）」

「共 y」＝實際試過而且有結論的台數（成功＋失敗）；沒試到的另寫「另 N 台沒收到」。不支援、被 VMware 天條擋下、
平台判不出來略過的，不是「收失敗」，另外講，不算進 y。

讀 run 表的人（稽核彙總、月報…）以前寫 `status = 'ok'` 的，要改用 `RUN_DATA_SQL`／`run_has_data`：
partial 的那一輪有真的收到資料（只是不完整），failed 的才是沒資料。
不要各自再寫一份 'ok' 判斷——那正是這次要消滅的重複。

「這台收集成功嗎」的判斷點盤點（2026-12-21）：
  寫入端（本檔統一）：
    · 規格   host_spec_collector._collect_targets → spec_has_required（Windows 另有 win_host_spec.has_data，
             它只認真正的硬體事實，spec_json 的 notes 不算，行為本來就對）
    · 服務／軟體／帳號  *_inventory 的每台迴圈 → host_has_data；整輪 → judge_run
  讀取端（不在本檔，行為不變，只列出以免日後漏看）：
    · data_coverage._fail_index：看 collect_ssh_trace（連線事實）與 software_host_state（軟體每台結果）
    · service_inventory.stale_cond：看 hardware.collect_ok=0＋collect_checked_at（納管時試連的結果）
    · hardware.collect_ok：是「納管後可收集」的閘門旗標，不是「最近一輪收到了」。
      兩者語意不同，這次沒有動它（動了會改變 6.1／數字卡的口徑，需要主管與使用者拍板）。
"""
from __future__ import annotations

RUN_OK = "ok"
RUN_PARTIAL = "partial"
RUN_FAILED = "failed"
RUN_EMPTY = "empty"          # 一台都沒試到（畫面用語「沒收到」）
RUN_RUNNING = "running"

#: 「這一輪有收到可用資料」的狀態（成功＋只收到一半）。failed／empty／running 不算。
RUN_DATA_STATUSES = (RUN_OK, RUN_PARTIAL)
#: 給 SQL 的 WHERE 片段（不含 WHERE），欄位名固定為 status、host_count。
#: host_count>0：沒有任何目標的舊輪（舊程式記 ok）也不是「有資料」——把「不知道」顯示成「沒有」會把稽核洗成 0。
RUN_DATA_SQL = "status IN ('ok','partial') AND (host_count IS NULL OR host_count > 0)"

#: 畫面用語。全站固定六種狀態用語之二是「只收到一半」「沒收到」，沿用，不另創新詞。
RUN_LABEL = {
    RUN_OK: "成功",
    RUN_PARTIAL: "只收到一半",
    RUN_FAILED: "失敗",
    RUN_EMPTY: "沒收到",
    RUN_RUNNING: "執行中",
}


def judge_run(ok: int, failed: int, not_tried: int = 0) -> str:
    """整輪狀態。ok＝成功台數、failed＝失敗台數（不含不支援／略過）、
    not_tried＝排進目標卻沒試到的台數（例如盤中靜默窗中途停止）。

    · 一台都沒試（成功 0、失敗 0）→ empty：什麼都沒收到，**不是**成功，更不是「有資料」
    · 有任何失敗或沒試到的 → 有成功＝partial、沒成功＝failed
    · 其餘 → ok
    """
    ok, failed, not_tried = int(ok or 0), int(failed or 0), int(not_tried or 0)
    if ok <= 0 and failed <= 0:
        return RUN_EMPTY
    if failed <= 0 and not_tried <= 0:
        return RUN_OK
    return RUN_PARTIAL if ok > 0 else RUN_FAILED


def run_summary(ok: int, failed: int, other: int = 0, other_label: str = "不支援或略過",
                not_tried: int = 0, unit: str = "台") -> str:
    """畫面一行字。例：「成功 1／共 247」、「成功 2／共 2，另 8 台沒收到（盤中暫停）」。
    other＝不算失敗也不算成功的台數（不支援、略過）。
    unit＝「共 N」的單位字：預設「台」；帳號收集的目標是不重複位址（同一個 IP 只收一次），那條路傳「個位址」。"""
    ok, failed = int(ok or 0), int(failed or 0)
    s = f"成功 {ok}／共 {ok + failed}"
    if not_tried:
        s += f"，另 {int(not_tried)} {unit}沒收到（盤中暫停）"
    if other:
        s += f"（另 {int(other)} {unit}{other_label}）"
    return s


def run_detail(status: str | None, ok: int | None, failed: int | None, unit: str = "台") -> str | None:
    """狀態詞後面的說明（不含狀態詞本身，畫面另有狀態標籤，避免「只收到一半（只收到一半：…）」重複）。"""
    if status in (RUN_PARTIAL, RUN_FAILED) and ok is not None and failed is not None:
        tail = f"，{int(failed)} {unit}沒收到" if status == RUN_PARTIAL and failed else ""
        return f"{run_summary(ok, failed, unit=unit)}{tail}"
    return None


def run_status_text(status: str | None, ok: int | None, failed: int | None, unit: str = "台") -> str:
    """含缺哪一部分的完整說明：只收到一半 → 「只收到一半：成功 x／共 y，z 台沒收到」。"""
    label = RUN_LABEL.get(status or "", status or "—")
    detail = run_detail(status, ok, failed, unit)
    return f"{label}：{detail}" if detail else label


def run_has_data(status: str | None) -> bool:
    """舊程式的 `status == 'ok'` 改呼叫這個：成功或只收到一半，都算「這輪有資料」。"""
    return status in RUN_DATA_STATUSES


def join_errors(failed: list[dict], unit: str = "台") -> str | None:
    """整輪的失敗原因 → 存進 *_collect_runs.error 的那一串（U206⑤：以前逐台相接，同一句重複幾十次）。
    同一句只寫一次，兩台以上標次數「連線逾時（21 台）」，順序照第一次出現；上限 500 字。
    超過上限：整句整句放，放不下就停在句子邊界加「…」；連第一句都放不下才截原因本身，次數標記保持完整。
    unit 跟 run_summary 同一個意思：帳號收集的目標是不重複位址，傳「個位址」。"""
    limit = 500
    counts: dict[str, int] = {}
    for f in failed:
        counts[f["error"]] = counts.get(f["error"], 0) + 1
    parts = [(e, "" if n == 1 else f"（{n} {unit}）") for e, n in counts.items() if e]
    whole = "; ".join(e + mark for e, mark in parts)
    if len(whole) <= limit:
        return whole or None
    kept = ""
    for e, mark in parts:
        longer = f"{kept}; {e}{mark}" if kept else e + mark
        if len(longer) >= limit:            # 要留一個字給「…」
            break
        kept = longer
    if kept:
        return kept + "…"
    e, mark = parts[0]
    return e[:limit - 1 - len(mark)] + "…" + mark


def run_view(row, unit: str = "台") -> dict | None:
    """把一列 *_collect_runs 轉成 API 用的 dict，補上 status_effective／status_label／summary。

    · 不改寫歷史：舊程式記成 ok 但有失敗的輪（例如 247 台失敗 246 台），顯示時推導成
      「只收到一半（舊紀錄）」，status_label 與 summary 一致；原始 status 欄位原樣保留。
    · ok_count 沒記（舊的帳號／服務輪）時不亂推成功台數：summary 只講失敗幾台。
    · unit＝說明文字裡的單位：預設「台」；帳號收集（目標是不重複位址）傳「個位址」。說明文字都是讀取時才算，不存進資料庫。
    · 目標台數與「成功＋失敗」不同時，補「目標 N 台，另 M 台略過或沒收到」（略過的台沒存，不新增欄位）。
    """
    if row is None:
        return None
    d = dict(row)
    st = d.get("status")
    ok, failed, hosts = d.get("ok_count"), d.get("failed_count"), d.get("host_count")
    eff, legacy = st, False
    if st == RUN_OK and (failed or 0) > 0:
        eff, legacy = (RUN_PARTIAL if (ok is None or ok > 0) else RUN_FAILED), True
    label = RUN_LABEL.get(eff or "", eff or "—") + ("（舊紀錄）" if legacy else "")
    summary = None
    if ok is not None and failed is not None:
        summary = (run_summary(ok, failed, unit=unit) if eff == RUN_OK
                   else (run_detail(eff, ok, failed, unit) or run_summary(ok, failed, unit=unit)))
        rest = (hosts or 0) - ok - failed
        if hosts and rest > 0:
            summary += f"（目標 {int(hosts)} {unit}，另 {rest} {unit}略過或沒收到）"
    elif legacy:
        summary = f"{int(failed)} {unit}沒收到（沒存成功數）"
    d["status_effective"] = eff
    d["status_label"] = label
    d["summary"] = summary
    return d


# ---------------- 每一台「收到了嗎」 ----------------

#: 規格收集的「必要欄位」：這些全空＝指令沒跑起來（連不上／帳號錯／平台判錯），不是「這台沒有 CPU」。
SPEC_REQUIRED = ("cpu", "cores", "mem_mb", "model", "serial", "storage")


def spec_has_required(res: dict | None) -> bool:
    """規格收集這一台有沒有收到**任何必要欄位**。

    ⚠️ 不可以拿 `spec_json` 當證據：Linux／AIX 的 spec_json 幾乎一定有東西
    （例如 raid_hw_detail 的「沒有輸出」說明、AIX 的 notes），那是「為什麼沒收到」，不是資料。
    2026-12-21 實測 307 列全空規格就是這樣被記成功、蓋掉舊值。
    """
    if not res:
        return False
    s = res.get("spec") or {}
    if any(s.get(k) for k in SPEC_REQUIRED):
        return True
    st = res.get("storage") or {}
    return bool(st.get("items") or st.get("total_gb"))


def host_has_data(kind: str, res: dict | None) -> bool:
    """四種收集共用的「這台收到東西了嗎」。收到 0 筆一律當沒收到，不能當成「這台真的沒有」。

    kind：spec／service／software／account。
    """
    res = res or {}
    if kind == "spec":
        return spec_has_required(res)
    if kind == "service":
        return bool(res.get("services"))
    if kind == "software":
        return bool(res.get("packages"))
    if kind == "account":
        return bool(res.get("accounts"))
    raise ValueError(f"unknown collect kind: {kind}")
