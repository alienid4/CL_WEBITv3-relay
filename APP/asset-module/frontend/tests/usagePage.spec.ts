// U68 系統使用概況：請求帶的「目前在哪個選單」只能是選單路徑，不可帶網址參數（不記查了哪台主機）。
import { describe, it, expect } from 'vitest'
import { usagePageKey } from '../utils/usagePage'

describe('usagePageKey', () => {
  it('2.x 頁面歸到選單項目', () => {
    expect(usagePageKey('/v2/hosts')).toBe('/v2/hosts')
    expect(usagePageKey('/v2/machine/HW-1')).toBe('/v2/hosts')        // 主機頁算 2.1
    expect(usagePageKey('/v2/inventory/matrix')).toBe('/v2/inventory/account')
    expect(usagePageKey('/v2')).toBe('/v2')
  })
  it('舊頁只取第一段，不帶後面的識別值', () => {
    expect(usagePageKey('/assets/SN-123')).toBe('/assets')
    expect(usagePageKey('/v2/brief/abc')).toBe('/v2/brief')
    expect(usagePageKey('')).toBe('')
  })
})
