/**
 * N19／N18（2026-12-11）：6.1 待納管／已納管、檔案傳送挑主機都要看得到業務系統與等級 L1～L3；
 * 勾到 L1 要多確認；已納管有納管時間／納管人。讀原始碼守接線（後端口徑在 test_host_biz.py）。
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const read = (p: string) => readFileSync(resolve(process.cwd(), p), 'utf8')
const onboard = read('pages/v2/onboard.vue')
const managed = read('components/v2/AdoptManaged.vue')
const ft = read('components/v2/FileTransferHosts.vue')

describe('待納管', () => {
  it('有業務系統（可點進系統頁）與等級欄，等級可篩選', () => {
    expect(onboard).toContain("{ k: 'biz', label: '業務系統', link: bizLink }")
    expect(onboard).toContain("{ k: 'biz_level', label: '等級', tone: levelTone }")
    expect(onboard).toContain('aria-label="等級"')
  })
  it('SSH 與 Windows 納管都先過 L1 確認', () => {
    expect(onboard).toMatch(/l1Ok\(pickedRows\.filter\(\(r: any\) => r\.tab === 'ssh'\)\) &&/)
    expect(onboard).toMatch(/l1Ok\(pickedRows\.filter\(\(r: any\) => r\.tab === 'winrm'\)\) &&/)
    expect(onboard).toContain('含 L1 主機 ${l1.length} 台')
  })
})

describe('已納管', () => {
  it('有等級、納管時間、納管人；讀不到要講讀取失敗不留白', () => {
    for (const t of ["label: '等級'", "label: '納管時間'", "label: '納管人'", '讀取失敗', "'無紀錄'"]) expect(managed).toContain(t)
  })
  it('重新納管也過 L1 確認', () => {
    expect(managed).toContain("l1Ok(pickedRows.filter((r: any) => r.ip && !isWin(r.ip))) && emit('batch-onboard'")
    expect(managed).toContain("l1Ok(pickedRows.filter((r: any) => r.ip && isWin(r.ip))) && emit('win-onboard'")
  })
})

describe('多個業務系統', () => {
  it('兩張表的業務系統格都用 BizLinks（每個系統各自可點）', () => {
    expect(onboard).toContain('#cell-biz="{ row }"><V2BizLinks')
    expect(managed).toContain('#cell-system="{ row }"><V2BizLinks')
    const c = read('components/v2/BizLinks.vue')
    expect(c).toContain('v-for="(s, i) in systems"')
    expect(c).toContain('v-if="s.found"')
  })
})

describe('檔案傳送挑主機', () => {
  it('有 OS 版本、業務系統、等級欄與篩選', () => {
    for (const t of ["label: 'OS 版本'", "label: '業務系統'", "label: '等級'", 'OS 版本：全部', '等級：全部']) expect(ft).toContain(t)
  })
})

describe('NB 12-11 Q8MZT 實測回報', () => {
  it('1.3 SAN 單點：一台都沒收齊時講無法判斷、直接列哪幾台缺什麼', () => {
    const c = read('components/v2/SanSpof.vue')
    expect(c).toContain('都還沒收齊路徑資料，無法判斷有沒有 SAN 單點')
    expect(c).toContain("noneDone.value ? (d.value.kpi.incomplete ? 'unknown' : 'stale') : ''")
    expect(c).not.toContain('empty="已收齊的主機沒有 SAN 單點"')
    expect(read('pages/v2/risk.vue')).toContain("sanSpof.kpi.coverage[0] === 0 ? '無法判斷'")
  })
  it('主機頁 SAN 路徑：未納管的要你處理帶去納管', () => {
    expect(read('components/v2/SanPathCard.vue')).toContain("if (ref_ === 'ONBOARD')")
  })
  it('功能開關導過來寫停用來由，並可就地啟用', () => {
    const c = read('components/v2/Modules.vue')
    expect(c).toContain('安裝時預設停用')
    expect(c).toContain('data-test="mod-disabled"')
  })
})
