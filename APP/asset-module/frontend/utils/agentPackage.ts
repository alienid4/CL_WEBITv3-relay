// Push Agent 安裝包：主機端腳本（backend/agent_scripts/bootstrap_watcher.sh）實際要的目錄與檔名。
// 跟腳本是否一致由 tests/agentPackage.spec.ts 讀腳本比對。
export const AGENT_INCOMING_DIR = '/var/lib/webit3-agent/incoming'
export const AGENT_WATCHER = '/opt/webit3-agent/bin/run_auto_web3.sh'
export const AGENT_WATCHER_LOG = '/caslog/webit3_agent/run_auto_web3.log'
export const AGENT_DATA_FILES = ['agent_key', 'collector_url'] as const

/** 腳本跑完、兩個資料檔傳到操作者自己的家目錄之後要跑的指令（共用暫存目錄別台帳號讀得到、也能先放假檔，不經過那裡）。
 *  install 一步放成 root 擁有、600；.ready 一定最後建（先建會撿到沒放完的任務） */
export function agentTaskCommands(ip: string): string[] {
  const dir = `${AGENT_INCOMING_DIR}/webit3_${ip}`
  const files = AGENT_DATA_FILES.map(f => `~/${f}`).join(' ')
  return [
    `chmod 600 ${files}`,
    `sudo mkdir ${dir}`,
    `sudo install -o root -g root -m 600 ${files} ${dir}/`,
    `rm -f ${files}`,
    `sudo touch ${dir}/.ready`,
    `sudo ${AGENT_WATCHER}`,
  ]
}
