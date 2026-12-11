// @ts-nocheck
// Linux 事故檢查報告判讀規則（釘版複本，不要在這裡改）。來源：AI_note/tools/linux_check/judge.js（linux_check v0.1.0 那一版）
// 來源 SHA-256：b3efb23d5f5cdb22ed3f17f0967229dc63ce017e2520905d83369980f0bf00d9
// 更新方式：工具出新版後跑 scratchpad 的 pin 腳本（或手動複製 //@@JUDGE_START～//@@JUDGE_END 段，最後一行改成 ES export），並更新上面兩行。
//@@JUDGE_START
// linux_check 判讀（純程式規則，不用 AI）。等級：red＝影響或即將影響營運；yellow＝要排程處理或趨勢變壞；blue＝提醒；gray＝查不到（盲區）；green＝這項沒看到異常。
// 每項一定產出（查不到就灰，項次不飄）；截斷的證據不給綠；事後收集要明講只代表收集當下（同 aix_check v0.3 檢核結論）。
const RULES={version:"lrules-2026.12-09.3",
 cpu_idle:{red:5,yellow:15}, runq_per_cpu:{red:2,yellow:1}, steal_pct:{yellow:10}, iowait_pct:{yellow:20},
 mem_avail_pct:{red:5,yellow:10}, swap_pct:{red:90,yellow:70}, swap_io_kbs:{red:1000,yellow:100}, swap_pages_s:{red:1000,yellow:100},
 fs_pct:{red:98,yellow:90}, fs_ipct:{red:98,yellow:90}, fd_pct:{red:90,yellow:70}, dstate:{red:20,yellow:5},
 disk_await_ms:{red:50,yellow:20}, disk_util_pct:{yellow:90}, disk_min_iops:5,
 retrans_pct:{red:3,yellow:1}, retrans_min_pkts:100, close_wait:{red:200,yellow:50}, syn_recv:{yellow:100},
 ntp_offset_ms:{yellow:1000}, late_collect_min:15,
 rec_jump:{yellow:3}, rec_floor:{tps:100,mbps:10},
 cmp:{yellow:1.5,busy_points:20,min_days:3,max_age_days:14,med_hint:3,floor:{busy:20,runq_per_cpu:0.5,lat_ms:10}}};
const RULE_NOTE="門檻為起始值（【推論】業界常用經驗值，非 Red Hat 官方）；收滿 2 週正常日資料後改成「平常尖峰×1.5～2」。數字一律「≥ 門檻」就算。時間以台灣時區（+08:00）計算。sar 預設每 10 分鐘取樣一次，短於取樣間隔的尖峰會被平均掉。";

function num(s){if(s==null)return NaN;s=String(s).trim().replace(/%$/,"");const m=s.match(/^(-?[\d.]+)([KMGT]?)$/);if(!m)return NaN;return parseFloat(m[1])*({"":1,K:1e3,M:1e6,G:1e9,T:1e12})[m[2]]}
const avg=a=>{a=a.filter(isFinite);return a.length?a.reduce((x,y)=>x+y,0)/a.length:NaN}, max=a=>{a=a.filter(isFinite);return a.length?Math.max(...a):NaN};
const r1=x=>isFinite(x)?Math.round(x*10)/10:"—";
function lvl(v,t,low){
 if(!isFinite(v))return"gray";
 if(low){if(t.red!=null&&v<t.red)return"red";if(t.yellow!=null&&v<t.yellow)return"yellow";return"green"}
 if(t.red!=null&&v>=t.red)return"red";if(t.yellow!=null&&v>=t.yellow)return"yellow";return"green"}
const ORDER=["red","yellow","blue","gray","green"];
const worst=ls=>ORDER.find(l=>ls.includes(l))||"green";
const tw=d=>{const x=new Date(+d+8*3600e3);const p=n=>String(n).padStart(2,"0");return`${x.getUTCFullYear()}/${p(x.getUTCMonth()+1)}/${p(x.getUTCDate())} ${p(x.getUTCHours())}:${p(x.getUTCMinutes())}`};
const isoz=s=>{const m=String(s||"").match(/^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})([+-]\d{2})(\d{2})$/);return m?new Date(m[1]+m[2]+":"+m[3]):s?new Date(String(s).slice(0,19)+"+08:00"):null};
const runStart=D=>D.run&&D.run.start?isoz(D.run.start):null;
const tzOf=D=>{const m=String(D.run&&D.run.start||"").match(/([+-]\d{2})(\d{2})$/);return m?m[1]+":"+m[2]:"+08:00"};
const incTime=(D,hm)=>{const d=D.incident&&D.incident.date;if(!d)return null;return new Date(`${d.slice(0,4)}-${d.slice(4,6)}-${d.slice(6,8)}T${hm||"00:00"}:00${tzOf(D)}`)};
// shell 組 JSON 時把 0x80～0xFF 逐位元組寫成 \u00XX，這裡還原（整段合法 UTF-8 才轉，否則逐行試）
const u8=s=>{if(typeof s!=="string"||!/[\u0080-ÿ]/.test(s)||/[^\u0000-ÿ]/.test(s)||typeof TextDecoder==="undefined")return s;
 const b=x=>Uint8Array.from(x,c=>c.charCodeAt(0)),dec=x=>new TextDecoder("utf-8",{fatal:true}).decode(b(x));
 try{return dec(s)}catch(e){return s.split("\n").map(l=>{try{return dec(l)}catch(e2){return l}}).join("\n")}};
const median=a=>{a=a.filter(isFinite).sort((x,y)=>x-y);if(!a.length)return NaN;const h=a.length>>1;return a.length%2?a[h]:(a[h-1]+a[h])/2};
// 指令輸出切成「表頭＋資料列」：hdr 判斷表頭那一行，回傳 [{欄名:值}] 的多個區塊（iostat、vmstat 每次取樣各一塊）
const blocks=(t,isHdr)=>{const B=[];let H=null;String(t||"").split("\n").forEach(l=>{const r=l.trim().split(/\s+/);if(!r[0])return;
 if(isHdr(r)){H=r;B.push([]);return}if(H&&B.length&&r.length===H.length){const o={};H.forEach((k,i)=>o[k]=r[i]);B[B.length-1].push(o)}});return B};
// sar：表頭是「時間 + 英文欄名」，資料是「時間 + 數字」；12 小時制（AM/PM）也接受；Average／RESTART 不算
const hm=s=>{const m=String(s||"").match(/^(\d{1,2}):(\d{2})/);return m?+m[1]*60+(+m[2]):NaN};
function sarParse(t){const L=String(t||"").split("\n");let H=null;const rows=[];
 const head=L.find(l=>/^Linux\s/.test(l))||"";const dm=head.match(/(\d{4})-(\d{2})-(\d{2})/)||head.match(/(\d{2})\/(\d{2})\/(\d{2,4})/);
 let date="";if(dm)date=dm[0].includes("-")?dm[1]+dm[2]+dm[3]:(dm[3].length===2?"20"+dm[3]:dm[3])+dm[1]+dm[2];
 const cpus=num((head.match(/\((\d+) CPU\)/)||[])[1]);
 L.forEach(l=>{let r=l.trim().split(/\s+/);if(!/^\d{1,2}:\d{2}:\d{2}$/.test(r[0]||""))return;
  if(r[1]==="AM"||r[1]==="PM"){let h=+r[0].slice(0,2)%12;if(r[1]==="PM")h+=12;r=[String(h).padStart(2,"0")+r[0].slice(2)].concat(r.slice(2))}
  if(/RESTART/.test(l))return;
  // 第二欄是英文就是表頭（CPU、runq-sz、DEV、IFACE…）；例外：表頭第二欄是 CPU／DEV／IFACE 時，資料列第二欄是裝置名（all、sda、eth0），後面全是數字
  if(r.length>1&&/^[A-Za-z%]/.test(r[1])){const isData=H&&r.length===H.length&&/^(CPU|DEV|IFACE)$/.test(H[1])&&!r.slice(2).some(x=>/^[A-Za-z%]/.test(x));if(!isData){H=r;return}}
  if(H&&r.length===H.length){const o={time:r[0]};H.forEach((k,i)=>{if(i)o[k]=/^(CPU|DEV|IFACE)$/.test(k)?r[i]:num(r[i])});rows.push(o)}});
 return{date,cpus,rows}}

function judge(D,opts){opts=opts||{};
 (D.items||[]).forEach(it=>{if(!it.u8){it.out=u8(it.out);it.cmd=u8(it.cmd);it.u8=1}});
 const I={};(D.items||[]).forEach(it=>I[it.id]=it);
 const ok=id=>!!(I[id]&&I[id].rc===0&&typeof I[id].out==="string");
 const out=id=>ok(id)?I[id].out:"";
 const C=[];
 const add=(area,name,level,value,ref,rule,ev,detail)=>{ev=ev.filter(e=>I[e]);
  const cut=ev.filter(e=>I[e].truncated);
  if(cut.length&&level==="green"){level="gray";value+="（輸出被截斷，只看到前段，不能算正常）"}
  C.push({area,name,level,value:String(value),ref,rule,ev,detail:detail||""})};
 const gray=(area,name,why,ev)=>add(area,name,"gray",why,"","",ev);
 const ncpu=num(out("nproc").trim());
 const memKB=k=>num((out("meminfo").match(new RegExp("^"+k+":\\s+(\\d+)","m"))||[])[1]);
 const iy=String(D.incident&&D.incident.date||"");

 // CPU／換頁：vmstat -w 1 5（第一筆是開機以來平均，略過）
 {const B=blocks(out("vmstat_t"),r=>r[0]==="r"&&r.includes("id"));const rows=B.flat();const vs=rows.length>1?rows.slice(1):rows;
  if(vs.length){const g=k=>avg(vs.map(r=>num(r[k])));const id=g("id"),us=g("us"),sy=g("sy"),wa=g("wa"),st=g("st"),rq=g("r"),sw=g("si")+g("so");
   add("CPU","CPU 閒置",lvl(id,RULES.cpu_idle,true),`閒置 ${r1(id)}%（使用者 ${r1(us)}、系統 ${r1(sy)}、等 I/O ${r1(wa)}、被偷 ${r1(st)}）`,`紅 <${RULES.cpu_idle.red}%、黃 <${RULES.cpu_idle.yellow}%`,`vmstat 取樣 ${vs.length} 次平均（略過開機以來那筆）`,["vmstat_t"]);
   const q=Math.max(0,rq-1)/ncpu;   // Linux 的 r 含正在跑的（含 vmstat 自己），扣 1（檢核 13）
   add("CPU","等 CPU 的程式數",isFinite(q)?lvl(q,RULES.runq_per_cpu):"gray",`平均 ${r1(rq)} 個／CPU ${isFinite(ncpu)?ncpu:"?"} 顆`,`紅 ≥${RULES.runq_per_cpu.red} 倍、黃 ≥${RULES.runq_per_cpu.yellow} 倍 CPU 數`,"vmstat r 欄（Linux 的 r 含正在跑的）",["vmstat_t","nproc"]);
   add("CPU","CPU 被虛擬化平台偷走（steal）",isFinite(st)?lvl(st,RULES.steal_pct):"gray",`${r1(st)}%`,`黃 ≥${RULES.steal_pct.yellow}%`,"vmstat st；VM 上 st 高＝ESXi 主機 CPU 不夠分，要請 VMware 管理者看",["vmstat_t"]);
   add("記憶體","換頁（swap 讀寫）",lvl(sw,RULES.swap_io_kbs),`${r1(sw)} KB/秒（讀回 ${r1(g("si"))}、寫出 ${r1(g("so"))}）`,`紅 ≥${RULES.swap_io_kbs.red}、黃 ≥${RULES.swap_io_kbs.yellow} KB/秒`,"vmstat si、so",["vmstat_t","meminfo"]);}
  else{["CPU 閒置","等 CPU 的程式數","CPU 被虛擬化平台偷走（steal）"].forEach(n=>gray("CPU",n,"讀不到",["vmstat_t"]));gray("記憶體","換頁（swap 讀寫）","讀不到",["vmstat_t"]);}}
 {const m=out("loadavg").trim().split(/\s+/);
  if(m.length>=3&&isFinite(num(m[0])))add("CPU","系統負載（1/5/15 分）","blue",`${m[0]} / ${m[1]} / ${m[2]}（CPU ${isFinite(ncpu)?ncpu:"?"} 顆）`,"不判紅黃","Linux 負載含等 I/O（D 狀態）的程式，只列數字",["loadavg"]);
  else gray("CPU","系統負載（1/5/15 分）","讀不到",["loadavg"]);}
 // 記憶體可用量、swap 使用
 {const tot0=memKB("MemTotal"),av=memKB("MemAvailable"),hp=(memKB("HugePages_Total")||0)*(memKB("Hugepagesize")||0),tot=tot0-hp;
  if(tot>0&&isFinite(av)){const p=av/tot*100;add("記憶體","可用記憶體",lvl(p,RULES.mem_avail_pct,true),`可用 ${r1(p)}%（${Math.round(av/1024)}／${Math.round(tot/1024)} MB${hp>0?`；另有 HugePages 預留 ${Math.round(hp/1024)} MB 不算在內`:""}）`,`紅 <${RULES.mem_avail_pct.red}%、黃 <${RULES.mem_avail_pct.yellow}%`,"/proc/meminfo MemAvailable（含可回收的快取）",["meminfo","free"]);}
  else gray("記憶體","可用記憶體","讀不到",["meminfo"]);
  const st=memKB("SwapTotal"),sf=memKB("SwapFree");
  if(st>0&&isFinite(sf)){const p=(st-sf)/st*100;add("記憶體","swap 使用",lvl(p,RULES.swap_pct),`${r1(p)}%（${Math.round((st-sf)/1024)}／${Math.round(st/1024)} MB）`,`紅 ≥${RULES.swap_pct.red}%、黃 ≥${RULES.swap_pct.yellow}%`,"/proc/meminfo",["meminfo","swaps"]);}
  else if(st===0)add("記憶體","swap 使用","blue","這台沒有設 swap","沒設就提醒","記憶體用完時會直接觸發 OOM 砍程式",["meminfo","swaps"]);
  else gray("記憶體","swap 使用","讀不到",["meminfo"]);}
 // 系統紀錄（事故日 00:00 起）：journal 優先；journal 不能用才看 /var/log/messages 當天的列
 const MON=["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
 const msgDay=iy.length===8?`${MON[+iy.slice(4,6)-1]} ${String(+iy.slice(6,8)).padStart(2," ")} `:"";
 // journal 只在「有權限、有資料」時採用；非 root（Hint: You are currently not seeing messages…）、沒存檔（-- No entries --）、或事故後重開過，
 // 一律再看 /var/log/messages（傳統 Mmm dd 或 ISO 格式都收）（檢核 2、3、11）
 const jText=id=>ok(id)?out(id):"";
 const jHint=(jText("journal_err")+"\n"+jText("journal_k")).split("\n").filter(l=>!/^\d{4}-\d{2}-\d{2}T/.test(l)).some(l=>/not seeing messages|No journal files were found|^Failed to (?:open|get|read|iterate|determine|add|seek)/i.test(l));   // 只看 journalctl 自己印的提示列；日誌內容的 "Failed to start" 不算（221 實測 12-09）
 const jRows=id=>jText(id).split("\n").filter(l=>/^\d{4}-\d{2}-\d{2}T/.test(l));
 const isoDay=iy.length===8?`${iy.slice(0,4)}-${iy.slice(4,6)}-${iy.slice(6,8)}`:"";
 const bootSec=num(out("proc_uptime").trim().split(/\s+/)[0]),rs0=runStart(D),incS=incTime(D,D.incident&&D.incident.start||"00:00");
 const bootAfter=isFinite(bootSec)&&rs0&&incS&&new Date(rs0-bootSec*1000)>=incS;
 const jUse=ok("journal_err")&&!jHint,jHas=jUse&&jRows("journal_err").concat(jRows("journal_k")).length>0;
 const msgRows=ok("messages")?out("messages").split("\n").filter(l=>(msgDay&&l.startsWith(msgDay))||(isoDay&&l.startsWith(isoDay+"T"))):null;
 const logSrc=jHas&&!bootAfter?"journal":msgRows&&jUse?"journal+messages":msgRows?"messages":jUse&&D.is_root?"journal":"";
 const LL=!logSrc?null:(logSrc.startsWith("journal")?jRows("journal_err").concat(jRows("journal_k")):[]).concat(logSrc.endsWith("messages")?msgRows:[]);
 const logEv=logSrc==="journal"?["journal_err","journal_k"]:logSrc==="messages"?["messages"]:["journal_err","journal_k","messages"];
 const inWinLog=l=>{const s=(D.incident.start||""),e=(D.incident.end||"");if(!s||!e)return false;const iso=l.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2})/),old=l.match(/^\w{3}\s+\d+\s+(\d{2}):(\d{2})/);
  if(!iso&&!old)return false;const x=iso?iso[2]+":"+iso[3]:old[1]+":"+old[2];const same=!iso||iso[1]===isoDay;
  return s<=e?same&&x>=s&&x<=e:(same&&x>=s)||(!same&&x<=e)};   // 跨午夜：事故日的 start 之後＋隔天的 end 之前
 const OOM=/Out of memory|oom-kill|oom_reaper|Killed process \d+/i;
 const HW=/I\/O error|Hardware Error|Machine Check|\bmce:|EDAC|XFS \(.*\): (?:.*corrupt|metadata I\/O error|Internal error|Corruption)|xfs_.*error|Shutting down filesystem|EXT4-fs error|Remounting filesystem read-only|blk_update_request|Buffer I\/O error|SCSI error|rejecting I\/O to offline device|hung_task|blocked for more than \d+ seconds|soft lockup|hard LOCKUP|Kernel panic|watchdog: BUG|NETDEV WATCHDOG|Link is Down|fc_remote_port|rport-|multipathd.*(?:failing|remaining active paths: 0)/i;
 {const ev=logEv;
  if(!LL)gray("錯誤","系統錯誤紀錄（事故日起）",jHint?"journal 沒權限看全部（非 root），/var/log/messages 也讀不到":"journal 沒有資料、/var/log/messages 也讀不到",ev);
  else{const hw=LL.filter(l=>HW.test(l)&&!OOM.test(l)),oom=LL.filter(l=>OOM.test(l)),oth=logSrc.startsWith("journal")?jRows("journal_err").filter(l=>!HW.test(l)&&!OOM.test(l)):[];
   const tag=l=>(inWinLog(l)?"★ ":"  ")+l;
   add("錯誤","系統錯誤紀錄（事故日起）",hw.length?"red":oth.length?"yellow":"green",
    `硬體／磁碟／檔案系統／核心卡住 ${hw.length} 筆、其他錯誤 ${oth.length} 筆${logSrc==="messages"?"（journal 不能用，改看 /var/log/messages 當天；其他錯誤不分級）":logSrc==="journal+messages"?"（journal 不完整或事故後重開過，另外併看 /var/log/messages）":""}；落在事故時段內 ${hw.concat(oth).filter(inWinLog).length} 筆`,
    "硬體、I/O、檔案系統錯誤、核心卡住紅；其他 err 等級黃","journalctl -p err＋核心 warning 以上，事故日 00:00 起；★＝事故時段內",ev,hw.concat(oth).slice(0,300).map(tag).join("\n"));
   add("記憶體","記憶體不足砍程式（OOM）",oom.length?"red":"green",oom.length?`${oom.length} 筆（落在事故時段內 ${oom.filter(inWinLog).length} 筆）`:"沒有","有就紅","系統紀錄裡的 Out of memory／Killed process（事故日起）",ev,oom.slice(0,100).map(tag).join("\n"));}}
 if(!LL)gray("記憶體","記憶體不足砍程式（OOM）","讀不到系統紀錄",logEv);
 // 檔案系統空間／inode（排除記憶體與光碟類）
 const SKIPFS=/^(tmpfs|devtmpfs|squashfs|iso9660|udf|overlay|ramfs|proc|sysfs|cgroup2?|debugfs|tracefs|autofs|nsfs|fuse\..*)$/;
 {const pr=t=>String(t||"").split("\n").slice(1).map(l=>l.trim().split(/\s+/)).filter(r=>r.length>=7&&/%$/.test(r[5])&&(!SKIPFS.test(r[1])||(r[1]==="overlay"&&r.slice(6).join(" ")==="/"))).map(r=>({fs:r.slice(6).join(" "),type:r[1],p:num(r[5])}));
  const u=pr(out("df")),ii={};pr(out("df_i")).forEach(x=>ii[x.fs]=x.p);
  if(u.length){const fs=u.map(x=>{const i=ii[x.fs];return{...x,i,l:worst([lvl(x.p,RULES.fs_pct),isFinite(i)?lvl(i,RULES.fs_ipct):"green"])}});
   const top=fs.slice().sort((a,b)=>ORDER.indexOf(a.l)-ORDER.indexOf(b.l)||Math.max(b.p,b.i||0)-Math.max(a.p,a.i||0))[0];
   add("磁碟","檔案系統空間",worst(fs.map(x=>x.l)),`最需注意 ${top.fs} 空間 ${top.p}%／inode ${isFinite(top.i)?top.i+"%":"—"}；黃紅 ${fs.filter(x=>x.l!=="green").length} 個`,`紅 ≥${RULES.fs_pct.red}%、黃 ≥${RULES.fs_pct.yellow}%（inode 同）`,"df -PT（已排除 tmpfs、光碟等）",["df","df_i"],fs.filter(x=>x.l!=="green").map(x=>`${x.fs} ${x.p}%／inode ${isFinite(x.i)?x.i+"%":"—"}`).join("\n"));}
  else gray("磁碟","檔案系統空間","讀不到",["df"]);}
 // 檔案系統變唯讀（xfs／ext 被核心切成 ro 通常是磁碟或檔案系統出錯）
 {const L=out("mounts").split("\n").map(l=>l.split(" ")).filter(r=>r.length>=4&&/^(xfs|ext[234]|btrfs)$/.test(r[2]));
  if(L.length){const ro=L.filter(r=>/^ro(,|$)/.test(r[3]));add("磁碟","檔案系統變唯讀",ro.length?"red":"green",ro.length?`${ro.length} 個：${ro.map(r=>r[1]).join("、")}`:`${L.length} 個都是可寫`,"有 xfs／ext 掛成唯讀就紅（除非本來就設計成唯讀）","/proc/mounts",["mounts"],ro.map(r=>r.join(" ")).join("\n"));}
  else gray("磁碟","檔案系統變唯讀","讀不到",["mounts"]);}
 // 磁碟回應時間：iostat -dxk 1 3（第一塊開機以來，略過）；欄名依版本不同（r_await／w_await／await）
 {const B=blocks(out("iostat_d"),r=>/^Device:?$/.test(r[0]));const use=B.length>1?B.slice(1):B;
  const per={};use.flat().forEach(o=>{const d=o["Device:"]||o.Device;if(!d||/^(loop|sr|ram|fd)\d/.test(d))return;(per[d]=per[d]||[]).push(o)});
  const ds=Object.entries(per).map(([d,rs])=>{const g=k=>max(rs.map(r=>num(r[k])));const ra=g("r_await"),wa=g("w_await"),aw=g("await"),io=max(rs.map(r=>num(r["r/s"])+num(r["w/s"])));
   const sv=max([ra,wa,aw]);const busy=g("%util");const few=isFinite(io)&&io<RULES.disk_min_iops;   // 幾乎沒在用的磁碟偶發一筆慢不算（檢核 12）
   return{d,n:rs.length,busy,io,rs:isFinite(ra)?ra:aw,ws:isFinite(wa)?wa:aw,sv,l:worst([isFinite(sv)?(few?"green":lvl(sv,RULES.disk_await_ms)):"gray",busy>=RULES.disk_util_pct.yellow?"yellow":"green"])}});
  if(ds.length){const w=ds.slice().sort((a,b)=>ORDER.indexOf(a.l)-ORDER.indexOf(b.l)||b.sv-a.sv)[0];
   add("磁碟","磁碟回應時間",worst(ds.map(x=>x.l)),`最需注意 ${w.d} 讀 ${r1(w.rs)}ms／寫 ${r1(w.ws)}ms、忙 ${r1(w.busy)}%（共 ${ds.length} 個裝置）${B.length<2?"；只有一次取樣（是開機以來平均）":""}`,`紅 ≥${RULES.disk_await_ms.red}ms、黃 ≥${RULES.disk_await_ms.yellow}ms（每秒 I/O 不到 ${RULES.disk_min_iops} 次的不判）；忙 ≥${RULES.disk_util_pct.yellow}% 黃（SSD／陣列上 %util 參考用）`,"iostat -x 後兩次取樣",["iostat_d"],ds.map(x=>`${x.d}：忙 ${r1(x.busy)}% 讀 ${r1(x.rs)} 寫 ${r1(x.ws)}ms`).join("\n"));}
  else gray("磁碟","磁碟回應時間",I.iostat_d&&I.iostat_d.rc===127?"這台沒有 iostat（sysstat 沒裝）":"讀不到",["iostat_d"]);}
 // 多重路徑：path 狀態 failed／faulty／offline＝壞；整個裝置沒有好路徑＝紅
 {const it=I.multipath;
  if(it&&it.rc===127)add("磁碟","磁碟路徑（multipath）","green","這台沒有裝 multipath（不適用）","不適用","—",["multipath"]);
  else if(!ok("multipath"))gray("磁碟","磁碟路徑（multipath）","讀不到（通常要 root）",["multipath"]);
  else{const maps={};let cur=null;out("multipath").split("\n").forEach(l=>{const m=l.match(/^(\S+)\s.*\bdm-\d+\b/);if(m){cur=m[1];maps[cur]={ok:0,bad:[]};return}
    const p=l.match(/[\d#]+:[\d#]+:[\d#]+:[\d#]+\s+(\S+)\s+[\d#]+:[\d#]+\s+(\S+)\s+(\S+)\s+(\S+)/);if(cur&&p){/failed|faulty|offline|shaky/i.test(p[2]+" "+p[3]+" "+p[4])?maps[cur].bad.push(p[1]+" "+p[2]+" "+p[3]+" "+p[4]):maps[cur].ok++}});
   const ks=Object.keys(maps),dead=ks.filter(k=>maps[k].ok===0&&maps[k].bad.length),bad=ks.flatMap(k=>maps[k].bad.map(b=>k+"："+b));
   add("磁碟","磁碟路徑（multipath）",dead.length?"red":bad.length?"yellow":"green",!ks.length?"沒有多重路徑裝置":dead.length?`${dead.join("、")} 沒有可用路徑`:bad.length?`${bad.length} 條路徑壞掉`:`${ks.length} 個裝置路徑都正常`,"整個裝置沒路徑紅、壞一條黃","multipath -l（只讀拓撲）",["multipath"],bad.join("\n"));}}
 // 等 I/O 卡住的程式（D 狀態）；殭屍只提醒
 {const L=out("ps_stat").split("\n").slice(1).map(l=>l.trim().split(/\s+/)).filter(r=>r.length>=5);
  if(L.length){const dd=L.filter(r=>/^D/.test(r[2])),zz=L.filter(r=>/^Z/.test(r[2]));
   add("磁碟","等 I/O 卡住的程式（D 狀態）",lvl(dd.length,RULES.dstate),`${dd.length} 個${zz.length?`；殭屍程式 ${zz.length} 個`:""}`,`紅 ≥${RULES.dstate.red}、黃 ≥${RULES.dstate.yellow} 個`,"ps 單次快照；D＝在等磁碟或網路檔案系統回應，多了通常是儲存或 NFS 卡住；等待點（wchan）看卡在哪",["ps_stat"],dd.concat(zz).map(r=>`${r[2]} ${r[0]} ${r[1]} 等在 ${r[3]} ${r.slice(4).join(" ")}`).join("\n"));}
  else gray("磁碟","等 I/O 卡住的程式（D 狀態）","讀不到",["ps_stat"]);}
 // 網卡：ip -s link 前後兩次增量（errors 增加黃；dropped 只提醒——Linux 會把不認得的封包也算 dropped）
 {const P=t=>{const o={};let cur=null,mode=null,H=null;String(t||"").split("\n").forEach(l=>{const m=l.match(/^\d+:\s+([^:@\s]+)/);if(m){cur=m[1];o[cur]={};return}
   const h=l.trim().match(/^(RX|TX):\s+(.*)$/);if(h&&cur){mode=h[1];H=h[2].trim().split(/\s+/);return}
   if(cur&&mode&&H){const v=l.trim().split(/\s+/);if(v.length>=H.length&&v.every(x=>/^\d+$/.test(x))){H.forEach((k,i)=>o[cur][mode+"_"+k]=+v[i]);mode=null}}});return o};
  const a=P(out("iplink_1")),b=P(out("iplink_2")),nics=Object.keys(b).filter(n=>n!=="lo"&&a[n]);
  if(!ok("iplink_1")||!ok("iplink_2")||!nics.length)gray("網路","網卡（收集期間增量）","讀不到",["iplink_1","iplink_2"]);
  else{const rows=nics.map(n=>{const d=k=>(b[n][k]||0)-(a[n][k]||0);const e=d("RX_errors")+d("TX_errors"),dr=d("RX_dropped")+d("TX_dropped");
    return{n,l:e>0?"yellow":dr>0?"blue":"green",txt:e>0||dr>0?`錯誤 +${e}、丟棄 +${dr}`:"無增加",tot:`${n} 開機以來：RX 錯誤 ${b[n].RX_errors||0}、丟棄 ${b[n].RX_dropped||0}；TX 錯誤 ${b[n].TX_errors||0}、丟棄 ${b[n].TX_dropped||0}`}});
   add("網路","網卡（收集期間增量）",worst(rows.map(r=>r.l)),rows.map(r=>`${r.n} ${r.txt}`).join("；"),"錯誤增加黃；只有丟棄增加提醒","ip -s link 前後兩次",["iplink_1","iplink_2"],rows.map(r=>r.tot).join("\n"));}}
 // TCP 重傳率、listen 佇列滿：/proc/net/snmp、/proc/net/netstat 前後兩次
 {const kv=(t,p)=>{const L=String(t||"").split("\n").filter(l=>l.startsWith(p+":"));if(L.length<2)return{};const k=L[0].split(/\s+/).slice(1),v=L[1].split(/\s+/).slice(1);const o={};k.forEach((x,i)=>o[x]=num(v[i]));return o};
  const a=kv(out("snmp_1"),"Tcp"),b=kv(out("snmp_2"),"Tcp");
  if(isFinite(a.OutSegs)&&isFinite(b.OutSegs)){const ds=b.OutSegs-a.OutSegs,dr=b.RetransSegs-a.RetransSegs,p=ds>0?dr/ds*100:NaN;
   add("網路","TCP 重傳率（收集期間）",ds>=RULES.retrans_min_pkts?lvl(p,RULES.retrans_pct):"gray",ds>=RULES.retrans_min_pkts?`${r1(p)}%（送 ${ds}、重傳 ${dr}）`:`收集期間只送 ${ds} 包（<${RULES.retrans_min_pkts}），太少無法判斷`,`紅 ≥${RULES.retrans_pct.red}%、黃 ≥${RULES.retrans_pct.yellow}%（送出 ≥${RULES.retrans_min_pkts} 包才判）`,"/proc/net/snmp OutSegs、RetransSegs 前後相減",["snmp_1","snmp_2"]);}
  else gray("網路","TCP 重傳率（收集期間）","讀不到",["snmp_1","snmp_2"]);
  const x=kv(out("netstat_x_1"),"TcpExt"),y=kv(out("netstat_x_2"),"TcpExt");
  if(isFinite(x.ListenOverflows)&&isFinite(y.ListenOverflows)){const dq=(y.ListenOverflows-x.ListenOverflows)+((y.ListenDrops||0)-(x.ListenDrops||0))*0;
   add("網路","連線佇列滿被丟（收集期間）",dq>0?"yellow":"green",`增加 ${dq}（開機以來 ${y.ListenOverflows}）`,"有增加黃","/proc/net/netstat ListenOverflows",["netstat_x_1","netstat_x_2"]);}
  else gray("網路","連線佇列滿被丟（收集期間）","讀不到",["netstat_x_1","netstat_x_2"]);}
 // 連線狀態（ss -tan）；狀態名稱統一成 netstat 的寫法，報告與戰情室共用
 const conns=[];const SN={ESTAB:"ESTABLISHED","CLOSE-WAIT":"CLOSE_WAIT","SYN-RECV":"SYN_RCVD","SYN-SENT":"SYN_SENT","TIME-WAIT":"TIME_WAIT","FIN-WAIT-1":"FIN_WAIT_1","FIN-WAIT-2":"FIN_WAIT_2","LAST-ACK":"LAST_ACK",UNCONN:"UNCONN",LISTEN:"LISTEN",CLOSING:"CLOSING"};
 {out("ss_tan").split("\n").slice(1).map(l=>l.trim().split(/\s+/)).filter(r=>r.length>=5&&SN[r[0]]).forEach(r=>{const hp=s=>{const i=s.lastIndexOf(":");return[s.slice(0,i),s.slice(i+1)]};
   conns.push({st:SN[r[0]],lp:hp(r[3])[1],rh:hp(r[4])[0],local:r[3],remote:r[4]})});
  if(ok("ss_tan")){const n=s=>conns.filter(c=>c.st===s).length;const cw=n("CLOSE_WAIT"),sr=n("SYN_RCVD");
   add("連線","CLOSE_WAIT（對方已關、我方沒關）",lvl(cw,RULES.close_wait),`${cw} 條`,`紅 ≥${RULES.close_wait.red}、黃 ≥${RULES.close_wait.yellow}`,"ss -tan 單次快照",["ss_tan"]);
   add("連線","SYN_RCVD（連線建立中卡住）",lvl(sr,RULES.syn_recv),`${sr} 條`,`黃 ≥${RULES.syn_recv.yellow}`,"ss -tan 單次快照",["ss_tan"]);}
  else{gray("連線","CLOSE_WAIT（對方已關、我方沒關）","讀不到",["ss_tan"]);gray("連線","SYN_RCVD（連線建立中卡住）","讀不到",["ss_tan"]);}}
 // 檔案代碼用量
 {const r=out("file_nr").trim().split(/\s+/).map(num);
  if(r.length>=3&&r[2]>0){const p=r[0]/r[2]*100;add("上限","系統開檔數（file-nr）",lvl(p,RULES.fd_pct),`${r[0]}／${r[2]>1e12?"不限":r[2]}（${r1(p)}%）`,`紅 ≥${RULES.fd_pct.red}%、黃 ≥${RULES.fd_pct.yellow}%`,"/proc/sys/fs/file-nr；單一程式的上限（ulimit -n）另外看",["file_nr"]);}
  else gray("上限","系統開檔數（file-nr）","讀不到",["file_nr"]);}
 // 服務：systemd 失敗的單元
 {if(!ok("failed"))gray("服務","systemd 失敗的服務",I.failed&&I.failed.rc===127?"這台沒有 systemd（RHEL 6？）":"讀不到",["failed"]);
  else{const L=out("failed").split("\n").filter(l=>/\sfailed\s/.test(l));add("服務","systemd 失敗的服務",L.length?"yellow":"green",L.length?`${L.length} 個：${L.map(l=>l.trim().split(/\s+/)[0]).slice(0,8).join("、")}`:"沒有","有就黃（可能是平常就壞的，請跟平常比）","systemctl --failed",["failed"],L.join("\n"));}}
 // 開機時間：/proc/uptime 秒數；事故日 00:00 之後才開機＝紅
 {const sec=num(out("proc_uptime").trim().split(/\s+/)[0]),st=runStart(D),dd=incTime(D,"00:00");
  if(isFinite(sec)&&st&&dd){const boot=new Date(st-sec*1000),after=boot>=dd,mins=sec/60;
   add("主機","開機時間",after?"red":"green",`約 ${tw(boot)} 開機（已開 ${Math.floor(mins/1440)} 天 ${Math.floor(mins%1440/60)} 小時）`,"事故日當天或之後重開機紅","/proc/uptime 推算（台灣時間）；重開紀錄看 last -x",["proc_uptime","last"]);}
  else gray("主機","開機時間","讀不到",["proc_uptime"]);}
 // 校時：chrony 優先，沒有才看 ntpd
 {const t=out("chrony_t");
  if(t){const leap=(t.match(/Leap status\s*:\s*(.+)/)||[])[1]||"",m=t.match(/System time\s*:\s*([\d.]+) seconds (fast|slow)/),off=m?num(m[1])*1000:NaN;
   const lv=/Not synchronised/i.test(leap)?"yellow":isFinite(off)&&off>=RULES.ntp_offset_ms.yellow?"yellow":"green";
   add("主機","校時（chrony）",lv,/Not synchronised/i.test(leap)?"chrony 在跑但沒有同步":`同步中（${leap.trim()}），偏差 ${r1(off)}ms`,`沒同步或偏差 ≥${RULES.ntp_offset_ms.yellow}ms 黃`,"chronyc tracking",["chrony_t","chrony_s","timedate"]);}
  else if(ok("ntpq")&&!/refused|No association|timed out/i.test(out("ntpq"))){const pe=out("ntpq").split("\n").filter(l=>/^[*+#o\-x. ]\S+\s+\S+\s+\d+/.test(l)),sync=pe.find(l=>l.startsWith("*")||l.startsWith("o")),off=sync?num(sync.trim().split(/\s+/)[8]):NaN;
   add("主機","校時（ntpd）",!sync?"yellow":Math.abs(off)>=RULES.ntp_offset_ms.yellow?"yellow":"green",!sync?"ntpd 在跑但沒有同步來源":`同步中，偏差 ${r1(off)}ms`,`沒同步來源或偏差 ≥${RULES.ntp_offset_ms.yellow}ms 黃`,"ntpq -pn",["ntpq","timedate"]);}
  else{const td=out("timedate"),y=/synchronized:\s*yes/i.test(td);
   add("主機","校時",td?(y?"green":"blue"):"gray",td?(y?"timedatectl 顯示已同步（看不到偏差）":"chrony／ntpd 都沒在跑（時間可能漂移，多台比對 log 時間要小心）"):"讀不到","沒跑提醒","timedatectl",["chrony_t","ntpq","timedate"]);}}

 // ===== 事故時段：sar 錄製（sysstat，預設 10 分鐘一筆） =====
 // 跟 aix_check 一樣比兩件事：絕對門檻＋「事故時段最高 ÷ 前後中位數」≥ rec_jump 倍
 const rec={rows:[],disks:[],why:"",from:"",to:"",base:{},src:"sar"};
 const cmp={days:[],metrics:[],why:"",custom:!!opts.days,min_days:RULES.cmp.min_days,x:RULES.cmp.yellow};
 const s0=hm(D.incident&&D.incident.start);let e0=hm(D.incident&&D.incident.end);
 const xm=isFinite(s0)&&isFinite(e0)&&e0<s0;if(xm)e0+=1440;
 const tt=t=>xm&&isFinite(t)&&t<s0-60?t+1440:t;
 const inW=t=>isFinite(s0)&&isFinite(e0)&&isFinite(t)&&t>=s0-10&&t<=e0+10;    // sar 10 分鐘一筆：前後各放寬 10 分鐘
 const why1=id=>!I[id]?`${id} 沒有收`:I[id].rc!==0?`${id} ${I[id].rc===124?"逾時":I[id].rc===127?"這台沒有 sar":"失敗（rc "+I[id].rc+"）"}`:"";
 // 一天份的 sar（pfx＝sar 或 base_YYMMDD）→ 每個時間點一列＋每顆磁碟一列；ymd＝這份應該是哪一天（核對檔頭）
 const day=(pfx,ymd)=>{const P={},bad={};["u","q","r","W","b","d","n","e"].forEach(k=>{const id=`${pfx}_${k}`;if(!I[id])return;const p=sarParse(out(id));P[k]=p;
   bad[k]=I[id].truncated?"被截斷":I[id].rc===124?"逾時":I[id].rc!==0?`失敗（rc ${I[id].rc}）`:!p.date&&ymd?"檔頭讀不到日期，無法確認是哪一天，不採信":p.date&&ymd&&p.date!==ymd?`檔頭日期 ${p.date} 不是 ${ymd}（sar 檔每月輪替，這是別的月份）`:""});
  const by={};const row=x=>{const t=tt(hm(x.time));return by[x.time]||(by[x.time]={time:x.time,t,win:inW(t)})};
  const g=k=>P[k]&&!bad[k]?P[k].rows:[];
  g("u").filter(x=>x.CPU==="all").forEach(x=>Object.assign(row(x),{id:x["%idle"],us:x["%user"],sy:x["%system"],wa:x["%iowait"],stl:x["%steal"]}));
  g("q").forEach(x=>Object.assign(row(x),{runq:isFinite(x["ldavg-1"])?x["ldavg-1"]:x["runq-sz"],rqi:x["runq-sz"],blk:x.blocked}));   // runq-sz 是瞬間值會誤報（221 實測閒置 88% 時衝到 6），改用 ldavg-1
  g("W").forEach(x=>Object.assign(row(x),{swp:(x["pswpin/s"]||0)+(x["pswpout/s"]||0)}));
  g("r").forEach(x=>Object.assign(row(x),{kbavail:x.kbavail}));
  g("b").forEach(x=>Object.assign(row(x),{tps:x.tps,dmb:((x["bread/s"]||0)+(x["bwrtn/s"]||0))*512/1e6}));
  const nm={};g("n").filter(x=>x.IFACE!=="lo").forEach(x=>{const r=row(x);r.nmb=(isFinite(r.nmb)?r.nmb:0)+((x["rxkB/s"]||0)+(x["txkB/s"]||0))/1024});
  g("e").filter(x=>x.IFACE!=="lo").forEach(x=>{const r=row(x);r.rdrp=Math.max(isFinite(r.rdrp)?r.rdrp:0,(x["rxerr/s"]||0)+(x["txerr/s"]||0));r.xdrp=Math.max(isFinite(r.xdrp)?r.xdrp:0,(x["rxdrop/s"]||0)+(x["txdrop/s"]||0))});
  const disks=g("d").filter(x=>x.DEV&&!/^(loop|sr|ram)\d/.test(x.DEV)).map(x=>{const t=tt(hm(x.time));const aw=isFinite(x.await)?x.await:NaN;
   return{time:x.time,t,win:inW(t),d:x.DEV,busy:x["%util"],tps:x.tps,art:aw,awt:aw,aqw:isFinite(x["aqu-sz"])?x["aqu-sz"]:x["avgqu-sz"],lat:aw,mrt:NaN,mwt:NaN}});
  const cpus=(P.u&&P.u.cpus)||NaN;
  return{rows:Object.values(by).sort((a,b)=>a.t-b.t),disks,bad,cpus}};
 const T=day("sar",iy);
 rec.rows=T.rows;rec.disks=T.disks;const lc=isFinite(ncpu)?ncpu:T.cpus;rec.lcpu=lc;
 if(rec.rows.length){rec.from=rec.rows[0].time;rec.to=rec.rows[rec.rows.length-1].time}
 const W=rec.rows.filter(r=>r.win),Bk=rec.rows.filter(r=>!r.win);
 ["tps","dmb","nmb"].forEach(k=>rec.base[k]=median(Bk.map(r=>r[k])));
 const FL={tps:RULES.rec_floor.tps,dmb:RULES.rec_floor.mbps,nmb:RULES.rec_floor.mbps};
 const jump=k=>{const w=max(W.map(r=>r[k])),b=rec.base[k];const hit=isFinite(w)&&w>=FL[k]&&isFinite(b)&&(b<=0||w/b>=RULES.rec_jump.yellow);/* 沒有前後基準不判暴增（檢核 7） */return{w,b,x:isFinite(w)&&b>0?w/b:NaN,hit}};
 rec.jumpRow=(k,v)=>FL[k]!=null&&isFinite(v)&&v>=FL[k]&&isFinite(rec.base[k])&&(rec.base[k]<=0||v/rec.base[k]>=RULES.rec_jump.yellow);
 const jt=(n,j,u)=>`${n} 最高 ${r1(j.w)}${u}（${isFinite(j.b)?"前後中位數 "+r1(j.b)+u+(isFinite(j.x)?"，"+r1(j.x)+" 倍":""):"沒有前後基準"}）`;
 const evN=["sar_info","sar_skip","sar_stop"],evR=evN;   // 每項只放自己用到的報表，免得一份被截斷其他全部連坐變灰（檢核 9）
 const skip=(out("sar_skip")||out("sar_stop")).trim();
 const badTxt=Object.entries(T.bad).filter(([k,v])=>v).map(([k,v])=>`sar -${k} ${v}`).join("；");
 const noW=id=>skip||(!isFinite(s0)||!isFinite(e0)?"沒有給事故時段（-s/-e），不讀 sar 錄製":why1(id)||badTxt||(rec.rows.length?`錄製資料 ${rec.from}～${rec.to} 沒涵蓋事故時段 ${D.incident.start}～${D.incident.end}`:"沒有 sar 錄製報表"));
 rec.why=W.length?"":noW("sar_u");
 const RJ=`或事故時段最高 ≥ 前後中位數 ${RULES.rec_jump.yellow} 倍（黃）`,RR="sar 錄製（預設 10 分鐘平均；短於取樣間隔的尖峰會被平均掉，綠燈只代表平均沒看到）；事故時段前後各放寬 10 分鐘";
 if(!W.some(r=>isFinite(r.id)))gray("事故時段","事故時段 CPU（sar）",noW("sar_u"),evN.concat(["sar_u","sar_q"]));
 else{const idm=Math.min(...W.map(r=>r.id).filter(isFinite)),rq=max(W.map(r=>r.runq)),q=isFinite(lc)&&lc>0?rq/lc:NaN,wa=max(W.map(r=>r.wa)),stl=max(W.map(r=>r.stl));
  add("事故時段","事故時段 CPU（sar）",worst([lvl(idm,RULES.cpu_idle,true),isFinite(q)?lvl(q,RULES.runq_per_cpu):"green",isFinite(wa)?lvl(wa,RULES.iowait_pct):"green",isFinite(stl)?lvl(stl,RULES.steal_pct):"green"]),
   `${W.length} 筆：最低閒置 ${r1(idm)}%、1 分鐘負載最高 ${r1(rq)}（CPU ${isFinite(lc)?lc:"?"} 顆）、等 I/O 最高 ${r1(wa)}%、被偷最高 ${r1(stl)}%`,
   `閒置紅 <${RULES.cpu_idle.red}%、黃 <${RULES.cpu_idle.yellow}%；1 分鐘負載紅 ≥${RULES.runq_per_cpu.red}、黃 ≥${RULES.runq_per_cpu.yellow} 倍 CPU 數；等 I/O ≥${RULES.iowait_pct.yellow}% 黃；被偷 ≥${RULES.steal_pct.yellow}% 黃`,RR,evN.concat(["sar_u","sar_q"]));}
 {const sw=max(W.map(r=>r.swp)),tot=memKB("MemTotal"),av=Math.min(...W.map(r=>r.kbavail).filter(isFinite)),ap=tot>0&&isFinite(av)?av/tot*100:NaN;
  if(!W.length||(!isFinite(sw)&&!isFinite(ap)))gray("事故時段","事故時段記憶體（sar）",W.length?"sar 沒有 swap／可用記憶體欄位":noW("sar_W"),evN.concat(["sar_W","sar_r"]));
  else add("事故時段","事故時段記憶體（sar）",worst([isFinite(sw)?lvl(sw,RULES.swap_pages_s):"green",isFinite(ap)?lvl(ap,RULES.mem_avail_pct,true):"green"]),
   `swap 讀寫最高 ${r1(sw)} 頁/秒${isFinite(ap)?`、可用記憶體最低 ${r1(ap)}%`:"（這版 sar 沒有可用記憶體欄）"}`,`swap 紅 ≥${RULES.swap_pages_s.red}、黃 ≥${RULES.swap_pages_s.yellow} 頁/秒；可用記憶體紅 <${RULES.mem_avail_pct.red}%、黃 <${RULES.mem_avail_pct.yellow}%`,RR,evN.concat(["sar_W","sar_r"]));}
 const WD=rec.disks.filter(x=>x.win);
 if(!W.some(r=>isFinite(r.tps))&&!WD.length)gray("事故時段","事故時段磁碟（sar）",noW("sar_d"),evN.concat(["sar_b","sar_d"]));
 else{const jt1=jump("tps"),jm=jump("dmb"),jl=jt1.hit||jm.hit?"yellow":"green";
  const WDa=WD.filter(x=>!(isFinite(x.tps)&&x.tps<RULES.disk_min_iops)),wd=WDa.slice().sort((a,b)=>(b.lat||0)-(a.lat||0))[0],wb=WD.slice().sort((a,b)=>(b.busy||0)-(a.busy||0))[0];
  const lv=WD.length?worst([wd?lvl(wd.lat,RULES.disk_await_ms):"green",wb&&wb.busy>=RULES.disk_util_pct.yellow?"yellow":"green",jl]):jl==="green"?"gray":jl;
  add("事故時段","事故時段磁碟（sar）",lv,
   `${WD.length&&!wd?"每秒 I/O 都不到 "+RULES.disk_min_iops+" 次，回應時間不判；":""}${wd?`最慢 ${wd.d}（${wd.time}）平均回應 ${r1(wd.lat)}ms、佇列 ${r1(wd.aqw)}；最忙 ${wb.d}（${wb.time}）${r1(wb.busy)}%；`:WD.length?"":`沒有每顆磁碟的錄製（${why1("sar_d")||"沒有事故時段的資料"}），延遲無法判斷；`}${jt("I/O 次數",jt1,"/秒")}；${jt("傳輸量",jm," MB/秒")}`,
   `平均回應紅 ≥${RULES.disk_await_ms.red}ms、黃 ≥${RULES.disk_await_ms.yellow}ms；忙碌 ≥${RULES.disk_util_pct.yellow}% 黃；${RJ}（I/O 至少 ${RULES.rec_floor.tps}/秒、傳輸至少 ${RULES.rec_floor.mbps} MB/秒才算）`,RR,evN.concat(["sar_b","sar_d"]),
   WD.filter(x=>x.lat>=RULES.disk_await_ms.yellow||x.busy>=RULES.disk_util_pct.yellow).map(x=>`${x.time} ${x.d} 忙 ${r1(x.busy)}% 回應 ${r1(x.lat)}ms 佇列 ${r1(x.aqw)}`).join("\n"));}
 if(!W.some(r=>isFinite(r.nmb)))gray("事故時段","事故時段網路（sar）",noW("sar_n"),evN.concat(["sar_n","sar_e"]));
 else{const er=max(W.map(r=>r.rdrp)),dp=max(W.map(r=>r.xdrp)),jn=jump("nmb");
  add("事故時段","事故時段網路（sar）",er>0||jn.hit?"yellow":"green",`網卡錯誤最高 ${isFinite(er)?r1(er):"—"} 個/秒、丟棄最高 ${isFinite(dp)?r1(dp):"—"} 個/秒；${jt("傳輸量",jn," MB/秒")}`,`有網卡錯誤黃（丟棄只列數字）；${RJ}，至少 ${RULES.rec_floor.mbps} MB/秒才算`,RR,evN.concat(["sar_n","sar_e"]));}
 // 平常對照：前幾天同時段（base_YYMMDD_*）。規則同 aix_check：同類型日子（平日比平日、假日比假日）不到 min_days 天改拿全部；最高只給黃
 {const dnum=y=>Date.UTC(2000+ +y.slice(0,2),+y.slice(2,4)-1,+y.slice(4,6)),dow=y=>new Date(dnum(y)).getUTCDay(),hol=y=>{const d=dow(y);return d===0||d===6};
  const valid=y=>{const d=new Date(dnum(y));return d.getUTCMonth()===+y.slice(2,4)-1&&d.getUTCDate()===+y.slice(4,6)};
  const iy6=iy.slice(2),iok=/^\d{6}$/.test(iy6),ihol=iok?hol(iy6):false;
  const CF=RULES.cmp.floor,MIN=RULES.cmp.min_days,X=RULES.cmp.yellow;
  const MET=[{k:"busy",g:"CPU",name:"CPU 使用率",u:"%",fl:CF.busy,src:"u"},{k:"runq",g:"CPU",name:"1 分鐘負載",u:"",fl:CF.runq_per_cpu*(isFinite(lc)&&lc>0?lc:2),src:"q"},
   {k:"tps",g:"磁碟",name:"磁碟 I/O 次數",u:"/秒",fl:RULES.rec_floor.tps,src:"b"},{k:"dmb",g:"磁碟",name:"磁碟傳輸量",u:" MB/秒",fl:RULES.rec_floor.mbps,src:"b"},{k:"lat",g:"磁碟",name:"最慢磁碟回應",u:"ms",fl:CF.lat_ms,src:"d"},
   {k:"nmb",g:"網路",name:"網路傳輸量",u:" MB/秒",fl:RULES.rec_floor.mbps,src:"n"},{k:"drp",g:"網路",name:"網卡錯誤",u:" 個/秒",fl:0,src:"e"}];
  const REP=["u","q","b","d","n","e"],RN={u:"CPU",q:"佇列",b:"總 I/O",d:"每顆磁碟",n:"網路",e:"網卡錯誤"};
  const ser=rows=>rows.map(r=>({time:r.time,t:r.t,win:r.win,busy:isFinite(r.id)?100-r.id:NaN,runq:r.runq,tps:r.tps,dmb:r.dmb,nmb:r.nmb,drp:r.rdrp}));
  const pk=(s,k)=>max(s.filter(r=>r.win).map(r=>r[k]));
  const dpk=ds=>{const o={};ds.filter(x=>x.win&&isFinite(x.lat)&&!(isFinite(x.tps)&&x.tps<RULES.disk_min_iops)).forEach(x=>o[x.d]=Math.max(o[x.d]==null?-1:o[x.d],x.lat));return o};
  cmp.today=ser(rec.rows);cmp.todayDisks=rec.disks;const nowD=dpk(rec.disks),nW=W.length;
  const ys=[...new Set(Object.keys(I).map(k=>(k.match(/^base_(\d{6})_/)||[])[1]).filter(Boolean))].sort().reverse();
  ys.forEach(y=>{const Dy=day("base_"+y,"20"+y),bad={};REP.forEach(r=>{const x=I[`base_${y}_${r}`];bad[r]=!x?"沒收到":Dy.bad[r]||""});
   const s=ser(Dy.rows),n=s.filter(r=>r.win).length;
   const age=iok&&valid(y)?Math.round((dnum(iy6)-dnum(y))/864e5):NaN,part=REP.filter(r=>bad[r]).map(r=>RN[r]+"報表"+bad[r]).join("、");
   const why=I[`base_${y}_skip`]?String(I[`base_${y}_skip`].out).trim():!valid(y)?"日期不合法":!(age>0)?"不是事故日之前的日子":age>RULES.cmp.max_age_days?`距事故日 ${age} 天，太舊不拿來比`:REP.every(r=>bad[r])?part:n<Math.max(1,Math.ceil(nW/2))?`這個時段只有 ${n} 筆（這次 ${nW} 筆），資料不完整`:"";
   const peak={};MET.forEach(m=>{if(m.k!=="lat")peak[m.k]=bad[m.src]?NaN:pk(s,m.k)});
   cmp.days.push({ymd:y,date:`20${y.slice(0,2)}/${y.slice(2,4)}/${y.slice(4,6)}`,dow:valid(y)?"日一二三四五六"[dow(y)]:"?",hol:valid(y)&&hol(y),n,ok:!why,use:false,why,part:why?"":part,s,disks:bad.d?[]:Dy.disks,peak,dp:bad.d?{}:dpk(Dy.disks)})});
  const same=cmp.days.filter(d=>d.ok&&d.hol===ihol);
  cmp.fallback=!opts.days&&same.length<MIN&&cmp.days.filter(d=>d.ok).length>same.length;
  cmp.days.forEach(d=>{const pick=opts.days?opts.days.includes(d.ymd):cmp.fallback||d.hol===ihol;d.use=d.ok&&pick;if(d.ok&&!pick)d.why=opts.days?"你選了不納入":ihol?"事故在假日，平日不納入":"事故在平日，假日不納入"});
  const U=cmp.days.filter(d=>d.use);
  const baseNote=["base_skip","base_stop"].filter(i=>I[i]).map(i=>String(I[i].out).trim()).join("；");
  cmp.why=!W.length?"事故時段沒有錄製資料，無法跟平常比":!ys.length?(baseNote||"這次沒有收前幾天的錄製，無法跟平常比"):!U.length?"前幾天的錄製都不能用（"+cmp.days.map(d=>d.date.slice(5)+" "+d.why).join("、")+"）":"";
  cmp.note=[baseNote,xm?"事故跨午夜：錄製只讀到 23:59，這裡只比到午夜之前":"",cmp.fallback?`${ihol?"假日":"平日"}可比的日子不到 ${MIN} 天，改拿全部可用的天來比（平日與假日混在一起，參考用）`:""].filter(Boolean).join("；");
  const lev=(k,now,vs,fl)=>{if(cmp.why||!isFinite(now))return["gray","沒比到"];if(vs.length<MIN)return["blue","天數不足"];
   const hi=max(vs),md=median(vs),up=hi<=0?now>0:(now/hi>=X||(k==="busy"&&now-hi>=RULES.cmp.busy_points));
   if(now>=fl&&now>0&&up)return["yellow","比平常高"];
   if(now>=fl&&now>0&&md>0&&now/md>=RULES.cmp.med_hint)return["blue","有一天也這麼高"];
   return["green","平常範圍"]};
  const pack=(m,now,per)=>{const vs=per.map(p=>p.v),hi=max(vs),[level,tag]=lev(m.k,now,vs,m.fl),top=per.slice().sort((a,b)=>b.v-a.v)[0];
   return{...m,now,hi,lo:vs.length?Math.min(...vs):NaN,med:median(vs),x:isFinite(now)&&hi>0?Math.round(now/hi*100)/100:NaN,n:per.length,per,level,tag,
    hint:tag==="有一天也這麼高"?`比平常中位數高 ${r1(now/median(vs))} 倍，但 ${top.date.slice(5)} 也有 ${r1(top.v)}${m.u}；那天若不正常，請到「平常對照」頁把它排除再看`:""}};
  const RK={yellow:0,blue:1,green:2,gray:3};
  cmp.metrics=MET.map((m,i)=>{let r;
   if(m.k!=="lat")r=pack(m,pk(cmp.today,m.k),U.map(d=>({ymd:d.ymd,date:d.date,v:d.peak[m.k]})).filter(p=>isFinite(p.v)));
   else{const ds=Object.keys(nowD).map(d=>({d,...pack(m,nowD[d],U.filter(x=>x.dp[d]!=null).map(x=>({ymd:x.ymd,date:x.date,v:x.dp[d]})))}));
    ds.sort((a,b)=>RK[a.level]-RK[b.level]||(isFinite(b.x)?b.x:0)-(isFinite(a.x)?a.x:0)||b.now-a.now);
    r=ds.length?{...ds[0],disk:ds[0].d,name:`${m.name}（${ds[0].d}）`,disks:ds.map(x=>({d:x.d,now:x.now,lo:x.lo,hi:x.hi,x:x.x,n:x.n,level:x.level,tag:x.tag}))}:pack(m,NaN,[])}
   return{no:"M"+(i+1),...r}});
  const fx=v=>isFinite(v)?r1(v):"—",EVG={CPU:["u","q"],磁碟:["b","d"],網路:["n","e"]};
  ["CPU","磁碟","網路"].forEach(g=>{const ms=cmp.metrics.filter(m=>m.g===g),name=`跟平常比：${g}（sar）`;
   const ev=["base_info","base_skip","base_stop"].concat(EVG[g].map(r=>"sar_"+r),U.flatMap(d=>EVG[g].map(r=>`base_${d.ymd}_${r}`)).filter(i=>I[i]&&I[i].rc===0&&!I[i].truncated));
   if(cmp.why)return gray("平常對照",name,cmp.why,ev);
   const got=ms.filter(m=>m.level!=="gray"),miss=ms.filter(m=>m.level==="gray"),few=got.filter(m=>m.tag==="天數不足");
   let lv=!got.length?"gray":worst(got.map(m=>m.level));
   if(lv==="green"&&g==="磁碟"&&miss.some(m=>m.k==="lat"))lv="gray";
   const more=m=>m.tag==="比平常高"?(m.hi>0?(m.now/m.hi>=X?`（${m.x} 倍）`:`（高 ${r1(m.now-m.hi)} 個百分點）`):"（平常是 0）"):"";
   add("平常對照",name,lv,
    (few.length?`${few.map(m=>m.name).join("、")}可比的平常日只有 ${Math.min(...few.map(m=>m.n))} 天（至少 ${MIN} 天才判），只列數字；`:"")+got.map(m=>`${m.name} 這次最高 ${fx(m.now)}${m.u}／平常 ${fx(m.lo)}～${fx(m.hi)}${m.u}${more(m)}`).join("；")+(miss.length?`；沒比到：${miss.map(m=>m.name).join("、")}`:"")+got.filter(m=>m.hint).map(m=>`；${m.name}${m.hint}`).join(""),
    `這次事故時段最高 ≥ 平常同時段最高的 ${X} 倍（CPU 使用率另加：高出 ${RULES.cmp.busy_points} 個百分點）、且超過最低量＝黃；磁碟回應時間每顆跟自己比；可比天數 <${MIN} 只提醒；這項最高只給黃，紅燈看「事故時段」的絕對門檻`,
    `平常＝同一台前幾天同一時段（${U.map(d=>d.date.slice(5)+"（"+d.dow+"）").join("、")}）的 sar 最高值；${cmp.custom?"基準日是自己選的":cmp.fallback?"同類型的日子不夠，平日假日一起比":"預設只拿"+(ihol?"假日":"平日")+"比"}；國定假日／結算日程式不知道，請到「平常對照」頁自己排除`,ev,
    ms.map(m=>`${m.no} ${m.name}：這次 ${fx(m.now)}${m.u}；${m.per.map(p=>p.date.slice(5)+" "+fx(p.v)).join("、")||"沒有可比的天"}`).join("\n"));});}
 // 誰在用 CPU：ps 兩次 CPU 時間相減（格式同 aix_check：pid ppid user time etime pcpu vsz args）
 const top=[];
 {const sec=t=>{const m=String(t).match(/^(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)$/);return m?(+(m[1]||0))*86400+(+(m[2]||0))*3600+(+m[3])*60+(+m[4]):NaN};
  const p=t=>{const o={};String(t||"").split("\n").slice(1).forEach(l=>{const r=l.trim().split(/\s+/);if(r.length<8)return;o[r[0]]={pid:r[0],user:r[2],cpu:sec(r[3]),pcpu:num(r[5]),vsz:num(r[6]),cmd:r.slice(7).join(" ")}});return o};
  const a=p(out("ps_t1")),b=p(out("ps_t2"));
  const secs=I.ps_t1&&I.ps_t2&&I.ps_t1.t1&&I.ps_t2.t1?(new Date(I.ps_t2.t1.slice(0,19))-new Date(I.ps_t1.t1.slice(0,19)))/1000:NaN;
  Object.values(b).forEach(x=>{const o=a[x.pid];if(o&&o.cmd===x.cmd&&x.cpu>=o.cpu)top.push({...x,used:x.cpu-o.cpu,secs,isNew:false});else if(!o&&isFinite(x.cpu))top.push({...x,used:x.cpu,secs,isNew:true})});
  top.sort((x,y)=>y.used-x.used||y.vsz-x.vsz);}
 const st=runStart(D),ie0=incTime(D,D.incident&&D.incident.end),ie=ie0&&xm?new Date(+ie0+864e5):ie0;   // 跨午夜：結束在隔天（檢核 10）
 const lateMin=st&&ie&&D.incident.end?Math.round((st-ie)/60000):NaN;
 const blind=(D.items||[]).filter(it=>it.rc!==0||it.truncated).map(it=>({id:it.id,cmd:it.cmd,why:it.rc===124?"逾時":it.rc===127?"這台沒有這個指令":it.truncated?"輸出太大被截斷":"失敗（rc "+it.rc+"）"}));
 C.forEach((c,i)=>c.no="A"+(i+1));
 return{checks:C,top,conns,blind,lcpu:lc,lateMin,rec,cmp,median,late:isFinite(lateMin)&&lateMin>=RULES.late_collect_min};
}
//@@JUDGE_END
export { judge, RULES, RULE_NOTE }
