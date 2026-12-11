// WR-N5 一鍵開工單：草稿內容（假資料 192.0.2.x）
import { describe, expect, it } from 'vitest'
import { ticketDraft, ticketText } from '../utils/trackTicket'

const row = {
  id: 'hardware:SN1', cat_label: '硬體異常', level: '高', target: 'DEMO-AP01', ip: '192.0.2.11', systems: 'PAY',
  detail: '電源供應器 PSU2 故障', first_seen: '2026-12-06 09:12:33', deadline: '2026-12-08 09:12:33', notify: '王小明',
  advice: '通知機房／原廠報修', last_fix: { at: '2026-11-02', by: 'admin', note: '原廠換 PSU' }, link: '/v2/machine/SN1',
}

describe('一鍵開工單', () => {
  it('主旨帶等級、類別、對象、狀況', () => {
    expect(ticketDraft(row).subject).toBe('[高][硬體異常] DEMO-AP01：電源供應器 PSU2 故障')
  })
  it('內容帶主機、建議、上次怎麼解決、完整連結與來源', () => {
    const b = ticketDraft(row, { origin: 'http://example.test', no: 'T3', now: '2026-12-07 10:00' }).body
    expect(b).toContain('對象：DEMO-AP01（192.0.2.11）')
    expect(b).toContain('建議處理：通知機房／原廠報修')
    expect(b).toContain('上次怎麼解決：2026-11-02 admin：原廠換 PSU')
    expect(b).toContain('證據：http://example.test/v2/machine/SN1')
    expect(b).toContain('第一次出現：2026-12-06 09:12')
    expect(b).toContain('來源：IT 戰情室 1.4 追蹤處理・第 T3 項・代號 hardware:SN1・產生於 2026-12-07 10:00')
  })
  it('缺的欄位整行不出現，不寫空值', () => {
    const b = ticketDraft({ target: 'X', cat_label: '單點風險' }).body
    expect(b).not.toContain('業務系統')
    expect(b).not.toContain('上次怎麼解決')
    expect(b).not.toContain('undefined')
    expect(b).not.toContain('null')
  })
  it('狀況太長時主旨截斷', () => {
    const d = ticketDraft({ target: 'X', detail: 'a'.repeat(60) })
    expect(d.subject.endsWith('…')).toBe(true)
    expect(ticketText(d).startsWith('主旨：X：')).toBe(true)
  })
})
