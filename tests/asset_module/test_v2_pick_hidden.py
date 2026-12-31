"""勾選結果只能是畫面清單上看得到的列（W-PICK，2.128.3）。

共用表格滿 20 列會自動出現搜尋框；每個可勾選的 V2Table 要三選一：
  1. 關掉自帶搜尋 :search="false"（頁面自己剪裁勾選；或屬於下面另列的「名單式」）
  2. 開 prune-hidden（表格把看不到的列的勾選拿掉）
  3. 列在下面的白名單（只改資料、不連主機／設備的頁面，尚未處理）
白名單只能減不能加：新頁面請用 1 或 2。
"""
import re
from pathlib import Path

FE = Path(__file__).resolve().parents[2] / "APP" / "asset-module" / "frontend"
TAG = re.compile(r"""<(?:V2Table|v2-table)\b(?:[^>"']|"[^"]*"|'[^']*')*>""")
SELECTABLE = re.compile(r"""(?<![\w-]):?selectable(?![\w-])""")
HANDLED = re.compile(r"""(?<![\w-]):search="false"|(?<![\w:-])prune-hidden(?![\w="-])""")

# 檔案 → (還沒處理的可勾選表格數, 動作, 為什麼這次不修)
ALLOW: dict[str, tuple[int, str, str]] = {
    "components/EosNotifySettings.vue": (2, "轉派、指定收件人", "只改資料"),
    "components/v2/AdoptClassify.vue": (1, "改分類、加標籤", "只改資料"),
    "components/v2/AdoptCollect.vue": (1, "取消收集排隊", "只會取消排隊，不連主機"),
    "components/v2/AssetNew.vue": (1, "匯入掃到的主機為資產", "只改資料"),
    "components/v2/AssetRecords.vue": (1, "下線標記、批次偵測存活",
                                       "偵測存活會連主機：勾選在重新載入與表格搜尋時由頁面自己剪裁（pruneSelected），伺服器端另排除 VMware"),
    "components/v2/CiaCases.vue": (1, "案件處理", "只改資料"),
    "components/v2/Classify.vue": (1, "分類", "只改資料"),
    "components/v2/HmcSchedule.vue": (1, "存 HMC 排程收集清單", "整份設定一起存，依搜尋剪裁會刪掉設定；另案"),
    "components/v2/HostDuplicates.vue": (1, "解除重複登記", "只改資料"),
    "components/v2/IpRelations.vue": (1, "批次套用 IP 關係", "只改資料"),
    "components/v2/RackDiffList.vue": (1, "批次處理機櫃差異", "只改資料"),
    "components/v2/RackExcelCompare.vue": (1, "套用機櫃匯入", "只改資料"),
    "components/v2/SanSchedule.vue": (2, "存 SAN 排程清單與舊版 SSH 清單", "整份設定一起存，依搜尋剪裁會刪掉設定；另案"),
    "components/v2/ScanShells.vue": (1, "併回掃描空殼", "只改資料"),
    "pages/v2/certs/index.vue": (1, "憑證批次更新", "只改資料；伺服器端分頁，沒有表格搜尋框"),
    "pages/v2/changes.vue": (1, "異常結案、已讀", "只改資料"),
    "pages/v2/ciafix.vue": (1, "CIA 更正處理", "只改資料"),
    "pages/v2/ciareg.vue": (1, "CIA 補登處理", "只改資料"),
    "pages/v2/claims.vue": (1, "差異認領", "只改資料"),
    "pages/v2/dailycheck.vue": (1, "每日檢查確認、更正", "只改資料"),
    "pages/v2/datacenter.vue": (1, "機櫃批次標記", "只改資料"),
    "pages/v2/datafix.vue": (1, "CIA 待更正標記", "只改資料"),
    "pages/v2/hosts.vue": (1, "下線標記、加入盤點、匯出；批次納管、偵測存活（只送看得到的）",
                           "換頁、換條件清勾選；同條件重讀剪掉不在的列；會連主機的兩個動作另由 SHOWN_ONLY 釘住"),
    "pages/v2/inventory/account.vue": (1, "帳號發現處置", "只改資料"),
    "pages/v2/print/labels.vue": (1, "列印標籤", "只讀"),
    "pages/v2/reconcile.vue": (1, "對帳口徑覆寫", "只改資料"),
}
CEILING = 28   # 2.128.4 的數字；只能往下改


# 名單式：先挑進名單、到別的頁籤才動手。換篩選不取消勾選（要能累加），改用「明講名單」防誤送。
# 只准列在這裡的檔案這樣做，而且下面每個標記都要在；新增一個要改這張表。檔案 → (理由, {檔案: [必須有的字串]})
LIST_STYLE: dict[str, tuple[str, dict[str, list[str]]]] = {
    "components/v2/FileTransferHosts.vue": ("傳檔／指令的主機名單，可換篩選累加", {
        "components/v2/FileTransferHosts.vue": ['data-test="pick-outside"', 'data-test="pick-only"', 'data-test="pick-clear"'],
        "components/v2/FileTransferCmd.vue": ['<FileTransferTargets :hosts="pickedHosts" />', "ips: props.pickedHosts.map(h => h.ip)"],
        "components/v2/FileTransferFiles.vue": ['<FileTransferTargets :hosts="pickedHosts" />', "props.pickedHosts.map(h => h.ip))"],
        "components/v2/FileTransferTargets.vue": ['v-for="h in hosts"'],
    }),
}


def test_名單式的清單有把名單講清楚():
    assert list(LIST_STYLE) == ["components/v2/FileTransferHosts.vue"]
    for f, (why, need) in LIST_STYLE.items():
        assert why and f not in ALLOW
        tags = [t for t in TAG.findall((FE / f).read_text(encoding="utf-8")) if SELECTABLE.search(_names(t))]
        assert tags and all(':search="false"' in t and "prune-hidden" not in t for t in tags), f
        for g, marks in need.items():
            src = re.sub(r"<!--.*?-->", "", (FE / g).read_text(encoding="utf-8"), flags=re.S)
            missing = [m for m in marks if m not in src]
            assert not missing, f"{g} 缺：{missing}"


def _unhandled(src: str) -> int:
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    return sum(1 for t in TAG.findall(src) if SELECTABLE.search(_names(t)) and not HANDLED.search(t))


def _names(tag: str) -> str:
    """只留屬性名稱（值拿掉），免得值裡出現 selectable 這個字被當成屬性。"""
    return re.sub(r"""=("[^"]*"|'[^']*')""", "", tag)


def _found() -> dict[str, int]:
    out = {}
    for d in ("components", "pages", "layouts"):
        for p in (FE / d).rglob("*.vue"):
            n = _unhandled(p.read_text(encoding="utf-8"))
            if n:
                out[p.relative_to(FE).as_posix()] = n
    return out


def test_每個可勾選的表格都有處理看不到的勾選():
    found = _found()
    new = {f: n for f, n in found.items() if n > ALLOW.get(f, (0,))[0]}
    assert not new, f"可勾選的 V2Table 要關掉自帶搜尋（:search=\"false\"）或開 prune-hidden：{new}"


def test_白名單只能減不能加():
    found = _found()
    stale = {f: (v[0], found.get(f, 0)) for f, v in ALLOW.items() if found.get(f, 0) != v[0]}
    assert not stale, f"白名單跟實際不符（處理掉的要從白名單扣掉）{stale}"
    assert sum(v[0] for v in ALLOW.values()) <= CEILING


def test_會連主機或設備的表格不在白名單():
    for f in ("components/v2/FileTransferHosts.vue", "components/v2/Funnel.vue", "components/v2/AdoptManaged.vue",
              "components/v2/HostUnregistered.vue", "components/v2/Flash.vue", "components/v2/Hmc.vue",
              "components/v2/San.vue", "components/v2/Vios.vue", "pages/v2/risk.vue", "pages/v2/onboard.vue"):
        assert f not in ALLOW
        src = (FE / f).read_text(encoding="utf-8")
        assert any(SELECTABLE.search(_names(t)) for t in TAG.findall(src)), f   # 掃描器真的有認到這個表
        assert _unhandled(src) == 0, f


def test_掃描器認得出沒處理的表格():
    assert _unhandled('<V2Table v-model:selected="p" :rows="r.filter(x => x > 1)" selectable row-key="ip" />') == 1
    assert _unhandled('<V2Table :selectable="isAdmin" :rows="r" />') == 1
    assert _unhandled('<V2Table selectable prune-hidden />') == 0
    assert _unhandled('<V2Table selectable :search="false" />') == 0
    assert _unhandled('<V2Table selectable :search="true" />') == 1
    assert _unhandled('<V2Table :rows="selectableRows" />') == 0


# 白名單那張表上、但有動作會連主機的：那幾個動作的送出清單必須由「畫面上看得到的列」組出來
SHOWN_ONLY = {
    "pages/v2/hosts.vue": ["shownPicked.value.filter(r => !r.vmware && !r.ocp)", "shownPicked.value.map(r => r.serial)",
                           '<BatchOnboardModal v-if="showOnboard" :ips="sendIps"', "l1Confirm(list, '納管')", "selected.value = drop(selected.value)"],
    "components/v2/AssetRecords.vue": ["selected.value = pruneSelected(selected.value, r.data)"],
    # 表格剪裁之外的第二層：送出的來源只能是「清單上看得到的」那一份（元件測試分不出來，用原始碼釘）
    "components/v2/San.vue": ['@click="ask(pickedIps)"'],
}


def test_白名單裡會連主機的動作只送看得到的():
    for f, marks in SHOWN_ONLY.items():
        src = (FE / f).read_text(encoding="utf-8")
        assert not [m for m in marks if m not in src], f


def test_會決定之後連哪裡的網段表格有剪裁():
    for f, key in (("components/v2/AdoptCollect.vue", 'v-model:selected="segSel"'),
                   ("components/v2/Connections.vue", 'v-model:selected="segSel"')):
        tags = [t for t in TAG.findall((FE / f).read_text(encoding="utf-8")) if key in t]
        assert len(tags) == 1 and HANDLED.search(tags[0]), f


# ── 自己畫的勾選框（共用表格的 prune-hidden 管不到，也掃不到）──
INPUT = re.compile(r"""<input\b(?:[^>"']|"[^"]*"|'[^']*')*>""")
ROW_BOX = re.compile(r""":checked="[^"]*(?:\[|\.has\(|\.includes\()|v-model="[^"]*\[|\s:value=""")


def _own_boxes(src: str) -> int:
    src = re.sub(r"<!--.*?-->", "", src, flags=re.S)
    return sum(1 for t in INPUT.findall(src) if 'type="checkbox"' in t and ROW_BOX.search(t))


#: 檔案 → (個數, 為什麼看不到的勾選不會被拿去連主機)
OWN: dict[str, tuple[int, str]] = {
    "components/IssuesList.vue": (1, "異常確認處理，只改資料"),
    "components/MultiFilter.vue": (1, "篩選器，勾的是條件不是主機"),
    "components/RackElevation.vue": (1, "機櫃設備標記，只改資料且有確認框"),
    "components/ScanScope.vue": (1, "掃描範圍設定整份存（排程用），依搜尋剪裁會刪掉設定；另案"),
    "components/v2/AccountMatrix.vue": (1, "選匯出欄位"),
    "components/v2/BatchAuto.vue": (1, "會連主機：未登記清單逐台確認，剪裁見 OWN_HOSTS"),
    "components/v2/DailyCheckSettings.vue": (1, "設定值"),
    "components/v2/DataFixRequired.vue": (1, "必填欄位設定"),
    "components/v2/MergeReview.vue": (1, "併列整理，只改資料"),
    "components/v2/PageVisibility.vue": (1, "頁面放回，設定值"),
    "components/v2/Table.vue": (1, "共用表格本身；可勾選的用法由上面的表格守門管"),
    "components/v2/WeeklyCollectSettings.vue": (1, "每週收集的環境別設定值，不是勾主機"),
    "components/v2/WugEvents.vue": (1, "星期幾條件"),
    "pages/account-matrix.vue": (1, "舊頁（網址一律轉到 V2）"),
    "pages/adopt.vue": (9, "舊頁（網址一律轉到 V2）"),
    "pages/assets/index.vue": (3, "舊頁（網址一律轉到 V2）"),
    "pages/assets/new.vue": (1, "舊頁（網址一律轉到 V2）"),
    "pages/batch-onboard.vue": (1, "舊頁（網址一律轉到 V2）"),
    "pages/data-fix.vue": (1, "必填欄位設定值"),
    "pages/datacenter.vue": (2, "舊頁（網址一律轉到 V2）"),
    "pages/pipeline.vue": (1, "舊頁（網址一律轉到 V2）"),
    "pages/print/labels.vue": (1, "列印標籤，只讀"),
    "pages/rack-audit.vue": (1, "開機櫃盤點單，只改資料"),
    "pages/reports/classify.vue": (1, "舊頁（網址一律轉到 V2）"),
    "pages/san.vue": (1, "舊頁（網址一律轉到 V2）"),
    "pages/scan-shells.vue": (1, "舊頁（網址一律轉到 V2）"),
    "pages/settings/index.vue": (1, "舊頁（網址一律轉到 V2）"),
    "pages/v2/ciareg.vue": (2, "補登試點範圍設定值"),
    "pages/v2/datacenter.vue": (1, "列印篩選的機房，只讀"),
}
#: 其中會連主機的：剪裁的寫法必須在
OWN_HOSTS = {"components/v2/BatchAuto.vue": ["includeUnknown.value[k] && unkShown.value.has(k)", "unkTable.value?.filteredRows",
                                             'data-test="ba-offpage"', "pickedUnknown.value"]}


def _found_own() -> dict[str, int]:
    out = {}
    for d in ("components", "pages", "layouts"):
        for p in (FE / d).rglob("*.vue"):
            n = _own_boxes(p.read_text(encoding="utf-8"))
            if n:
                out[p.relative_to(FE).as_posix()] = n
    return out


def test_自己畫的逐列勾選框都登記過():
    found = _found_own()
    bad = {f: (n, OWN.get(f, (0,))[0]) for f, n in found.items() if n != OWN.get(f, (0,))[0]}
    gone = sorted(set(OWN) - set(found))
    assert not bad and not gone, f"自己畫勾選框的要登記在 OWN（會連主機的另進 OWN_HOSTS 並剪掉看不到的）：{bad} {gone}"


def test_自己畫且會連主機的有剪裁():
    for f, marks in OWN_HOSTS.items():
        assert f in OWN
        src = (FE / f).read_text(encoding="utf-8")
        assert not [m for m in marks if m not in src], f


def test_舊頁理由要成立():
    legacy = (FE / "utils" / "v2LegacyMap.ts").read_text(encoding="utf-8")
    for f, (_n, why) in OWN.items():
        if why.startswith("舊頁"):
            route = "/" + f[len("pages/"):-len(".vue")].removesuffix("/index")
            assert f"'{route}'" in legacy, f


def test_掃描器認得出自己畫的勾選框():
    assert _own_boxes('<input type="checkbox" :checked="!!sel[row.ip]" @change="x">') == 1
    assert _own_boxes('<input v-model="picked[d.key]" type="checkbox">') == 1
    assert _own_boxes('<input type="checkbox" :checked="sel.has(h.ip)">') == 1
    assert _own_boxes('<input type="checkbox" :checked="cfg.enabled">') == 0
