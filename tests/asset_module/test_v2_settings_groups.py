"""驗收 C1（2026-12-05）：⚙ 系統設定頂層改 5 組，組內再切頁。

守兩件事：
1. 每個頁籤（BASE_TABS＋動態加的 transfer／integrations／access）都屬於某一組——漏了就點不到。
2. 全站連到 /v2/settings?st=<頁> 的連結，<頁> 一定在某一組裡——網址參數沒改，組別由 st 推出來。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FE = ROOT / "APP" / "asset-module" / "frontend"
SRC = (FE / "pages" / "v2" / "settings.vue").read_text(encoding="utf-8")


def _groups():
    block = re.search(r"const GROUPS: .*?= \[(.*?)\n\]", SRC, re.S).group(1)
    out = {}
    for k, label, pages in re.findall(r"\{ k: '(\w+)', label: '([^']+)', pages: \[([^\]]*)\] \}", block):
        out[k] = (label, re.findall(r"'(\w+)'", pages))
    return out


def _all_tab_keys():
    base = re.search(r"const BASE_TABS = \[(.*?)\n\]", SRC, re.S).group(1)
    keys = set(re.findall(r"k: '(\w+)'", base))
    tabs = re.search(r"const TABS = computed\(\(\) => \{(.*?)\n\}\)", SRC, re.S).group(1)
    return keys | set(re.findall(r"k: '(\w+)'", tabs))


def test_five_groups_cover_every_tab_exactly_once():
    g = _groups()
    assert len(g) == 5, g
    pages = [p for _, ps in g.values() for p in ps]
    assert len(pages) == len(set(pages)), "同一頁出現在兩組"
    assert set(pages) == _all_tab_keys()


def test_group_row_drives_v2page_and_url_params_unchanged():
    assert '<V2Page v-model="group" :tabs="GROUP_TABS"' in SRC
    # 點組＝到那組第一頁；點頁＝只換 st；子頁照舊 st+sub
    assert "router.replace({ query: { st: g.pages[0] } })" in SRC
    assert "function pickPage(k: string) { if (k !== tab.value) router.replace({ query: { st: k } }) }" in SRC
    assert "function pickSub(k: string) { router.replace({ query: { st: tab.value, sub: k" in SRC


def test_every_settings_link_lands_in_a_group():
    pages = {p for _, ps in _groups().values() for p in ps}
    legacy = {"reset", "dev"}  # reset → backup、dev&sub=connections → conn（stOld 轉換）
    found = set()
    for f in FE.rglob("*"):
        if f.suffix not in (".vue", ".ts") or "node_modules" in f.parts or ".nuxt" in f.parts or ".output" in f.parts:
            continue
        t = f.read_text(encoding="utf-8", errors="ignore")
        found |= set(re.findall(r"/v2/settings\?st=(\w+)", t))
        found |= set(re.findall(r"path: '/v2/settings', query: \{[^}]*?st: '(\w+)'", t))
        found |= set(re.findall(r"to\('/v2/settings', \{ st: '(\w+)'", t))
    assert found, "沒抓到任何設定頁連結，正則壞了"
    missing = found - pages - legacy
    assert not missing, f"這些 st 不在任何一組，連結會落到預設頁：{missing}"


def test_export_filename_uses_page_label_not_group():
    assert "provide('v2TabLabel'" in SRC and '<PageLabelScope :label="pageLabel">' in SRC
