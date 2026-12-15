"""OCP 叢集層盤點（2.116.0，U89 第一階段＋Antigravity 檢核 15 點修正）：帳號、高權限、SCC、Operator、EOS、漏斗「API 掌握」。

假叢集＝scripts/fake_ocp_api.py 的同一份示範資料（dataset），用轉接器換掉 ocp_api.SEND（不開網路埠）。
示範資料只用 demo-* 名稱、*.example.local 網域與 10.99.x IP；不連任何真的叢集。測試時鐘由 conftest 釘在 2026-11-07。
"""
import json
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "scripts"))

import account_inventory as ai  # noqa: E402
import api  # noqa: E402
import arch  # noqa: E402
import auth  # noqa: E402
import db  # noqa: E402
import fake_ocp_api as fake  # noqa: E402
import ocp_api as oa  # noqa: E402
import ocp_inventory as oi  # noqa: E402
import pipeline  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ROLE_AWARE_TESTS = True

TOK = {"demo-ocp-a": "sha256~demoTokenAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "demo-ocp-b": "sha256~demoTokenBBBBBBBBBBBBBBBBBBBBBBBBBBBB"}
HOST = {f"api.{c}.example.local": c for c in TOK}


class Adapter:
    """把 fake_ocp_api 的示範資料接成 ocp_api.SEND（跟假伺服器的 do_GET 同一套路由規則）；page 控制每頁筆數（測分頁）。"""

    def __init__(self, scenario="normal", page=500):
        self.data = fake.dataset(scenario)
        self.page = page
        self.calls: list[tuple[str, str]] = []
        self.queries: list[dict] = []
        self.extra_deny: dict[str, set] = {}
        self.not_found: dict[str, set] = {}
        self.bad_continue: dict[str, str] = {}      # 路徑 → 回這個 continue 權杖（測格式不合格）

    def __call__(self, method, url, *, headers, ca_pem, connect_timeout, read_timeout, deadline=None):
        assert method == "GET"
        u = urlsplit(url)
        cl = HOST[u.hostname]
        self.calls.append((cl, u.path))
        q = parse_qs(u.query)
        self.queries.append(q)
        if headers.get("Authorization") != "Bearer " + TOK[cl]:
            return 401, {"kind": "Status"}
        d = self.data[cl]
        if u.path in d.get("deny", set()) | self.extra_deny.get(cl, set()):
            return 403, {"kind": "Status", "code": 403}
        if u.path in self.not_found.get(cl, set()):
            return 404, {"kind": "Status", "code": 404}
        lists = {oa.P_NODES: d["nodes"], **d.get("lists", {})}
        if u.path in lists:
            items = lists[u.path]
            if u.path in self.bad_continue:
                return 200, {"items": items[:1], "metadata": {"continue": self.bad_continue[u.path]}}
            start = int((q.get("continue") or ["0"])[0] or 0)
            lim = min(int((q.get("limit") or ["500"])[0]), self.page)
            nxt = start + lim
            return 200, {"items": items[start:nxt], "metadata": {"continue": str(nxt) if nxt < len(items) else ""}}
        if u.path in d.get("single", {}):
            return 200, d["single"][u.path]
        if u.path == oa.P_VERSION:
            return 200, d["cv"]
        if u.path == oa.P_OPERATORS:
            return 200, d["co"]
        return 404, None


def _setup(tmp_path, monkeypatch, scenario="normal", page=500):
    p = tmp_path / "t.db"
    db.init_db(p)
    c = db.get_connection(p)
    monkeypatch.setattr(oa, "KEY_PATH", str(tmp_path / "cred.key"))
    ad = Adapter(scenario, page)
    monkeypatch.setattr(oa, "SEND", ad)
    c.execute("UPDATE feature_flags SET enabled=1 WHERE module_key='ocp_api'")
    c.commit()
    oa.save_config(c, {"enabled": False, "run_at": "18:30", "clusters": [
        {"name": n, "api_url": f"https://api.{n}.example.local:6443", "token": t} for n, t in TOK.items()]}, "admin")
    return c, ad


@pytest.fixture
def env(tmp_path, monkeypatch):
    c, ad = _setup(tmp_path, monkeypatch)
    yield c, ad
    c.close()


@pytest.fixture
def env_bad(tmp_path, monkeypatch):
    c, ad = _setup(tmp_path, monkeypatch, "bad")
    yield c, ad
    c.close()


def _acc(c, name):
    """完整判讀（含名單；管理員視角）。"""
    return next(x for x in ai._ocp_accounts_all(c, True) if x["name"] == name)


def _cfg(**kw):
    base = {n: {"name": n, "api_url": f"https://api.{n}.example.local:6443"} for n in TOK}
    for n, extra in kw.items():
        base[n.replace("_", "-")].update(extra)
    return {"enabled": False, "run_at": "18:30", "clusters": list(base.values())}


# ======================================================================== 只讀、只 GET、只讀允許的路徑、參數白名單
def test_只讀允許清單_刻意排除的資源一律不碰_不讀identities(env):
    c, ad = env
    oa.run_collect(c, "manual", "admin")
    paths = {p for _, p in ad.calls}
    assert paths <= oa.ALLOWED_PATHS
    assert set(oi.INV_PATHS.values()) <= paths                # 九項都有讀
    assert not any("identities" in p for p in paths) and "identities" not in oi.INV_PATHS
    for p in oa.ALLOWED_PATHS:
        assert p.rstrip("/").split("/")[-1] not in oi.FORBIDDEN_RESOURCES, p
    for q in ad.queries:                                      # 參數只有 limit／continue
        assert set(q) <= {"limit", "continue"}, q


def test_不在允許清單的路徑與參數_送出前就拒絕(env):
    c, _ = env
    r = dict(c.execute("SELECT * FROM ocp_api_cluster WHERE name='demo-ocp-a'").fetchone())
    cl = oa._Client(r, TOK["demo-ocp-a"])
    for bad in (("/api/v1/secrets", None), ("/apis/machineconfiguration.openshift.io/v1/machineconfigs", None),
                (oa.P_NODES, {"watch": "true"}), (oa.P_NODES, {"limit": 501}), (oa.P_NODES, {"limit": "500"}),
                (oa.P_NODES, {"continue": "a b"}), (oa.P_NODES, {"continue": "x" * 5000}),
                (oa.P_NODES, {"limit": None}), (oa.P_NODES, {"continue": None}), (oa.P_NODES, {"continue": 5}),
                (oa.P_NODES, {"continue": "abc\n"}), (oa.P_NODES, {"limit": True})):
        with pytest.raises(ValueError):
            cl.get(*bad)
    assert cl.calls == 0


def test_原始碼沒有刻意排除資源的讀取路徑():
    for f in ("ocp_api.py", "ocp_inventory.py"):
        src = (ROOT / "APP" / "asset-module" / "backend" / f).read_text(encoding="utf-8")
        for r in oi.FORBIDDEN_RESOURCES:
            assert not re.search(rf'["\'][^"\']*/{r}(\?|["\'/])', src), f"{f} 出現 /{r} 路徑"


def test_continue權杖格式不合格_停止翻頁_那一項記缺(env):
    c, ad = env
    ad.bad_continue[oi.P_USERS] = "壞掉的權杖 含空白"
    oa.run_collect(c, "manual", "admin")
    a = _acc(c, "demo-ocp-a")
    assert a["humans"]["n"] is None and "continue 權杖格式不合格" in a["humans"]["why"]
    assert sum(1 for cl, p in ad.calls if cl == "demo-ocp-a" and p == oi.P_USERS) == 1


def test_盤點清單也分頁讀到底(tmp_path, monkeypatch):
    c, ad = _setup(tmp_path, monkeypatch, page=2)
    oa.run_collect(c, "manual", "admin")
    a = _acc(c, "demo-ocp-a")
    assert a["humans"]["n"] == 4
    assert sum(1 for cl, p in ad.calls if cl == "demo-ocp-a" and p == oi.P_USERS) == 2
    c.close()


def test_每頁當場裁剪_快照不存managedFields與annotations(env):
    c, ad = env
    for it in ad.data["demo-ocp-a"]["lists"][fake.P["users"]]:
        it["metadata"]["managedFields"] = [{"manager": "x" * 5000}]
        it["metadata"]["annotations"] = {"demo/secret-ish": "y" * 5000}
    oa.run_collect(c, "manual", "admin")
    raw = c.execute("SELECT inventory FROM ocp_api_snapshot WHERE cluster='demo-ocp-a'").fetchone()["inventory"]
    assert "managedFields" not in raw and "secret-ish" not in raw and len(raw) < 20000


# ======================================================================== 上限：超過＝只收到一半、寫原因
def test_群組成員超過上限_群組記缺_依賴它的卡不知道(env, monkeypatch):
    c, _ = env
    monkeypatch.setattr(oi, "MAX_GROUP_MEMBERS", 1)
    oa.run_collect(c, "manual", "admin")
    a = _acc(c, "demo-ocp-a")
    assert a["status"] == "只收到一半"
    assert any(m["part"] == "groups" and "超過上限" in m["why"] for m in a["missing"])
    assert a["holders"]["n"] is None and a["holders"]["builtin_n"] is None and a["holders"]["rows"] == []
    assert a["priv_sa"]["n"] is None
    assert a["humans"]["n"] == 4 and "群組" in a["humans"]["why_partial"]


def test_盤點總大小超過上限_優先順序後面的先不存(env, monkeypatch):
    c, _ = env
    monkeypatch.setattr(oi, "MAX_INV_BYTES", 3000)
    oa.run_collect(c, "manual", "admin")
    snap = json.loads(c.execute("SELECT inv_missing FROM ocp_api_snapshot WHERE cluster='demo-ocp-a'").fetchone()["inv_missing"])
    parts = [m["part"] for m in snap]
    assert parts and all("總大小" in m["why"] for m in snap)
    assert "oauth" not in parts                                 # 排最前面的先存
    assert parts == [p for p in oi.INV_PARTS if p in parts]     # 缺的都是排後面的


def test_綁定對象超過上限_那一項記缺(env, monkeypatch):
    c, _ = env
    monkeypatch.setattr(oi, "MAX_SUBJECTS", 0)
    oa.run_collect(c, "manual", "admin")
    a = _acc(c, "demo-ocp-a")
    assert any(m["part"] == "crb" and "超過上限" in m["why"] for m in a["missing"]) and a["holders"]["n"] is None


def test_盤點有自己的時間預算_用完排後面的記缺_核心三項照樣正常(env, monkeypatch):
    c, _ = env
    monkeypatch.setattr(oa, "INV_BUDGET", 0.0)
    oa.run_collect(c, "manual", "admin")
    s = c.execute("SELECT status, nodes_ok, inv_missing FROM ocp_api_snapshot WHERE cluster='demo-ocp-a'").fetchone()
    assert s["status"] == "只收到一半" and s["nodes_ok"] == 1
    assert {m["part"] for m in json.loads(s["inv_missing"])} == set(oi.INV_PARTS)
    assert "盤點" in json.loads(s["inv_missing"])[0]["why"]


# ======================================================================== 帳號與高權限
def test_正常情境_全部讀到_整座正常(env):
    c, _ = env
    out = oa.run_collect(c, "manual", "admin")
    assert {d["cluster"]: d["status"] for d in out["clusters"]} == {"demo-ocp-a": "正常", "demo-ocp-b": "正常"}
    a = _acc(c, "demo-ocp-a")
    assert a["missing"] == []
    assert [r["name"] for r in a["humans"]["rows"]] == ["demo-alice", "demo-bob", "demo-carol", "demo-dave"]
    alice = a["humans"]["rows"][0]
    assert alice["sources"] == "demo-ldap（LDAP）" and alice["groups"] == "demo-devs" and alice["high"] is True
    carol = next(r for r in a["humans"]["rows"] if r["name"] == "demo-carol")
    assert carol["sources"] == "local-htpasswd（HTPasswd）" and carol["high"] is False


def test_cluster_admin_直接給人_給群組_經群組取得的成員都列(env):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    h = _acc(c, "demo-ocp-a")["holders"]
    by = {(r["kind"], r["name"]): r for r in h["rows"]}
    assert ("使用者", "demo-alice") in by and ("使用者", "demo-bob") in by
    assert "成員 2 人" in by[("群組", "demo-ocp-admins")]["note"]
    assert any("經群組 demo-ocp-admins" in v for v in by[("使用者", "demo-dave")]["via"])
    assert any("經群組 demo-ocp-admins" in v for v in by[("使用者", "demo-erin")]["via"])
    assert by[("群組", "system:masters")]["builtin"] is True and "看不到成員" in by[("群組", "system:masters")]["note"]
    assert ("使用者", "demo-carol") not in by
    assert h["n"] == len(h["rows"]) and h["builtin_n"] == sum(1 for r in h["rows"] if r["builtin"])
    nsr = _acc(c, "demo-ocp-a")["ns_high"]
    assert nsr["n"] == 1 and nsr["rows"][0]["subject"] == "demo-carol" and nsr["rows"][0]["namespace"] == "demo-app"


def test_高權限服務帳號_cluster_admin綁定_特權SCC直接授權_群組裡的服務帳號_平台內建另標(env):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    sa = _acc(c, "demo-ocp-a")["priv_sa"]
    by = {(r["namespace"], r["name"]): r for r in sa["rows"]}
    assert any("cluster-admin" in v for v in by[("demo-backup", "backup-sa")]["via"])
    legacy = by[("demo-app", "legacy-sa")]
    assert any("SCC privileged" in v and "特權容器" in v for v in legacy["via"]) and legacy["builtin"] is False
    # 群組成員是服務帳號 → 歸高權限服務帳號（不是「使用者」、不標內建）；pods/* 萬用子資源有配到
    dep = by[("demo-ci", "deployer")]
    assert dep["builtin"] is False and any("經群組 demo-ci-bots" in v and "可進入任何容器" in v for v in dep["via"])
    assert ("使用者", "system:serviceaccount:demo-ci:deployer") not in {(r["kind"], r["name"]) for r in _acc(c, "demo-ocp-a")["holders"]["rows"]}
    assert by[("openshift-infra", "build-controller")]["builtin"] is True
    assert sa["n"] == len(sa["rows"]) == 4


def test_SCC經ClusterRole_use授權_RoleBinding也算(env):
    c, ad = env
    ad.data["demo-ocp-a"]["lists"][fake.P["rb"]].append(fake._crb("demo-scc-grant", "system:openshift:scc:privileged",
                                                                  [{"kind": "ServiceAccount", "name": "runner"}], ns="demo-ci"))
    oa.run_collect(c, "manual", "admin")
    by = {(r["namespace"], r["name"]): r for r in _acc(c, "demo-ocp-a")["priv_sa"]["rows"]}
    assert any("命名空間 demo-ci" in v and "privileged" in v for v in by[("demo-ci", "runner")]["via"])


# ---- 規則表（#3 #4）
@pytest.mark.parametrize("rule,hit", [
    ({"apiGroups": [""], "resources": ["pods/*"], "verbs": ["create"]}, "可進入任何容器"),
    ({"apiGroups": [""], "resources": ["*/exec"], "verbs": ["create"]}, "可進入任何容器"),
    ({"apiGroups": [""], "resources": ["nodes/*"], "verbs": ["get"]}, "節點代理"),
    ({"apiGroups": [""], "resources": ["pods/attach"], "verbs": ["create"]}, "可進入任何容器"),
    ({"apiGroups": [""], "resources": ["pods/ephemeralcontainers"], "verbs": ["patch"]}, "除錯容器"),
    ({"apiGroups": [""], "resources": ["serviceaccounts/token"], "verbs": ["create"]}, "發權杖"),
    ({"apiGroups": ["oauth.openshift.io"], "resources": ["oauthaccesstokens"], "verbs": ["list"]}, "登入權杖"),
    ({"apiGroups": ["user.openshift.io"], "resources": ["groups"], "verbs": ["update"]}, "改群組成員"),
    ({"apiGroups": ["security.openshift.io"], "resources": ["securitycontextconstraints"], "verbs": ["patch"]}, "改 SCC"),
    ({"apiGroups": ["authentication.k8s.io"], "resources": ["uids"], "verbs": ["impersonate"]}, "冒用身分"),
    ({"apiGroups": ["authentication.k8s.io"], "resources": ["userextras/scopes.authorization.openshift.io"], "verbs": ["impersonate"]}, "冒用身分"),
    ({"apiGroups": ["authentication.k8s.io"], "resources": ["userextras/*"], "verbs": ["impersonate"]}, "冒用身分"),
])
def test_高權限規則_萬用子資源與新增項目都配得到(rule, hit):
    assert hit in oi.judge_clusterrole("demo-role", [rule])


def test_高權限規則_resourceNames限定的不算全權_讀機密要沒限定名稱():
    named_all = {"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"], "resourceNames": ["only-this"]}
    assert oi.judge_clusterrole("demo-r", [named_all]) != oi.FULL_POWER_WHY
    assert oi.judge_clusterrole("demo-r", [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}]) == oi.FULL_POWER_WHY
    assert "機密" not in oi.judge_clusterrole("demo-r", [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"], "resourceNames": ["x"]}])
    assert oi.judge_clusterrole("demo-r", [{"apiGroups": [""], "resources": ["pods", "pods/log"], "verbs": ["get"]}]) == ""


def test_SCC旗標_主機目錄外掛與危險能力():
    assert "可掛主機目錄" in oi.scc_flags({"allowHostDirVolumePlugin": True, "volumes": ["configMap"]})
    assert any("SYS_ADMIN" in f for f in oi.scc_flags({"allowedCapabilities": ["SYS_ADMIN"]}))
    assert any("ALL" in f for f in oi.scc_flags({"allowedCapabilities": ["ALL"]}))
    assert any("*" in f for f in oi.scc_flags({"defaultAddCapabilities": ["*"]}))
    assert oi.scc_flags({"allowedCapabilities": ["NET_BIND_SERVICE"], "volumes": ["configMap"]}) == []


def test_SCC只給能力也算高權限_授權的服務帳號列進名單(env):
    c, ad = env
    ad.data["demo-ocp-a"]["lists"][fake.P["scc"]].append(
        {"metadata": {"name": "demo-caps"}, "allowedCapabilities": ["SYS_ADMIN"], "runAsUser": {"type": "MustRunAsRange"},
         "volumes": ["configMap"], "users": ["system:serviceaccount:demo-ops:tuner"], "groups": []})
    oa.run_collect(c, "manual", "admin")
    by = {(r["namespace"], r["name"]): r for r in _acc(c, "demo-ocp-a")["priv_sa"]["rows"]}
    assert any("SYS_ADMIN" in v for v in by[("demo-ops", "tuner")]["via"])


def test_內建命名空間精確比對():
    assert oi._builtin_ns("openshift") and oi._builtin_ns("openshift-infra") and oi._builtin_ns("kube-system")
    assert not oi._builtin_ns("openshiftfoo") and not oi._builtin_ns("kubeflow") and not oi._builtin_ns("demo-app")


# ---- kubeadmin（#6）
def test_kubeadmin_證明不蓋掉API跡象_有來源是聲明_沒來源是矛盾(env):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    assert _acc(c, "demo-ocp-b")["kubeadmin"]["state"] == "疑似仍在"
    assert _acc(c, "demo-ocp-a")["kubeadmin"]["state"] == "待確認"
    oa.save_config(c, _cfg(demo_ocp_a={"kubeadmin_removed_on": "2026-11-01", "kubeadmin_note": "demo-文件-001"},
                           demo_ocp_b={"kubeadmin_removed_on": "2026-11-02", "kubeadmin_note": "demo-文件-002"}), "admin")
    ka = _acc(c, "demo-ocp-a")["kubeadmin"]
    assert ka["state"] == "管理員聲明已移除（2026-11-01，未經 API 驗證）" and ka["tone"] != "ok" and "demo-文件-001" in ka["why"]
    kb = _acc(c, "demo-ocp-b")["kubeadmin"]
    assert kb["state"].startswith("矛盾") and kb["tone"] == "bad"
    assert "kubeadmin 移除證明日期" in c.execute("SELECT action FROM ocp_api_config_audit ORDER BY id DESC LIMIT 1").fetchone()["action"]


def test_kubeadmin_證明說明必填_不收未來日期(env):
    c, _ = env
    import integration_http as ih
    for bad in ({"kubeadmin_removed_on": "2026-11-01"}, {"kubeadmin_note": "只有說明"},
                {"kubeadmin_removed_on": "2026-12-31", "kubeadmin_note": "demo-文件"}):
        with pytest.raises(ih.ConfigError):
            oa.save_config(c, _cfg(demo_ocp_a=bad), "admin")


# ---- 不知道不可以變 0（#1 #2 #15）
def test_403只收到一半_寫缺哪項影響哪幾項_數字是不知道不是0(env_bad):
    c, ad = env_bad
    out = oa.run_collect(c, "manual", "admin")
    st = {d["cluster"]: d for d in out["clusters"]}
    assert st["demo-ocp-b"]["status"] == "只收到一半" and "使用者（users）" in st["demo-ocp-b"]["message"] \
        and "人員帳號清單" in st["demo-ocp-b"]["message"]
    assert st["demo-ocp-a"]["status"] == "正常"
    b = _acc(c, "demo-ocp-b")
    assert b["humans"]["n"] is None and b["humans"]["rows"] == [] and "users" in b["humans"]["why"]
    assert [m["part"] for m in b["missing"]] == ["users"] and "人員帳號清單" in b["missing"][0]["affects"]
    assert b["holders"]["n"] is not None                          # 高權限不靠 users，照算
    pub = next(x for x in ai.ocp_cluster_accounts(c, admin=False)["clusters"] if x["name"] == "demo-ocp-b")
    assert "403" not in json.dumps(pub, ensure_ascii=False)       # 一般登入者不看底層狀態碼
    assert (("demo-ocp-b", oi.P_SUBS) in ad.calls) and b["kubeadmin"]["state"] == "疑似仍在"
    assert "403" in c.execute("SELECT inv_missing FROM ocp_api_snapshot WHERE cluster='demo-ocp-b'").fetchone()["inv_missing"]


@pytest.mark.parametrize("gone,cards", [
    (oi.P_CLUSTERROLES, ("holders", "priv_sa", "ns_high")),
    (oi.P_RB, ("holders", "priv_sa", "ns_high")),
    (oi.P_SCC, ("holders", "priv_sa")),
    (oi.P_GROUPS, ("holders", "priv_sa")),
    (oi.P_CRB, ("holders", "priv_sa")),
])
def test_任一依賴項缺_那幾張卡都是不知道_rows不回半套(env, gone, cards):
    c, ad = env
    ad.not_found["demo-ocp-a"] = {gone}
    oa.run_collect(c, "manual", "admin")
    a = _acc(c, "demo-ocp-a")
    assert a["status"] == "只收到一半"
    for k in ("humans", "holders", "priv_sa", "ns_high"):
        if k in cards:
            assert a[k]["n"] is None and a[k]["rows"] == [] and a[k]["why"], k
            if k in ("holders", "priv_sa"):
                assert a[k]["builtin_n"] is None
        else:
            assert a[k]["n"] is not None, k


def test_舊快照沒有盤點欄_九項全缺_狀態不是正常(env):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    c.execute("UPDATE ocp_api_snapshot SET inventory=NULL, inv_missing=NULL, inventory_at=NULL WHERE cluster='demo-ocp-a'")
    c.commit()
    a = _acc(c, "demo-ocp-a")
    assert a["status"] == "只收到一半" and oi.NOT_READ_YET in a["message"]
    assert {m["part"] for m in a["missing"]} == set(oi.INV_PARTS)
    for k in ("humans", "holders", "priv_sa", "ns_high"):
        assert a[k]["n"] is None and oi.NOT_READ_YET in a[k]["why"]
    m = next(x for x in arch.ocp_topology(c)["api"]["clusters"] if x["name"] == "demo-ocp-a")
    assert m["operators"]["n"] is None and m["status"] == "只收到一半"


def test_快照少了某個鍵也算缺_跟Operator同一規矩():
    inv = {"oauth": {"providers": []}, "clusterroles": {"high": {}, "scc_use": {}}, "crb": {"items": []}, "scc": [], "groups": [], "rb": {"items": []}}
    out = oi.cluster_accounts(inv, [])                             # 沒有 users 鍵、也沒記在 missing
    assert out["humans"]["n"] is None and out["holders"]["n"] == 0
    assert oi.operators_of(inv, [])["n"] is None


def test_盤點不沿用上次_這次沒讀到就是不知道(env):
    c, ad = env
    oa.run_collect(c, "manual", "admin")
    assert _acc(c, "demo-ocp-a")["humans"]["n"] == 4
    ad.extra_deny["demo-ocp-a"] = {oi.P_USERS}
    oa.run_collect(c, "manual", "admin")
    assert _acc(c, "demo-ocp-a")["humans"]["n"] is None


def test_待設定與沒收到_顯示狀態字不是0(env):
    c, _ = env
    a = _acc(c, "demo-ocp-a")
    assert a["status"] == "沒收到" and a["humans"]["n"] is None and a["humans"]["why"] == "沒收到"
    oa.save_config(c, _cfg(demo_ocp_a={"clear_token": True}), "admin")
    a = _acc(c, "demo-ocp-a")
    assert a["status"] == "待設定" and a["holders"]["n"] is None and a["priv_sa"]["why"] == "待設定" and a["holders"]["builtin_n"] is None


def test_整座失敗_帳號卡全部是失敗(env):
    c, ad = env
    oa.run_collect(c, "manual", "admin")
    ad.data["demo-ocp-a"]["deny"] = {oa.P_NODES}
    oa.run_collect(c, "manual", "admin")
    a = _acc(c, "demo-ocp-a")
    assert a["status"] == "失敗" and a["humans"]["n"] is None and a["holders"]["why"] == "失敗"


# ======================================================================== Operator、軟體搜尋
def test_已裝Operator_名稱頻道版本來源_卡片數字等於列數(env):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    topo = arch.ocp_topology(c)
    ops = next(x for x in topo["api"]["clusters"] if x["name"] == "demo-ocp-a")["operators"]
    assert ops["n"] == len(ops["rows"]) == 3
    es = next(r for r in ops["rows"] if r["name"] == "elasticsearch-operator")
    assert (es["channel"], es["version"], es["catalog"], es["namespace"]) == ("stable-5.8", "5.8.1", "redhat-operators", "openshift-operators-redhat")
    assert next(x for x in topo["api"]["clusters"] if x["name"] == "demo-ocp-b")["operators"]["n"] == 1
    assert oi.csv_version("foo.v1.2.3-rc1") == "1.2.3-rc1" and oi.csv_version("no-version") == ""


def test_軟體搜尋查得到Operator_不混進主機台數(env):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    hits = oi.search_operators(c, "GITOPS")
    assert [(h["cluster"], h["version"]) for h in hits] == [("demo-ocp-a", "1.12.3"), ("demo-ocp-b", "1.12.3")]
    import software_inventory as si
    assert si.software_summary(c)["names"] == 0


def test_讀取有快取_快照沒變不重新反序列化盤點(env, monkeypatch):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    oa.latest(c, admin=False, inventory=True)
    n = {"k": 0}
    real = oa._jl

    def counting(s, d):
        if isinstance(s, str) and ('"oauth"' in s or '"kubelet"' in s):     # 只數大欄（盤點、節點清單）
            n["k"] += 1
        return real(s, d)
    monkeypatch.setattr(oa, "_jl", counting)
    oa.latest(c, admin=False, inventory=True)
    before = n["k"]
    oa.latest(c, admin=False, inventory=True)
    assert before == 0 and n["k"] == 0                            # 快照沒變：nodes、inventory 都不再 json.loads
    c.execute("UPDATE ocp_api_snapshot SET collected_at='2026-11-07 09:00:01' WHERE cluster='demo-ocp-a'")
    c.commit()
    oa.latest(c, admin=False, inventory=True)
    assert n["k"] >= 1                                            # 快照時間變了才重讀那一座
    oa.nodes_view(c)                                              # 第一次建節點比對表（每座讀一次節點清單）
    n["k"] = 0
    pipeline.summarize(c)
    oa.nodes_view(c)
    assert n["k"] == 0                                          # 漏斗不讀盤點、節點比對表也命中快取


# ======================================================================== EOS
def test_EOS用API實測版本_沒設定是待設定_設定後算狀態_格式與出處要對(env):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    m = next(x for x in arch.ocp_topology(c)["api"]["clusters"] if x["name"] == "demo-ocp-a")
    assert m["eos"]["minor"] == "4.16" and m["eos"]["status"] == "待設定"
    cfg = oa.get_config(c)
    assert [r["version"] for r in cfg["eos"]] == ["4.16"] and cfg["eos"][0]["in_use"] is True and cfg["eos"][0]["date"] == ""
    body = {**_cfg(), "eos": [{"version": "4.16", "date": "2027-06-27", "source": "https://access.redhat.com/support/policy/updates/openshift"}]}
    oa.save_config(c, body, "admin")
    import datetime as _d
    e = oi.eos_for("4.16.21", oi.eos_settings(c), today=_d.date(2026, 12, 15))
    assert e["status"] == "一年內到期" and e["days"] == 194
    assert oi.eos_for("4.16.21", oi.eos_settings(c), today=_d.date(2027, 7, 1))["status"] == "已過期"
    assert oi.eos_for("", {}, None)["status"] == "沒收到"
    assert "OCP 版本 EOS" in c.execute("SELECT action FROM ocp_api_config_audit ORDER BY id DESC LIMIT 1").fetchone()["action"]
    import integration_http as ih
    for bad in ({"version": "4", "date": "2027-01-01", "source": "x"}, {"version": "4.16", "date": "2027/01/01", "source": "x"},
                {"version": "4.16", "date": "2027-01-01", "source": ""}):
        with pytest.raises(ih.ConfigError):
            oa.save_config(c, {**body, "eos": [bad]}, "admin")
    oa.save_config(c, _cfg(), "admin")                            # 沒帶 eos＝不變
    assert oi.eos_settings(c)["4.16"]["date"] == "2027-06-27"


# ======================================================================== 漏斗「API 掌握」（#7）
def _seed(c, rows):
    for sn, h, ip, os_, st in rows:
        db.insert_hardware(c, asset_serial=sn, hostname=h, ip=ip, os=os_, asset_status=st)
    c.commit()


def _seed_nodes(c):
    _seed(c, [("S-1", "demo-ocp-a-master-0", "10.99.80.1", "CoreOS 4.16", "使用中"),      # IP 與名字都對得上
              ("S-2", "DEMO-OCP-A-WORKER-0.demo-ocp-a.ocp.example.local", "10.99.80.211", "CoreOS 4.16", "使用中"),   # IP 不同、分群對到 a、短名在 a
              ("S-3", "demo-ocp-x-worker-9", "10.99.80.99", "CoreOS 4.16", "使用中"),      # API 沒有
              ("S-4", "demo-ocp-a-worker-1", "10.99.80.12", "CoreOS 4.16", "報廢"),        # 退役不算
              ("S-5", "demo-rhel-1", "10.99.80.2", "Red Hat Enterprise Linux 9", "使用中")])   # 不是 OpenShift


def test_API掌握_IP或主機名對得上_退役與非OCP不算_數字可下鑽(env):
    c, _ = env
    _seed_nodes(c)
    oa.run_collect(c, "manual", "admin")
    s = pipeline.summarize(c)
    by = {it["asset_serial"]: it for it in s["items"]}
    assert by["S-1"]["api_seen"] is True and by["S-2"]["api_seen"] is True and by["S-3"]["api_seen"] is False
    assert by["S-4"]["api_seen"] is None and by["S-5"]["api_seen"] is None
    box = s["ocp_api"]
    live = [it for it in s["items"] if it["os_type"] == pipeline.OS_OPENSHIFT and it["stage"] not in ("retired", "retired_alive")]
    assert box["enabled"] is True and box["nodes"] == len(live) == 3
    assert box["seen"] == sum(1 for it in s["items"] if it["api_seen"] is True) == 2
    assert box["stale"] == 0


def test_API掌握_跨叢集同名節點只在自己的叢集比_對不上分群只認IP(env):
    c, ad = env
    ad.data["demo-ocp-a"]["nodes"].append(fake._node("worker-0", "10.99.80.50", "worker"))
    ad.data["demo-ocp-b"]["nodes"].append(fake._node("worker-0", "10.99.81.50", "worker"))
    _seed(c, [("X-1", "worker-0.demo-ocp-b.ocp.example.local", "10.99.90.1", "CoreOS 4.16", "使用中"),   # 分群 demo-ocp-b → 對到
              ("X-2", "worker-0.demo-ocp-x.ocp.example.local", "10.99.90.2", "CoreOS 4.16", "使用中"),   # 分群對不上 → 只認 IP
              ("X-3", "worker-0", "10.99.90.3", "CoreOS 4.16", "使用中"),                                # 未分群 → 只認 IP
              ("X-4", "demo-ocp-a-master-0", "10.99.90.4", "CoreOS 4.16", "使用中")])                    # 短名全域唯一，但未分群 → 也不算
    oa.run_collect(c, "manual", "admin")
    by = {it["asset_serial"]: it for it in pipeline.summarize(c)["items"]}
    assert by["X-1"]["api_seen"] is True
    for k in ("X-2", "X-3", "X-4"):
        assert by[k]["api_seen"] is False and by[k]["api_stale"] is False


def test_API掌握_節點清單過期的叢集不算掌握_另外標出(env):
    c, _ = env
    _seed_nodes(c)
    oa.run_collect(c, "manual", "admin")
    c.execute("UPDATE ocp_api_snapshot SET nodes_at='2026-10-01 00:00:00' WHERE cluster='demo-ocp-a'")
    c.commit()
    s = pipeline.summarize(c)
    by = {it["asset_serial"]: it for it in s["items"]}
    assert by["S-1"]["api_seen"] is False and by["S-1"]["api_stale"] is True
    assert s["ocp_api"]["seen"] == 0 and s["ocp_api"]["stale"] >= 1 and "demo-ocp-a" in s["ocp_api"]["stale_clusters"]


def test_API掌握_模組關閉整欄不顯示_沒收過全是沒看到(env):
    c, _ = env
    _seed_nodes(c)
    s = pipeline.summarize(c)
    assert s["ocp_api"]["enabled"] is True and s["ocp_api"]["seen"] == 0
    c.execute("UPDATE feature_flags SET enabled=0 WHERE module_key='ocp_api'")
    c.commit()
    s = pipeline.summarize(c)
    assert s["ocp_api"] == {"enabled": False} and all(it["api_seen"] is None for it in s["items"])


# ======================================================================== 數字核對（verify_numbers，#13）
def _vn_fails(c):
    import verify_numbers as vn
    before = vn.FAILS
    vn.check_ocp_inventory(c)
    return vn.FAILS - before


def test_verify_numbers_正常與缺項都過_改壞會紅(env, monkeypatch):
    c, ad = env
    _seed_nodes(c)
    oa.run_collect(c, "manual", "admin")
    assert _vn_fails(c) == 0
    ad.extra_deny["demo-ocp-a"] = {oi.P_GROUPS}                   # 缺項情境也要過（且會檢查 None）
    oa.run_collect(c, "manual", "admin")
    assert _vn_fails(c) == 0
    real = oi.cluster_accounts

    def zero_instead_of_none(*a, **k):                            # 把「不知道」偷換成 0 → 要紅
        out = real(*a, **k)
        for card in ("holders", "priv_sa"):
            if out[card]["n"] is None:
                out[card] = {"n": 0, "rows": [], "why": "", "builtin_n": 0}
        return out
    monkeypatch.setattr(oi, "cluster_accounts", zero_instead_of_none)
    assert _vn_fails(c) > 0


def test_verify_numbers_漏列cluster_admin持有人會紅(env, monkeypatch):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    real = oi.cluster_accounts

    def drop_dave(*a, **k):
        out = real(*a, **k)
        h = out["holders"]
        if h["n"] is not None:
            h["rows"] = [r for r in h["rows"] if r["name"] != "demo-dave"]
            h["n"] = len(h["rows"])
        return out
    monkeypatch.setattr(oi, "cluster_accounts", drop_dave)
    assert _vn_fails(c) > 0


def test_verify_numbers_Operator缺項要是None(env, monkeypatch):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    monkeypatch.setattr(oi, "operators_of", lambda inv, miss: {"n": 0, "rows": [], "why": ""})
    c.execute("UPDATE ocp_api_snapshot SET inventory=NULL WHERE cluster='demo-ocp-a'")
    c.commit()
    assert _vn_fails(c) > 0


# ======================================================================== 路由與權限（#8）
def _client_env(monkeypatch, tmp):
    db_path = Path(tmp) / "test.db"
    db.init_db(db_path)

    def _dep():
        cc = db.get_connection(db_path)
        try:
            yield cc
        finally:
            cc.close()
    api.app.dependency_overrides[api.get_db] = _dep
    monkeypatch.setattr(oa, "KEY_PATH", str(Path(tmp) / "cred.key"))
    ad = Adapter()
    monkeypatch.setattr(oa, "SEND", ad)
    conn = db.get_connection(db_path)
    conn.execute("UPDATE feature_flags SET enabled=1 WHERE module_key='ocp_api'")
    conn.commit()
    oa.save_config(conn, {"enabled": False, "run_at": "18:30", "clusters": [
        {"name": n, "api_url": f"https://api.{n}.example.local:6443", "token": t} for n, t in TOK.items()]}, "admin")
    oa.run_collect(conn, "manual", "admin")
    db.create_user(conn, "demo-user", auth.hash_password("test-password-123"), None)
    db.create_user(conn, "demo-boss", auth.hash_password("test-password-456"), None)
    conn.execute("UPDATE users SET role='admin' WHERE username='demo-boss'")
    conn.commit()
    return db_path, ad, conn


def test_路由_一般登入者只看數字_名單限管理員且留紀錄_不連叢集(monkeypatch):
    with tempfile.TemporaryDirectory() as tmp:
        try:
            db_path, ad, conn = _client_env(monkeypatch, tmp)
            client = TestClient(api.app, raise_server_exceptions=False)
            assert client.get("/api/accounts/ocp-clusters").status_code == 401
            assert client.post("/api/auth/login", json={"username": "demo-user", "password": "test-password-123"}).status_code == 200
            n_calls = len(ad.calls)
            r = client.get("/api/accounts/ocp-clusters")
            assert r.status_code == 200 and r.json()["enabled"] is True and r.json()["can_detail"] is False
            body = json.dumps(r.json(), ensure_ascii=False)
            assert "demo-alice" not in body and "Demo Alice" not in body and '"rows"' not in body
            a = next(x for x in r.json()["clusters"] if x["name"] == "demo-ocp-a")
            assert a["holders"]["n"] >= 1 and a["humans"]["n"] == 4
            d = client.get("/api/accounts/ocp-clusters/detail", params={"cluster": "demo-ocp-a", "card": "humans"})
            assert d.status_code == 403
            r = client.get("/api/software/packages", params={"q": "elasticsearch"})
            assert r.status_code == 200 and [p["name"] for p in r.json()["platform"]] == ["elasticsearch-operator"]
            client.post("/api/auth/logout")
            client2 = TestClient(api.app, raise_server_exceptions=False)
            assert client2.post("/api/auth/login", json={"username": "demo-boss", "password": "test-password-456"}).status_code == 200
            r = client2.get("/api/accounts/ocp-clusters")
            assert r.json()["can_detail"] is True and '"rows"' not in json.dumps(r.json())
            d = client2.get("/api/accounts/ocp-clusters/detail", params={"cluster": "demo-ocp-a", "card": "holders"})
            assert d.status_code == 200
            h = next(x for x in r.json()["clusters"] if x["name"] == "demo-ocp-a")["holders"]
            assert d.json()["n"] == h["n"] == len(d.json()["rows"])
            assert client2.get("/api/accounts/ocp-clusters/detail", params={"cluster": "demo-ocp-a", "card": "nope"}).status_code == 404
            logs = conn.execute("SELECT username, action, path FROM activity_log WHERE action='view_ocp_account_list'").fetchall()
            assert [(x["username"], "card=holders" in x["path"]) for x in logs] == [("demo-boss", True)]
            assert len(ad.calls) == n_calls                       # 讀頁面不連叢集
            conn.close()
        finally:
            api.app.dependency_overrides.clear()


# ======================================================================== 複查 A／B 修正（2.116.0 第三輪）
TOK_C = "sha256~demoTokenCCCCCCCCCCCCCCCCCCCCCCCCCCCC"


def _add_cluster_c(c):
    body = _cfg()
    body["clusters"].append({"name": "demo-ocp-c", "api_url": "https://api.demo-ocp-c.example.local:6443", "token": TOK_C})
    oa.save_config(c, body, "admin")


def test_API掌握_對不到分群沒有短名退路_別座過期也不誤標(env):
    c, _ = env
    _seed(c, [("U-1", "demo-ocp-a-worker-1", "10.99.90.7", "CoreOS 4.16", "使用中"),                         # 未分群、短名只在 a
              ("U-2", "demo-ocp-a-worker-1.demo-ocp-a.ocp.example.local", "10.99.90.6", "CoreOS 4.16", "使用中")])   # 分群 a
    oa.run_collect(c, "manual", "admin")
    by = {it["asset_serial"]: it for it in pipeline.summarize(c)["items"]}
    assert (by["U-1"]["api_seen"], by["U-1"]["api_stale"]) == (False, False)
    assert by["U-2"]["api_seen"] is True
    _add_cluster_c(c)                                              # 第三座設好但從沒讀到節點清單（＝過期）
    s = pipeline.summarize(c)
    by = {it["asset_serial"]: it for it in s["items"]}
    assert s["ocp_api"]["stale_clusters"] == ["demo-ocp-c"]
    assert (by["U-1"]["api_seen"], by["U-1"]["api_stale"]) == (False, False)      # c 跟它無關，不標過期
    assert (by["U-2"]["api_seen"], by["U-2"]["api_stale"]) == (True, False)


def test_API掌握_清單過期只看IP對到過期叢集或分群對到的叢集過期(env):
    c, ad = env
    for cl, ip in (("demo-ocp-a", "10.99.80.77"), ("demo-ocp-b", "10.99.81.77")):
        ad.data[cl]["nodes"].append(fake._node("worker-7", ip, "worker"))
    _seed(c, [("W-1", "worker-7", "10.99.90.8", "CoreOS 4.16", "使用中"),                                  # 未分群、IP 沒對到
              ("W-2", "demo-ocp-b-worker-0", "10.99.90.9", "CoreOS 4.16", "使用中"),                       # 未分群、短名只在過期的 b
              ("W-3", "demo-ocp-b-worker-0.demo-ocp-b.ocp.example.local", "10.99.90.10", "CoreOS 4.16", "使用中"),   # 分群對到過期的 b
              ("W-4", "demo-ocp-b-worker-77", "10.99.81.77", "CoreOS 4.16", "使用中"),                     # IP 對到過期 b 的節點
              ("W-5", "worker-7.demo-ocp-a.ocp.example.local", "10.99.90.11", "CoreOS 4.16", "使用中")])     # 分群 a、a 新鮮、有這個短名
    oa.run_collect(c, "manual", "admin")
    c.execute("UPDATE ocp_api_snapshot SET nodes_at='2026-10-01 00:00:00' WHERE cluster='demo-ocp-b'")
    c.commit()
    s = pipeline.summarize(c)
    by = {it["asset_serial"]: (it["api_seen"], it["api_stale"]) for it in s["items"]}
    assert by["W-1"] == (False, False) and by["W-2"] == (False, False)     # 對不到分群、IP 沒對到：既不掌握也不標過期
    assert by["W-3"] == (False, True) and by["W-4"] == (False, True)
    assert by["W-5"] == (True, False)
    assert s["ocp_api"]["stale_clusters"] == ["demo-ocp-b"] and s["ocp_api"]["stale"] == 2


def test_API掌握_分群名去空白_空的不收_同分群混新鮮與過期要標過期():
    fresh = {"name": "x1", "cia": "x", "fresh": True, "names": frozenset({"a1"}), "ips": frozenset()}
    stale = {"name": "x2", "cia": "x", "fresh": False, "names": frozenset({"b1"}), "ips": frozenset()}
    idx = {"ips": frozenset(), "stale_ips": frozenset({"10.99.81.5"}), "by_cia": {"x": [fresh, stale], "y": [fresh]}}
    assert oi.api_seen(idx, None, "a1", "  X ") == (True, False)
    assert oi.api_seen(idx, None, "b1", "x") == (False, True)
    assert oi.api_seen(idx, None, "zz", "x") == (False, True)        # 同分群有一座過期：不知道，標過期
    assert oi.api_seen(idx, None, "zz", "y") == (False, False)       # 分群全新鮮、沒有：就是沒有
    assert oi.api_seen(idx, None, "b1", None) == (False, False)      # 沒分群：只認 IP，不拿短名比、也不標過期
    assert oi.api_seen(idx, None, "a1", "   ") == (False, False)     # 空白分群＝沒分群：沒有短名退路
    assert oi.api_seen(idx, "10.99.81.5", "q", None) == (False, True)    # IP 對到過期叢集的節點
    assert oi._cia_key(None) == "" and oi._cia_key("  Demo ") == "demo"


def test_軟體搜尋只取subscriptions_不讀整份盤點(env, monkeypatch):
    c, _ = env
    oa.run_collect(c, "manual", "admin")

    def no_full(*a, **k):
        raise AssertionError("軟體搜尋不該讀整份盤點")
    monkeypatch.setattr(oa, "latest", no_full)
    assert [h["cluster"] for h in oi.search_operators(c, "gitops")] == ["demo-ocp-a", "demo-ocp-b"]
    c.execute("UPDATE ocp_api_snapshot SET inventory=NULL, inv_missing=NULL, inventory_at=NULL WHERE cluster='demo-ocp-b'")   # 舊快照：查不到，不當 0 個
    c.commit()
    assert [h["cluster"] for h in oi.search_operators(c, "gitops")] == ["demo-ocp-a"]


def test_SCC授權對象與登入來源超過上限_記缺不截斷(env, monkeypatch):
    c, _ = env
    monkeypatch.setattr(oi, "MAX_SUBJECTS", 2)
    monkeypatch.setattr(oi, "MAX_IDPS", 1)
    oa.run_collect(c, "manual", "admin")
    a = _acc(c, "demo-ocp-a")
    why = {m["part"]: m["why"] for m in a["missing"]}
    assert "超過上限" in why["scc"] and "超過上限" in why["oauth"]
    assert a["holders"]["n"] is None and a["priv_sa"]["n"] is None


def test_人員帳號_高權限判不出來時寫原因(env):
    c, ad = env
    ad.not_found["demo-ocp-a"] = {oi.P_CLUSTERROLES}
    oa.run_collect(c, "manual", "admin")
    h = _acc(c, "demo-ocp-a")["humans"]
    assert h["n"] == 4 and all(r["high"] is None for r in h["rows"])
    assert "高權限欄無法判定" in h["why_partial"]


@pytest.mark.parametrize("rule,hit", [
    ({"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["*"], "verbs": ["*"], "resourceNames": ["demo-role"]}, "可提權"),
    ({"apiGroups": ["user.openshift.io"], "resources": ["*"], "verbs": ["update"], "resourceNames": ["demo-admins"]}, "改群組成員"),
    ({"apiGroups": ["security.openshift.io"], "resources": ["*"], "verbs": ["update"], "resourceNames": ["demo-scc"]}, "改 SCC"),
    ({"apiGroups": [""], "resources": ["pods/*"], "verbs": ["create"], "resourceNames": ["demo-pod"]}, "可進入任何容器"),
])
def test_resourceNames限定的萬用資源_照常算高權限_註明限定名稱(rule, hit):
    why = oi.judge_clusterrole("demo-r", [rule])
    assert hit in why and f"（限定名稱：{rule['resourceNames'][0]}）" in why
    unnamed = oi.judge_clusterrole("demo-r", [{k: v for k, v in rule.items() if k != "resourceNames"}])
    assert unnamed and why == unnamed + f"（限定名稱：{rule['resourceNames'][0]}）"      # 只多註明，不漏、不改判


def test_resourceNames_只有讀機密這類不算_其他結果跟沒限定一樣只多註明():
    assert oi.judge_clusterrole("demo-r", [{"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"], "resourceNames": ["x"]}]) == ""
    # rbac 群組＋resources * ＋ update＋限定名稱：有沒有 resourceNames 判定一致（update 不在提權規則表，兩者都是空；不會因限定名稱而改變）
    base = {"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["*"], "verbs": ["update"]}
    assert oi.judge_clusterrole("demo-r", [{**base, "resourceNames": ["demo-role"]}]) == oi.judge_clusterrole("demo-r", [base]) == ""
    # 同一條高權限理由同時有沒限定的規則命中：不加註（實際權限不限名稱）
    both = oi.judge_clusterrole("demo-r", [{"apiGroups": [""], "resources": ["pods/*"], "verbs": ["create"], "resourceNames": ["p"]},
                                           {"apiGroups": [""], "resources": ["pods/exec"], "verbs": ["create"]}])
    assert "可進入任何容器" in both and "限定名稱" not in both


def test_resourceNames限定的萬用規則_照實寫_不誤標成其他高權限():
    why = oi.judge_clusterrole("demo-r", [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"], "resourceNames": ["demo-x"]}])
    assert why == oi.NAMED_ALL_WHY.format(names="demo-x")
    assert "容器" not in why and "權杖" not in why and why != oi.FULL_POWER_WHY
    # 明寫資源＋限定名稱：冒用 system:admin 照算
    assert "冒用身分" in oi.judge_clusterrole("demo-r", [{"apiGroups": [""], "resources": ["systemusers"], "verbs": ["impersonate"],
                                                         "resourceNames": ["system:admin"]}])
    assert "SCC" in oi.judge_clusterrole("demo-r", [{"apiGroups": ["security.openshift.io"], "resources": ["securitycontextconstraints"],
                                                    "verbs": ["create"]}])


def test_快照值是None或型別不對也算缺():
    inv = {"oauth": {"providers": []}, "clusterroles": {"high": {}, "scc_use": {}}, "crb": {"items": []}, "scc": [], "groups": [],
           "users": None, "rb": {"items": "壞的"}, "subscriptions": {"x": 1}, "mcp": []}
    miss = oi.missing_of(inv, [])
    assert {"users", "rb", "subscriptions"} <= set(miss) and "格式不對" in miss["users"]
    out = oi.cluster_accounts(inv, [])
    assert out["humans"]["n"] is None and out["ns_high"]["n"] is None and out["holders"]["n"] is None
    assert oi.operators_of(inv, [])["n"] is None


def test_kubeadmin_一般登入者只看已確認或待確認_不帶證明(env):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    oa.save_config(c, _cfg(demo_ocp_a={"kubeadmin_removed_on": "2026-11-01", "kubeadmin_note": "demo-文件-001"}), "admin")
    pub = {x["name"]: x["kubeadmin"] for x in ai.ocp_cluster_accounts(c, admin=False)["clusters"]}
    assert pub["demo-ocp-a"]["state"] == "已確認" and pub["demo-ocp-b"]["state"] == "待確認"    # b 其實是「疑似仍在」
    body = json.dumps(ai.ocp_cluster_accounts(c, admin=False), ensure_ascii=False)
    assert "疑似" not in body and "2026-11-01" not in body and "demo-文件-001" not in body
    assert all(x["kubeadmin_removed_on"] == "" and x["kubeadmin_note"] == "" for x in oa.latest(c, admin=False)["clusters"])
    adm = {x["name"]: x["kubeadmin"] for x in ai.ocp_cluster_accounts(c, admin=True)["clusters"]}
    assert adm["demo-ocp-b"]["state"] == "疑似仍在" and "confirmed" not in adm["demo-ocp-a"]


def test_盤點逾時只記缺_不讓整座變停止(env, monkeypatch):
    c, _ = env
    monkeypatch.setattr(oa, "INV_BUDGET", 0.0)
    r = dict(c.execute("SELECT * FROM ocp_api_cluster WHERE name='demo-ocp-a'").fetchone())
    res = oa.collect_one(r, TOK["demo-ocp-a"])
    assert res["stopped"] is None and all(res["parts"].values())
    assert {m["part"] for m in res["inv_missing"]} == set(oi.INV_PARTS) and "這項沒讀" in res["inv_missing"][0]["why"]
    oa.run_collect(c, "manual", "admin")
    s = c.execute("SELECT status, message FROM ocp_api_snapshot WHERE cluster='demo-ocp-a'").fetchone()
    assert s["status"] == "只收到一半" and "先停" not in s["message"]


def test_快取是唯讀的_可pickle_多執行緒不出錯(tmp_path, monkeypatch):
    import pickle
    import threading
    c, _ = _setup(tmp_path, monkeypatch)
    oa.run_collect(c, "manual", "admin")
    a = oa.latest(c, inventory=True)["clusters"][0]
    with pytest.raises(TypeError):
        a["nodes"].append({})
    with pytest.raises(TypeError):
        a["inventory"]["users"] = []
    with pytest.raises(TypeError):
        a["nodes"][0]["ip"] = "10.99.99.99"
    back = pickle.loads(pickle.dumps(a["inventory"]))
    assert type(back) is dict and type(back["users"]) is list
    monkeypatch.setattr(oa, "_JCACHE_MAX", 2)
    errs = []

    def work():
        cc = db.get_connection(tmp_path / "t.db")
        try:
            for _ in range(20):
                oa.latest(cc, inventory=True)
                oa.nodes_view(cc)
        except Exception as exc:  # noqa: BLE001
            errs.append(repr(exc))
        finally:
            cc.close()
    th = [threading.Thread(target=work) for _ in range(6)]
    for t in th:
        t.start()
    for t in th:
        t.join()
    assert errs == []
    c.close()


def test_節點比對表_停用的叢集不算新鮮不計數_舊快照狀態跟latest一致(env):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    oa.save_config(c, _cfg(demo_ocp_b={"enabled": False}), "admin")
    v = {x["name"]: x for x in oa.nodes_view(c)["clusters"]}
    assert v["demo-ocp-b"]["active"] is False and v["demo-ocp-b"]["fresh"] is False and v["demo-ocp-b"]["names"]
    assert sum(oa.nodes_view(c)["counts"].values()) == 1
    c.execute("UPDATE ocp_api_snapshot SET inventory=NULL, inv_missing=NULL, inventory_at=NULL WHERE cluster='demo-ocp-a'")   # 舊快照
    c.commit()
    assert oa.nodes_view(c)["clusters"][0]["status"] == oa.latest(c)["clusters"][0]["status"] == "只收到一半"


def test_名單端點只算那一座_模組停用回None(env, monkeypatch):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    n = {"k": 0}
    real = oi.cluster_accounts

    def counting(*a, **k):
        n["k"] += 1
        return real(*a, **k)
    monkeypatch.setattr(oi, "cluster_accounts", counting)
    assert ai.ocp_cluster_account_rows(c, "demo-ocp-a", "holders")["n"] >= 1 and n["k"] == 1
    c.execute("UPDATE feature_flags SET enabled=0 WHERE module_key='ocp_api'")
    c.commit()
    assert ai.ocp_cluster_account_rows(c, "demo-ocp-a", "holders") is None


def test_verify_numbers_命名空間層獨立重算_via與API掌握上限都會紅(env, monkeypatch):
    c, _ = env
    _seed_nodes(c)
    oa.run_collect(c, "manual", "admin")
    assert _vn_fails(c) == 0
    real = oi.cluster_accounts

    def drop_ns(*a, **k):
        out = real(*a, **k)
        if out["ns_high"]["n"]:
            out["ns_high"]["rows"] = out["ns_high"]["rows"][1:]
            out["ns_high"]["n"] = len(out["ns_high"]["rows"])
        return out
    monkeypatch.setattr(oi, "cluster_accounts", drop_ns)
    assert _vn_fails(c) > 0
    monkeypatch.setattr(oi, "cluster_accounts", real)

    def no_via(*a, **k):
        out = real(*a, **k)
        for r in out["holders"]["rows"]:
            r["via"] = []
        return out
    monkeypatch.setattr(oi, "cluster_accounts", no_via)
    assert _vn_fails(c) > 0
    monkeypatch.setattr(oi, "cluster_accounts", real)
    monkeypatch.setattr(oi, "api_seen", lambda *a, **k: (True, False))      # 全部說掌握 → 超過獨立上限
    assert _vn_fails(c) > 0


def test_節點比對表與不含盤點的latest_完全不碰盤點大欄也不算長度(env):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    seen = []
    c.set_trace_callback(seen.append)
    try:
        oa.latest(c, admin=True, inventory=False)
        oa.nodes_view(c)
        with oa._JLOCK:
            oa._JCACHE.clear()                                    # 沒命中快取時也一樣：只讀 nodes 欄
        oa.latest(c, admin=False, inventory=False)
        oa.nodes_view(c)
    finally:
        c.set_trace_callback(None)
    assert seen and not [q for q in seen if re.search(r"\binventory\b", q)], [q for q in seen if re.search(r"\binventory\b", q)]
    assert not [q for q in seen if "length(" in q.lower()]


def test_軟體搜尋_停用或沒設定的叢集不查(env):
    c, _ = env
    oa.run_collect(c, "manual", "admin")
    assert [h["cluster"] for h in oi.search_operators(c, "gitops")] == ["demo-ocp-a", "demo-ocp-b"]
    oa.save_config(c, _cfg(demo_ocp_b={"enabled": False}), "admin")
    assert [h["cluster"] for h in oi.search_operators(c, "gitops")] == ["demo-ocp-a"]
    assert [x["name"] for x in oa.subscriptions_view(c)] == ["demo-ocp-a"]
    c.execute("UPDATE ocp_api_cluster SET token_enc=NULL WHERE name='demo-ocp-a'")    # 沒設定（權杖清掉）
    c.commit()
    assert oi.search_operators(c, "gitops") == [] and oa.subscriptions_view(c) == []
