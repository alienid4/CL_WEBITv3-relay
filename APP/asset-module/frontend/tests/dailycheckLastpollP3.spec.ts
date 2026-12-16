// UI3L-1b（11-14 審查 P3）：上次輪循週末不算過期、時段外超過 4 天照樣過期；狀態讀不到時那一列照樣列出、標失敗。
import { describe, expect, it } from 'vitest'
import { buildSources, lastpollStatus } from '../utils/dailycheckSources'

const lp = (age: number) => ({ latest: { collected_at: '2026-12-05 10:00:00', complete: true }, latest_complete: { age_min: age, collected_at: '2026-12-05 10:00:00' }, groups: [] })

describe('上次輪循：週末與時段外', () => {
  it('平日時段內超過門檻＝過期', () => {
    expect(lastpollStatus(lp(60), 35, '10:00', null, '2026-12-07')?.status).toBe('過期')   // 12-07 週一
  })
  it('週六白天不輪循，不算過期', () => {
    expect(lastpollStatus(lp(600), 35, '10:00', null, '2026-12-05')?.status).toBe('正常')  // 12-05 週六
  })
  it('時段外超過 4 天照樣過期', () => {
    expect(lastpollStatus(lp(5 * 1440), 35, '22:00', null, '2026-12-07')?.status).toBe('過期')
  })
})

describe('狀態讀不到：那一列不可以消失', () => {
  it('上次輪循 API 失敗 → 列出、標失敗、寫原因', () => {
    const s = buildSources({ rows: [], vmConfigured: true, lpErr: '500 伺服器錯誤', nowHM: '10:00', nowYMD: '2026-12-07' })
    const r = s.find(x => x.key === 'lastpoll')
    expect(r?.status).toBe('失敗')
    expect(r?.next).toContain('狀態讀不到')
  })
  it('VMware API 失敗 → 也列出', () => {
    const s = buildSources({ rows: [], vmConfigured: true, vmErr: '逾時' })
    expect(s.find(x => x.key === 'vmware')?.status).toBe('失敗')
  })
})
