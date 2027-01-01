#!/usr/bin/env python3
"""放一個「假的 OCP（OpenShift）叢集 API」，讓沒有 OCP 的機器也能測 WEBIT3 的「OCP 叢集 API 唯讀收集」整條路（2.113.0，U86）。

兩座假叢集各開一個 HTTPS 埠（自簽 CA，腳本自己產生），只回唯讀端點：
  /api/v1/nodes、/apis/config.openshift.io/v1/clusterversions/version、/apis/config.openshift.io/v1/clusteroperators，
  2.116.0（U89）起另有叢集層盤點九項：users、groups、oauths/cluster、clusterroles、clusterrolebindings、rolebindings、
  securitycontextconstraints、operators.coreos.com subscriptions、machineconfigpools（清單類都支援 limit／continue 分頁）。
檢查 Authorization: Bearer <權杖>（錯＝401）；**只接受 GET**，其他方法一律 405。不改任何設定、不連任何真的叢集。

示範情境（demo-ocp-a）：kubeadmin 以外還有 LDAP＋htpasswd 登入；cluster-admin 直接給 2 個使用者（demo-alice、demo-bob）＋1 個群組
（demo-ocp-admins，成員 demo-dave、demo-erin）＋1 個服務帳號（demo-backup:backup-sa）；特權 SCC privileged 直接授權給服務帳號
demo-app:legacy-sa；群組 demo-ci-bots 的成員是服務帳號 demo-ci:deployer、經自訂角色 demo-debug-all（pods/* create）
拿到「可進入任何容器」；3 個 Operator。demo-ocp-b：沒有設定任何其他登入來源（kubeadmin 疑似仍在）、1 個 Operator。
--scenario bad：另外 demo-ocp-b 的 users 回 403（測「只收到一半」：缺哪一項、影響哪幾項）。

在 WEBIT3 主機上跑（只綁 127.0.0.1，憑證與權杖放在 --dir，預設 /tmp/fake_ocp_api）：

    python3 fake_ocp_api.py serve                 # 開兩座：demo-ocp-a（16443）、demo-ocp-b（16444），前景執行，Ctrl+C 結束
    python3 fake_ocp_api.py serve --scenario bad  # demo-ocp-b 有 1 台 NotReady、2 個元件異常、升級中
    python3 fake_ocp_api.py info                  # 再印一次要貼到設定頁的值（網址、CA、權杖）

設定頁（系統設定 › 收集 › 外部整合 › OCP 叢集 API）照 info 印出來的填：
  叢集名 demo-ocp-a、API 網址 https://localhost:16443、CA 貼 ca.pem 全文、權杖貼 token_a；demo-ocp-b 同理（16444）。
假資料一律：叢集名 demo-ocp-*、節點名 demo-ocp-*-master-N／worker-N、IP 10.99.80.x／10.99.81.x。
產生憑證優先用 Python 的 cryptography 套件（WEBIT3 的 venv 有）；沒有就改呼叫 openssl。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import secrets
import ssl
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

DEFAULT_DIR = "/tmp/fake_ocp_api"
CLUSTERS = {"demo-ocp-a": 16443, "demo-ocp-b": 16444}
RHCOS = "Red Hat Enterprise Linux CoreOS 416.94.202410211619-0"


# ---------------------------------------------------------------- 假資料
def _node(name: str, ip: str, role: str, ready: bool = True, n: int = 0) -> dict:
    return {"metadata": {"name": name, "labels": {f"node-role.kubernetes.io/{role}": "", "kubernetes.io/os": "linux"}},
            "spec": {},
            "status": {"addresses": [{"type": "InternalIP", "address": ip}, {"type": "Hostname", "address": name}],
                       "conditions": [{"type": "MemoryPressure", "status": "False"}, {"type": "DiskPressure", "status": "False"},
                                      {"type": "Ready", "status": "True" if ready else "Unknown"}],
                       "nodeInfo": {"osImage": RHCOS, "kernelVersion": "5.14.0-427.40.1.el9_4.x86_64", "kubeletVersion": "v1.29.9+5865c5b",
                                    "systemUUID": f"4c4c4544-0000-1000-8000-{n:012d}"},
                       "capacity": {"cpu": "8" if role == "master" else "16", "memory": "32834512Ki" if role == "master" else "65826900Ki"}}}


def dataset(scenario: str) -> dict:
    a = [_node(f"demo-ocp-a-master-{i}", f"10.99.80.{i + 1}", "master", n=i) for i in range(3)] + \
        [_node(f"demo-ocp-a-worker-{i}", f"10.99.80.{i + 11}", "worker", n=10 + i) for i in range(2)]
    bad = scenario == "bad"
    b = [_node(f"demo-ocp-b-master-{i}", f"10.99.81.{i + 1}", "master", n=20 + i) for i in range(3)] + \
        [_node("demo-ocp-b-infra-0", "10.99.81.21", "infra", n=30)] + \
        [_node(f"demo-ocp-b-worker-{i}", f"10.99.81.{i + 11}", "worker", ready=not (bad and i == 1), n=40 + i) for i in range(2)]

    def cv(ver, progressing=False):
        return {"apiVersion": "config.openshift.io/v1", "kind": "ClusterVersion", "metadata": {"name": "version"},
                "status": {"desired": {"version": ver}, "history": [{"state": "Partial" if progressing else "Completed", "version": ver}],
                           "conditions": [{"type": "Available", "status": "True"}, {"type": "Failing", "status": "False"},
                                          {"type": "Progressing", "status": "True" if progressing else "False"}]}}

    def co(names_bad: dict):
        out = []
        for n in ("authentication", "console", "dns", "etcd", "ingress", "kube-apiserver", "monitoring", "network"):
            why = names_bad.get(n)
            out.append({"metadata": {"name": n}, "status": {"conditions": [
                {"type": "Available", "status": "False" if why == "unavailable" else "True"},
                {"type": "Degraded", "status": "True" if why == "degraded" else "False"}]}})
        return {"apiVersion": "config.openshift.io/v1", "kind": "ClusterOperatorList", "items": out}

    a_data = {"nodes": a, "cv": cv("4.16.21"), "co": co({}), **inventory("a")}
    b_data = {"nodes": b, "cv": cv("4.16.23" if bad else "4.16.21", progressing=bad),
              "co": co({"ingress": "degraded", "monitoring": "unavailable"} if bad else {}), **inventory("b")}
    if bad:
        b_data["deny"] = {P["users"]}           # 唯讀角色少給 users：回 403
    return {"demo-ocp-a": a_data, "demo-ocp-b": b_data}


P = {"users": "/apis/user.openshift.io/v1/users", "groups": "/apis/user.openshift.io/v1/groups",
     "oauth": "/apis/config.openshift.io/v1/oauths/cluster",
     "clusterroles": "/apis/rbac.authorization.k8s.io/v1/clusterroles", "crb": "/apis/rbac.authorization.k8s.io/v1/clusterrolebindings",
     "rb": "/apis/rbac.authorization.k8s.io/v1/rolebindings", "scc": "/apis/security.openshift.io/v1/securitycontextconstraints",
     "subs": "/apis/operators.coreos.com/v1alpha1/subscriptions", "mcp": "/apis/machineconfiguration.openshift.io/v1/machineconfigpools"}


def _crb(name, role, subjects, ns=None):
    md = {"name": name, **({"namespace": ns} if ns else {})}
    return {"metadata": md, "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": role}, "subjects": subjects}


def _sub(ns, pkg, channel, csv, source="redhat-operators"):
    return {"metadata": {"name": pkg, "namespace": ns}, "spec": {"name": pkg, "channel": channel, "source": source,
                                                                   "sourceNamespace": "openshift-marketplace"},
            "status": {"installedCSV": csv, "currentCSV": csv, "state": "AtLatestKnown"}}


def _mcp(name, n):
    return {"metadata": {"name": name}, "status": {"machineCount": n, "readyMachineCount": n, "updatedMachineCount": n, "degradedMachineCount": 0,
                                                   "configuration": {"name": f"rendered-{name}-0a1b2c", "source": [
                                                       {"name": f"00-{name}"}, {"name": f"01-{name}-kubelet"}, {"name": f"99-{name}-ssh"}]},
                                                   "conditions": [{"type": "Updated", "status": "True"}, {"type": "Updating", "status": "False"},
                                                                  {"type": "Degraded", "status": "False"}]}}


def inventory(which: str) -> dict:
    """叢集層盤點的假資料（名稱一律 demo-*）。"""
    roles = [
        {"metadata": {"name": "cluster-admin"}, "rules": [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}, {"nonResourceURLs": ["*"], "verbs": ["*"]}]},
        {"metadata": {"name": "admin"}, "rules": [{"apiGroups": [""], "resources": ["pods/exec", "secrets"], "verbs": ["create", "get", "list"]}]},
        {"metadata": {"name": "view"}, "rules": [{"apiGroups": [""], "resources": ["pods", "services"], "verbs": ["get", "list", "watch"]}]},
        {"metadata": {"name": "sudoer"}, "rules": [{"apiGroups": ["", "user.openshift.io"], "resources": ["systemusers"],
                                                   "resourceNames": ["system:admin"], "verbs": ["impersonate"]}]},
        {"metadata": {"name": "system:openshift:scc:privileged"}, "rules": [{"apiGroups": ["security.openshift.io"],
                                                                             "resources": ["securitycontextconstraints"], "resourceNames": ["privileged"], "verbs": ["use"]}]},
    ]
    scc = [
        {"metadata": {"name": "privileged"}, "allowPrivilegedContainer": True, "allowHostNetwork": True, "allowHostPID": True,
         "runAsUser": {"type": "RunAsAny"}, "volumes": ["*"],
         "users": ["system:admin", "system:serviceaccount:openshift-infra:build-controller"] + (["system:serviceaccount:demo-app:legacy-sa"] if which == "a" else []),
         "groups": ["system:cluster-admins", "system:nodes", "system:masters"]},
        {"metadata": {"name": "anyuid"}, "allowPrivilegedContainer": False, "runAsUser": {"type": "RunAsAny"}, "volumes": ["configMap", "secret"],
         "users": [], "groups": ["system:cluster-admins"]},
        {"metadata": {"name": "restricted-v2"}, "allowPrivilegedContainer": False, "runAsUser": {"type": "MustRunAsRange"},
         "volumes": ["configMap", "secret"], "users": [], "groups": []},
    ]
    builtin_crb = [_crb("cluster-admin", "cluster-admin", [{"kind": "Group", "apiGroup": "rbac.authorization.k8s.io", "name": "system:masters"}]),
                   _crb("system:openshift:scc:restricted-v2", "view", [{"kind": "Group", "name": "system:authenticated"}])]
    mcp = [_mcp("master", 3), _mcp("worker", 2 if which == "a" else 3)]
    if which == "b":
        return {"lists": {P["users"]: [], P["groups"]: [], P["clusterroles"]: roles, P["crb"]: builtin_crb,
                          P["rb"]: [], P["scc"]: scc, P["subs"]: [_sub("openshift-gitops-operator", "openshift-gitops-operator", "latest",
                                                                          "openshift-gitops-operator.v1.12.3")], P["mcp"]: mcp},
                "single": {P["oauth"]: {"metadata": {"name": "cluster"}, "spec": {}}}}

    def user(name, full, idp):
        return {"metadata": {"name": name}, "fullName": full, "identities": [f"{idp}:{name}"]}

    users = [user("demo-alice", "Demo Alice", "demo-ldap"), user("demo-bob", "Demo Bob", "demo-ldap"),
             user("demo-carol", "Demo Carol", "local-htpasswd"), user("demo-dave", "Demo Dave", "demo-ldap")]
    groups = [{"metadata": {"name": "demo-ocp-admins", "labels": {"openshift.io/ldap.host": "ldap.example.local"}}, "users": ["demo-dave", "demo-erin"]},
              {"metadata": {"name": "demo-devs"}, "users": ["demo-alice", "demo-carol"]},
              {"metadata": {"name": "demo-ci-bots"}, "users": ["system:serviceaccount:demo-ci:deployer"]}]
    roles = roles + [{"metadata": {"name": "demo-debug-all"}, "rules": [{"apiGroups": [""], "resources": ["pods/*"], "verbs": ["create"]}]}]
    crb = builtin_crb + [
        _crb("demo-cluster-admin-alice", "cluster-admin", [{"kind": "User", "apiGroup": "rbac.authorization.k8s.io", "name": "demo-alice"}]),
        _crb("demo-cluster-admin-bob", "cluster-admin", [{"kind": "User", "apiGroup": "rbac.authorization.k8s.io", "name": "demo-bob"}]),
        _crb("demo-cluster-admins", "cluster-admin", [{"kind": "Group", "apiGroup": "rbac.authorization.k8s.io", "name": "demo-ocp-admins"}]),
        _crb("demo-backup-cluster-admin", "cluster-admin", [{"kind": "ServiceAccount", "name": "backup-sa", "namespace": "demo-backup"}]),
        _crb("demo-view-carol", "view", [{"kind": "User", "apiGroup": "rbac.authorization.k8s.io", "name": "demo-carol"}]),
        _crb("demo-ci-bots-debug", "demo-debug-all", [{"kind": "Group", "apiGroup": "rbac.authorization.k8s.io", "name": "demo-ci-bots"}]),
    ]
    rb = [_crb("demo-app-admin", "admin", [{"kind": "User", "apiGroup": "rbac.authorization.k8s.io", "name": "demo-carol"}], ns="demo-app")]
    subs = [_sub("openshift-operators-redhat", "elasticsearch-operator", "stable-5.8", "elasticsearch-operator.v5.8.1"),
            _sub("openshift-gitops-operator", "openshift-gitops-operator", "latest", "openshift-gitops-operator.v1.12.3"),
            _sub("openshift-operators", "openshift-pipelines-operator-rh", "latest", "openshift-pipelines-operator-rh.v1.15.1")]
    oauth = {"metadata": {"name": "cluster"}, "spec": {"identityProviders": [{"name": "demo-ldap", "type": "LDAP"},
                                                                            {"name": "local-htpasswd", "type": "HTPasswd"}]}}
    return {"lists": {P["users"]: users, P["groups"]: groups, P["clusterroles"]: roles, P["crb"]: crb,
                      P["rb"]: rb, P["scc"]: scc, P["subs"]: subs, P["mcp"]: mcp},
            "single": {P["oauth"]: oauth}}


# ---------------------------------------------------------------- 憑證與權杖
def _make_certs(d: Path) -> None:
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1", "-addext", "basicConstraints=critical,CA:TRUE",
                        "-keyout", str(d / "server.key"), "-out", str(d / "server.pem")], check=True, capture_output=True)
        (d / "ca.pem").write_bytes((d / "server.pem").read_bytes())
        return
    import ipaddress
    now = _dt.datetime.now(_dt.timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fake-ocp-api test CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - _dt.timedelta(days=1))
          .not_valid_after(now + _dt.timedelta(days=30)).add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    san = [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))] + \
          [x509.DNSName(f"api.{c}.example.local") for c in CLUSTERS]
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
            .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - _dt.timedelta(days=1)).not_valid_after(now + _dt.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True).sign(ca_key, hashes.SHA256()))
    (d / "ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    (d / "server.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (d / "server.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                     serialization.NoEncryption()))


def prepare(d: Path) -> dict:
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    if not (d / "server.pem").exists():
        _make_certs(d)
    os.chmod(d / "server.key", 0o600)
    tf = d / "tokens.json"
    if not tf.exists():
        tf.write_text(json.dumps({c: "sha256~fake-" + secrets.token_urlsafe(32) for c in CLUSTERS}), encoding="utf-8")
        os.chmod(tf, 0o600)
    return json.loads(tf.read_text(encoding="utf-8"))


def info(d: Path, bind: str) -> None:
    tokens = prepare(d)
    host = "localhost" if bind in ("127.0.0.1", "localhost") else bind
    print("要貼到 系統設定 › 收集 › 外部整合 › OCP 叢集 API 的值（假資料，只給測試用）：\n")
    for c, port in CLUSTERS.items():
        print(f"  叢集名 {c}\n    API 網址 https://{host}:{port}\n    權杖     {tokens[c]}\n")
    print(f"  CA（兩座都貼同一份，檔案 {d / 'ca.pem'}）：\n")
    print((d / "ca.pem").read_text(encoding="ascii"))


# ---------------------------------------------------------------- 伺服器
def make_handler(cluster: str, token: str, data: dict):
    class H(BaseHTTPRequestHandler):
        server_version = "fake-ocp-api/1.0"

        def log_message(self, fmt, *args):     # 印到標準輸出，看得到 WEBIT3 打了哪些請求（不印權杖）
            sys.stdout.write(f"[{cluster}] {self.command} {self.path.split('?')[0]} → {args[1] if len(args) > 1 else ''}\n")

        def _json(self, code: int, body) -> None:
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _deny(self) -> None:
            self.send_response(405)
            self.send_header("Allow", "GET")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _deny

        def do_GET(self):  # noqa: N802 - http.server 的命名
            if self.headers.get("Authorization") != "Bearer " + token:
                return self._json(401, {"kind": "Status", "status": "Failure", "message": "Unauthorized", "code": 401})
            u = urlsplit(self.path)
            q = parse_qs(u.query)
            if u.path in data.get("deny", ()):
                return self._json(403, {"kind": "Status", "status": "Failure", "reason": "Forbidden", "code": 403})
            lists = {"/api/v1/nodes": data["nodes"], **data.get("lists", {})}
            if u.path in lists:
                items = lists[u.path]
                start = int((q.get("continue") or ["0"])[0] or 0)
                lim = max(1, min(int((q.get("limit") or ["500"])[0] or 500), 500))
                nxt = start + lim
                return self._json(200, {"kind": "List", "apiVersion": "v1", "items": items[start:nxt],
                                        "metadata": {"continue": str(nxt) if nxt < len(items) else ""}})
            if u.path in data.get("single", {}):
                return self._json(200, data["single"][u.path])
            if u.path == "/apis/config.openshift.io/v1/clusterversions/version":
                return self._json(200, data["cv"])
            if u.path == "/apis/config.openshift.io/v1/clusteroperators":
                return self._json(200, data["co"])
            return self._json(404, {"kind": "Status", "status": "Failure", "code": 404})
    return H


def serve(d: Path, bind: str, scenario: str) -> None:
    tokens = prepare(d)
    data = dataset(scenario)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(d / "server.pem"), str(d / "server.key"))
    servers = []
    for c, port in CLUSTERS.items():
        srv = ThreadingHTTPServer((bind, port), make_handler(c, tokens[c], data[c]))
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        servers.append(srv)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    info(d, bind)
    print(f"假 OCP API 已啟動（情境 {scenario}），Ctrl+C 結束。")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        for s in servers:
            s.shutdown()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="假的 OCP 叢集 API（只接受 GET）")
    ap.add_argument("cmd", choices=["serve", "info"])
    ap.add_argument("--dir", default=DEFAULT_DIR, help="憑證與權杖放哪（預設 %(default)s）")
    ap.add_argument("--bind", default="127.0.0.1", help="綁哪個位址（預設 127.0.0.1，只給本機測）")
    ap.add_argument("--scenario", choices=["normal", "bad"], default="normal")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(errors="replace")      # Windows 主控台不是 UTF-8 時不要因為印中文而整支掛掉
    except (AttributeError, ValueError):
        pass  # 不是一般的文字串流（被導到別處）：照原樣印
    d = Path(a.dir)
    if a.cmd == "info":
        info(d, a.bind)
    else:
        serve(d, a.bind, a.scenario)
    return 0


if __name__ == "__main__":
    sys.exit(main())
