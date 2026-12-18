/**
 * U60 指令查詢：範本與給 AI 的報告。例子一律虛構（10.99.x、DEMO- 主機名）。
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { CMD_TEMPLATES, cmdReport, cmdReportName, templateMisfit } from '../composables/cmdReport'

const run = {
  id: 7, command: 'uname -r', box: 'linux', at: '2026-12-11 11:20:05', by_user: 'admin', host_count: 3, done: 2, redacted_total: 1,
  results: [
    { ip: '10.99.1.1', hostname: 'DEMO-L1', ok: 1, rc: 0, output: '5.14.0\n', truncated: 0 },
    { ip: '10.99.1.2', hostname: '', ok: 0, rc: 127, output: 'x ``` y', truncated: 1 },
  ],
}

describe('報告', () => {
  const t = cmdReport(run, ip => (ip === '10.99.1.1' ? 'RHEL 9' : undefined))
  it('每台一段：主機、IP、系統、結果、離開碼、輸出', () => {
    expect(t).toContain('## DEMO-L1（10.99.1.1）')
    expect(t).toContain('系統：RHEL 9　結果：成功　離開碼：0')
    expect(t).toContain('5.14.0')
  })
  it('查不到系統寫「無法確認」、沒主機名用 IP', () => {
    expect(t).toContain('## 10.99.1.2（10.99.1.2）')
    expect(t).toContain('系統：無法確認　結果：失敗　離開碼：127')
  })
  it('沒回齊要講不完整、遮蔽與截斷要講', () => {
    expect(t).toContain('還有 1 台沒回報')
    expect(t).toContain('已遮蔽機密：1 處')
    expect(t).toContain('輸出太長')
  })
  it('指令放在程式碼區塊裡', () => {
    expect(t).toContain('- 指令：\n```\nuname -r\n```')
  })
  it('輸出裡的 ``` 不會把區塊截斷', () => {
    expect(t).not.toContain('x ``` y')
  })
  it('檔名帶編號與時間', () => {
    expect(cmdReportName(run)).toBe('指令查詢報告_7_202612111120.md')
  })
})

describe('範本', () => {
  it('NFS 盤點範本就是使用者給的那行，沒跑 NFS 的主機不算失敗', () => {
    expect(CMD_TEMPLATES.find(x => x.k === 'nfs-linux')?.cmd)
      .toBe("uname -r; systemctl is-active nfs-server; ss -ltn 'sport = :2049'; cat /proc/fs/nfsd/versions 2>/dev/null || echo '（沒有跑 NFS 伺服器）'")
  })
  it('平台優先：AIX 判斷看 platform', () => {
    const nfs = CMD_TEMPLATES.find(x => x.k === 'nfs-linux')!
    expect(templateMisfit(nfs, [{ os_label: 'Linux', platform: 'aix' }])).toBe(1)
  })
  it('只放唯讀查詢：不含改東西的指令', () => {
    const bad = /\b(rm|mv|chmod|chown|kill|reboot|shutdown|systemctl\s+(start|stop|restart|enable|disable)|Set-|Remove-|Stop-|Restart-|New-)/i
    for (const x of CMD_TEMPLATES) expect(bad.test(x.cmd), x.k).toBe(false)
  })
  it('Linux 專用範本勾到 AIX 要算出不適用台數', () => {
    const nfs = CMD_TEMPLATES.find(x => x.k === 'nfs-linux')!
    expect(templateMisfit(nfs, [{ os_label: 'RHEL 9' }, { os_label: 'AIX 7.2' }])).toBe(1)
    const aix = CMD_TEMPLATES.find(x => x.k === 'nfs-aix')!
    expect(templateMisfit(aix, [{ os_label: 'RHEL 9' }, { os_label: 'AIX 7.2' }])).toBe(1)
  })
})

describe('接線', () => {
  const cmd = readFileSync(resolve(process.cwd(), 'components/v2/FileTransferCmd.vue'), 'utf8')
  const log = readFileSync(resolve(process.cwd(), 'components/v2/FileTransferLog.vue'), 'utf8')
  it('指令頁有範本、下載報告、複製給 AI', () => {
    expect(cmd).toContain('CMD_TEMPLATES')
    expect(cmd).toContain('下載報告')
    expect(cmd).toContain('複製給 AI')
  })
  it('點範本只帶進輸入框，不會自動執行', () => {
    expect(cmd).toMatch(/function useTpl[^}]*cmd\.value = /)
    expect(cmd).not.toMatch(/function useTpl[^}]*go\(\)/)
  })
  it('指令執行紀錄的明細也能下載報告', () => {
    expect(log).toContain('cmdReport(')
    expect(log).toContain('下載報告')
  })
})
