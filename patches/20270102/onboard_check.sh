#!/usr/bin/env bash
# 納管事後體檢查詢（全部唯讀：資料庫用唯讀模式開，只有 SELECT，不寫任何檔案）
# 用法：sudo bash onboard_check.sh            （查今天）
#       sudo bash onboard_check.sh 2027-01-02 （查指定日期）
# 內容取自 deliverables/納管事後體檢步驟_2027-01-02.md 的甲1＋甲2，查詢本體一字未改。
set -eu
SVC=/etc/systemd/system/webit3-api.service
DB="$(grep -E '^Environment=.*ASSET_DB_PATH=' "$SVC" | head -1 | sed -E 's/.*ASSET_DB_PATH=//; s/["'"'"' ].*$//')"
RUNAS="$(grep -E '^User=' "$SVC" | head -1 | cut -d= -f2)"
DAY="${1:-$(date +%F)}"
if [ -z "$DB" ] || [ ! -r "$DB" ]; then echo "找不到資料庫路徑，停下回報（沒有做任何事）"; exit 1; fi
echo "版本：$(cat /opt/webit3/app/backend/version.json 2>/dev/null | tr -d '\n' | cut -c1-200)"
echo "服務帳號：${RUNAS:-?}　查詢日期：$DAY"
sudo -u "${RUNAS:-sysinfra}" env DB="$DB" DAY="$DAY" /opt/webit3/venv/bin/python -I -B -X utf8 - <<'PYEOF'
import os, sqlite3
db = sqlite3.connect("file:%s?mode=ro" % os.environ["DB"], uri=True, timeout=10)
db.row_factory = sqlite3.Row
db.execute("PRAGMA query_only=1")
day = os.environ["DAY"]
def has(t):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone() is not None
def q(sql, *a):
    return db.execute(sql, a).fetchall()
H = {}
def host(ip):
    return H.setdefault(ip, {"ok": False, "win": False, "via": set(), "fail": "", "flags": set(), "maybe": set(), "restore": False})
MARKS = [("WEBIT3_LEGACY_REMOVED", "移除舊收集帳號"), ("帳號 UID 已由", "改UID"), ("GID 已由", "改GID"),
         ("主要群組已對齊", "改群組(AIX)"), ("WEBIT3_ROOT_KEY_SET", "佈root金鑰"), ("Match Address", "改sshd(Match)"),
         ("AllowUsers 原本沒有放行", "改sshd(AllowUsers)"), ("pam_access 有啟用", "改pam_access")]
for r in q("SELECT target_ip, platform, trigger, ok, stage, message, output FROM onboard_audit "
           "WHERE substr(created_at,1,10)=? ORDER BY id", day):
    if r["trigger"] == "verify":
        continue
    if r["trigger"] == "revoke":
        host(r["target_ip"])["maybe"].add("今天做過取消納管")
        continue
    h = host(r["target_ip"])
    h["via"].add(r["trigger"])
    if r["platform"] == "windows":
        h["win"] = True
    text = (r["output"] or "") + "\n" + (r["message"] or "")
    for mark, name in MARKS:
        if mark in text:
            h["flags"].add(name)
    if "WEBIT3_UID_KEPT" in text or "沒改成 50100" in text:
        h["maybe"].add("UID沒改成50100")
    if "/restore." in text:
        h["restore"] = True
    if r["ok"] and (r["stage"] in ("execute", "verify") or r["platform"] == "windows"):
        h["ok"] = True
    elif not r["ok"]:
        h["fail"] = r["stage"] or "?"
unify = set()
for r in q("SELECT ip, onboarded, password_unified, fail_stage FROM batch_onboard_result "
           "WHERE substr(created_at,1,10)=? ORDER BY id", day):
    h = host(r["ip"])
    h["via"].add("batch_auto")
    if r["onboarded"]:
        h["ok"] = True
    else:
        h["fail"] = r["fail_stage"] or "?"
    if r["password_unified"]:
        h["flags"].add("改root密碼")
    elif r["fail_stage"] == "unify":
        h["maybe"].add("統一密碼失敗(要確認密碼)")
for ip, h in H.items():
    old = q("SELECT 1 FROM onboard_audit WHERE target_ip=? AND ok=1 AND trigger<>'revoke' AND substr(created_at,1,10)<? LIMIT 1", ip, day)
    old = old or q("SELECT 1 FROM batch_onboard_result WHERE ip=? AND onboarded=1 AND substr(created_at,1,10)<? LIMIT 1", ip, day)
    if old:
        h["maybe"].add("以前納管過(帳號原本就在)")
    if has("collect_account_probe") and q("SELECT 1 FROM collect_account_probe WHERE ip=? AND old_ok=1 LIMIT 1", ip):
        h["maybe"].add("探測時有舊帳號")
    hw = q("SELECT asset_serial, root_key_at, collect_ok, collect_checked_at FROM hardware WHERE ip=?", ip)
    if any((x["root_key_at"] or "").startswith(day) for x in hw):
        h["flags"].add("佈root金鑰")
    elif any(x["root_key_at"] for x in hw):
        h["maybe"].add("以前佈過root金鑰")
    h["collect"] = "收得到" if any(x["collect_ok"] == 1 for x in hw) else ("收不到" if any(x["collect_ok"] == 0 for x in hw) else "沒紀錄")
    h["post"] = "沒紀錄"
    if has("collect_attempt_log"):
        for x in hw:
            p = q("SELECT ok FROM collect_attempt_log WHERE kind='post_onboard' AND target=? AND substr(at,1,10)=? ORDER BY id DESC LIMIT 1", x["asset_serial"], day)
            if p:
                h["post"] = "齊" if p[0]["ok"] else "有缺"
                break
show = os.environ.get("SHOW_IP") == "1"
codes = {ip: "H%03d" % i for i, ip in enumerate(sorted(H), 1)}
done = [ip for ip in sorted(H) if H[ip]["ok"]]
unix = [ip for ip in done if not H[ip]["win"]]
high = [ip for ip in sorted(H) if H[ip]["flags"]]
maybe = [ip for ip in unix if not H[ip]["flags"] and H[ip]["maybe"]]
print("代號 | 納管成功 | 失敗階段 | 確定的高風險 | 可能(要上主機看) | 收集 | 納管後收集 | 紀錄有還原路徑")
for ip in sorted(H):
    h = H[ip]
    print(" | ".join([codes[ip] + (" " + ip if show else ""), "是" if h["ok"] else "否", h["fail"] or "-",
          "、".join(sorted(h["flags"])) or "-", "、".join(sorted(h["maybe"])) or "-", h["collect"], h["post"],
          "有" if h["restore"] else "查不到"]))
print("---- 彙總")
print("今天碰過的位址:", len(H))
print("納管成功:", len(done), "（其中 Windows:", len(done) - len(unix), "）")
print("沒成功:", len(H) - len(done))
print("有確定高風險:", len(high), [codes[i] for i in high])
print("可能高風險:", len(maybe), [codes[i] for i in maybe])
print("資料庫看不出高風險(不等於只新增):", len(unix) - len(maybe) - len([i for i in unix if H[i]["flags"]]))
print("收不到或沒紀錄:", len([i for i in done if H[i]["collect"] != "收得到"]))
if has("onboard_paste_pending"):
    print("發出貼指令但還沒偵測到成功:", q("SELECT COUNT(*) FROM onboard_paste_pending WHERE substr(issued_at,1,10)=? AND state<>'ok'", day)[0][0])
PYEOF
