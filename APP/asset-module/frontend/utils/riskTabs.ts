// 1.3 設備風險頁籤（使用者 11-14「這也不用」）：track_uptime_enabled 關著（預設）時沒有「逾期未重開機」頁籤，預設頁籤是磁碟快滿。
export const RISK_TABS_BASE = ['disk', 'hardware', 'spof', 'contract', 'hk', 'src'] as const

/** 這次可用的頁籤 key（uptimeOn＝後端 /api/risk 的 uptime_enabled；沒回這個欄位＝舊後端，當作開著） */
export function riskTabKeys(uptimeOn: boolean | undefined): string[] {
  return [...(uptimeOn !== false ? ['uptime'] : []), ...RISK_TABS_BASE]
}

/** 網址的 tab 不在可用清單（例如關掉後還帶 tab=uptime）→ 第一個可用的 */
export function pickRiskTab(q: unknown, uptimeOn: boolean | undefined): string {
  const keys = riskTabKeys(uptimeOn)
  const t = String(q ?? '')
  return keys.includes(t) ? t : keys[0]
}

/** 1.3 要馬上處理的：磁碟「已滿」（最滿那顆 ≥100%，同 1.3 已滿卡）與硬體故障台數。1.1「要你處理」用（WR-N1 2.083.4）。
 *  只收這兩種：使用者 11-04 定 1.1 只放今天要動手的事，保固／EOS 這類長期待辦不上首頁（在 1.4、1.6）。 */
export function riskTodoCounts(risk: any): { full: number; fault: number } {
  const rows: any[] = risk?.hardware?.rows ?? []
  return { full: rows.filter(r => (r.disks ?? []).length && Math.round(r.disks[0].pct) >= 100).length,
           fault: rows.filter(r => (r.faults ?? []).length).length }
}
