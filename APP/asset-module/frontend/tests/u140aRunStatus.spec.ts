// U140-A：盤點「這一輪收得怎樣」七個畫面都要讀後端算好的 status_effective／status_label／summary，
// 不可自己用 status === 'ok' 判斷（舊紀錄 247 台失敗 246 台原本顯示成功）。靜態檢查，不掛元件。
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const read = (p: string) => readFileSync(resolve(__dirname, '..', p), 'utf-8')

const SCREENS: Array<[string, string]> = [
  ['components/v2/AccountOps.vue', 'summary.run.status_effective'],
  ['pages/account-ops.vue', 'summary.run.status_effective'],
  ['components/v2/AccountMatrix.vue', 'summary.run.status_effective'],
  ['components/AccountDashboard.vue', 'summary.run.status_effective'],
  ['pages/software.vue', 'summary.last_run.status_effective'],
  ['pages/v2/inventory/software.vue', 'cov.last_run.status_effective'],
  ['pages/v2/inventory/service.vue', 'data.summary.last_run.status_effective'],
  ['pages/services.vue', 'summary.last_run.status_effective'],
]

describe('U140-A 收集狀態畫面', () => {
  for (const [file, needle] of SCREENS) {
    it(`${file} 用 status_effective 顯示狀態`, () => {
      const src = read(file)
      expect(src).toContain(needle)
      expect(src).toContain('run-status')
    })
  }

  it('收集完的提示認得「沒收到」「只收到一半」，不把非 ok 都當成功', () => {
    for (const f of ['components/v2/AccountOps.vue', 'pages/account-ops.vue', 'pages/v2/inventory/service.vue', 'pages/services.vue']) {
      const src = read(f)
      expect(src, f).toContain('沒收到')
      expect(src, f).toContain('只收到一半')
    }
  })
})
