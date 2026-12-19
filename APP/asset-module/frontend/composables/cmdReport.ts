// U60（2026-12-11）：指令查詢的「常用範本」與「報告」。
// 範本只放唯讀查詢；點範本只帶進輸入框，仍要人按執行（不自動跑）。
// 報告＝一次指令在每台的輸出，整份貼給 AI 分析；輸出在後端存檔前已遮蔽機密，這裡不再加工內容。

export type CmdBox = 'windows' | 'linux'
/** 範本適用的系統：linux＝只 Linux、aix＝只 AIX、any＝箱子裡都能跑 */
export type CmdFit = 'linux' | 'aix' | 'windows' | 'any'

export interface CmdTemplate { k: string; label: string; box: CmdBox; fit: CmdFit; cmd: string }

export const CMD_TEMPLATES: CmdTemplate[] = [
  { k: 'nfs-linux', label: 'NFS 伺服器盤點（Linux）', box: 'linux', fit: 'linux',
    cmd: "uname -r; systemctl is-active nfs-server; ss -ltn 'sport = :2049'; cat /proc/fs/nfsd/versions 2>/dev/null || echo '（沒有跑 NFS 伺服器）'" },
  { k: 'nfs-aix', label: 'NFS 伺服器盤點（AIX）', box: 'linux', fit: 'aix',
    cmd: 'oslevel -s; lssrc -g nfs; netstat -an | grep "\\.2049 " | grep LISTEN; cat /etc/exports 2>/dev/null || echo "（沒有 /etc/exports）"' },
  { k: 'kernel', label: '核心版本與開機時間', box: 'linux', fit: 'any', cmd: 'uname -a; uptime' },
  { k: 'df-linux', label: '磁碟用量（Linux）', box: 'linux', fit: 'linux', cmd: 'df -hP' },
  { k: 'df-aix', label: '磁碟用量（AIX）', box: 'linux', fit: 'aix', cmd: 'df -g' },
  { k: 'listen-linux', label: '監聽中的埠（Linux）', box: 'linux', fit: 'linux', cmd: 'ss -ltn' },
  { k: 'win-ver', label: '系統版本與開機時間', box: 'windows', fit: 'windows',
    cmd: 'Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,LastBootUpTime | Format-List' },
  { k: 'win-nfs', label: 'NFS 伺服器服務', box: 'windows', fit: 'windows',
    cmd: 'Get-Service NfsService -ErrorAction SilentlyContinue | Format-List Name,Status,StartType' },
  { k: 'win-listen', label: '監聽中的埠', box: 'windows', fit: 'windows',
    cmd: 'Get-NetTCPConnection -State Listen | Sort-Object LocalPort | Format-Table LocalAddress,LocalPort,OwningProcess -AutoSize' },
]

export const isAix = (platformOrLabel: string | null | undefined) => /aix/i.test(platformOrLabel ?? '')

/** 這個範本對勾選的主機中有幾台不適用（例：Linux 專用範本勾到 AIX）。 */
export function templateMisfit(t: CmdTemplate, hosts: { os_label: string; platform?: string }[]): number {
  if (t.fit === 'any' || t.fit === 'windows') return 0
  return hosts.filter(h => (t.fit === 'aix') !== isAix(h.platform || h.os_label)).length     // 平台（aix／linux）優先，沒有才看顯示名稱
}

export interface CmdReportRun {
  id: number; command: string; box: string; at: string; by_user?: string | null
  host_count: number; done: number; redacted_total?: number
  results: { ip: string; hostname: string; ok: number; rc: number | null; output: string; truncated: number }[]
}

/** 組成給 AI 讀的純文字報告（Markdown）。osOf：ip → 系統名稱，查不到就寫「無法確認」。 */
export function cmdReport(r: CmdReportRun, osOf: (ip: string) => string | undefined): string {
  const ok = r.results.filter(x => x.ok).length
  const lines = [
    `# 指令查詢報告 #${r.id}`,
    '',
    `- 時間：${r.at}${r.by_user ? `　執行者：${r.by_user}` : ''}`,
    `- 系統：${r.box === 'windows' ? 'Windows' : 'Linux／AIX'}　主機：${r.host_count} 台　已回：${r.done} 台　成功：${ok} 台　失敗：${r.results.length - ok} 台`,
    '- 指令：', '```', r.command.replace(/```/g, "'''"), '```',
  ]
  if (r.redacted_total) lines.push(`- 已遮蔽機密：${r.redacted_total} 處`)
  if (r.done < r.host_count) lines.push(`- 注意：還有 ${r.host_count - r.done} 台沒回報，這份報告不完整`)
  for (const x of r.results) {
    lines.push('', `## ${x.hostname || x.ip}（${x.ip}）`, '',
      `- 系統：${osOf(x.ip) || '無法確認'}　結果：${x.ok ? '成功' : '失敗'}　離開碼：${x.rc ?? '無'}`,
      '', '```', (x.output || '（沒有輸出）').replace(/```/g, "'''"), '```')
    if (x.truncated) lines.push('（輸出太長，系統只存了前面一段）')
  }
  return lines.join('\n') + '\n'
}

export function cmdReportName(r: { id: number; at: string }): string {
  const ts = (r.at || '').replace(/[^0-9]/g, '').slice(0, 12)
  return `指令查詢報告_${r.id}${ts ? `_${ts}` : ''}.md`
}

export function downloadText(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/markdown;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url; a.download = name; a.click()
  URL.revokeObjectURL(url)
}
