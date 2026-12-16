"""OCP 叢集層盤點（2.116.0，U89 第一階段）：帳號、高權限、已裝 Operator、版本生命週期（EOS）、漏斗「API 掌握」。

資料全部來自 ocp_api 每天對叢集 API 做的 GET（唯讀角色 webit3scan-readonly 有的資源）；本模組分兩半：
1. **解析**（*_item＋finish_part）：ocp_api.fetch_list 每讀一頁就當場把每筆裁成只留盤點要的欄位（丟掉 managedFields、
   annotations 等），不先把整份原始 JSON 存起來；再壓成小份 JSON 存進快照（ocp_api_snapshot.inventory）。
   超過上限（群組成員數、綁定對象數、單項大小、總大小）＝那一項記「只收到一半」並寫原因，不硬存。
2. **判讀**（cluster_accounts／operators_of／eos_for／api_seen_index）：讀快照算畫面要的清單。
   **卡片數字＝清單列數**（verify_numbers 釘住）；卡片依賴的任何一項沒讀到（403／404／這次失敗／超過上限／舊快照
   根本還沒讀過）＝那張卡 n＝None（不知道）、builtin_n＝None、rows＝[]（不回半套），**絕不當成 0／沒有**。

## 高權限的口徑（跟 3-7「特權帳號」同一個意思：拿得到節點 root 或整個平台的管理權）
規則集中在下面 HIGH_RULES／FULL_POWER／scc_flags 三處（來源【推論】：依 Kubernetes RBAC 文件與 OpenShift
「Using RBAC／Managing SCCs」文件歸納哪些權限可換到節點 root 或全叢集控制，非紅帽官方清單）。
叢集層（ClusterRoleBinding）綁到「高權限 ClusterRole」的使用者／群組／服務帳號；可以使用「高權限 SCC」的
（SCC 本身的 users／groups，或經 ClusterRole「use」授權——ClusterRoleBinding 或 RoleBinding 都算）。
命名空間層（RoleBinding）綁到高權限 ClusterRole 的，只列「命名空間層」不計入。
平台內建（system: 開頭的使用者／群組、openshift／openshift-*／kube-* 命名空間的服務帳號）照算、另標「平台內建」。
群組成員若是服務帳號（system:serviceaccount:<ns>:<名>），歸到高權限服務帳號。

## 已知限制（畫面 InfoNote 也寫）
- OCP 使用者清單只含登入過的人；AD 離職不會自動移除 → 要跟 AD 帳號狀態比對（第二步）。
- 外部群組（AD 群組直接綁權限、或 system: 群組）叢集內看不到成員 → 列群組本身並標「成員叢集內看不到」。
- kubeadmin 存在與否要讀 kube-system 的 Secret（角色刻意不給）→ 只能推；管理員登記的移除證明不會蓋掉 API 看到的跡象。
- 不讀命名空間內的 Role（只看 ClusterRole），命名空間 Role 授權的 SCC use 看不到。
- identities（身分物件）不讀：User.identities 已帶「登入來源:帳號」，另讀身分物件只多一份 AD 帳號個資與成本（2.116.0 檢核 #14）。
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime

# ---------------------------------------------------------------- 要讀的部分（只 GET；全部在唯讀角色 webit3scan-readonly 裡）
P_USERS = "/apis/user.openshift.io/v1/users"
P_GROUPS = "/apis/user.openshift.io/v1/groups"
P_OAUTH = "/apis/config.openshift.io/v1/oauths/cluster"
P_CLUSTERROLES = "/apis/rbac.authorization.k8s.io/v1/clusterroles"
P_CRB = "/apis/rbac.authorization.k8s.io/v1/clusterrolebindings"
P_RB = "/apis/rbac.authorization.k8s.io/v1/rolebindings"
P_SCC = "/apis/security.openshift.io/v1/securitycontextconstraints"
P_SUBS = "/apis/operators.coreos.com/v1alpha1/subscriptions"
P_MCP = "/apis/machineconfiguration.openshift.io/v1/machineconfigpools"

#: 讀的順序＝優先順序（時間預算或總大小不夠時，排後面的先沒讀）。clusterroles 要在綁定之前（綁定只留綁到高權限／SCC 角色的）。
INV_PARTS = ("oauth", "clusterroles", "crb", "scc", "groups", "users", "rb", "subscriptions", "mcp")
INV_PATHS = {"users": P_USERS, "groups": P_GROUPS, "oauth": P_OAUTH, "clusterroles": P_CLUSTERROLES,
             "crb": P_CRB, "rb": P_RB, "scc": P_SCC, "subscriptions": P_SUBS, "mcp": P_MCP}
#: 是單一物件（GET 一筆），不是清單（要分頁）
INV_SINGLE = {"oauth"}
#: 每部分：顯示名、影響哪幾項（缺的時候畫面要講出來）
INV_LABEL = {
    "users": ("使用者（users）", "人員帳號清單"),
    "groups": ("群組（groups）", "人員帳號的群組、高權限持有人、高權限服務帳號"),
    "oauth": ("登入來源（oauths）", "人員帳號的登入來源類型、kubeadmin 判斷"),
    "clusterroles": ("角色（clusterroles）", "高權限持有人、高權限服務帳號、命名空間層高權限"),
    "crb": ("叢集角色綁定（clusterrolebindings）", "高權限持有人、高權限服務帳號"),
    "rb": ("命名空間角色綁定（rolebindings）", "高權限持有人、高權限服務帳號（經 RoleBinding 的 SCC 授權）、命名空間層高權限"),
    "scc": ("安全情境限制（SCC）", "高權限持有人、高權限服務帳號"),
    "subscriptions": ("Operator 訂閱（subscriptions）", "已裝 Operator 清單"),
    "mcp": ("節點設定組（machineconfigpools）", "節點設定組狀態"),
}
#: 每張卡依賴哪幾項：任何一項缺＝這張卡 n＝None（不知道）。verify_numbers 也照這張表反查。
CARD_NEEDS = {
    "humans": ("users",),
    "holders": ("crb", "clusterroles", "scc", "rb", "groups"),
    "priv_sa": ("crb", "clusterroles", "scc", "rb", "groups"),
    "ns_high": ("rb", "clusterroles"),
}
#: 人員帳號卡：數字只靠 users；這幾項缺時人數照算，但群組／登入來源欄有一部分不知道（why_partial）
HUMANS_COLS_NEED = ("groups", "oauth")
#: 刻意不讀（可能含密碼、環境變數、私鑰）。守門測試掃原始碼與實際送出的路徑。
FORBIDDEN_RESOURCES = ("secrets", "pods", "deployments", "daemonsets", "cronjobs", "machineconfigs", "routes")

# ---------------------------------------------------------------- 上限（超過＝那一項只收到一半，寫原因）
MAX_ITEMS = 20000                 # 每項最多幾筆
MAX_GROUP_MEMBERS = 10000         # 單一群組成員數
MAX_SUBJECTS = 2000               # 單一綁定的對象數
MAX_PART_BYTES = 8 * 1024 * 1024  # 單項裁剪後的大小
MAX_INV_BYTES = 24 * 1024 * 1024  # 全部盤點裁剪後的總大小（快照一列）
_TXT = 200
NOT_READ_YET = "尚未讀過盤點項目"


class InvLimit(Exception):
    """超過上限：這一項當沒讀完整（ocp_api 記成缺，不硬存）。"""


def _s(v, n: int = _TXT) -> str:
    return str(v if v is not None else "")[:n]


def _md(it: dict) -> dict:
    return it.get("metadata") or {} if isinstance(it, dict) else {}


# ================================================================ 規則表（集中一處；來源【推論】見檔頭）
#: 等同全權：apiGroups／resources／verbs 都是 *，而且**沒有** resourceNames（限定名稱的不算全權）
FULL_POWER_WHY = "全權（所有資源所有動作，等同 cluster-admin）"
ADMIN_ROLE = "cluster-admin"
ADMIN_WHY = "cluster-admin（全權，可 oc debug 取得節點 root）"
#: (理由, apiGroups, resources, verbs, 必須沒限定名稱)。resources 寫「xxx/*」＝xxx 底下任何子資源都算。
HIGH_RULES = (
    ("可冒用身分（impersonate）", ("", "user.openshift.io", "authentication.k8s.io"),
     ("users", "groups", "serviceaccounts", "systemusers", "systemgroups", "uids", "userextras/*"), ("impersonate",), False),
    ("可提權（escalate／bind 角色）", ("rbac.authorization.k8s.io", "authorization.openshift.io"), ("clusterroles", "roles"), ("escalate", "bind"), False),
    ("可讀全叢集機密（secrets）", ("",), ("secrets",), ("get", "list", "watch"), True),
    ("可進入任何容器（pods/exec、pods/attach）", ("",), ("pods/exec", "pods/attach"), ("create", "get"), False),
    ("可注入除錯容器（pods/ephemeralcontainers）", ("",), ("pods/ephemeralcontainers",), ("update", "patch"), False),
    ("可經節點代理下指令（nodes/proxy）", ("",), ("nodes/proxy",), ("create", "get"), False),
    ("可替任何服務帳號發權杖（serviceaccounts/token）", ("",), ("serviceaccounts/token",), ("create",), False),
    ("可讀或發登入權杖（oauthaccesstokens）", ("oauth.openshift.io",), ("oauthaccesstokens",), ("get", "list", "watch", "create"), True),
    ("可改群組成員（自加進管理群組）", ("user.openshift.io",), ("groups",), ("update", "patch"), False),
    ("可建立或改 SCC（放寬特權）", ("security.openshift.io",), ("securitycontextconstraints",), ("create", "update", "patch"), False),
)
#: 限定了 resourceNames、但 apiGroups／resources／verbs 全是 * 的規則：不算全權，也不拿去套上面的規則（* 不是明寫的資源），
#: 照實寫「對指定名稱的物件有全部權限」並列為高權限（寧可多列，管理員看名稱判斷）
NAMED_ALL_WHY = "對指定名稱的物件有全部權限（resourceNames：{names}）"
#: SCC 的能力：加了這些就等於可拿節點 root
DANGEROUS_CAPS = {"SYS_ADMIN", "*", "ALL"}


def _res_match(rule_res: str, target: str) -> bool:
    """規則裡的 resource 有沒有涵蓋目標。規則端支援 *、xxx/*、*/sub；目標寫 xxx/* ＝xxx 底下任何子資源。"""
    rr = rule_res or ""
    if rr == "*":
        return True
    if target.endswith("/*"):
        base = target[:-1]                     # "userextras/"
        return rr.startswith(base)             # userextras/*、userextras/scopes…
    if rr == target:
        return True
    if rr.endswith("/*") and "/" in target and target.startswith(rr[:-1]):
        return True                            # pods/* 涵蓋 pods/exec
    if rr.startswith("*/") and target.endswith(rr[1:]):
        return True                            # */exec 涵蓋 pods/exec
    return False


def _rule_hit(rule: dict, groups: tuple, resources: tuple, verbs: tuple, need_unnamed: bool = False) -> bool:
    """限定了 resourceNames 的規則：need_unnamed 的（讀機密、讀權杖）不算；其餘照常命中（萬用寫法也算），
    由 judge_clusterrole 在理由後面註明「限定名稱」（第三輪複查：不可因為有 resourceNames 就漏掉提權規則）。"""
    if not isinstance(rule, dict):
        return False
    g = set(rule.get("apiGroups") or [])
    r = [x for x in (rule.get("resources") or []) if isinstance(x, str)]
    v = set(rule.get("verbs") or [])
    if need_unnamed and rule.get("resourceNames"):
        return False
    return (("*" in g) or bool(g & set(groups))) and any(_res_match(x, t) for x in r for t in resources) \
        and (("*" in v) or bool(v & set(verbs)))


def _full_power(rule) -> bool:
    return isinstance(rule, dict) and not rule.get("resourceNames") and "*" in (rule.get("apiGroups") or []) \
        and "*" in (rule.get("resources") or []) and "*" in (rule.get("verbs") or [])


def judge_clusterrole(name: str, rules) -> str:
    """這個 ClusterRole 算不算高權限；算就回理由（給人看），不算回空字串。"""
    if name == ADMIN_ROLE:
        return ADMIN_WHY
    rules = rules if isinstance(rules, list) else []
    if any(_full_power(r) for r in rules):
        return FULL_POWER_WHY
    def _names(r) -> str:
        return "、".join(_s(n, 60) for n in (r.get("resourceNames") or [])[:5] if isinstance(n, str))

    def _named_all(r) -> bool:
        return isinstance(r, dict) and bool(r.get("resourceNames")) and "*" in (r.get("apiGroups") or []) \
            and "*" in (r.get("resources") or []) and "*" in (r.get("verbs") or [])
    why = []
    for w, g, res, v, un in HIGH_RULES:
        hits = [r for r in rules if not _named_all(r) and _rule_hit(r, g, res, v, un)]
        if not hits:
            continue
        if all(r.get("resourceNames") for r in hits):          # 只有限定名稱的規則命中：照算，註明限定哪些名稱
            why.append(f"{w}（限定名稱：{'、'.join(dict.fromkeys(_names(r) for r in hits))}）")
        else:
            why.append(w)
    for r in rules:
        if _named_all(r):                                      # */*/* 加 resourceNames：維持原寫法
            why.append(NAMED_ALL_WHY.format(names=_names(r)))
    return "、".join(dict.fromkeys(why))


def scc_use_of(rules) -> list[str]:
    """這個 ClusterRole 可以「use」哪些 SCC（* ＝全部）。"""
    out: list[str] = []
    for r in rules if isinstance(rules, list) else []:
        if _rule_hit(r, ("security.openshift.io",), ("securitycontextconstraints",), ("use",)):
            names = r.get("resourceNames") or ["*"]
            out += [_s(n) for n in names if isinstance(n, str)]
    return sorted(set(out))


def scc_flags(it: dict) -> list[str]:
    f = []
    if it.get("allowPrivilegedContainer"):
        f.append("特權容器")
    if ((it.get("runAsUser") or {}).get("type")) == "RunAsAny":
        f.append("任何 UID（含 root）")
    host = [w for k, w in (("allowHostNetwork", "網路"), ("allowHostPID", "PID"), ("allowHostIPC", "IPC")) if it.get(k)]
    if host:
        f.append("主機" + "／".join(host))
    vols = it.get("volumes") or []
    if "hostPath" in vols or "*" in vols or it.get("allowHostDirVolumePlugin"):
        f.append("可掛主機目錄")
    caps = {str(c).upper().removeprefix("CAP_") for c in (it.get("allowedCapabilities") or []) + (it.get("defaultAddCapabilities") or [])
            if isinstance(c, str)}
    bad = sorted(caps & DANGEROUS_CAPS)
    if bad:
        f.append("可加能力 " + "／".join(bad))
    return f


# ================================================================ 解析：每筆當場裁剪（fetch_list 每頁呼叫）
def user_item(it: dict) -> dict:
    return {"name": _s(_md(it).get("name")), "full_name": _s(it.get("fullName"), 100),
            "identities": [_s(x) for x in (it.get("identities") or []) if isinstance(x, str)][:20]}


def group_item(it: dict) -> dict:
    name = _s(_md(it).get("name"))
    users = [u for u in (it.get("users") or []) if isinstance(u, str)]
    if len(users) > MAX_GROUP_MEMBERS:
        raise InvLimit(f"群組 {name} 成員 {len(users)} 人，超過上限 {MAX_GROUP_MEMBERS}")
    labels = _md(it).get("labels") or {}
    ann = _md(it).get("annotations") or {}
    synced = any(isinstance(k, str) and k.startswith("openshift.io/ldap") for k in list(labels) + list(ann))
    return {"name": name, "users": [_s(u) for u in users], "ldap_sync": bool(synced)}


def clusterrole_item(it: dict) -> dict | None:
    """只留「算高權限」或「可 use SCC」的角色（全叢集幾百個角色不用全存）。"""
    name = _s(_md(it).get("name"))
    why = judge_clusterrole(name, it.get("rules"))
    use = scc_use_of(it.get("rules"))
    if not why and not use:
        return None
    return {"name": name, "why": why, "scc_use": use}


def _subjects(it: dict) -> list[dict]:
    subs = [s for s in it.get("subjects") or [] if isinstance(s, dict)]
    if len(subs) > MAX_SUBJECTS:
        raise InvLimit(f"綁定 {_s(_md(it).get('name'))} 對象 {len(subs)} 個，超過上限 {MAX_SUBJECTS}")
    return [{"kind": _s(s.get("kind")), "name": _s(s.get("name")), "namespace": _s(s.get("namespace"))} for s in subs]


def binding_item(keep_roles: set[str]):
    """綁定：只留綁到 keep_roles（高權限或可 use SCC 的 ClusterRole）的那幾筆。"""
    def f(it: dict) -> dict | None:
        ref = it.get("roleRef") or {}
        if ref.get("kind") != "ClusterRole" or _s(ref.get("name")) not in keep_roles:
            return None
        md = _md(it)
        return {"name": _s(md.get("name")), "namespace": _s(md.get("namespace")), "role": _s(ref.get("name")), "subjects": _subjects(it)}
    return f


def scc_item(it: dict) -> dict:
    """SCC 授權對象超過上限＝這項記缺（丟 InvLimit），不截斷假裝完整（複查 A）。"""
    name = _s(_md(it).get("name"))
    users = [u for u in (it.get("users") or []) if isinstance(u, str)]
    groups = [g for g in (it.get("groups") or []) if isinstance(g, str)]
    if len(users) > MAX_SUBJECTS or len(groups) > MAX_SUBJECTS:
        raise InvLimit(f"SCC {name} 授權對象（使用者 {len(users)}、群組 {len(groups)}）超過上限 {MAX_SUBJECTS}")
    return {"name": name, "flags": scc_flags(it), "users": [_s(u) for u in users], "groups": [_s(g) for g in groups]}


_CSV_VER = re.compile(r"\.v?(\d+\.\d+(?:\.\d+)?(?:[-+.][0-9A-Za-z.-]+)?)$")


def csv_version(csv: str) -> str:
    """CSV 名稱（例 elasticsearch-operator.v5.8.1）取版本；取不到回空字串（不猜）。"""
    m = _CSV_VER.search(csv or "")
    return m.group(1) if m else ""


def subscription_item(it: dict) -> dict:
    md, sp, st = _md(it), it.get("spec") or {}, it.get("status") or {}
    csv = _s(st.get("installedCSV") or st.get("currentCSV"))
    return {"namespace": _s(md.get("namespace")), "subscription": _s(md.get("name")), "name": _s(sp.get("name")),
            "channel": _s(sp.get("channel")), "catalog": _s(sp.get("source")), "catalog_ns": _s(sp.get("sourceNamespace")),
            "csv": csv, "version": csv_version(csv), "installed": bool(st.get("installedCSV")), "state": _s(st.get("state"))}


def _cond(conds, typ: str):
    for c in conds or []:
        if isinstance(c, dict) and c.get("type") == typ:
            return c.get("status") == "True"
    return None


def mcp_item(it: dict) -> dict:
    st = it.get("status") or {}
    cfg = st.get("configuration") or {}
    return {"name": _s(_md(it).get("name")), "machines": st.get("machineCount"), "ready": st.get("readyMachineCount"),
            "updated_n": st.get("updatedMachineCount"), "degraded_n": st.get("degradedMachineCount"),
            "updated": _cond(st.get("conditions"), "Updated"), "updating": _cond(st.get("conditions"), "Updating"),
            "degraded": _cond(st.get("conditions"), "Degraded"), "config": _s(cfg.get("name")),
            "sources": [_s(x.get("name")) for x in (cfg.get("source") or []) if isinstance(x, dict)][:50]}


MAX_IDPS = 100


def parse_oauth(body: dict) -> dict:
    """登入來源超過上限＝這項記缺（丟 InvLimit），不截斷（複查 A）。"""
    idps = [p for p in (((body.get("spec") or {}).get("identityProviders")) or []) if isinstance(p, dict)]
    if len(idps) > MAX_IDPS:
        raise InvLimit(f"登入來源 {len(idps)} 個，超過上限 {MAX_IDPS}")
    return {"providers": [{"name": _s(p.get("name")), "type": _s(p.get("type"))} for p in idps]}


#: 每項的「每筆裁剪」函式（綁定另外帶 keep 角色）
ITEM_SLIM = {"users": user_item, "groups": group_item, "clusterroles": clusterrole_item, "scc": scc_item,
             "subscriptions": subscription_item, "mcp": mcp_item}


def finish_part(part: str, items: list, total: int):
    """把裁剪後的筆數壓成快照形狀。"""
    if part == "clusterroles":
        return {"total": total, "high": {x["name"]: x["why"] for x in items if x["why"]},
                "scc_use": {x["name"]: x["scc_use"] for x in items if x["scc_use"]}}
    if part in ("crb", "rb"):
        return {"total": total, "items": items}
    return items


# ---- 舊介面（測試與一次性解析用）：整份 items 一次解析
def parse_users(items: list) -> list[dict]:
    return [user_item(i) for i in items if isinstance(i, dict)]


def parse_groups(items: list) -> list[dict]:
    return [group_item(i) for i in items if isinstance(i, dict)]


def parse_clusterroles(items: list) -> dict:
    got = [x for x in (clusterrole_item(i) for i in items if isinstance(i, dict)) if x]
    return finish_part("clusterroles", got, sum(1 for i in items if isinstance(i, dict)))


def parse_bindings(items: list, keep_roles: set[str]) -> dict:
    f = binding_item(keep_roles)
    got = [x for x in (f(i) for i in items if isinstance(i, dict)) if x]
    return {"total": sum(1 for i in items if isinstance(i, dict)), "items": got}


def parse_scc(items: list) -> list[dict]:
    return [scc_item(i) for i in items if isinstance(i, dict)]


def parse_subscriptions(items: list) -> list[dict]:
    return [subscription_item(i) for i in items if isinstance(i, dict)]


def parse_mcp(items: list) -> list[dict]:
    return [mcp_item(i) for i in items if isinstance(i, dict)]


# ================================================================ 判讀：帳號與高權限
def _builtin_user(name: str) -> bool:
    return (name or "").startswith("system:")


def _builtin_ns(ns: str) -> bool:
    ns = ns or ""
    return ns == "openshift" or ns.startswith("openshift-") or ns.startswith("kube-")


def _sa_of_user(u: str):
    """system:serviceaccount:<ns>:<名> → (ns, 名)；不是服務帳號回 None。"""
    p = (u or "").split(":")
    if len(p) == 4 and p[0] == "system" and p[1] == "serviceaccount":
        return p[2], p[3]
    return None


def _sa_group(g: str):
    """system:serviceaccounts（全部）／system:serviceaccounts:<ns>（整個命名空間） → ns（全部＝"*"）；不是回 None。"""
    if g == "system:serviceaccounts":
        return "*"
    if (g or "").startswith("system:serviceaccounts:"):
        return g.split(":", 2)[2]
    return None


class _Acc:
    """收集高權限：holders（使用者／群組）與 sas（服務帳號），同一個身分多個來源合成一列。"""

    def __init__(self, groups: dict[str, list[str]] | None):
        self.holders: dict[tuple, dict] = {}
        self.sas: dict[tuple, dict] = {}
        self.groups = groups

    def holder(self, kind: str, name: str, via: str, note: str = "") -> None:
        h = self.holders.setdefault((kind, name), {"kind": kind, "name": name, "builtin": _builtin_user(name), "via": [], "note": ""})
        if via not in h["via"]:
            h["via"].append(via)
        if note and not h["note"]:
            h["note"] = note

    def group(self, name: str, via: str) -> None:
        if self.groups is None:
            self.holder("群組", name, via, "群組清單沒讀到，成員不知道")
            return
        members = self.groups.get(name)
        if members is None:
            self.holder("群組", name, via, "外部或系統群組，叢集內看不到成員")
            return
        self.holder("群組", name, via, f"成員 {len(members)} 人")
        for u in members:
            sa = _sa_of_user(u)
            if sa:
                self.sa(sa[0], sa[1], f"經群組 {name}：{via}")
            else:
                self.holder("使用者", u, f"經群組 {name}：{via}")

    def sa(self, ns: str, name: str, via: str) -> None:
        s = self.sas.setdefault((ns, name), {"namespace": ns, "name": name, "builtin": _builtin_ns(ns) if ns != "*" else False, "via": []})
        if via not in s["via"]:
            s["via"].append(via)

    def subject(self, s: dict, via: str) -> None:
        kind, name = s.get("kind"), s.get("name") or ""
        if kind == "User":
            sa = _sa_of_user(name)
            if sa:
                self.sa(sa[0], sa[1], via)
            else:
                self.holder("使用者", name, via)
        elif kind == "Group":
            ns = _sa_group(name)
            if ns is not None:
                self.sa(ns, "（全部服務帳號）" if ns != "*" else "（所有命名空間的全部服務帳號）", via)
            else:
                self.group(name, via)
        elif kind == "ServiceAccount":
            self.sa(s.get("namespace") or "", name, via)


#: 每項在快照裡該有的形狀（值是 None 或型別不對＝當缺，不當 0；複查 A）
def _shape_ok(part: str, v) -> bool:
    if part == "oauth":
        return isinstance(v, dict) and isinstance(v.get("providers"), list)
    if part == "clusterroles":
        return isinstance(v, dict) and isinstance(v.get("high"), dict) and isinstance(v.get("scc_use"), dict)
    if part in ("crb", "rb"):
        return isinstance(v, dict) and isinstance(v.get("items"), list)
    return isinstance(v, list)


def missing_of(inv: dict | None, missing: list[dict] | None) -> dict[str, str]:
    """{缺的項目: 原因}。快照沒有這個鍵（舊快照、或這次沒存）也算缺——跟 operators_of 同一個規矩；
    有鍵但值是 None 或形狀不對也算缺。"""
    inv = inv if isinstance(inv, dict) else {}
    out = {m.get("part"): (m.get("why") or "沒讀到") for m in missing or [] if isinstance(m, dict) and m.get("part") in INV_LABEL}
    for p in INV_PARTS:
        if p in out:
            continue
        if p not in inv:
            out[p] = NOT_READ_YET
        elif not _shape_ok(p, inv[p]):
            out[p] = "快照裡這一項的資料格式不對"
    return out


def _why_missing(miss: dict[str, str], parts: tuple) -> str:
    return "；".join(f"缺{INV_LABEL[p][0]}：{miss[p]}" for p in INV_PARTS if p in parts and p in miss)


def kubeadmin_state(inv: dict, missing: list[dict], removed_on: str | None, note: str | None) -> dict:
    """kubeadmin 還在不在。不讀 Secret（角色刻意不給）。管理員登記的移除證明**不蓋掉** API 看到的跡象：
    - 有證明＋API 看得到其他登入來源 → 「管理員聲明已移除（日期，未經 API 驗證）」
    - 有證明＋API 看不到任何其他登入來源 → 「矛盾：聲明已移除但未見其他登入來源，待確認」
    - 有證明＋登入來源沒讀到 → 聲明，但寫明登入來源沒讀到
    - 沒證明：沒有其他登入來源＝疑似仍在；有＝待確認；沒讀到＝待確認"""
    miss = missing_of(inv, missing)
    oauth = (inv or {}).get("oauth") if "oauth" not in miss else None
    providers = (oauth or {}).get("providers") if isinstance(oauth, dict) else None
    declared = f"管理員聲明已移除（{removed_on}，未經 API 驗證）" if removed_on else ""
    ev = f"依據：{note}" if note else ""
    if removed_on:
        if providers is None:
            return {"state": declared, "why": "；".join(x for x in (ev, "登入來源（oauths）沒讀到，無法對照") if x), "tone": "warn"}
        if not providers:
            return {"state": "矛盾：聲明已移除但未見其他登入來源，待確認",
                    "why": "；".join(x for x in (f"管理員聲明 {removed_on} 已移除", ev, "API 看不到任何其他登入來源，移除 kubeadmin 後應該沒人能登入") if x),
                    "tone": "bad"}
        return {"state": declared, "why": "；".join(x for x in (ev, f"API 看得到 {len(providers)} 個其他登入來源") if x), "tone": "warn",
                "confirmed": True}
    if providers is None:
        return {"state": "待確認", "why": "登入來源（oauths）沒讀到；可請 OCP 管理員出具移除證明後到設定頁登記", "tone": "warn"}
    if not providers:
        return {"state": "疑似仍在", "why": "叢集沒有設定任何其他登入來源（AD／LDAP／htpasswd），只剩 kubeadmin 能登入", "tone": "bad"}
    return {"state": "待確認", "why": "有其他登入來源，但 kubeadmin 是否已刪要看 Secret（唯讀角色刻意不給）；可請 OCP 管理員出具移除證明後到設定頁登記",
            "tone": "warn"}


def kubeadmin_public(ka: dict) -> dict:
    """一般登入者只看「已確認／待確認」這一級（複查 B #8）：疑似仍在、矛盾、證明日期與依據只給管理員。"""
    if ka.get("confirmed"):
        return {"state": "已確認", "why": "管理員已登記移除證明；詳細依據限管理員查看", "tone": ""}
    return {"state": "待確認", "why": "詳細情況限管理員查看", "tone": "warn"}


def _card(rows: list[dict], why: str, with_builtin: bool = False) -> dict:
    """缺依賴＝n、builtin_n 都是 None、rows 不回半套。"""
    if why:
        c = {"n": None, "rows": [], "why": why}
        if with_builtin:
            c["builtin_n"] = None
        return c
    for i, r in enumerate(rows, 1):
        r["__no"] = i
    c = {"n": len(rows), "rows": rows, "why": ""}
    if with_builtin:
        c["builtin_n"] = sum(1 for r in rows if r.get("builtin"))
    return c


def cluster_accounts(inv: dict, missing: list[dict], removed_on: str | None = None, note: str | None = None) -> dict:
    """一座叢集的帳號盤點。每張卡 {"n": 數字或 None, "rows": [...], "why": 缺什麼}；有數字時 n＝len(rows)；
    卡片依賴（CARD_NEEDS）任何一項缺 → n＝None、rows＝[]。"""
    inv = inv if isinstance(inv, dict) else {}
    miss = missing_of(inv, missing)
    have = lambda p: p not in miss  # noqa: E731

    groups_list = inv.get("groups") if have("groups") else None
    gmap = {g["name"]: g["users"] for g in groups_list} if isinstance(groups_list, list) else None
    u2g: dict[str, list[str]] = {}                      # 使用者 → 群組（反向索引，一次建好）
    for gname, mem in (gmap or {}).items():
        for u in mem:
            u2g.setdefault(u, []).append(gname)
    ptype = {p["name"]: p["type"] for p in (inv.get("oauth") or {}).get("providers", [])} if have("oauth") else None
    cr = inv.get("clusterroles") if have("clusterroles") else None
    high = dict((cr or {}).get("high") or {})
    high.setdefault(ADMIN_ROLE, ADMIN_WHY)
    scc_use = (cr or {}).get("scc_use") or {}
    scc_list = inv.get("scc") if have("scc") else None
    hi_scc = {s["name"]: s["flags"] for s in scc_list or [] if s.get("flags")}
    crb = (inv.get("crb") or {}).get("items") if have("crb") else None
    rb = (inv.get("rb") or {}).get("items") if have("rb") else None

    acc = _Acc(gmap)
    for b in crb or []:
        if b["role"] in high:
            for s in b["subjects"]:
                acc.subject(s, f"綁定 {b['role']}（{high[b['role']]}；{b['name']}）")
    for s in scc_list or []:
        if not s.get("flags"):
            continue
        via = f"可用 SCC {s['name']}（{'、'.join(s['flags'])}）"
        for u in s["users"]:
            acc.subject({"kind": "User", "name": u}, via)
        for g in s["groups"]:
            acc.subject({"kind": "Group", "name": g}, via)
    for b in (crb or []) + (rb or []):
        names = scc_use.get(b["role"]) or []
        hit = sorted(hi_scc) if "*" in names else [n for n in names if n in hi_scc]
        if not hit:
            continue
        where = f"命名空間 {b['namespace']}" if b.get("namespace") else "全叢集"
        via = f"可用 SCC {'、'.join(hit)}（經 {b['role']}，{where}，{b['name']}）"
        for s in b["subjects"]:
            if s.get("kind") == "ServiceAccount" and not s.get("namespace"):
                s = {**s, "namespace": b.get("namespace") or ""}
            acc.subject(s, via)

    h_rows = sorted(acc.holders.values(), key=lambda x: (x["builtin"], x["kind"], x["name"]))
    sa_rows = sorted(acc.sas.values(), key=lambda x: (x["builtin"], x["namespace"], x["name"]))
    for r in h_rows + sa_rows:
        r["via_text"] = "；".join(r["via"])
    holders = _card(h_rows, _why_missing(miss, CARD_NEEDS["holders"]), with_builtin=True)
    sas = _card(sa_rows, _why_missing(miss, CARD_NEEDS["priv_sa"]), with_builtin=True)

    # 人員帳號
    h_names = {r["name"] for r in holders["rows"] if r["kind"] == "使用者"} if holders["n"] is not None else None
    hu_rows = []
    for u in (inv.get("users") if have("users") else None) or []:
        srcs = []
        for idn in u.get("identities") or []:
            prov = idn.split(":", 1)[0]
            if ptype is None:
                srcs.append(f"{prov}（類型沒讀到）")
            else:
                srcs.append(f"{prov}（{ptype.get(prov) or '設定裡已沒有這個登入來源'}）")
        g = sorted(u2g.get(u["name"], [])) if gmap is not None else None
        hu_rows.append({"name": u["name"], "full_name": u.get("full_name") or "", "sources": "、".join(sorted(set(srcs))) or "（沒有身分紀錄）",
                        "groups": "、".join(g) if g is not None else "（群組沒讀到）",
                        "high": (u["name"] in h_names) if h_names is not None else None})
    hu_rows.sort(key=lambda x: x["name"])
    humans = _card(hu_rows, _why_missing(miss, CARD_NEEDS["humans"]))
    sub_why = _why_missing(miss, HUMANS_COLS_NEED)
    if holders["n"] is None:                          # 高權限判不出來 → 每列「高權限」欄是 None，要寫為什麼（複查 A）
        sub_why = "；".join(x for x in (sub_why, f"高權限欄無法判定（{holders['why']}）") if x)
    if humans["n"] is not None and sub_why:
        humans["why_partial"] = sub_why

    # 命名空間層（不計入）
    ns_rows = []
    for b in rb or []:
        if b["role"] in high:
            for s in b["subjects"]:
                ns_rows.append({"namespace": b["namespace"], "binding": b["name"], "role": b["role"], "kind": s.get("kind"),
                                "subject": (f"{s.get('namespace')}:" if s.get("kind") == "ServiceAccount" and s.get("namespace") else "")
                                + (s.get("name") or "")})
    ns_high = _card(ns_rows, _why_missing(miss, CARD_NEEDS["ns_high"]))
    return {"humans": humans, "holders": holders, "priv_sa": sas, "ns_high": ns_high,
            "kubeadmin": kubeadmin_state(inv, missing, removed_on, note)}


# ---------------------------------------------------------------- 判讀：已裝 Operator
def operators_of(inv: dict, missing: list[dict]) -> dict:
    miss = missing_of(inv, missing)
    if "subscriptions" in miss or not isinstance((inv or {}).get("subscriptions"), list):
        return {"n": None, "rows": [], "why": _why_missing(miss, ("subscriptions",)) or f"缺{INV_LABEL['subscriptions'][0]}：沒讀到"}
    rows = sorted(inv["subscriptions"], key=lambda x: (x.get("name") or "", x.get("namespace") or ""))
    out = [{**r, "__no": i} for i, r in enumerate(rows, 1)]
    return {"n": len(out), "rows": out, "why": ""}


def search_operators(conn, q: str | None) -> list[dict]:
    """7.3 軟體盤點「搜尋軟體」：叢集已裝 Operator 也查得到（名稱、CSV、頻道部分字，不分大小寫）。只回有讀到的叢集。"""
    import ocp_api as oa
    k = (q or "").strip().lower()
    if not k or not oa.module_enabled(conn):
        return []
    out = []
    for c in oa.subscriptions_view(conn):                # 只取 subscriptions 那一段（複查 A #11）
        for r in c["subs"] or []:
            if not isinstance(r, dict):
                continue
            if any(k in (r.get(f) or "").lower() for f in ("name", "csv", "channel")):
                out.append({"cluster": c["name"], "cia_cluster": c["cia_name"], "status": c["status"], **{f: r.get(f) for f in
                            ("name", "channel", "version", "csv", "catalog", "namespace", "installed", "state")}})
    out.sort(key=lambda x: (x["name"] or "", x["cluster"]))
    return [{**r, "__no": i} for i, r in enumerate(out, 1)]


# ---------------------------------------------------------------- 版本生命週期（EOS）：日期放設定，不寫死
K_EOS = "ocp_eos_dates"
EOS_UNSET, EOS_EXPIRED, EOS_SOON, EOS_OK, EOS_NOVER = "待設定", "已過期", "一年內到期", "有效", "沒收到"
_MINOR = re.compile(r"^(\d+)\.(\d+)")
_EOS_KEY = re.compile(r"^\d{1,2}\.\d{1,3}$")
MAX_EOS_ROWS = 60


def minor_of(version: str | None) -> str:
    """實測叢集版本 4.16.21 → 4.16；取不到回空字串。"""
    m = _MINOR.match((version or "").strip())
    return f"{int(m.group(1))}.{int(m.group(2))}" if m else ""


def eos_settings(conn) -> dict[str, dict]:
    from db import get_setting
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='app_settings'").fetchone():
        return {}                                        # 讀取路徑不建表：沒有設定表＝全部待設定
    try:
        d = json.loads(get_setting(conn, K_EOS, "{}") or "{}")
    except ValueError:  # 設定值不是 JSON＝當作沒設定：每個版本顯示「待設定」（看得到，不會顯示成有效），設定頁重存即修好
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}


def eos_for(version: str | None, settings: dict[str, dict], today: date | None = None) -> dict:
    """叢集版本 → EOS。版本沒收到＝沒收到；設定沒有這個小版＝待設定（不猜）。"""
    mi = minor_of(version)
    if not mi:
        return {"minor": "", "date": "", "source": "", "status": EOS_NOVER, "days": None}
    s = settings.get(mi) or {}
    d = (s.get("date") or "").strip()
    if not d:
        return {"minor": mi, "date": "", "source": "", "status": EOS_UNSET, "days": None}
    try:
        dd = datetime.strptime(d, "%Y-%m-%d").date()
    except ValueError:
        return {"minor": mi, "date": d, "source": s.get("source") or "", "status": EOS_UNSET, "days": None}
    today = today or _today()
    days = (dd - today).days
    st = EOS_EXPIRED if days < 0 else EOS_SOON if days <= 365 else EOS_OK
    return {"minor": mi, "date": d, "source": s.get("source") or "", "status": st, "days": days}


def _today() -> date:
    import quiet_window as qw
    return qw.local_now().date()


def validate_eos(rows) -> dict[str, dict]:
    """設定頁送來的 EOS 表：[{version, date, source}]。日期空白＝刪掉這一列（回到待設定）。"""
    import integration_http as ih
    if not isinstance(rows, list):
        raise ih.ConfigError("EOS 表格式不對")
    if len(rows) > MAX_EOS_ROWS:
        raise ih.ConfigError(f"EOS 表最多 {MAX_EOS_ROWS} 列")
    out: dict[str, dict] = {}
    for i, r in enumerate(rows, 1):
        if not isinstance(r, dict) or set(r) - {"version", "date", "source"}:
            raise ih.ConfigError(f"EOS 表第 {i} 列欄位不對")
        v = r.get("version")
        if not isinstance(v, str) or not _EOS_KEY.match(v.strip()):
            raise ih.ConfigError(f"EOS 表第 {i} 列：版本要寫到小版，例 4.16")
        v = minor_of(v.strip())
        d = r.get("date") or ""
        src = r.get("source") or ""
        if not isinstance(d, str) or not isinstance(src, str):
            raise ih.ConfigError(f"EOS 表 {v}：日期與出處要是文字")
        d, src = d.strip(), src.strip()
        if re.search(r"[\x00-\x1f\x7f]", src) or len(src) > 300:
            raise ih.ConfigError(f"EOS 表 {v}：出處最多 300 字、不可有控制字元")
        if not d:
            continue
        try:
            d = datetime.strptime(d, "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError:
            raise ih.ConfigError(f"EOS 表 {v}：日期格式要是 YYYY-MM-DD") from None
        if not src:
            raise ih.ConfigError(f"EOS 表 {v}：要寫出處（紅帽生命週期頁網址或文件），查不到就留空日期＝待設定")
        if v in out:
            raise ih.ConfigError(f"EOS 表版本 {v} 重複")
        out[v] = {"date": d, "source": src}
    return out


def eos_rows_for_settings(conn, measured_versions: list[str]) -> list[dict]:
    """設定頁的 EOS 表：已設定的＋實測看到但還沒設定的小版（後者日期空白＝待設定），附 EOS 對照表的參考值（只參考、不自動帶入）。"""
    import eos as _eos
    s = eos_settings(conn)
    keys = set(s) | {minor_of(v) for v in measured_versions if minor_of(v)}
    out = []
    for k in sorted(keys, key=lambda x: tuple(int(p) for p in x.split("."))):
        ref = _eos.lookup_os_eos(f"Red Hat CoreOS {k}") or {}
        out.append({"version": k, "date": (s.get(k) or {}).get("date", ""), "source": (s.get(k) or {}).get("source", ""),
                    "in_use": k in {minor_of(v) for v in measured_versions}, "ref_date": str(ref.get("eos_date") or "")[:10],
                    "ref_source": ref.get("source_url") or ""})
    return out


# ---------------------------------------------------------------- 漏斗「API 掌握」
def _short(h: str | None) -> str:
    return (h or "").strip().lower().split(".")[0]


def _cia_key(v) -> str:
    return v.strip().lower() if isinstance(v, str) else ""


def api_seen_index(conn) -> dict | None:
    """漏斗 API 掌握的比對表（只讀節點的 IP／短名，不讀整份盤點；ocp_api.nodes_view 依快照時間快取）。模組沒開回 None。
    - 掌握只看 fresh（啟用、節點清單這次有讀到、沒過期）的叢集；
    - 短名只在分群對得到的叢集裡比（by_cia：啟用且設定好的叢集，分群名去頭尾空白、小寫、空的不收）；
      對不到分群的只認 IP，沒有全域短名的退路（第三輪複查 #7：最保守）。"""
    import ocp_api as oa
    if not oa.module_enabled(conn):
        return None
    view = oa.nodes_view(conn)
    allc = view["clusters"]
    act = [c for c in allc if c["active"]]
    fresh = [c for c in act if c["fresh"]]
    stale = [c for c in act if not c["fresh"]]
    by_cia: dict[str, list[dict]] = {}
    for c in act:
        k = _cia_key(c.get("cia"))
        if k:
            by_cia.setdefault(k, []).append(c)
    return {"ips": frozenset().union(*(c["ips"] for c in fresh)) if fresh else frozenset(),
            "stale_ips": frozenset().union(*(c["ips"] for c in stale)) if stale else frozenset(),
            "by_cia": by_cia,
            "clusters": [{k: c[k] for k in ("name", "cia", "status", "nodes_at", "fresh")} for c in act],
            "stale_clusters": [c["name"] for c in stale], "counts": view["counts"]}


def api_seen(idx: dict, ip: str | None, hostname: str | None, cia_cluster: str | None = None) -> tuple[bool, bool]:
    """回 (掌握, 清單過期)。
    1. IP（同一筆登記多個 IP 任一）對到任一座「新鮮」叢集的節點 → 掌握（全域比對）。
    2. 短主機名只在**分群對得到的叢集**裡比：這台在 CIA／架構頁的分群 → 設定的 cia_name 對到的 API 叢集（同名多座都看）。
    3. 分群對不上任何 API 叢集：只認 IP，短名不比（master-0 這種到處都有的名字不會誤配）。
    4. 沒掌握時標「清單過期」只有兩種：IP 對到過期叢集的節點；或分群對到的叢集裡有一座過期（它的節點現在有哪些不知道）。
       對不到分群、IP 也沒對到的：既不算掌握也不標過期。"""
    import manage_state
    ips = manage_state.ips_of(ip)
    if any(x in idx["ips"] for x in ips):
        return True, False
    short = _short(hostname)
    ip_stale = any(x in idx["stale_ips"] for x in ips)
    key = _cia_key(cia_cluster)
    mapped = idx["by_cia"].get(key) if key else None
    if mapped:
        fresh = [c for c in mapped if c["fresh"]]
        if short and any(short in c["names"] for c in fresh):
            return True, False
        return False, ip_stale or any(not c["fresh"] for c in mapped)
    return False, ip_stale                                   # 對不到分群：只認 IP，不拿短名比（第三輪複查：最保守）
