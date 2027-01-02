// U206③：首頁與 1.5 每日檢查的兩份來源清單內容不同，名稱要分得出來。
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const read = (p: string) => readFileSync(resolve(__dirname, '..', p), 'utf-8')

describe('U206③ 兩份來源清單改名', () => {
  it('首頁叫「全系統資料來源」、1.5 叫「檢查資料來源」', () => {
    const home = read('pages/v2/index.vue'), dc = read('pages/v2/dailycheck.vue')
    expect(home).toContain("label: '全系統資料來源'")
    expect(dc).toContain("{ k: 'sources', label: '檢查資料來源' }")
    expect(dc).toContain("label: '檢查資料來源', link:")
    expect(home).not.toContain("label: '資料來源'")
    expect(dc).not.toContain("label: '資料來源'")
    expect(dc).toContain('<summary>判斷依據與檢查資料來源</summary>')
    expect(dc).toContain('看這個檢查資料來源</NuxtLink>')
    expect(read('content/featureIndex.json')).toContain('"n": "檢查資料來源（每日檢查）"')
  })
})
