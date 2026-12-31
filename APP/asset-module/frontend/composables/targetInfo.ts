// 納管視窗（批次／Windows）開窗時自己查每個位址的主機名、作業系統大類、系統等級，讓人按下去之前核對得了。
// 唯讀查詢；查不到（或整支失敗）回空的，畫面顯示「—」，絕不擋納管、也不少列。
export interface TargetInfo { name: string; os: string; level: string }

export async function loadTargetInfo(apiFetch: (url: string, opts?: any) => Promise<any>, ips: string[]): Promise<Record<string, TargetInfo>> {
  try {
    const got = await apiFetch('/api/v2/onboard/host-info', { method: 'POST', body: { ips } })
    return Object.fromEntries(ips.map(ip => [ip, { name: got?.[ip]?.hostname || '', os: got?.[ip]?.os_class || '', level: got?.[ip]?.biz_level || '' }]))
  } catch { return {} }
}
