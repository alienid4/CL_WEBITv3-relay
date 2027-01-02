"""Q91：端點權限分級登記簿（誰能呼叫哪一支）。

三級：viewer 只能看 < user 一般 < admin 管理員（auth.LEVELS）。
**所有**判定集中在這一份，api.py 掛路由時依這裡替每支端點加一道 `require_level(...)` 依賴。
這樣新增端點時只要在這裡登記一次；忘了登記的非 GET 端點：
  · 執行期一律當 admin 才能呼叫（fail-closed），
  · tests/asset_module/test_auth_coverage.py 會直接紅燈，逼你做一次明確的決定。

規則：
  · GET：預設 viewer 就能看。例外 → ADMIN_READ（設定、金鑰、操作紀錄、備份、檔案傳送…）。
  · 匯出／下載（回應是檔案的端點，含 POST 版）→ EXPORT_LEVEL：**viewer 一律不能匯出**；
    大量匯出或含帳號資料 → admin，其餘 → user。
  · 非 GET：必須明確列在 ADMIN_WRITE／USER_WRITE／VIEWER_WRITE 其中一份。
    VIEWER_WRITE ＝「用 POST 但其實唯讀」的查詢，與「只動自己偏好」的寫入。
  · 登入停用（auth_disabled）時假 session 的 role 是 admin，所以**既有功能照舊全開**；
    唯一的例外是各模組自己 fail-closed 的閘門（檔案傳送、Aria、WhatsUp：登入停用就拒絕）。

跟舊判定的對應：原本零散的 `_can_edit_nav`（帳號名＝admin）、傳送／整合模組的 is_admin，
現在都改成讀同一個 users.role，所以「帶 admin 閘門的端點」在這裡一律登記為 ADMIN。
"""
from __future__ import annotations

VIEWER, USER, ADMIN = "viewer", "user", "admin"

# ---- 不掛等級依賴的端點：自己有別的驗證，或刻意公開（跟 test_auth_coverage.PUBLIC 同步）----
PUBLIC_ROUTES = frozenset({
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/version"),
    ("GET", "/api/onboard/fetch/{token}"),     # 憑一次性權杖下載納管腳本
})
#: push agent 用 X-Agent-Key（機器對機器）驗證，不是人的 session。
AGENT_ROUTES = frozenset({
    ("POST", "/api/agent/facts"),
})

# ---- GET 中需要 admin 才能看的（設定、金鑰、操作紀錄、備份、對外整合…）----
ADMIN_READ_EXACT = frozenset({
    "/api/activity", "/api/activity/summary", "/api/v2/usage", "/api/v2/usage/user", "/api/credentials", "/api/collector-key", "/api/export-key",
    "/api/accounts/collect-config", "/api/diagnostics", "/api/cmdb/pull",
    "/api/access/users", "/api/access/export-log", "/api/access/level-audit", "/api/quiet-window/export",
    "/api/issues/auto-close/preview",   # 系統預計自動關閉的「異常消失」清單（預覽模式），admin 才能看
    "/api/machine-state/compare",   # 整台狀態聚合上線前評估（逐台變動清單），admin 才能看
    "/api/v2/hosts/duplicates/releases",   # 重複登記釋放紀錄（含可還原清單），admin 才能看
    "/api/v2/nav-layout/backups",          # 2.x 選單備份（含誰改的、完整版面），admin 才能看（審查 P3）
    "/api/onboard/managed/export-rows",    # 6.1 已納管匯出欄位（同 /api/onboard/managed/export，含納管帳號名稱），admin 才能看
    "/api/integrations/ocp",               # 2.113.0 OCP 叢集 API 設定（叢集網址、CA、權杖到期日、設定稽核；權杖本身永不回傳），admin 才能看
})
# 對外整合（/api/integrations/*）的 GET 同理維持「登入即可看」（密碼一律遮罩）；設定與執行才限 admin。
# 通知／排程類設定（digest／eos-notify／vuln-notify／collect dispatch／Windows 設定）的 GET 維持「登入即可看」
# （既有行為：一般帳號的設定頁要顯示目前值；寫入才限 admin）。
# 整份帳號清冊的 JSON 讀取：只能看的帳號不能讀（Q91 M4）。要看數量請用摘要端點（/api/accounts/coverage、/api/account-audit/status…）。
# 超過門檻列數會寫 export_log（api.py _bulk_json_middleware）。
USER_READ_EXACT = frozenset({
    "/api/accounts", "/api/accounts/findings", "/api/accounts/hosts", "/api/accounts/sudo-rules",
    "/api/accounts/by-username", "/api/accounts/inventoried-hosts",
    "/api/number-proof/diff",     # W221-007 完整差異清單（逐台主機名／IP），一般帳號以上才能讀
})
ADMIN_READ_PREFIX = (
    "/api/admin/", "/api/backup/", "/api/transfer/", "/api/patch/blob",
)

# ---- 匯出／下載：(方法, 路徑) → 最低等級（viewer 一律不可）----
_ADMIN_EXPORTS = [
    ("GET", "/api/contacts/roster/template"),     # 值班電話名冊範本（只有管理員）
    # 帳號資料
    ("GET", "/api/accounts/by-username/export"), ("GET", "/api/accounts/export"), ("GET", "/api/accounts/findings/export"),
    ("GET", "/api/accounts/inventoried-hosts/export"), ("GET", "/api/accounts/matrix/export"),
    ("GET", "/api/inventory/{kind}/hosts/export"),
    # 整庫／大量
    ("GET", "/api/backup/dump"), ("GET", "/api/export"), ("GET", "/api/import/{source}/export/dump"),
    ("GET", "/api/import/{source}/export/excel"), ("GET", "/api/import/{source}/export/original"),
    ("GET", "/api/reports/hardware-master/export"), ("GET", "/api/reports/host-sources/export"),
    ("GET", "/api/monthly-report/export"), ("GET", "/api/v2/machine/export.xlsx"), ("GET", "/api/relocation/export"),
    ("GET", "/api/onboard/managed/export"), ("GET", "/api/onboard/batch-auto/export"),
    ("GET", "/api/onboard/failures/export"), ("GET", "/api/stats/onboard-matrix/export"),
    ("GET", "/api/v2/onboard/lists/{kind}/export"),
    ("GET", "/api/measured-mismatch/export"), ("GET", "/api/measured-mismatch/cia-report"),
    ("GET", "/api/existence/cia-pending/export"), ("GET", "/api/cia-pending/export"),
    ("GET", "/api/config-audit/export"), ("GET", "/api/system/collect-log/export"),
    ("GET", "/api/segments/export"), ("GET", "/api/connections/suggest-segments"),
    ("GET", "/api/v2/nmon/raw"), ("GET", "/api/san/archive/{archive_id}/text"),
    # 納管腳本／部署工具、選單設定
    ("GET", "/api/onboard/bundle/download"), ("GET", "/api/scripts/{name}/download"),
    # 經 _xlsx_response／rack_inventory 這類 helper 回檔案的（靜態掃 Content-Disposition 看不到，2.014.3 獨立審查補登）
    ("GET", "/api/account-audit/export"), ("GET", "/api/account-audit/template"),
    ("GET", "/api/rack-diagram/export.xlsx"), ("GET", "/api/rack-diagram/imports/{iid}/cia-fix.xlsx"),
    ("GET", "/api/rack-audits/{audit_id}/report.xlsx"),
    ("GET", "/api/nav-layout/export"), ("GET", "/api/v2/nav-layout/export"),
    ("POST", "/api/certs/export-identified"),     # 憑證管理含人名匯出（管理員＋用途＋稽核）
    ("GET", "/api/certs/probe-list.txt"),         # 憑證探測清單（給中繼 PC 的探測腳本；管理員）
]
_USER_EXPORTS = [
    ("GET", "/api/blast/impact/csv"), ("GET", "/api/blast/snapshot/{snapshot_id}/csv"),
    ("GET", "/api/racks/position/pending-cia.xlsx"), ("GET", "/api/racks/field-edits.xlsx"),
    ("GET", "/api/segments/export-template"), ("GET", "/api/import/dynassets/export-template"),
    ("GET", "/api/import/{source}/export-template"), ("GET", "/api/reports/system-category/template"),
    ("GET", "/api/assets/{asset_serial}/provision-attachment-file"), ("GET", "/api/documents/{doc_id}/download"),
    ("GET", "/api/normalize/pending/export"), ("GET", "/api/reports/scan-gaps/export"),
    ("GET", "/api/incidents/{eid}/export.csv"), ("GET", "/api/v2/incident/{eid}/contacts.csv"),
    ("GET", "/api/v2/inv/{kind}/tasks/{tid}/report.xlsx"), ("GET", "/api/tools/alive-check/runs/{run_id}/export"),
    ("GET", "/api/eos/export"), ("POST", "/api/nav-layout/mapping.xlsx"),
    ("GET", "/api/changes/export.xlsx"),          # 1.2 每日異動：整份日報（2.065.3）
    # 畫面表格匯出（前端把「目前畫面那幾列」丟來轉 xlsx）：端點內另有「大量／含帳號欄位 → admin」的判斷
    ("POST", "/api/export/table-xlsx"),
]
EXPORT_LEVEL: dict[tuple[str, str], str] = {
    **{k: ADMIN for k in _ADMIN_EXPORTS},
    **{k: USER for k in _USER_EXPORTS},
}

# ---- 非 GET（會改東西／觸發動作）----
def _routes(method: str, *paths: str) -> set[tuple[str, str]]:
    return {(method, p) for p in paths}


ADMIN_WRITE: frozenset[tuple[str, str]] = frozenset(
    # 帳號資料／收集身分／金鑰
    _routes("PUT", "/api/v2/usage/settings")   # U68 使用概況排除帳號
    | _routes("POST", "/api/account-audit/import", "/api/accounts/collect", "/api/ad/import",
            "/api/collect-account/migration/probe", "/api/collect-account/migration/revert",
            "/api/collect-account/migration/switch", "/api/collector-key/import", "/api/export-key/generate")
    | _routes("PUT", "/api/accounts/collect-config", "/api/accounts/exclude", "/api/export-key/encryption",
              "/api/export-key/recipient")
    # 匯入
    | _routes("POST", "/api/business-systems/import", "/api/business-systems/import-class", "/api/segments/import",
              "/api/documents/import", "/api/import/dump/preview", "/api/import/dynassets", "/api/import/excel",
              "/api/import/excel/preview", "/api/import/excel/confirm",
              "/api/import/rvtools", "/api/normalize/pending/import", "/api/reports/system-category/import",
              "/api/contracts/import", "/api/contracts/preview", "/api/rack-diagram/import",
              "/api/contacts/roster/preview", "/api/contacts/roster/import",
              "/api/racks/excel-import/preview", "/api/racks/excel-import/apply", "/api/relocation/import",
              "/api/san/import", "/api/assets/scan/import", "/api/classify/seed")
    | _routes("PUT", "/api/import/field-mapping", "/api/night/settings", "/api/housekeeping/night")   # 目錄清理夜間自動開關（2.046.0，R19）
    # 手動建資產、探索、收集／掃描觸發
    | _routes("POST", "/api/assets/manual", "/api/assets/scan/discover", "/api/host-spec/collect",
              "/api/host-spec/reparse", "/api/host-spec/rebuild-collect", "/api/host-schedule/collect",
              "/api/san/collect", "/api/san/reparse", "/api/services/collect", "/api/software/collect",
              "/api/hmc/collect", "/api/flash/collect", "/api/config-audit/collect", "/api/config-audit/import", "/api/drift/recheck",
              "/api/manage-state/collect", "/api/manage-state/refresh", "/api/scan/run", "/api/scan/scope/apply",
              "/api/collect/agent-package", "/api/collect/dispatch", "/api/collect/dispatch/{run_id}/mark-interrupted",
              "/api/collect/dispatch/{run_id}/stop", "/api/connections", "/api/connections/batch-segments",
              "/api/connections/{connection_id}/test", "/api/vcenter-autoimport/run",
              "/api/health-check/baseline/run", "/api/health-check/run", "/api/system/collector-selfheal",
              "/api/tools/ssh-probe", "/api/housekeeping/scan", "/api/ci/rebuild", "/api/san/schedule/resume", "/api/hmc/schedule/resume",
              "/api/scan-shells/apply", "/api/scan-shells/restore/{audit_id}")
    | _routes("PUT", "/api/blast/observed-collect", "/api/ci/schedule", "/api/collect/dispatch/gap",
              "/api/collect/dispatch/settings", "/api/collect/dispatch/weekly", "/api/connections/{connection_id}",
              "/api/scan/schedule", "/api/san/schedule", "/api/hmc/schedule", "/api/scan/scope", "/api/scan/scope/policy", "/api/vcenter-autoimport",
              "/api/config-audit/windows-settings")
    | _routes("DELETE", "/api/connections/{connection_id}")
    | _routes("PATCH", "/api/connections/{connection_id}/enabled", "/api/connections/{connection_id}/scan-time")
    # 納管、憑證、自動納管
    | _routes("POST", "/api/onboard", "/api/onboard/windows", "/api/onboard/windows/revoke", "/api/onboard/revoke",
              "/api/onboard/verify", "/api/onboard/precheck", "/api/onboard/batch-auto",
              "/api/onboard/batch-auto/preview", "/api/onboard/batch-probe", "/api/onboard/paste/issue",
              "/api/onboard/preview",     # U45 ②（2.100.0）：單台納管確認前的預覽（腳本全文、憑證範圍）
              "/api/onboard/post-collect-batch", "/api/onboard/post-collect-queue/cancel",
              "/api/onboard/post-collect-queue/requeue-lost", "/api/onboard/post-collect/{asset_serial}",
              "/api/onboard-exempt", "/api/onboard-exempt/remove", "/api/agent/stage",
              "/api/auto-onboard/run", "/api/auto-onboard/segments",
              "/api/credentials", "/api/credentials/{name}/test")
    | _routes("PUT", "/api/credentials/{name}",
              "/api/onboard/root-key-policy")   # E8（U44）：佈 root 收集金鑰總開關，預設開（維持現狀）、關掉要填理由、改了留稽核
    | _routes("DELETE", "/api/credentials/{name}", "/api/auto-onboard/segments/{seg_id}")
    | _routes("PATCH", "/api/auto-onboard/enabled", "/api/auto-onboard/segments/{seg_id}/enabled")
    # 設定、重設、備份還原、功能開關、選單編輯器
    | _routes("PUT", "/api/admin/raw-mask", "/api/admin/auth-disabled", "/api/admin/write-guard", "/api/backup/offsite", "/api/backup/retention", "/api/digest/settings",
              "/api/eos-notify/settings", "/api/vuln-notify/settings", "/api/teams-notify/settings", "/api/teams-notify/webhook", "/api/teams-notify/disk-alert/settings", "/api/risk/settings", "/api/v2/san-impact/settings", "/api/expiry/settings", "/api/data-fix/required",
              "/api/feature-flags/{module_key}", "/api/nav-layout", "/api/v2/nav-layout", "/api/model-specs", "/api/model-vendors",
              "/api/patch/blob/{key}", "/api/transfer/settings", "/api/integrations/vrops",
              "/api/integrations/whatsup", "/api/integrations/ad", "/api/integrations/vrops/dailycheck", "/api/integrations/ocp", "/api/count-bridge/override", "/api/access/users/{username}/level",
              "/api/quiet-window")
    | _routes("POST", "/api/quiet-window/pending/{entry}/reset")
    | _routes("POST", "/api/v2/incident-report/upload")   # 事故檢查報告上傳（2026-12-05）：含主機指令原文，管理員
    | _routes("DELETE", "/api/v2/incident-report/{rid}")
    | _routes("POST", "/api/health-check/exceptions")   # 健檢已知例外登記／撤銷（U12）：管理員，留稽核
    | _routes("DELETE", "/api/health-check/exceptions/{xid}")
    | _routes("POST", "/api/issues/auto-close/apply", "/api/issues/{issue_id}/restore-auto-close")   # 套用預覽清單／還原自動關閉：改寫正式資料，admin
    | _routes("POST", "/api/access/users", "/api/admin/reset-inventory", "/api/backup/restore", "/api/backup/run",
              "/api/nav-layout/apply-default", "/api/nav-layout/import", "/api/nav-layout/restore", "/api/v2/nav-layout/reset",
              "/api/v2/nav-layout/import", "/api/v2/nav-layout/restore",
              "/api/digest/test-mail", "/api/teams-notify/test", "/api/teams-notify/test-live", "/api/teams-notify/disk-alert/sample", "/api/teams-notify/log/{delivery_id}/retry", "/api/eos-notify/run", "/api/vuln-notify/preview", "/api/vuln-notify/run",
              "/api/vulns/import", "/api/integrations/vrops/run", "/api/integrations/vrops/test",
              "/api/integrations/whatsup/poll", "/api/integrations/whatsup/test",
              "/api/integrations/ad/run", "/api/integrations/ad/test", "/api/integrations/vrops/dailycheck/run",
              "/api/integrations/ocp/run", "/api/integrations/ocp/test",
              "/api/storage/devices", "/api/storage/devices/{device_id}/test", "/api/storage/devices/{device_id}/collect",
              "/api/storage/devices/{device_id}/health-check",
              "/api/certs/import/preview", "/api/certs/import/apply",
              "/api/certs/mount-types/add", "/api/certs/mount-types/set-active", "/api/certs/mount-types/remove")
    | _routes("PUT", "/api/storage/devices/{device_id}")
    | _routes("DELETE", "/api/storage/devices/{device_id}")
    | _routes("PUT", "/api/night/alerts/settings", "/api/certs/settings", "/api/v2/capacity/config", "/api/v2/capacity/mappings", "/api/v2/capacity/mappings/{map_id}/end")
    # 交易日情境標記：只有管理員群組可以新增、修訂、作廢、連結事件（USER／viewer 唯讀）；路由內另有一道管理員與登入停用檢查
    | _routes("POST", "/api/v2/capacity/markers", "/api/v2/capacity/markers/{marker_id}/revise", "/api/v2/capacity/markers/{marker_id}/void")
    | _routes("PUT", "/api/v2/capacity/markers/{marker_id}", "/api/v2/capacity/markers/{marker_id}/events")
    # 日摘要封存：人工封存、保存期限、清理預覽與清理只有管理員（路由內另有管理員與登入停用 fail-closed 檢查）
    | _routes("POST", "/api/v2/capacity/archive/run", "/api/v2/capacity/archive/purge/preview", "/api/v2/capacity/archive/purge",
              "/api/v2/capacity/archive-citations", "/api/v2/capacity/archive-citations/{cid}/revise", "/api/v2/capacity/archive-citations/{cid}/void")
    | _routes("PUT", "/api/v2/capacity/archive/settings")
    # 中繼匯入：設定與立即匯入只有管理員（路由內另有管理員與登入停用 fail-closed 檢查）；GET 紀錄與鮮度燈登入即可看
    | _routes("PUT", "/api/v2/relay-import/settings")
    | _routes("POST", "/api/v2/relay-import/run")
    | _routes("POST", "/api/v2/relay-import/unity/accept-empty")   # Unity 接受空快照（管理員，只生效一次）
    | _routes("DELETE", "/api/patch/blob/{key}", "/api/teams-notify/webhook")
    # 檔案傳送模組（本身另有 fail-closed 閘門：登入停用時一律拒絕）
    | _routes("POST", "/api/transfer/commands", "/api/transfer/jobs", "/api/transfer/jobs/{job_id}/retry-failed",
              "/api/transfer/jobs/{job_id}/reverify", "/api/transfer/jobs/{job_id}/stop", "/api/transfer/library",
              "/api/transfer/preflight", "/api/transfer/pull", "/api/transfer/audit-digest")
    | _routes("DELETE", "/api/transfer/library/{file_id}")
    # 機櫃：原本就是「限管理員」（_can_edit_nav）的寫入，維持
    | _routes("POST", "/api/racks/diff/{item_id}/act", "/api/racks/diff/batch-preview", "/api/racks/diff/batch-apply")  # 2.043.17 差異待辦結案（管理員）
    | _routes("PUT", "/api/racks/merge-confirm")  # 2.043.15 合櫃台數變動由管理員確認
    | _routes("PUT", "/api/racks/name-map")      # 2.043.13 同一實體櫃合一的對照（管理員）
    | _routes("PUT", "/api/racks/position", "/api/racks/position/bulk", "/api/racks/state/bulk",
              "/api/racks/reservations/{rid}/cancel", "/api/racks/field-edit", "/api/racks/position/move",
              "/api/rack-audits/{audit_id}/rack")
    | _routes("POST", "/api/racks/reservations", "/api/racks/add-device", "/api/racks/overlaps/decide",
              "/api/racks/overlaps/{decision_id}/undo", "/api/racks/position/moves/{move_id}/undo",
              "/api/ip-relations/review", "/api/ip-relations/{review_id}/undo",
              "/api/ip-relations/batch/preview", "/api/ip-relations/batch/apply", "/api/ip-relations/batch/{batch_id}/undo",
              "/api/rack-audits", "/api/rack-audits/{audit_id}/close", "/api/rack-audits/{audit_id}/diffs/act",
              "/api/rack-audits/{audit_id}/diffs/status", "/api/rack-audits/{audit_id}/upload",
              "/api/v2/inv/{kind}/tasks", "/api/v2/inv/{kind}/tasks/{tid}/diffs/status")
    | _routes("DELETE", "/api/racks/field-edit")
)

USER_WRITE: frozenset[tuple[str, str]] = frozenset(
    # 帳號盤點的處置與標註
    _routes("PUT", "/api/accounts/findings/disposition", "/api/accounts/kind", "/api/accounts/note")
    # 資產資料維護與標註
    | _routes("PUT", "/api/assets/{asset_serial}", "/api/classify", "/api/os-type-overrides")
    | _routes("DELETE", "/api/os-type-overrides", "/api/assets/{asset_serial}/tags/{tag}",
              "/api/normalize/alias/{alias_id}",
              "/api/normalize/canonical-override/{kind}/{old_canonical}", "/api/eos/category-override/{canonical}")
    | _routes("POST", "/api/asset-tags/batch", "/api/asset-tags/by-serial", "/api/assets/adopt",
              "/api/assets/batch-status", "/api/assets/duplicates/dismiss",
              "/api/assets/{asset_serial}/provision-attachment", "/api/assets/{asset_serial}/tags",
              "/api/cia-pending/synced", "/api/adopt/move-tab", "/api/normalize/alias",
              "/api/normalize/canonical-override", "/api/eos/category-override",
              "/api/merge-reviews/batch-merge", "/api/changes/snapshot")
    | _routes("POST", "/api/issues/mark-read") | _routes("PATCH", "/api/issues/{issue_id}")
    # 架構／依賴／系統
    | _routes("PUT", "/api/arch/ocp/cluster", "/api/arch/ocp/role", "/api/blast/checklist/item/{item_id}",
              "/api/systems/{system_id}", "/api/racks/state")
    | _routes("POST", "/api/blast/checklist", "/api/blast/snapshot", "/api/deps", "/api/systems")
    | _routes("DELETE", "/api/deps/{dep_id}", "/api/systems/{system_id}")
    # 文件、掃描缺口、報表備註、聯絡人、事件
    | _routes("POST", "/api/documents/{doc_id}/bind", "/api/documents/{doc_id}/review",
              "/api/reports/system-group/snapshots", "/api/rack-diagram/rows/{row_id}/review",
              "/api/data-quality/person-merge", "/api/drift/{drift_id}/disposition", "/api/golive/{asset_serial}/item",
              "/api/golive/{asset_serial}/pass", "/api/golive/{asset_serial}/refresh", "/api/tools/alive-check", "/api/tools/alive-check/batch",
              "/api/incidents", "/api/incidents/{eid}/alerts", "/api/incidents/{eid}/check",
              "/api/incidents/{eid}/close", "/api/incidents/{eid}/note", "/api/incidents/{eid}/report",
              "/api/v2/host-monthly/nmon", "/api/v2/hosts/alive-check",
              "/api/certs/items", "/api/certs/items/{item_id}/reactivate", "/api/certs/items/{item_id}/observations",
              "/api/certs/items/{item_id}/deactivate", "/api/certs/items/{item_id}/observations/{obs_id}/void",
              "/api/certs/items/{item_id}/observations/{obs_id}/restore", "/api/certs/batch/preview", "/api/certs/batch/apply",
              "/api/certs/batch/{batch_id}/undo", "/api/certs/items/{item_id}/mark-replaced", "/api/certs/items/{item_id}/planned-import")
    | _routes("PUT", "/api/certs/items/{item_id}", "/api/reports/scan-gaps/note", "/api/reports/scan-gaps/visibility",
              "/api/reports/system-group/note", "/api/contacts/entry", "/api/contacts/oncall",
              "/api/incidents/tasks/{tid}", "/api/incidents/{eid}/scope", "/api/v2/host-monthly/note")
)

VIEWER_WRITE: frozenset[tuple[str, str]] = frozenset(
    # 用 POST 但其實是查詢（不改資料）
    _routes("POST", "/api/assets/batch-lookup", "/api/assets/scope-preview", "/api/onboard/audit/latest-by-ip",
            "/api/data-quality/person-merge/preview")
    # 只動自己的畫面偏好
    | _routes("PUT", "/api/nav/favorites", "/api/nav/v2-groups")
)


# 單機維運記錄本（2.041.38）：處理紀錄的新增／更正／作廢＝一般帳號以上（跟 /api/incidents/{eid}/note 同級；
# 寫入都留操作者、時間、改前改後，更正與作廢不刪原文）；MD 下載是匯出，viewer 不可。
USER_WRITE = USER_WRITE | _routes("POST", "/api/v2/machine/ops/notes", "/api/v2/machine/ops/notes/{note_id}/correct",
                                  "/api/v2/machine/ops/notes/{note_id}/void")
EXPORT_LEVEL[("GET", "/api/v2/machine/ops.md")] = USER
# 主機履歷 CPU 分析／檔案系統空間（2.071.0，第一期）：唯讀、輕量，一般帳號以上可按（裁判 A14）；
# 第二期目錄掃描會另開端點並限管理員。看紀錄（GET）登入即可。
USER_WRITE = USER_WRITE | _routes("POST", "/api/v2/host-diag/run")
# 分析紀錄含目標機的程式帳號與負責人聯絡資訊：一般帳號以上才能讀（Antigravity C19／D16）
USER_READ_EXACT = USER_READ_EXACT | {"/api/v2/host-diag/history", "/api/v2/host-diag/{run_id}"}


# EOS 通知與回覆追蹤（2.041.51）：記錄／更正回覆與保留依據＝一般帳號以上（管理人員）；類別／催辦設定與示範資料＝管理員。
# 登入停用時各端點另有 fail-closed（403）。
USER_WRITE = USER_WRITE | _routes("PUT", "/api/eos/follow") | _routes("POST", "/api/eos/follow/void")
# 2.059.17 EOS 指定收件人：轉派（主機規則）＝一般以上；設備類別／業務系統規則與刪除在端點內再擋管理員（同一支 PUT 依種類分）
USER_WRITE = USER_WRITE | _routes("PUT", "/api/eos-notify/assign") | _routes("DELETE", "/api/eos-notify/assign/{rule_id}") | _routes("POST", "/api/eos-notify/transfer")
# EOS 批二（2.041.73）：官方證據記錄＝一般帳號以上（登入停用時另有 fail-closed）
USER_WRITE = USER_WRITE | _routes("PUT", "/api/eos/evidence")
# WhatsUp 告警事件（2.043.0）：回報真假＝一般帳號以上；告警設定＝管理員（兩者登入停用時另有 fail-closed）
USER_WRITE = USER_WRITE | _routes("PUT", "/api/v2/wug-alerts/events/{event_id}/verdict")
# 2.066.24 追蹤處理「標已處理」：一般帳號以上（只記處理狀態；登入停用時另有 fail-closed）
USER_WRITE = USER_WRITE | _routes("POST", "/api/v2/track/ack", "/api/v2/track/unack")
USER_WRITE = USER_WRITE | _routes("POST", "/api/v2/track/recheck")          # 2026-12-04 現在再檢查（轉綠才結案）
ADMIN_WRITE = ADMIN_WRITE | _routes("PUT", "/api/v2/track/escalate-settings")   # 2026-12-04 逾期升級主管（通知預設關）
ADMIN_WRITE = ADMIN_WRITE | _routes("PUT", "/api/v2/opening/demo")   # 2026-12-15 S06 開盤尖峰示範開關（假資料只在記憶體）
# 機櫃差異待辦（2.043.17）：現場回報＝一般帳號以上（只開待辦、不改正式資料）；結案在 ADMIN_WRITE
USER_WRITE = USER_WRITE | _routes("POST", "/api/racks/diff")
USER_WRITE = USER_WRITE | _routes("PUT", "/api/asset-claims")          # 2.079.0 資產差異認領（寫本系統，不動 CIA）
ADMIN_WRITE = ADMIN_WRITE | _routes("PUT", "/api/v2/wug-alerts/settings")
# 2.060.18 告警不通知清單：加、刪＝管理員（登入停用時另有 fail-closed）
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/v2/wug-alerts/mutes") | _routes("DELETE", "/api/v2/wug-alerts/mutes/{mute_id}")
# 2.044.2（R15）告警聯絡資訊：手動覆寫與匯入只有管理員；2.044.2（R16）一鍵通知：一般帳號以上（只能看的帳號擋）
ADMIN_WRITE = ADMIN_WRITE | _routes("PUT", "/api/v2/alert-contacts/{api_id}") | _routes("POST", "/api/v2/alert-contacts/import", "/api/v2/alert-contacts/restore/{snapshot_id}")
USER_WRITE = USER_WRITE | _routes("POST", "/api/v2/wug-alerts/events/{event_id}/notify")
# 2.066.x 例行時段／建議例行／需要注意門檻：管理員（登入停用時另有 fail-closed，端點內也擋）
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/v2/routine", "/api/v2/routine/decide") | _routes("PUT", "/api/v2/routine/{window_id}", "/api/v2/routine-settings") | _routes("DELETE", "/api/v2/routine/{window_id}")
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/assets/duplicates/release", "/api/v2/hosts/duplicates/release-preview",
                                    "/api/v2/hosts/duplicates/release", "/api/v2/hosts/duplicates/restore") | _routes("PUT", "/api/eos/follow/settings") | _routes("POST", "/api/eos/follow/demo") | _routes("DELETE", "/api/eos/follow/demo")

# 2.118.0（W-U100）選單項目顯示／隱藏＋指定首頁：存＝管理員（端點內也擋、進操作紀錄）；讀＝登入即可（每個人的選單都要套）
ADMIN_WRITE = ADMIN_WRITE | _routes("PUT", "/api/v2/nav-visibility")

# G3 線 B（2026-12-10）VIOS 對應：線上收集（盤中另有 manual_diag 確認）與離線匯入＝管理員
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/vios/collect", "/api/vios/import")

# U121（2026-12-17）6.2 設備收集「測連線」：對設備發 TCP 連線（不登入）＝跟收集同級，管理員；盤中另有 manual_diag 確認
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/device-reach/test") | _routes("DELETE", "/api/hmc/consoles/{ip}/attempt")

# U139（2026-12-20）6.2 沒在用的設備三層：人工確認（設定／取消）與兩個開關＝管理員；這幾支都不連任何主機
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/device-scope/marks", "/api/device-scope/marks/clear") \
    | _routes("PUT", "/api/device-scope/settings")


# 2.128.11 6.1 找負責人清單「解除」（同一組密碼可再試一次）＝管理員
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/v2/onboard/lists/owner/release")


def classification(method: str, path: str) -> str | None:
    """非 GET 端點的明確分級；沒登記回 None。"""
    key = (method, path)
    if key in ADMIN_WRITE:
        return ADMIN
    if key in USER_WRITE:
        return USER
    if key in VIEWER_WRITE:
        return VIEWER
    return None


def is_exempt(method: str, path: str) -> bool:
    return (method, path) in PUBLIC_ROUTES or (method, path) in AGENT_ROUTES


def level_for(method: str, path: str) -> str | None:
    """這支端點要的最低等級；None ＝不掛等級依賴（公開／agent 自己驗證）。

    沒登記的非 GET → ADMIN（fail-closed）。"""
    method = method.upper()
    if is_exempt(method, path):
        return None
    if (method, path) in EXPORT_LEVEL:
        return EXPORT_LEVEL[(method, path)]
    if method in ("GET", "HEAD"):
        if path in USER_READ_EXACT:
            return USER
        if path in ADMIN_READ_EXACT or path.startswith(ADMIN_READ_PREFIX):
            return ADMIN
        return VIEWER
    return classification(method, path) or ADMIN


def all_registered_writes() -> set[tuple[str, str]]:
    return set(ADMIN_WRITE) | set(USER_WRITE) | set(VIEWER_WRITE)


# 2.1 主機查詢貼多筆批次查詢（2.041.84）：POST 但只讀（不寫庫、不連目標機），viewer 可用。
VIEWER_WRITE = VIEWER_WRITE | _routes("POST", "/api/v2/hosts/batch-lookup")
# N18／N19（2.103.0）：6.1 已納管每列的業務系統、等級、納管時間／人。POST 只因 IP 清單長，只讀。
VIEWER_WRITE = VIEWER_WRITE | _routes("POST", "/api/v2/onboard/host-info")
# 2.088.0 意見回饋（BUG 回報＋許願池）：提出、留言、我也要、看過結果、設機密＝任何登入的人（回報問題不該受權限限制）；處理＝管理員
VIEWER_WRITE = VIEWER_WRITE | _routes("POST", "/api/v2/feedback", "/api/v2/feedback/{item_id}/comments", "/api/v2/feedback/{item_id}/vote",
                                      "/api/v2/feedback/{item_id}/seen", "/api/v2/feedback/{item_id}/confidential")
ADMIN_WRITE = ADMIN_WRITE | _routes("PUT", "/api/v2/feedback/{item_id}")


# 9.3 CIA 修正包（2.060.0）：下載一包（含整份 CIA 硬體頁的修正後全表）＝管理員；產包、真實對照設定、交回檔預覽／記錄＝管理員
# （跟其他匯入同級；交回檔預覽是 POST 上傳檔案）；逐筆改決定／撤回／重開＝一般帳號以上（只動修正包自己的紀錄，不改資產）。
EXPORT_LEVEL[("GET", "/api/cia-fix/batches/{batch_id}/packages/{pkg_no}.xlsx")] = ADMIN
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/cia-fix/batches", "/api/cia-fix/upload/preview", "/api/cia-fix/upload/confirm")     | _routes("PUT", "/api/cia-fix/settings")
USER_WRITE = USER_WRITE | _routes("POST", "/api/cia-fix/items/decide", "/api/cia-fix/items/withdraw", "/api/cia-fix/items/reopen")
# 2.060.x V2 待答②（11-10 PC 自決）：業務系統改分級影響全站報表口徑 → 限管理員（原本一般帳號可改）
ADMIN_WRITE = ADMIN_WRITE | _routes("PUT", "/api/systems/class")
# U76（2026-12-12）業務系統營運持續資訊（核心、RTO、備援…）人改＝跟分級同級（管理員）；看＝任何登入者；
# 匯出含「中斷替代方案」（有內部 IP）只給管理員，由 bs_info.RESTRICTED_EXPORT 在程式裡拿掉該欄（裁判 12-12 第 3 題）
ADMIN_WRITE = ADMIN_WRITE | _routes("PUT", "/api/business-systems/{api_id}/bcp")

# 9.4 CIA 補登（P2 VM 補登，試辦）：下載每人檔／補登包（含擁有者、使用者等個人欄位）＝管理員；分派、設定、改派、撤出、
# 不登記確認、交回檔、彙整＝管理員（目前只有一個登入帳號；同仁有帳號前再分權，11-10 使用者定）。
EXPORT_LEVEL[("GET", "/api/cia-reg/files/{assignee}.xlsx")] = ADMIN
EXPORT_LEVEL[("GET", "/api/cia-reg/batches/{batch_id}/packages/{pkg_no}.xlsx")] = ADMIN
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/cia-reg/rounds", "/api/cia-reg/items/reassign", "/api/cia-reg/items/withdraw",
                                    "/api/cia-reg/items/claim", "/api/cia-reg/upload/preview", "/api/cia-reg/upload/confirm",
                                    "/api/cia-reg/merge", "/api/cia-reg/files/{file_id}/sent", "/api/cia-reg/items/missing",
                                    "/api/cia-reg/items/restore")     | _routes("PUT", "/api/cia-reg/settings", "/api/cia-reg/rounds/{round_id}/deadline")
EXPORT_LEVEL[("GET", "/api/cia-reg/files.zip")] = ADMIN
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/srv-sheet/preview", "/api/srv-sheet/confirm")   # 2.060.20 伺服器資料彙整表（參考來源）
# CIA 第三批（2.061.x）：確認／撤回／標例外／重新比對／交出＝管理員（設計 GPT 第 1 點）
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/cia-case/act", "/api/cia-case/dup/scan", "/api/cia-case/dup/confirm",
                                    "/api/cia-case/dup/handoff", "/api/cia-case/physical/scan",
                                    "/api/cia-case/rack/scan", "/api/cia-case/rack/handoff", "/api/cia-rack/roster/load",
                                    "/api/cia-rack/roster/approve", "/api/cia-rack/alias")     | _routes("PUT", "/api/cia-open/settings")

# 1.5 每日檢查（2.060.x 試辦）：產生、確認、批次確認、送出、更正＝一般帳號以上（只寫每日檢查自己的紀錄）；設定＝管理員；匯出＝一般以上。
USER_WRITE = USER_WRITE | _routes("POST", "/api/daily-check/generate", "/api/daily-check/confirm", "/api/daily-check/confirm-fresh-ok",
                                  "/api/daily-check/submit", "/api/daily-check/correct")
ADMIN_WRITE = ADMIN_WRITE | _routes("PUT", "/api/daily-check/settings")
# 2.062.0（S13）核准 WhatsUp 群組目前成員（範圍跳動後恢復判定）＝管理員
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/daily-check/approve-members")
# 2026-11-14 已知例外（容量／磁碟不提醒）：設定、編輯、移除、知道了＝管理員（路由內也掛 require_level("admin")）
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/storage/exempt", "/api/storage/exempt/{eid}/edit",
                                    "/api/storage/exempt/{eid}/remove", "/api/storage/exempt/{eid}/ack")
EXPORT_LEVEL[("GET", "/api/daily-check/{run_id}/export.xlsx")] = USER
# 每日檢查升級信寄送紀錄（含收件人信箱）＝管理員才能看
ADMIN_READ_EXACT = ADMIN_READ_EXACT | frozenset({"/api/daily-check/mail-log", "/api/daily-check/disk-notice-shadow"})
# 2.069.5 硬碟通知影子模式：開關、手動試算＝管理員（只記錄、不寄信）
ADMIN_WRITE = ADMIN_WRITE | _routes("PUT", "/api/daily-check/disk-notice-shadow/settings") | _routes("POST", "/api/daily-check/disk-notice-shadow/run")
# 2026-12-04 趨勢預警（影子）：磁碟預估幾天滿＋CPU／記憶體吃緊；看與改都只給管理員（跟硬碟通知影子同級）
ADMIN_READ_EXACT = ADMIN_READ_EXACT | frozenset({"/api/daily-check/forecast"})
ADMIN_WRITE = ADMIN_WRITE | _routes("PUT", "/api/daily-check/forecast/settings") | _routes("POST", "/api/daily-check/forecast/run")
# 2.060.x WhatsUp 記憶體／SWAP 告警設定＝管理員（同磁碟告警）
ADMIN_WRITE = ADMIN_WRITE | _routes("PUT", "/api/teams-notify/mem-alert/settings")
# 2026-11-15 夜間速查改版：緊急檢查快照、我在處理、處理結果＝一般帳號以上（路由內登入停用時 403；只寫夜間速查自己的紀錄）
USER_WRITE = USER_WRITE | _routes("POST", "/api/v2/night/handle", "/api/v2/night/handle/{handling_id}/result")
# 存即時檢測快照＝管理員（跟即時檢測 /api/health-check/run 同級；一般帳號只能標我在處理／寫結果）
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/v2/night/check-snapshot")

# 新機上線在網頁按 A（NB-Q6）：A／只檢查／標記交 PAM／取消＝一般帳號以上（端點內再看可操作人員名單，盤中要人工確認）；
# 解鎖、撤銷解鎖、改設定＝管理員。看狀態與紀錄＝一般帳號以上（含工單、登入帳號、來源位址）；設定只給管理員看。
# 下載報告＝一般帳號以上（含主機設定細節）。登入停用時寫入端點一律 403（端點內 fail-closed）。
USER_WRITE = USER_WRITE | _routes("POST", "/api/golive-run/{asset_serial}/submit", "/api/golive-run/{asset_serial}/pam-mark",
                                  "/api/golive-run/jobs/{job_id}/cancel")
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/golive-run/{asset_serial}/unlock", "/api/golive-run/unlock-revoke") \
    | _routes("PUT", "/api/golive-run/config")
USER_READ_EXACT = USER_READ_EXACT | {"/api/golive-run/state", "/api/golive-run/jobs", "/api/golive-run/jobs/{job_id}",
                                     "/api/golive-run/audit"}
ADMIN_READ_EXACT = ADMIN_READ_EXACT | frozenset({"/api/golive-run/config"})
EXPORT_LEVEL[("GET", "/api/golive-run/jobs/{job_id}/report/{name}")] = USER
# 第二批工具包（含 root 密碼的設定檔、腳本、EDR／防毒檔）：看、上傳、啟用、作廢＝管理員（上傳與啟用不同人，端點內再擋）
ADMIN_READ_EXACT = ADMIN_READ_EXACT | frozenset({"/api/golive-run/toolkit", "/api/golive-run/toolkit/{file_id}/fields",
                                                 "/api/golive-run/toolkit/{file_id}/diff"})
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/golive-run/toolkit/upload", "/api/golive-run/toolkit/{file_id}/activate",
                                    "/api/golive-run/toolkit/{file_id}/discard")
# 2.108.0 G8 HA 對（業務系統層判斷用）：新增／修改／刪除＝管理員，端點內也擋，資料與稽核同一個交易
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/v2/ha-pairs") | _routes("PUT", "/api/v2/ha-pairs/{pair_id}") | _routes("DELETE", "/api/v2/ha-pairs/{pair_id}")
# 2.109.0 G9-R13 SAN 單點例外：列例外／修改延期／結案＝管理員，端點內也擋＋管理密碼關卡，資料與稽核同交易
ADMIN_WRITE = ADMIN_WRITE | _routes("POST", "/api/v2/san-exceptions", "/api/v2/san-exceptions/{exc_id}/close") | _routes("PUT", "/api/v2/san-exceptions/{exc_id}")
