"""新機上線按 A：工具新版（NB 留言 BTUHY，選單 v1.4.9／主程式 v1.6.25）配合——附加檔、防毒依 EL 版本、規格表 SHA256，
以及 Antigravity 第三輪檢核 12 點（標「三輪 N」）。SSH 全部是假物件（沿用 test_golive_executor 的假主機），假 IP 一律 10.99.x。
"""
import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "APP" / "asset-module" / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import golive_executor as ge  # noqa: E402
import golive_run as gr  # noqa: E402
import golive_toolkit as gt  # noqa: E402
from test_golive_executor import (AV8, AV9, CONF, FCB_P, NOW, SAT_P, SAT_T, FakeHost, _job, _run,  # noqa: E402,F401
                                  _template_db, kit)

G = "/root/golive/"
VG, FCB, SATP, SATT = "LINUX_init_vgcreate_v1.2.sh", "fcb_v2.tgz", "register_satellite_prod.tgz", "register_satellite_uat.tgz"


# ---------------------------------------------------------------- 附加檔（NB 第 1 點）＋三輪 4、9
def test_附加檔都放到同一資料夾_tgz跑完就刪_建VG腳本留著(kit, monkeypatch):
    h = FakeHost()
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is True, res
    for n in (VG, FCB, SATP):
        assert f"put:{n}" in h.order                                  # 都放到 /root/golive
    assert f"put:{SATT}" not in h.order                               # 三輪 4：正式機不拿測試槽
    assert h.modes[G + VG] == "700" and h.modes[G + FCB] == "600" and h.modes[G + SATP] == "600"
    assert G + FCB not in h.files and G + SATP not in h.files         # attach_tmp：跑完照清理清單刪
    assert h.files[G + VG] == b"#!/bin/bash\nvg\n"                    # 三輪 9：建 VG 腳本不含秘密、留著（同選單）
    assert G + FCB in h.timer_cmd and G + SATP in h.timer_cmd         # 也在自動刪除清單
    assert not any("/opt" in c for c in h.inner if not c.startswith(("echo @@HOST", "for f in /opt/", "rm -f -- /opt/")))
    prep = next(c for c in h.inner if c.startswith("[ -L /root/golive ]"))
    assert "fcb*.tgz" in prep


def test_測試機拿測試槽_缺槽不拿另一個環境的(kit, monkeypatch):
    """三輪 4：Satellite／FCB 分正式／測試；測試機沒有測試 FCB 就不送，列警告，不拿正式的。"""
    h = FakeHost()
    res, _, _ = _run(kit, h, monkeypatch, job=_job(env_group="測試"))
    assert res["ok"] is True and f"put:{SATT}" in h.order and f"put:{SATP}" not in h.order
    assert f"put:{FCB}" not in h.order and any("測試環境的FCB" in w.replace(" ", "") for w in res["summary"]["warnings"])
    h2 = FakeHost()
    _run(kit, h2, monkeypatch, job=_job(env_group=""))                # 判不出用正式
    assert f"put:{SATP}" in h2.order and f"put:{SATT}" not in h2.order


def test_建VG腳本不加密_tgz加密(kit):
    assert gt.KINDS["vgcreate"]["encrypt"] is False and not gt.KINDS["vgcreate"].get("attach_tmp")
    for k in ("fcb_prod", "fcb_test", "satellite_prod", "satellite_test", "edr", "av_el8"):
        assert gt.KINDS[k]["encrypt"] and gt.KINDS[k]["attach_tmp"], k
    raw = Path(kit.snap["satellite_prod"]["path"]).read_bytes()
    assert raw.startswith(gt.MAGIC) and b"sat-key-prod" not in raw


# ---------------------------------------------------------------- 三輪 1：腳本一定要在規格表上
def test_腳本不在規格表上一律拒(kit):
    c = kit.conn
    body = b"#!/bin/bash\nnew\n"
    for name in ("golive_check_linux_v1.6.26.sh", "golive_check_linux_v01.6.25.sh", "golive_check_linux_v1.6.25.0.sh"):
        f = gt.upload(c, "main", name, io.BytesIO(body), "boss", NOW)
        with pytest.raises(gt.ToolkitDenied) as e:
            gt.activate(c, f["id"], "boss2", sha256=hashlib.sha256(body).hexdigest(), now=NOW)
        assert e.value.code == "not_published" and "更新規格表" in e.value.message, name
    f = gt.upload(c, "vgcreate", "LINUX_init_vgcreate_v9.9.sh", io.BytesIO(body), "boss", NOW)
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.activate(c, f["id"], "boss2", sha256=hashlib.sha256(body).hexdigest(), now=NOW)
    assert e.value.code == "not_published"


def test_規格表上的檔名_內容不符就不能啟用(kit, monkeypatch):
    monkeypatch.setattr(gt, "PUBLISHED_SHA256", dict(ge.gt.PUBLISHED_SHA256) | {"golive_check_linux_v1.6.25.sh": "1ecb9529faaf0a6b843e873b223414dd5ec01e0a4a08574749531c4c246b4f99"})
    c = kit.conn
    body = b"#!/bin/bash\nnot the published one\n"
    f = gt.upload(c, "main", "golive_check_linux_v1.6.25.sh", io.BytesIO(body), "boss", NOW)
    for typed in (hashlib.sha256(body).hexdigest(), "1ecb9529faaf0a6b843e873b223414dd5ec01e0a4a08574749531c4c246b4f99"):
        with pytest.raises(gt.ToolkitDenied) as e:
            gt.activate(c, f["id"], "boss2", sha256=typed, now=NOW)
        assert e.value.code == "published_mismatch"


def test_規格表是NB留言的三個SHA256():
    assert gt.PUBLISHED_SHA256 == {                                    # 其他測試只用 monkeypatch 換掉（會還原）
        "golive_check_linux_v1.6.25.sh": "1ecb9529faaf0a6b843e873b223414dd5ec01e0a4a08574749531c4c246b4f99",
        "LINUX_init_menu_v1.4.9.sh": "fa0c0d4576298f0783a8c215daf597d7e31f0f47c1b3be7dde0e24258d2d436b",
        "LINUX_init_vgcreate_v1.1.sh": "b118fe2bbdcf3db9b975c5fd497c28767f86028e3db9a708e6bc4140409a5b9a",
    }


def test_附加檔與防毒_仍要雙人加輸入SHA256(kit):
    c = kit.conn
    f = gt.upload(c, "fcb_test", "fcb_v3.tgz", io.BytesIO(b"\x1f\x8bfcb3"), "boss", NOW)
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.activate(c, f["id"], "boss", sha256=hashlib.sha256(b"\x1f\x8bfcb3").hexdigest(), now=NOW)
    assert e.value.code == "same_person"
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.activate(c, f["id"], "boss2", now=NOW)
    assert e.value.code == "need_sha"
    assert gt.activate(c, f["id"], "boss2", sha256=hashlib.sha256(b"\x1f\x8bfcb3").hexdigest(), now=NOW)["status"] == "active"


# ---------------------------------------------------------------- 三輪 2、10：計時器在任何上傳前；prep 先刪殘留再停計時器
def test_計時器在任何上傳前_涵蓋全部會放的檔(kit, monkeypatch):
    h = FakeHost()
    _run(kit, h, monkeypatch, job=_job(options={"edr": True}))
    o = h.order
    assert o.index("timer") < min(i for i, x in enumerate(o) if x.startswith("sftp:"))
    for n in ("golive_site.conf", "edr_install.sh", FCB, SATP, AV9, VG, "LINUX_init_menu_v1.4.8.sh", "/tmp/golive-stage."):
        assert n in h.timer_cmd, n
    sec = int(h.timer_cmd.split("--on-active=")[1].split("s ")[0])
    assert sec >= ge.RUN_TIMEOUT_SEC + ge.CLEAN_MARGIN_SEC


def test_prep先刪殘留敏感檔再停舊計時器(kit, monkeypatch):
    h = FakeHost()
    _run(kit, h, monkeypatch)
    prep = next(c for c in h.inner if c.startswith("[ -L /root/golive ]"))
    i_stop = prep.index("systemctl stop")
    for s in (CONF, "/root/golive/edr_install.sh", "/root/golive/.part-*", "rm -rf -- /tmp/golive-stage.*"):
        assert prep.index(s) < i_stop, s


# ---------------------------------------------------------------- 三輪 3：/opt 複本
def test_opt複本_只刪這次新出現且雜湊相符的(kit, monkeypatch):
    other = b"\x1f\x8b someone else's fcb"
    h = FakeHost(opt={"/opt/fcb.tgz": other, "/opt/register_satellite_old.tgz": SAT_P})   # 原本就有（含一份雜湊跟我們一樣的）
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is True and res["cleaned"] is True
    assert h.opt["/opt/fcb.tgz"] == other                              # 原本就有：不動
    assert "/opt/register_satellite_old.tgz" in h.opt                 # 原本就有（雜湊相同也不動）
    assert "/opt/" + FCB not in h.opt and "/opt/" + SATP not in h.opt  # 這次新出現、雜湊相符：刪
    assert set(h.opt_removed) == {"/opt/" + FCB, "/opt/" + SATP}


def test_opt複本刪不掉_算沒清乾淨_列警告(kit, monkeypatch):
    h = FakeHost(opt_rm_fail=True)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["cleaned"] is False and any("/opt" in w for w in res["summary"]["warnings"])


def test_執行前讀不到opt_不刪_照實列(kit, monkeypatch):
    h = FakeHost(opt_snapshot_fail=True)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["cleaned"] is False and h.opt_removed == []


# ---------------------------------------------------------------- 三輪 5：舊種類遷移
def test_舊種類av與fcb_遷移_不會讓畫面壞掉(kit):
    c = kit.conn
    root = gt.toolkit_root()
    for i, (kind, name, status) in enumerate((("av", "Agent-PGPCore-1.el8.x86_64.rpm", "pending"),
                                              ("av", "Agent-PGPCore-1.x86_64.rpm", "active"),
                                              ("fcb", "fcb_old.tgz", "active"), ("satellite", "register_satellite.tgz", "retired"))):
        cur = c.execute("INSERT INTO golive_toolkit_file (kind, filename, sha256, size, encrypted, status, uploaded_by, uploaded_at) "
                        "VALUES (?,?,?,?,1,?,'old','2026-12-01 00:00:00')", (kind, name, "a" * 64, 3, status))
        stored = f"{cur.lastrowid:06d}_{kind}.bin"
        (root / stored).write_bytes(b"secret-cipher")
        c.execute("UPDATE golive_toolkit_file SET stored = ? WHERE id = ?", (stored, cur.lastrowid))
    c.commit()
    st = gt.state(c)                                                    # 不可 KeyError
    rows = {r["filename"]: dict(r) for r in c.execute("SELECT * FROM golive_toolkit_file WHERE uploaded_by = 'old'")}
    assert rows["Agent-PGPCore-1.el8.x86_64.rpm"]["kind"] == "av_el8"
    for n in ("Agent-PGPCore-1.x86_64.rpm", "fcb_old.tgz", "register_satellite.tgz"):
        assert rows[n]["status"] in ("retired", "discarded") and rows[n]["stored"] is None, n
    left = [p for p in root.iterdir() if p.is_file() and p.read_bytes() == b"secret-cipher"]
    assert len(left) == 1 and left[0].name == rows["Agent-PGPCore-1.el8.x86_64.rpm"]["stored"]   # 只剩改名成 av_el8 的那份
    assert any(a["action"] == "toolkit_migrate" for a in gr.list_audit(c))
    assert json.dumps(st, ensure_ascii=False)
    assert gt.public({"id": 1, "kind": "zzz", "filename": "x", "sha256": "a" * 64, "size": 1, "status": "retired",
                      "encrypted": 0, "uploaded_by": "a", "uploaded_at": "t"})["label"].startswith("舊種類")


# ---------------------------------------------------------------- 三輪 6：工具輸出
def test_工具輸出_敏感行略去_最多2KB():
    t = "ok line\nsubscription-manager register --activationkey=AK-SECRET-1 --org=X\nBEGIN RSA PRIVATE KEY\n" + "x" * 5000
    out = ge._tail(t, 99999)
    assert "AK-SECRET-1" not in out and "PRIVATE KEY" not in out and len(out) <= ge.TAIL_MAX


def test_工具異常時_錯誤訊息不含啟用碼(kit, monkeypatch):
    class H(FakeHost):
        pass
    h = H(exit=20)
    orig = __import__("test_golive_executor").FakeSess._do

    def do(self, c, keep):
        r = orig(self, c, keep)
        if c.startswith("systemd-run --unit golive-a-"):
            return ge.RunResult(20, b"registering...\nactivationkey=AK-SECRET-9\n" + b"y" * 4000, b"")
        return r
    monkeypatch.setattr(__import__("test_golive_executor").FakeSess, "_do", do)
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is False and "AK-SECRET-9" not in json.dumps(res, ensure_ascii=False, default=str)
    assert len(res["error"]) < 2500


# ---------------------------------------------------------------- 三輪 7、8：檔名與檔頭
@pytest.mark.parametrize("kind,name,ok", [("av_el8", "Agent-PGPCore-3.1-1.el8.x86_64.rpm", True),
                                          ("av_el10", "Agent-PGPCore-3.1-1.el10.x86_64.rpm", True),
                                          ("av_el10", "Agent-PGPCore-3.1-1.el8.x86_64.rpm", False),
                                          ("av_el10", "Agent-PGPCore-1.el8.el10.x86_64.rpm", False),
                                          ("av_el8", "Agent-PGPCore-3.1-1.el8.aarch64.rpm", False),
                                          ("av_el8", "Agent-PGPCore-3.1-1.el8.x86_64.rpm.tgz", False),
                                          ("fcb_prod", "fcb_v2.tgz", True), ("fcb_prod", "fcb.sh.tgz", False),
                                          ("fcb_prod", "fcb..tgz", False), ("fcb_prod", "fcb.tar.gz", False),
                                          ("satellite_test", "register_satellite_uat.tgz", True),
                                          ("satellite_test", "register_satellite.x.tgz", False)])
def test_檔名白名單(kind, name, ok):
    assert bool(gt.KINDS[kind]["name_re"].match(name)) is ok


@pytest.mark.parametrize("kind,name,data", [("av_el8", AV8, b"not an rpm"), ("fcb_prod", "fcb_v9.tgz", b"PK\x03\x04zip"),
                                            ("satellite_prod", "register_satellite_x.tgz", b"plain text"),
                                            ("vgcreate", "LINUX_init_vgcreate_v1.3.sh", b"echo no shebang\n")])
def test_檔頭不對就拒收(kit, kind, name, data):
    with pytest.raises(gt.ToolkitDenied) as e:
        gt.upload(kit.conn, kind, name, io.BytesIO(data), "boss", NOW)
    assert e.value.code in ("bad_magic", "bad_script")


# ---------------------------------------------------------------- 三輪 11：殘留清單與派送紀錄
def test_派送紀錄有每個檔名與SHA256前12碼(kit, monkeypatch):
    res, _, _ = _run(kit, FakeHost(), monkeypatch)
    sent = {x["name"]: x["sha256_12"] for x in res["summary"]["toolkit"]["sent"]}
    assert sent[SATP] == hashlib.sha256(SAT_P).hexdigest()[:12] and AV9 in sent and FCB in sent and "prod.conf" in sent


def test_清理失敗_警告列出全部可能殘留的敏感檔(kit, monkeypatch):
    def hook(h):
        h.connect_error = ConnectionRefusedError("refused")
        return "closed"
    monkeypatch.setattr(ge, "RECONNECT_LOGIN_MAX", 2)
    res, _, _ = _run(kit, FakeHost(run_hook=hook), monkeypatch)
    w = " ".join(res["summary"]["warnings"])
    for n in (CONF, SATP, FCB, AV9, "/tmp/golive-stage.", "/opt/register_satellite*.tgz"):
        assert n in w, n


# ---------------------------------------------------------------- 三輪 12：只驗這台要用的、沒送防毒一定有警告
def test_不相干EL的防毒壞了_不連坐(kit, monkeypatch):
    Path(kit.snap["av_el8"]["path"]).write_bytes(b"corrupted")
    res, _, _ = _run(kit, FakeHost(), monkeypatch)                      # EL9 主機
    assert res["ok"] is True
    res8, _, _ = _run(kit, FakeHost(osrel={"ID": "rhel", "VERSION_ID": "8.10"}), monkeypatch)
    assert res8["ok"] is False and res8["error_kind"] == "toolkit"


def test_非RHEL或沒有防毒_一定列警告(kit, monkeypatch):
    res, _, _ = _run(kit, FakeHost(osrel={"ID": "ubuntu", "VERSION_ID": "22.04"}), monkeypatch)
    assert res["ok"] is True and any("不是 RHEL" in w for w in res["summary"]["warnings"])
    snap = {k: v for k, v in kit.snap.items() if not k.startswith("av_")}
    monkeypatch.setattr(ge, "_CONNECT", __import__("test_golive_executor")._connector(FakeHost()))
    r = ge.real_executor(_job(), {"password": "x-pw-123"}, lambda p: None, toolkit=snap, cfg=kit.cfg)
    assert any("沒有啟用任何防毒" in w for w in r["summary"]["warnings"])


def test_沒有相符EL的防毒_不送_列警告_不拒跑(kit, monkeypatch):
    h = FakeHost(osrel={"ID": "rhel", "VERSION_ID": "10.0", "PRETTY_NAME": "RHEL 10"})
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is True and not any(n.startswith("put:Agent-PGPCore") for n in h.order)
    assert any("EL10" in w and "防毒" in w for w in res["summary"]["warnings"])


def test_防毒只送相符EL的那支(kit, monkeypatch):
    h = FakeHost(osrel={"ID": "rhel", "VERSION_ID": "8.10", "PRETTY_NAME": "RHEL 8.10"})
    res, _, _ = _run(kit, h, monkeypatch)
    assert res["ok"] is True and f"put:{AV8}" in h.order and f"put:{AV9}" not in h.order
    assert G + AV8 not in h.files


def test_新版號檔名都收():
    assert gt.KINDS["menu"]["name_re"].match("LINUX_init_menu_v1.4.9.sh")
    assert gt.KINDS["main"]["name_re"].match("golive_check_linux_v1.6.25.sh")
    assert gt.KINDS["vgcreate"]["name_re"].match("LINUX_init_vgcreate_v1.1.sh")


def test_KNOWN寫明v149的api尚未真機驗():
    assert "v1.4.9 的 --api 尚未在真機驗" in ge.__doc__
