/**
 * 勾選多台一次納管：自動停止之後不可以卡在「等待中」（v1.468.4）。
 *
 * 2026-10-19 使用者（公司機）：「失敗會卡住」——7 台，前 4 台登入被拒、系統自動停下，
 * 剩下 3 台一直寫「等待中」、計數寫「等待 3」，看起來像當掉。
 * 例子 IP 一律 10.99.x。
 */
import { describe, expect, it } from 'vitest'
import { runQueue, isAuthFail, type QRow } from '../composables/batchQueue'

interface Row extends QRow { ip: string }
const mk = (n: number): Row[] =>
  Array.from({ length: n }, (_, i) => ({ ip: `10.99.7.${i + 1}`, state: 'waiting', message: '', stage: '' }))
const REJECT = '登入被拒——帳號或密碼不對，或該帳號不允許 SSH 登入'

describe('runQueue', () => {
  it('第 1 台就被拒 → 自動停止，剩下 6 台標「未執行（已停止）」，沒有任何一列還在等待／進行中', async () => {
    const rows = mk(7)
    const res = await runQueue(rows, async (r) => { r.state = 'failed'; r.message = REJECT }, 4)
    expect(res.autoStopped).toBe(true)
    expect(res.authFailed).toBe(1)
    expect(res.notRun.map((r) => r.ip)).toEqual(mk(7).slice(1).map((r) => r.ip))
    expect(rows.filter((r) => r.state === 'stopped')).toHaveLength(6)
    // 這是使用者踩到的坑：停了卻寫「等待中」
    expect(rows.some((r) => r.state === 'waiting' || r.state === 'running')).toBe(false)
  })

  it('成功過之後零星被拒不停；連續 3 台被拒就停', async () => {
    const rows = mk(9)
    const res = await runQueue(rows, async (r) => {
      if (['10.99.7.1', '10.99.7.4'].includes(r.ip)) { r.state = 'ok'; return }
      r.state = 'failed'; r.message = REJECT
    }, 1)
    // 2、3 被拒（連 2，不停）→ 4 成功歸零 → 5、6、7 被拒（連 3）→ 8、9 不再試
    expect(res.autoStopped).toBe(true)
    expect(res.notRun.map((r) => r.ip)).toEqual(['10.99.7.8', '10.99.7.9'])
  })

  it('防鎖死擋下的（沒有連線）不算帳密被拒，不會停整批', async () => {
    const rows = mk(4)
    const res = await runQueue(rows, async (r) => {
      r.state = 'failed'; r.message = '探測失敗，未執行納管：密碼已改（待負責人），沒有連線：這組密碼已被這台拒絕過'
    }, 1)
    expect(res.autoStopped).toBe(false)
    expect(res.authFailed).toBe(0)
  })

  it('某一台丟例外／沒有改狀態：那台標失敗，整輪照樣結束', async () => {
    const rows = mk(3)
    const res = await runQueue(rows, async (r) => {
      if (r.ip === '10.99.7.1') throw new Error('network down')
      if (r.ip === '10.99.7.2') return            // 沒改狀態（不該發生，但不能因此卡住）
      r.state = 'ok'
    }, 2)
    expect(res.autoStopped).toBe(false)
    expect(rows.map((r) => r.state)).toEqual(['failed', 'failed', 'ok'])
  })

  it('非帳密的失敗（沒有 sudo）不觸發自動停止', async () => {
    const rows = mk(5)
    const res = await runQueue(rows, async (r) => { r.state = 'failed'; r.message = '沒有 sudo 權限' }, 2)
    expect(res.autoStopped).toBe(false)
    expect(rows.every((r) => r.state === 'failed')).toBe(true)
  })

  it('後端的「登入被拒」字樣算帳密錯', () => {
    expect(isAuthFail({ state: 'failed', message: REJECT })).toBe(true)
    expect(isAuthFail({ state: 'failed', message: 'Permission denied (publickey,password)' })).toBe(true)
    expect(isAuthFail({ state: 'ok', message: REJECT })).toBe(false)
  })
})

// 2027-01-02 使用者（公司機 2.128.12）：15 台前 7 台成功，接著被拒 7 台才停——平行在跑的沒算進停止計數
const later = () => new Promise<void>((res) => setTimeout(res, 2))
/** 前 okFirst 台成功、okAt 指定的也成功，其餘帳密被拒；回傳實際打出去幾次、其中被拒幾次 */
async function run(n: number, okAt: number[]) {
  const rows = mk(n)
  let calls = 0, rejected = 0
  const res = await runQueue(rows, async (r) => {
    calls++
    await later()
    if (okAt.includes(Number(r.ip.split('.')[3]))) { r.state = 'ok'; return }
    rejected++
    r.state = 'failed'; r.message = REJECT
  }, 4)
  return { rows, res, calls, rejected }
}

describe('runQueue 同時 4 台：正在跑的要算進停止計數', () => {
  it('尚無任何成功、一路被拒 → 實際只打 1 台', async () => {
    const { res, calls, rows } = await run(15, [])
    expect(calls).toBe(1)
    expect(res.autoStopped).toBe(true)
    expect(rows.filter((r) => r.state === 'stopped')).toHaveLength(14)
  })

  it('先成功 7 台再一路被拒 → 實際被拒最多 3 台', async () => {
    const { res, rejected, rows } = await run(15, [1, 2, 3, 4, 5, 6, 7])
    expect(rejected).toBe(3)
    expect(res.autoStopped).toBe(true)
    expect(rows.some((r) => r.state === 'waiting' || r.state === 'running')).toBe(false)
  })

  it('中間有成功 → 連續數歸零，照樣往下跑', async () => {
    const { res, calls } = await run(12, [1, 4, 7, 10])
    expect(calls).toBe(12)
    expect(res.autoStopped).toBe(false)
  })

  it('防鎖死擋下的不算被拒，整批跑完', async () => {
    const rows = mk(8)
    let calls = 0
    const res = await runQueue(rows, async (r) => {
      calls++
      await later()
      r.state = 'failed'; r.message = '密碼已改（待負責人），沒有連線'
    }, 4)
    expect(calls).toBe(8)
    expect(res.autoStopped).toBe(false)
  })
})
