"""會直接顯示給人看的字串，不准用 markdown 寫法。

2026-09-23 實際發生：健檢頁的「摘要」欄印出「這兩項**沒有查到**」——
後端用 `**粗體**` 寫，前端是純文字渲染，星號就原樣印給值班看。

前端已經在顯示層剝掉了，但那是治標：源頭還是會一直產生 markdown。
這條擋在源頭，本機閘門就會紅，不會等到有人在畫面上看到星號才發現。

**為什麼不乾脆讓前端渲染 markdown**：`notes` 內含主機名與 SSH 錯誤原文，
用 `v-html` 等於替後端字串開一個注入口。為了一點排版在金融業主機的工具上
開洞，一次都不能發生。所以方向是「後端不要產生 markdown」。

掃描範圍（U159，2026-12-21 補盲區後）——整個後端（含 routers／agent_scripts 等子資料夾）、
**所有「把字串放進某個東西」的寫法**：
  * 指派：`x = "..."`、帶型別標註 `x: str = "..."`、累加 `x += "..."`
  * 逐句加入：`任何清單.append/extend/insert("...")`（不只 notes）
  * 字典裡任何鍵的值

排除（不是給人看的字串）一律用「檔名＋函式名＋變數名」三者都對上才算，不再只看變數名——
變數名是全後端共用的，別的檔案沿用同名就會繞過（例如 `script`）。

docstring 與註解不在此限：那是寫給改程式的人看的，用 markdown 強調沒有問題。
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "APP" / "asset-module" / "backend"

#: **反向白名單：預設「全部都算給人看的」，只列出不是的。**
#:
#: 2026-09-23 這道門漏過兩次：第一次是只掃 dict 鍵、漏掉「先指派給同名變數再放進
#: dict」的寫法（parse_failed_detail 的 verdict）；第二次是 USER_KEYS 裡沒有 `text`
#: （AIX session 新寫的顯示欄位就叫 text，10 處違規有一半沒被抓到）。
#: **同一道門，兩次都是「漏了一個鍵」。**
#:
#: 正向白名單的失敗方向是**危險的**：新增一個顯示欄位、忘了回來加名字，
#: 這道門就**靜靜放行**——它平常都綠，所以沒有人會去懷疑它。
#: 反向之後失敗方向變成安全的：忘了列進來，最多是多擋一個不該擋的，
#: **會紅、會被看到、會有人來處理**。

#: 排除單位＝(檔名［相對後端資料夾］, 最內層函式名［模組層級寫 "<module>"］, 變數名或字典鍵)，三者都對上才排除。
#: 這裡面的東西**不是寫給人看的散文**，所以 markdown 規則不適用。每一筆都必須真的用到（沒用到會紅，防止留著過寬的空位）。
#: （舊版另有字典鍵排除 inspect／act／command／cmd，實際沒有任何一處用到，2026-12-21 一併拿掉；要用再用三者都對上的寫法加回來。）
NOT_USER_FACING: set[tuple[str, str, str]] = {
    # 腳本／sudoers／SQL／prompt，或**外部指令真的會印出來的字面值**。
    # `_LASTLOG_NEVER` 是最好的例子——`lastlog` 的輸出就是 `**Never logged in**`，
    # 那兩個星號是**別人的資料**，不是我們的排版，拿掉會讓比對失效。
    ("account_collector.py", "<module>", "ACCOUNT_HELPER_SCRIPT"),
    ("account_collector.py", "<module>", "SUDO_RULES"),
    ("account_collector.py", "<module>", "_LASTLOG_NEVER"),
    ("monthly_report.py", "<module>", "PROMPT"),                 # 給模型的指令，不是給人看的畫面
    ("vuln_notify.py", "<module>", "RUN_SQL"),                   # SQL 建表語句
    # onboard_engine 的 build_linux_script／build_aix_script 先組成 `script` 再過 with_log：
    # 那是送到目標主機跑的 shell 原文（註解裡的 ** 是給審閱腳本的人看的），不是畫面文字。
    ("onboard_engine.py", "build_linux_script", "script"),
    ("onboard_engine.py", "build_aix_script", "script"),
    # build_bootstrap 產生的 bootstrap shell 檔頭（腳本原文）。
    ("agent_scripts/build_bootstrap.py", "<module>", "HEADER"),
    # count_dictionary.render_markdown 產生 docs/台數詞典.md 的 markdown 原文：只有命令列與 test_count_dictionary 比對在用，
    # 不會出現在畫面或信件。名字刻意取得專用，不可拿去放畫面文字（通用的 out 不在名單內，照樣被檢查）。
    ("count_dictionary.py", "render_markdown", "md_doc_lines"),
    # host_ops.render_md 產生「單機維運記錄」.md 檔供下載（routers/v2.py 以 .md 檔名回傳），本來就是 markdown 文件。
    ("host_ops.py", "render_md", "L"),
}

#: 確定「會給人看、字串裡卻有 **」的處的暫時豁免（U159 補盲區後新抓到的 4 處真問題，U166 已全修掉，現為 0）。
#: 暫時豁免：只能減不能加。值＝這個 (檔, 函式, 變數) 目前被抓到的處數（逐處釘住，多一處就紅）。
#: 修掉一處：把字串的 ** 拿掉、同時把這裡的數字減掉（減到 0 就整筆刪）；沒修卻刪掉會紅。
TEMP_EXEMPT: dict[tuple[str, str, str], int] = {}   # U166（2026-12-22）：4 處都已修掉，豁免歸零
#: 暫時豁免的總處數上限（只能往下改，不能往上加）。
TEMP_EXEMPT_MAX_TOTAL = 0

_APPENDERS = {"append", "extend", "insert"}


def _strings_in(node: ast.AST) -> list[str]:
    """把一個運算式裡的字串常值全撈出來（含 f-string 的固定段與相加的字串）。"""
    out = []
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            out.append(n.value)
    return out


def _target_name(t: ast.AST) -> str:
    """append 的對象叫什麼：`notes.append`→notes、`r["notes"].append`→notes、`self.out.append`→out。"""
    if isinstance(t, ast.Name):
        return t.id
    if isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant):
        return str(t.slice.value)
    if isinstance(t, ast.Attribute):
        return t.attr
    return "?"


class _Scan(ast.NodeVisitor):
    """走過整棵樹，記下每一個「含 ** 的字串被放進某個名字」的處：(函式名, 名字, 行號, 種類, 字串前 50 字)。"""

    def __init__(self) -> None:
        self.fn: list[str] = []
        self.hits: list[tuple[str, str, int, str, str]] = []

    def _add(self, name: str, node: ast.AST, kind: str, value: ast.AST) -> None:
        for s in _strings_in(value):
            if "**" in s:
                self.hits.append((self.fn[-1] if self.fn else "<module>", name, node.lineno, kind, s[:50]))
                return        # 同一個敘述只記一處

    def visit_FunctionDef(self, n: ast.FunctionDef) -> None:
        self.fn.append(n.name)
        self.generic_visit(n)
        self.fn.pop()

    visit_AsyncFunctionDef = visit_FunctionDef  # type: ignore[assignment]

    def visit_Assign(self, n: ast.Assign) -> None:
        for t in n.targets:
            if isinstance(t, ast.Name):
                self._add(t.id, n, "指派", n.value)
        self.generic_visit(n)

    def visit_AnnAssign(self, n: ast.AnnAssign) -> None:        # `x: str = "..."`（U159 補）
        if n.value is not None and isinstance(n.target, ast.Name):
            self._add(n.target.id, n, "帶型別標註的指派", n.value)
        self.generic_visit(n)

    def visit_AugAssign(self, n: ast.AugAssign) -> None:        # `x += "..."`（U159 補）
        if isinstance(n.target, ast.Name):
            self._add(n.target.id, n, "累加", n.value)
        self.generic_visit(n)

    def visit_Call(self, n: ast.Call) -> None:                  # 任何清單的 append／extend／insert（U159 補，不只 notes）
        f = n.func
        if isinstance(f, ast.Attribute) and f.attr in _APPENDERS:
            for a in n.args:
                self._add(_target_name(f.value), n, "逐句加入", a)
        self.generic_visit(n)

    def visit_Dict(self, n: ast.Dict) -> None:
        for k, v in zip(n.keys, n.values):
            if isinstance(k, ast.Constant) and isinstance(k.value, str):
                self._add(k.value, k, "字典值", v)
        self.generic_visit(n)


def _scan_source(src: str, rel: str) -> list[tuple[str, str, str, int, str, str]]:
    """一段原始碼 -> [(檔, 函式, 名字, 行號, 種類, 字串前 50 字)]，尚未套用任何排除。"""
    s = _Scan()
    s.visit(ast.parse(src))
    return [(rel, fn, name, ln, kind, txt) for fn, name, ln, kind, txt in s.hits]


def _backend_files() -> list[Path]:
    """整個後端的 .py（含 routers／agent_scripts／tools 等所有子資料夾）。"""
    return sorted(p for p in BACKEND.rglob("*.py") if "__pycache__" not in p.parts)


def _rel(p: Path) -> str:
    return p.relative_to(BACKEND).as_posix()


def _all_hits() -> list[tuple[str, str, str, int, str, str]]:
    hits = []
    for f in _backend_files():
        hits += _scan_source(f.read_text(encoding="utf-8"), _rel(f))
    return hits


def _unexplained(hits, excluded=NOT_USER_FACING, temp=TEMP_EXEMPT):
    """扣掉「不是給人看的」與「暫時豁免」之後剩下的違規。三者（檔、函式、名字）都對上才排除。"""
    return [h for h in hits if (h[0], h[1], h[2]) not in excluded and (h[0], h[1], h[2]) not in temp]


def test_顯示給人看的字串不准用markdown寫法():
    bad = [f"{rel}:{ln} {fn}() {kind} {name}：{txt}" for rel, fn, name, ln, kind, txt in _unexplained(_all_hits())]
    assert not bad, (
        "這些字串會**原樣**印在畫面上，星號不會變粗體，值班看到的就是一堆 *：\n  "
        + "\n  ".join(bad)
        + "\n\n改法：把 ** 拿掉，用「」或直接寫清楚就好。"
          "要強調就在前端的 template 裡用 <b>，不要在後端字串裡塞 markdown。\n"
          "如果這個字串**不是給人看的**（指令、腳本、SQL、或外部指令真的會印出來的\n"
          "字面值），把（檔名, 函式名, 變數名）三個一起加進 NOT_USER_FACING 並寫明理由——\n"
          "但先想一遍：它真的不會出現在畫面或信件上嗎？")


# ---------------------------------------------------------------------------
# 守門本身的守門（U159）：盲區補上了、排除不能太寬、豁免只能減
# ---------------------------------------------------------------------------

def test_掃描範圍含routers與其他子資料夾():
    rels = {_rel(p) for p in _backend_files()}
    assert any(r.startswith("routers/") for r in rels), "routers 資料夾沒被掃到"
    assert any("/" in r and not r.startswith("routers/") for r in rels), "其他子資料夾（如 agent_scripts）沒被掃到"
    assert "_app_shared.py" in rels, "最上層檔案也要掃"


def test_盲區_帶型別標註的指派要抓到():
    hits = _scan_source('def f():\n    msg: str = "這是**粗體**"\n', "x.py")
    assert [(h[1], h[2], h[4]) for h in hits] == [("f", "msg", "帶型別標註的指派")]


def test_盲區_用append一句一句加要抓到_不只notes():
    hits = _scan_source('def f():\n    lines = []\n    lines.append("a **b** c")\n    lines.extend(["**d**"])\n', "x.py")
    assert sorted((h[2], h[4]) for h in hits) == [("lines", "逐句加入"), ("lines", "逐句加入")]


def test_盲區_累加要抓到():
    hits = _scan_source('def f():\n    msg = "a"\n    msg += "。**不符**"\n', "x.py")
    assert [(h[2], h[4]) for h in hits] == [("msg", "累加")]


def test_原本抓得到的照樣抓得到_指派_字典_notes():
    src = ('def f(notes, r):\n    v = "**a**"\n    d = {"why": "**b**"}\n'
           '    notes.append("**c**")\n    r["notes"].append("**d**")\n')
    kinds = sorted(h[4] for h in _scan_source(src, "x.py"))
    # `d = {...}` 本身也是指派（舊版就會兩邊都抓），所以指派有兩處
    assert kinds == ["字典值", "指派", "指派", "逐句加入", "逐句加入"]


def test_排除要檔名函式名變數名三者都對上():
    src = 'def build_linux_script():\n    script = "# **x**"\n'
    ex = {("onboard_engine.py", "build_linux_script", "script")}
    # 三者都對上 -> 排除
    assert _unexplained(_scan_source(src, "onboard_engine.py"), ex, {}) == []
    # 只有變數名對上（別的檔案沿用同名 script）-> 不排除
    assert len(_unexplained(_scan_source(src, "other.py"), ex, {})) == 1
    # 檔名、變數名對上、函式名不同 -> 不排除
    src2 = 'def render_page():\n    script = "# **x**"\n'
    assert len(_unexplained(_scan_source(src2, "onboard_engine.py"), ex, {})) == 1
    # 檔名、函式名對上、變數名不同 -> 不排除
    src3 = 'def build_linux_script():\n    text = "# **x**"\n'
    assert len(_unexplained(_scan_source(src3, "onboard_engine.py"), ex, {})) == 1


def test_script這個名字不再全後端通用():
    # 舊版只要變數叫 script 就放行；現在只有 onboard_engine 的兩個 build_*_script 函式內才放行
    scripts = {k for k in NOT_USER_FACING if k[2] == "script"}
    assert scripts == {("onboard_engine.py", "build_linux_script", "script"),
                       ("onboard_engine.py", "build_aix_script", "script")}


def test_每一筆排除都真的用到_沒用到就紅():
    used = {(h[0], h[1], h[2]) for h in _all_hits()}
    unused = sorted(k for k in NOT_USER_FACING if k not in used)
    assert not unused, f"這些排除已經沒有對應的違規字串，請刪掉（不要留過寬的空位）：{unused}"


def test_暫時豁免只能減不能加_逐處釘住筆數():
    count: dict[tuple[str, str, str], int] = {}
    for h in _all_hits():
        k = (h[0], h[1], h[2])
        if k in TEMP_EXEMPT:
            count[k] = count.get(k, 0) + 1
    assert count == TEMP_EXEMPT, (
        f"暫時豁免的處數對不上（多了＝新增違規；少了＝已修好，請把豁免同步減掉）：實際 {count}，登記 {TEMP_EXEMPT}")
    assert sum(TEMP_EXEMPT.values()) == TEMP_EXEMPT_MAX_TOTAL == 0, "暫時豁免總數必須等於登記的總數：修掉一處要同步把這個數字減掉，不可拿空出的額度加新豁免"
    assert not (set(TEMP_EXEMPT) & NOT_USER_FACING), "同一處不可同時是排除與暫時豁免"
