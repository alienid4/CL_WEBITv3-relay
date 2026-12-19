// WR-N1（2.083.4）：1.1「要你處理」的磁碟已滿／硬體故障台數，跟 1.3 已滿卡、硬體故障頁籤同一個篩法
import { describe, expect, it } from 'vitest'
import { riskTodoCounts } from '../utils/riskTabs'

describe('riskTodoCounts', () => {
  it('已滿＝最滿那顆四捨五入 ≥100；硬體故障＝有 faults', () => {
    const risk = { hardware: { rows: [
      { disks: [{ mount: '/', pct: 99.6 }] }, { disks: [{ mount: '/', pct: 95 }] }, { disks: [], faults: [{ item: 'PSU' }] }, { faults: [] },
    ] } }
    expect(riskTodoCounts(risk)).toEqual({ full: 1, fault: 1 })
  })
  it('讀不到資料＝0（呼叫端另外顯示讀不到）', () => {
    expect(riskTodoCounts(null)).toEqual({ full: 0, fault: 0 })
  })
})
