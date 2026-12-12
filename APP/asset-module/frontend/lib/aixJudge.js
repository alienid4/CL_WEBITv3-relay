// @ts-nocheck
// 事故檢查報告判讀規則（釘版複本，不要在這裡改）。來源：AI_note/tools/aix_check/judge.js（aix_check v0.3.2 那一版）
// 來源 SHA-256：faf891c5a7c3610934c59cea89b00db4ec39b2acfcca112b2dcdb843df65e010
// 更新方式：工具線出新版後，重新複製 //@@JUDGE_START～//@@JUDGE_END 段，最後一行改成 ES export，並更新上面兩行。
// 戰情室只換這個檔，不改規則內容（2026-12-05 使用者：工具先獨立開發到九成五再銜接）。
//@@JUDGE_START
// aix_check 判讀（純程式規則，不用 AI）。同一份給報告網頁與離線測試；WEBIT3 日後照同一份 RULES。
// 等級：red＝影響或即將影響營運；yellow＝要排程處理或趨勢變壞；blue＝設定差異／提醒；gray＝查不到（盲區）；green＝這項沒看到異常。
// v0.3 檢核（Antigravity 15 點）後：每項一定產出（查不到就灰，項次不飄）；截斷的證據不給綠；事後收集要明講只代表收集當下。
const RULES={version:"rules-2026.12-04.2",
 cpu_idle:{red:5,yellow:15}, runq_per_lcpu:{red:2,yellow:1}, entc_capped:{red:95},  app_free:{red:0.5},
 pgsp_pct:{red:90,yellow:70}, page_io_per_s:{red:100,yellow:1}, sr_fr:{yellow:4},
 fs_pct:{red:98,yellow:90}, fs_ipct:{red:98,yellow:90},
 disk_serv_ms:{red:50,yellow:20}, disk_busy_pct:{yellow:90},
 retrans_pct:{red:3,yellow:1}, retrans_min_pkts:100, close_wait:{red:200,yellow:50}, syn_rcvd:{yellow:100},
 ntp_offset_ms:{yellow:1000}, late_collect_min:15,
 rec_jump:{yellow:3}, rec_floor:{physb:1,tps:100,mbps:10},
 cmp:{yellow:1.5,busy_points:20,min_days:3,max_age_days:14,med_hint:3,floor:{busy:20,runq_per_lcpu:0.5,lat_ms:10}}};
const RULE_NOTE="門檻為起始值（【推論】業界常用經驗值，非 IBM 官方）；收滿 2 週正常日資料後改成「平常尖峰×1.5～2」。數字一律「≥ 門檻」就算。時間以台灣時區（+08:00）計算。";

function num(s){if(s==null)return NaN;s=String(s).trim().replace(/%$/,"");const m=s.match(/^(-?[\d.]+)([KMGT]?)$/);if(!m)return NaN;return parseFloat(m[1])*({"":1,K:1e3,M:1e6,G:1e9,T:1e12})[m[2]]}
// iostat 服務時間：預設毫秒；≥1 秒時 AIX 會帶 S（秒）、更久帶 M／H
function ms(s){if(s==null)return NaN;const m=String(s).trim().match(/^([\d.]+)([SHM]?)$/);if(!m)return NaN;return parseFloat(m[1])*({"":1,S:1e3,M:6e4,H:36e5})[m[2]]}
const avg=a=>{a=a.filter(isFinite);return a.length?a.reduce((x,y)=>x+y,0)/a.length:NaN}, max=a=>{a=a.filter(isFinite);return a.length?Math.max(...a):NaN};
const r1=x=>isFinite(x)?Math.round(x*10)/10:"—";
function lvl(v,t,low){
 if(!isFinite(v))return"gray";
 if(low){if(t.red!=null&&v<t.red)return"red";if(t.yellow!=null&&v<t.yellow)return"yellow";return"green"}
 if(t.red!=null&&v>=t.red)return"red";if(t.yellow!=null&&v>=t.yellow)return"yellow";return"green"}
const ORDER=["red","yellow","blue","gray","green"];
const worst=ls=>ORDER.find(l=>ls.includes(l))||"green";
const tw=d=>{const x=new Date(+d+8*3600e3);const p=n=>String(n).padStart(2,"0");return`${x.getUTCFullYear()}/${p(x.getUTCMonth()+1)}/${p(x.getUTCDate())} ${p(x.getUTCHours())}:${p(x.getUTCMinutes())}`};
const runStart=D=>{const s=D.run&&D.run.start;return s?new Date(s.slice(0,19)+"+08:00"):null};
const incTime=(D,hm)=>{const d=D.incident&&D.incident.date;if(!d)return null;return new Date(`${d.slice(0,4)}-${d.slice(4,6)}-${d.slice(6,8)}T${hm||"00:00"}:00+08:00`)};

// ksh 組 JSON 時把 0x80～0xFF 逐位元組寫成 \u00XX（AIX 輸出不保證是 UTF-8），這裡還原：整段是合法 UTF-8 才轉，否則逐行試、不合法的行原樣保留（可能是 Big5 等其他編碼，不硬轉以免毀損）
const u8=s=>{if(typeof s!=="string"||!/[\u0080-ÿ]/.test(s)||/[^\u0000-ÿ]/.test(s)||typeof TextDecoder==="undefined")return s;
 const b=x=>Uint8Array.from(x,c=>c.charCodeAt(0)),dec=x=>new TextDecoder("utf-8",{fatal:true}).decode(b(x));
 try{return dec(s)}catch(e){return s.split("\n").map(l=>{try{return dec(l)}catch(e2){return l}}).join("\n")}};
const median=a=>{a=a.filter(isFinite).sort((x,y)=>x-y);if(!a.length)return NaN;const h=a.length>>1;return a.length%2?a[h]:(a[h-1]+a[h])/2};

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

 // CPU：vmstat -wt 1 5（第一筆是開機以來平均，略過）
 const vrows=out("vmstat_t").split("\n").filter(l=>/^\s*\d+\s+\d+\s+\d+/.test(l)).map(l=>l.trim().split(/\s+/)).filter(r=>r.length>=17);
 const vs=vrows.length>1?vrows.slice(1):vrows;
 const lcpu=num((out("vmstat_t").match(/lcpu=(\d+)/)||out("lparstat_t").match(/lcpu=(\d+)/)||[])[1]);
 if(vs.length){
  const g=i=>avg(vs.map(r=>num(r[i])));const id=g(15),us=g(13),sy=g(14),wa=g(16),rq=g(0);
  add("CPU","CPU 閒置",lvl(id,RULES.cpu_idle,true),`閒置 ${r1(id)}%（使用者 ${r1(us)}、系統 ${r1(sy)}、等 I/O ${r1(wa)}）`,`紅 <${RULES.cpu_idle.red}%、黃 <${RULES.cpu_idle.yellow}%`,`vmstat 取樣 ${vs.length} 次平均（略過開機以來那筆）`,["vmstat_t"]);
  const q=rq/lcpu;
  add("CPU","等 CPU 的程式數",isFinite(q)?lvl(q,RULES.runq_per_lcpu):"gray",`平均 ${r1(rq)} 個／邏輯 CPU ${isFinite(lcpu)?lcpu:"?"} 顆`,`紅 ≥${RULES.runq_per_lcpu.red} 倍、黃 ≥${RULES.runq_per_lcpu.yellow} 倍邏輯 CPU`,"vmstat r 欄；SMT 下邏輯 CPU 多於實體，共用 CPU 另看「共用 CPU 池」",["vmstat_t"]);
  const pg=g(5)+g(6),fr=g(7),sr=g(8);const ratio=fr>0?sr/fr:(sr>0?Infinity:0);
  add("記憶體","換頁與記憶體回收",worst([lvl(pg,RULES.page_io_per_s),ratio>=RULES.sr_fr.yellow?"yellow":"green"]),`換頁進出 ${r1(pg)} 頁/秒（讀回 ${r1(g(5))}、寫出 ${r1(g(6))}）、掃描/回收比 ${ratio===Infinity?"只掃不回收":r1(ratio)}`,`換頁進出紅 ≥${RULES.page_io_per_s.red}、黃 ≥${RULES.page_io_per_s.yellow} 頁/秒；掃描/回收 ≥${RULES.sr_fr.yellow} 黃`,"vmstat pi、po、sr、fr",["vmstat_t","vmstat_v","svmon_g"]);
 } else {gray("CPU","CPU 閒置","讀不到",["vmstat_t"]);gray("CPU","等 CPU 的程式數","讀不到",["vmstat_t"]);gray("記憶體","換頁與記憶體回收","讀不到",["vmstat_t"]);}
 // 共用 CPU 池：lparstat 1 5（專用 CPU 不適用）
 {const t=out("lparstat_t");const mode=(t.match(/type=(\w+)/)||[])[1],cap=(t.match(/mode=(\w+)/)||[])[1]||"";
  const hl=t.split("\n").find(l=>/%user/.test(l));
  if(!t)gray("CPU","共用 CPU 池","讀不到",["lparstat_t"]);
  else if(!/Shared/i.test(mode||"")||!hl)add("CPU","共用 CPU 池","green",`${mode||"?"} 專用 CPU，不受共用池影響`,"不適用","lparstat",["lparstat_t","lparstat_h"]);
  else{const H=hl.trim().split(/\s+/).map(h=>h.replace(/^%/,""));const rows=t.split("\n").filter(l=>/^\s*[\d.]+\s+[\d.]+/.test(l)).map(l=>l.trim().split(/\s+/));
   const col=n=>H.includes(n)?avg(rows.map(r=>num(r[H.indexOf(n)]))):NaN;const entc=col("entc"),app=col("app");
   const capped=/^Capped$/i.test(cap);
   const lv=worst([capped&&entc>=RULES.entc_capped.red?"red":"green",isFinite(app)&&app<RULES.app_free.red?"red":"green"]);
   add("CPU","共用 CPU 池",lv,`${cap||"?"}，用到配額 ${r1(entc)}%${isFinite(app)?`、池內剩 ${r1(app)} 顆`:"（池剩餘量看不到）"}`,`固定配額用到 ≥${RULES.entc_capped.red}% 紅；池剩 <${RULES.app_free.red} 顆紅`,"lparstat %entc、app",["lparstat_t","lparstat_h"]);}}
 // 負載只呈現：SMT 下負載分母無 IBM 文件
 {const m=out("uptime").match(/load average:\s*([\d.]+),\s*([\d.]+),\s*([\d.]+)/);
  if(m)add("CPU","系統負載（1/5/15 分）","blue",`${m[1]} / ${m[2]} / ${m[3]}（邏輯 CPU ${isFinite(lcpu)?lcpu:"?"} 顆）`,"不判紅黃","SMT 下負載該比邏輯還是實體 CPU，查無 IBM 文件，只列數字",["uptime"]);
  else gray("CPU","系統負載（1/5/15 分）","讀不到",["uptime"]);}
 // 換頁空間
 {const m=out("svmon_g").match(/pg space\s+(\d+)\s+(\d+)/);
  if(m&&num(m[1])>0){const p=num(m[2])/num(m[1])*100;add("記憶體","換頁空間使用",lvl(p,RULES.pgsp_pct),`${r1(p)}%`,`紅 ≥${RULES.pgsp_pct.red}%、黃 ≥${RULES.pgsp_pct.yellow}%`,"svmon -G",["svmon_g","lsps"]);}
  else gray("記憶體","換頁空間使用","讀不到",["svmon_g","lsps"]);}
 // 開機以來 I/O 被擋（累計，只提醒）
 {const t=out("vmstat_v");const g=k=>num((t.match(new RegExp("(\\d+) "+k))||[])[1]);
  if(t){const pb=g("pending disk I/Os blocked with no pbuf"),fb=g("filesystem I/Os blocked with no fsbuf"),xb=g("external pager filesystem I/Os blocked with no fsbuf"),ps=g("paging space I/Os blocked with no psbuf");
   add("記憶體","開機以來 I/O 因緩衝不足被擋",(pb>0||fb>0||xb>0||ps>0)?"blue":"green",`pbuf ${pb}、fsbuf ${fb}、外部 fsbuf ${xb}、psbuf ${ps}`,"有就提醒","開機以來累計，不代表事故時段",["vmstat_v"]);}
  else gray("記憶體","開機以來 I/O 因緩衝不足被擋","讀不到",["vmstat_v"]);}
 // 檔案系統（排除光碟 cdrfs／udfs、/proc）
 {const cd=new Set(out("mount").split("\n").filter(l=>/\b(cdrfs|udfs)\b/.test(l)).map(l=>{const r=l.trim().split(/\s+/);const i=r.findIndex(x=>x==="cdrfs"||x==="udfs");return r[i-1]}));
  const rows=out("df").split("\n").slice(1).map(l=>l.trim().split(/\s+/)).filter(r=>r.length>=7&&/%$/.test(r[3])&&!/\/cd\d/.test(r[0])&&!cd.has(r[6])&&r[6]!=="/proc");
  if(rows.length){const fs=rows.map(r=>{const u=num(r[3]),i=num(r[5]);return{fs:r[6],u,i,l:worst([lvl(u,RULES.fs_pct),isFinite(i)?lvl(i,RULES.fs_ipct):"green"])}});
   const top=fs.slice().sort((a,b)=>ORDER.indexOf(a.l)-ORDER.indexOf(b.l)||Math.max(b.u,b.i||0)-Math.max(a.u,a.i||0))[0];
   add("磁碟","檔案系統空間",worst(fs.map(x=>x.l)),`最需注意 ${top.fs} 空間 ${top.u}%／inode ${isFinite(top.i)?top.i+"%":"—"}；黃紅 ${fs.filter(x=>x.l!=="green").length} 個`,`紅 ≥${RULES.fs_pct.red}%、黃 ≥${RULES.fs_pct.yellow}%（inode 同）`,"df -g（已排除光碟、/proc）",["df","mount"],fs.filter(x=>x.l!=="green").map(x=>`${x.fs} ${x.u}%／inode ${isFinite(x.i)?x.i+"%":"—"}`).join("\n"));}
  else gray("磁碟","檔案系統空間","讀不到",["df"]);}
 // 磁碟延遲：iostat -DlT 1 3（第一筆開機以來，略過）
 {const L=out("iostat_d").split("\n").filter(l=>/^[A-Za-z]+\d+\s+[\d.]/.test(l)).map(l=>l.trim().split(/\s+/)).filter(r=>r.length>=24);
  const per={};L.forEach(r=>(per[r[0]]=per[r[0]]||[]).push(r));
  const ds=Object.entries(per).map(([d,rs])=>{const s=rs.length>1?rs.slice(1):rs;const x={d,n:s.length,busy:max(s.map(r=>num(r[1]))),rs:max(s.map(r=>ms(r[7]))),ws:max(s.map(r=>ms(r[13]))),to:max(s.map(r=>num(r[10])+num(r[16]))),fail:max(s.map(r=>num(r[11])+num(r[17]))),qf:max(s.map(r=>num(r[23])))};
   const sv=Math.max(isFinite(x.rs)?x.rs:-1,isFinite(x.ws)?x.ws:-1);
   x.l=worst([sv<0?"gray":lvl(sv,RULES.disk_serv_ms),x.fail>0||x.to>0?"red":"green",x.qf>0||x.busy>=RULES.disk_busy_pct.yellow?"yellow":"green"]);x.sv=sv;return x});
  if(ds.length){const w=ds.slice().sort((a,b)=>ORDER.indexOf(a.l)-ORDER.indexOf(b.l)||b.sv-a.sv)[0];
   add("磁碟","磁碟回應時間",worst(ds.map(x=>x.l)),`最需注意 ${w.d} 讀 ${r1(w.rs)}ms／寫 ${r1(w.ws)}ms、逾時 ${w.to}、失敗 ${w.fail}（共 ${ds.length} 顆）${ds.some(x=>x.n<2)?"；只有一次取樣（可能是開機以來平均）":""}`,`紅 ≥${RULES.disk_serv_ms.red}ms 或有逾時/失敗、黃 ≥${RULES.disk_serv_ms.yellow}ms 或佇列滿`,"iostat -D 後兩次取樣",["iostat_d"],ds.map(x=>`${x.d}：忙 ${r1(x.busy)}% 讀 ${r1(x.rs)} 寫 ${r1(x.ws)}ms 逾時 ${x.to} 失敗 ${x.fail} 佇列滿 ${x.qf}`).join("\n"));}
  else gray("磁碟","磁碟回應時間","讀不到",["iostat_d"]);}
 // 多重路徑：Failed／Missing 才算壞；Defined 是沒設定的舊路徑，只提醒
 {const L=out("lspath").split("\n").map(l=>l.trim().split(/\s+/)).filter(r=>r.length>=3);
  if(L.length){const by={};L.forEach(r=>{const b=(by[r[1]]=by[r[1]]||{en:0,bad:[],def:[]});r[0]==="Enabled"?b.en++:/Failed|Missing/.test(r[0])?b.bad.push(r.join(" ")):b.def.push(r.join(" "))});
   const dead=Object.keys(by).filter(d=>by[d].en===0&&by[d].bad.length),bad=Object.values(by).flatMap(x=>x.bad),def=Object.values(by).flatMap(x=>x.def);
   add("磁碟","磁碟路徑",dead.length?"red":bad.length?"yellow":def.length?"blue":"green",dead.length?`${dead.join("、")} 沒有可用路徑`:bad.length?`${bad.length} 條路徑壞掉（Failed／Missing）`:def.length?`${def.length} 條 Defined（未啟用）`:`${L.length} 條全部 Enabled`,"整顆沒路徑紅、壞一條黃、Defined 提醒","lspath",["lspath"],bad.concat(def).join("\n"));}
  else gray("磁碟","磁碟路徑","讀不到",["lspath"]);}
 // 光纖卡：前後兩次增量；斷線類增加＝紅，資源不足＝黃
 {const ids=Object.keys(I).filter(k=>/^fcstat_.+_1$/.test(k));
  const RK=["Link Failure Count","Loss of Sync Count","Loss of Signal"],YK=["No DMA Resource Count","No Adapter Elements Count","No Command Resource Count"];
  if(!ids.length)gray("磁碟","光纖卡（收集期間增量）","這台沒有光纖卡或讀不到",[]);
  else{const rows=ids.map(k1=>{const k2=k1.replace(/_1$/,"_2"),n=k1.slice(7,-2);if(!ok(k1)||!ok(k2))return{n,l:"gray",txt:"前後兩次有一次失敗，無法比"};
    const g=(t,k)=>num((t.match(new RegExp(k+":\\s*(-?\\d+)"))||[])[1]);
    const inc=k=>{const x=g(out(k1),k),y=g(out(k2),k);return(!isFinite(x)||!isFinite(y)||x<0||y<0)?null:y-x};
    const r=RK.filter(k=>inc(k)>0),y=YK.filter(k=>inc(k)>0);
    return{n,l:r.length?"red":y.length?"yellow":"green",txt:r.concat(y).map(k=>k+" +"+inc(k)).join("、")||"無增加"}});
   add("磁碟","光纖卡（收集期間增量）",worst(rows.map(r=>r.l)),rows.map(r=>`${r.n} ${r.txt}`).join("；"),"斷線類增加紅、資源不足增加黃","fcstat 前後兩次；-1＝虛擬卡不提供",ids.flatMap(k=>[k,k.replace(/_1$/,"_2")]));}}
 // 網卡：前後兩次增量
 {const ids=Object.keys(I).filter(k=>/^entstat_.+_1$/.test(k));const keys=["Transmit Errors","Receive Errors","Packets Dropped","No Resource Errors","CRC Errors","S/W Transmit Queue Overflow","Hypervisor Send Failures","Hypervisor Receive Failures","No mbuf Errors","Adapter Reset Count"];
  const sum=t=>{const o={};keys.forEach(k=>{let s=0,f=false;const re=new RegExp(k.replace(/[/+]/g,"\\$&")+":\\s*(\\d+)","g");let m;while((m=re.exec(t))){s+=+m[1];f=true}o[k]=f?s:NaN});return o};
  if(!ids.length)gray("網路","網卡（收集期間增量）","讀不到",[]);
  else{const rows=ids.map(k1=>{const k2=k1.replace(/_1$/,"_2"),n=k1.slice(8,-2);if(!ok(k1)||!ok(k2))return{n,l:"gray",txt:"前後兩次有一次失敗，無法比",tot:[]};
    const a=sum(out(k1)),b=sum(out(k2));const inc=keys.filter(k=>b[k]-a[k]>0);
    return{n,l:inc.includes("Adapter Reset Count")?"red":inc.length?"yellow":"green",txt:inc.map(k=>k+" +"+(b[k]-a[k])).join("、")||"無增加",tot:keys.filter(k=>b[k]>0).map(k=>k+" "+b[k])}});
   add("網路","網卡（收集期間增量）",worst(rows.map(r=>r.l)),rows.map(r=>`${r.n} ${r.txt}`).join("；"),"網卡重置紅、錯誤／丟包增加黃","entstat -d 前後兩次",ids.flatMap(k=>[k,k.replace(/_1$/,"_2")]),rows.filter(r=>r.tot.length).map(r=>`${r.n} 開機以來：${r.tot.join("、")}`).join("\n"));}}
 // TCP 重傳率、listen 佇列滿：netstat -s 前後兩次（計數 0 時 AIX 可能省略該行＝當 0）
 {const a=out("netstat_s_1").replace(/\r/g,""),b=out("netstat_s_2").replace(/\r/g,"");
  if(a&&b){const g=(t,re)=>{const m=t.match(re);return m?num(m[1]):0};
   const S=/(\d+) data packets \(\d+ bytes\)(?! retransmitted)/,R=/(\d+) data packets \(\d+ bytes\) retransmitted/,Q=/(\d+) discarded due to listener's queue full/;
   const ds=g(b,S)-g(a,S),dr=g(b,R)-g(a,R),dq=g(b,Q)-g(a,Q);const p=ds>0?dr/ds*100:NaN;
   add("網路","TCP 重傳率（收集期間）",ds>=RULES.retrans_min_pkts?lvl(p,RULES.retrans_pct):"gray",ds>=RULES.retrans_min_pkts?`${r1(p)}%（送 ${ds}、重傳 ${dr}）`:`收集期間只送 ${ds} 包（<${RULES.retrans_min_pkts}），太少無法判斷`,`紅 ≥${RULES.retrans_pct.red}%、黃 ≥${RULES.retrans_pct.yellow}%（送出 ≥${RULES.retrans_min_pkts} 包才判）`,"netstat -s 前後相減",["netstat_s_1","netstat_s_2"]);
   add("網路","連線佇列滿被丟（收集期間）",dq>0?"yellow":"green",`增加 ${dq}`,"有增加黃","netstat -s listener's queue full",["netstat_s_1","netstat_s_2"]);}
  else{gray("網路","TCP 重傳率（收集期間）","讀不到",["netstat_s_1","netstat_s_2"]);gray("網路","連線佇列滿被丟（收集期間）","讀不到",["netstat_s_1","netstat_s_2"]);}}
 // 連線狀態
 const conns=[];
 {out("netstat_an").split("\n").filter(l=>/^tcp/.test(l)).map(l=>l.trim().split(/\s+/)).filter(r=>r.length>=6).forEach(r=>{
   const st=r[r.length-1];conns.push({st,lp:(r[3].match(/\.(\d+|\*)$/)||[])[1]||"",rh:r[4].replace(/\.(\d+|\*)$/,""),local:r[3],remote:r[4]})});
  if(conns.length){const n=s=>conns.filter(c=>c.st===s).length;const cw=n("CLOSE_WAIT"),sr=n("SYN_RCVD");
   add("連線","CLOSE_WAIT（對方已關、我方沒關）",lvl(cw,RULES.close_wait),`${cw} 條`,`紅 ≥${RULES.close_wait.red}、黃 ≥${RULES.close_wait.yellow}`,"netstat -an 單次快照",["netstat_an"]);
   add("連線","SYN_RCVD（連線建立中卡住）",lvl(sr,RULES.syn_rcvd),`${sr} 條`,`黃 ≥${RULES.syn_rcvd.yellow}`,"netstat -an 單次快照",["netstat_an"]);}
  else{gray("連線","CLOSE_WAIT（對方已關、我方沒關）","讀不到",["netstat_an"]);gray("連線","SYN_RCVD（連線建立中卡住）","讀不到",["netstat_an"]);}}
 // 錯誤紀錄（事故日起）：永久硬體紅；永久軟體／暫時／未知黃；資訊類提醒
 {const L=out("errpt").split("\n").filter(l=>/^[0-9A-F]{8}\s+\d{10}\s/.test(l)).map(l=>{const r=l.trim().split(/\s+/);return{id:r[0],ts:r[1],t:r[2],c:r[3],res:r[4],desc:r.slice(5).join(" ")}});
  if(ok("errpt")){const s=(D.incident.start||"").replace(":",""),e=(D.incident.end||"").replace(":","");
   L.forEach(x=>{const hm=x.ts.slice(4,8);x.inwin=!!(s&&e&&hm>=s&&hm<=e)});
   const ph=L.filter(x=>x.t==="P"&&x.c==="H"),ps=L.filter(x=>x.t==="P"&&x.c!=="H"),inf=L.filter(x=>x.t==="I"),oth=L.filter(x=>x.t!=="P"&&x.t!=="I");
   add("錯誤","系統錯誤紀錄（事故日起）",ph.length?"red":(ps.length||oth.length)?"yellow":inf.length?"blue":"green",L.length?`永久硬體 ${ph.length}、永久其他 ${ps.length}、暫時／未知 ${oth.length}、資訊 ${inf.length}；落在事故時段內 ${L.filter(x=>x.inwin).length} 筆`:"沒有錯誤紀錄","永久硬體紅、其他錯誤黃、資訊類提醒","errpt -s 事故日；時間 mmddHHMMyy；★＝事故時段內",["errpt","errpt_a"],L.map(x=>`${x.inwin?"★":"  "} ${x.ts} ${x.t}${x.c} ${x.res} ${x.desc}`).join("\n"));}
  else gray("錯誤","系統錯誤紀錄（事故日起）","讀不到",["errpt"]);}
 // 開機時間：事故日 00:00 之後才開機＝紅（含跨午夜）
 {const u=out("uptime");let mins=NaN;
  const m=u.match(/\bup\s+(.*?),\s+\d+\s+users?/);
  if(m){mins=0;const s=m[1];const d=s.match(/(\d+)\s+days?/),hm=s.match(/(\d+):(\d+)/),mi=s.match(/(\d+)\s+mins?/),hr=s.match(/(\d+)\s+hrs?/),se=s.match(/(\d+)\s+secs?/);
   if(d)mins+=(+d[1])*1440;if(hm)mins+=(+hm[1])*60+(+hm[2]);if(mi)mins+=+mi[1];if(hr)mins+=(+hr[1])*60;if(se)mins+=1;if(!d&&!hm&&!mi&&!hr&&!se)mins=NaN}
  const st=runStart(D),dd=incTime(D,"00:00");
  if(isFinite(mins)&&st&&dd){const boot=new Date(st-mins*60000);const after=boot>=dd;
   add("主機","開機時間",after?"red":"green",`約 ${tw(boot)} 開機（已開 ${Math.floor(mins/1440)} 天 ${Math.floor(mins%1440/60)} 小時）`,"事故日當天或之後重開機紅","uptime 推算（台灣時間）",["uptime"]);}
  else gray("主機","開機時間","讀不到",["uptime"]);}
 // 校時
 {if(!ok("lssrc"))gray("主機","校時服務 xntpd","讀不到",["lssrc","xntpd","ntpq"]);
  else{const run=out("lssrc").split("\n").some(l=>/\bxntpd\b/.test(l)&&/\sactive\b/.test(l));
   const pe=out("ntpq").split("\n").filter(l=>/^[*+#o\-x. ]\S+\s+\S+\s+\d+/.test(l));const sync=pe.find(l=>l.startsWith("*")||l.startsWith("o"));
   const off=sync?num(sync.trim().split(/\s+/)[8]):NaN;
   const lv=!run?"blue":!sync?"yellow":Math.abs(off)>=RULES.ntp_offset_ms.yellow?"yellow":"green";
   add("主機","校時服務 xntpd",lv,!run?"沒在跑（時間可能漂移，多台比對 log 時間要小心）":!sync?"在跑但沒有同步來源":`同步中，偏差 ${r1(off)}ms`,`沒跑提醒；沒同步來源或偏差 ≥${RULES.ntp_offset_ms.yellow}ms 黃`,"lssrc、ntpq -pn",["lssrc","xntpd","ntpq"]);}}
 // 事故時段：系統內建效能錄製（topasout，5 分鐘平均）。事後收集時，這是唯一看得到事故當下的數字。
 // 比兩件事：絕對門檻（跟上面同一份 RULES）＋「事故時段最高 ÷ 前後中位數」≥ rec_jump 倍（前後幾乎為 0 時改看是否超過最低量）。
 // 5 分鐘平均會稀釋 1～2 分鐘的尖峰（topasout -i 最小 5，IBM 文件）：綠燈只代表「5 分鐘平均沒看到」，不代表沒有短暫尖峰。
 const rec={rows:[],disks:[],why:"",from:"",to:"",base:{}};
 const cmp={days:[],metrics:[],why:"",custom:!!opts.days,min_days:RULES.cmp.min_days,x:RULES.cmp.yellow};
 {const hm=s=>{const m=String(s||"").match(/^(\d{1,2}):(\d{2})/);return m?+m[1]*60+(+m[2]):NaN};
  const s0=hm(D.incident&&D.incident.start);let e0=hm(D.incident&&D.incident.end);
  const xm=isFinite(s0)&&isFinite(e0)&&e0<s0;if(xm)e0+=1440;               // 跨午夜：結束時間加一天
  const tt=t=>xm&&isFinite(t)&&t<s0-60?t+1440:t;                            // 跨午夜時，凌晨的列排到前一天之後
  const inW=t=>isFinite(s0)&&isFinite(e0)&&isFinite(t)&&t>=s0-5&&t<=e0+5;
  const wrap=()=>{let p=NaN;return o=>{if(isFinite(p)&&isFinite(o.t)&&o.t<p-720){o.t+=1440;o.win=inW(o.t)}if(isFinite(o.t))p=o.t;return o}};   // 時間突然倒退半天以上＝過了午夜
  const why1=id=>!I[id]?`${id} 沒有收`:I[id].rc!==0?`${id} ${I[id].rc===124?"逾時":"失敗（rc "+I[id].rc+"）"}`:"";
  const tab=id=>{const L=out(id).split("\n");const h=L.findIndex(l=>/^\s*Time\s+InU/.test(l));if(h<0)return[];const H=L[h].trim().split(/\s+/);
   return L.slice(h+1).filter(l=>/^\s*\d{1,2}:\d{2}:\d{2}\s/.test(l)).map(l=>{const r=l.trim().split(/\s+/);if(r.length!==H.length)return null;const o={time:r[0],t:tt(hm(r[0]))};H.forEach((k,i)=>{if(i)o[k]=num(r[i])});o.win=inW(o.t);return o}).filter(Boolean).map(wrap())};
  const adp=id=>{const o=[];let cur=null,H=null;out(id).split("\n").forEach(l=>{const m=l.match(/^\s*Time:\s*(\d{1,2}:\d{2}:\d{2})/);if(m){cur=m[1];return}
   const r=l.trim().split(/\s+/);if(r[0]==="Disk"&&r.includes("ART")){H=r;return}
   if(cur&&H&&/^(hdisk|vpath|hdiskpower)\w*$/.test(r[0])&&r.length===H.length){const g=k=>num(r[H.indexOf(k)]);
    o.push({time:cur,t:tt(hm(cur)),win:inW(tt(hm(cur))),d:r[0],busy:g("Busy%"),tps:g("TPS"),art:g("ART"),awt:g("AWT"),aqw:g("AQW"),mrt:g("MRT"),mwt:g("MWT")})}});
   o.forEach(x=>x.lat=max([x.art,x.awt,x.aqw]));return o.map(wrap())};
  // 配額使用率欄：共享 LPAR 的 topasout summary 會多一欄（名稱【推論】Entc／EC，依表頭找，找不到就不判）
  const mk=(S,K,N)=>{const by={};const row=x=>by[x.time]||(by[x.time]={time:x.time,t:x.t,win:x.win});
   S.forEach(x=>{const ek=Object.keys(x).find(k=>/^%?(Entc|EC)$/i.test(k));Object.assign(row(x),{id:x.Id,us:x.Us,sy:x.Sy,wa:x.Wa,physb:x.PhysB,runq:x.RunQ,stl:x["%stl"],entc:ek?x[ek]:NaN})});
   K.forEach(x=>Object.assign(row(x),{tps:x.TPS,dmb:x.MBPS}));
   N.forEach(x=>Object.assign(row(x),{nmb:x.MBPS,rdrp:x.Rcvdrp,xdrp:x.Xmtdrp}));
   return Object.values(by).sort((a,b)=>a.t-b.t)};
  const S=tab("topas_summary"),K=tab("topas_disk"),N=tab("topas_lan");
  rec.disks=adp("topas_adapter");
  const rlc=num((out("topas_summary").match(/Logical CPUs:\s*(\d+)/)||[])[1]),lc=isFinite(rlc)?rlc:lcpu;
  const lp=out("lparstat_t"),ltype=(lp.match(/type=(\w+)/)||[])[1]||"",lcap=(lp.match(/mode=(\w+)/)||[])[1]||"",lent=num((lp.match(/ent=([\d.]+)/)||[])[1]);
  // 實體 CPU 暴增的最低量依配額縮放（裁判 2026-12-04）：配額 0.4 的小 LPAR 最低量 0.2 顆，不會永遠到不了 1 顆
  const fPhysb=/Shared/i.test(ltype)&&isFinite(lent)&&lent>0?Math.min(RULES.rec_floor.physb,Math.max(0.1,lent*0.5)):RULES.rec_floor.physb;
  rec.rows=mk(S,K,N);rec.lcpu=lc;
  if(rec.rows.length){rec.from=rec.rows[0].time;rec.to=rec.rows[rec.rows.length-1].time}
  const W=rec.rows.filter(r=>r.win),B=rec.rows.filter(r=>!r.win);
  ["physb","tps","dmb","nmb"].forEach(k=>rec.base[k]=median(B.map(r=>r[k])));
  const FL={physb:fPhysb,tps:RULES.rec_floor.tps,dmb:RULES.rec_floor.mbps,nmb:RULES.rec_floor.mbps};
  // 事故時段最高 ≥ 地板，且（前後中位數為 0 或沒有前後基準，或 ≥ 中位數 N 倍）就算暴增
  const jump=k=>{const w=max(W.map(r=>r[k])),b=rec.base[k];const hit=isFinite(w)&&w>=FL[k]&&(!isFinite(b)||b<=0||w/b>=RULES.rec_jump.yellow);return{w,b,x:isFinite(w)&&b>0?w/b:NaN,hit}};
  rec.jumpRow=(k,v)=>isFinite(v)&&v>=FL[k]&&(!isFinite(rec.base[k])||rec.base[k]<=0||v/rec.base[k]>=RULES.rec_jump.yellow);
  const jt=(n,j,u)=>`${n} 最高 ${r1(j.w)}${u}（${isFinite(j.b)?"前後中位數 "+r1(j.b)+u+(isFinite(j.x)?"，"+r1(j.x)+" 倍":""):"沒有前後基準"}）`;
  const evR=["topas_info","topas_skip","topas_stop","topas_summary","topas_disk","topas_adapter","topas_lan"];
  const skip=(out("topas_skip")||out("topas_stop")).trim();
  const noW=id=>skip||(!isFinite(s0)||!isFinite(e0)?"沒有給事故時段（-s/-e），不讀效能錄製":why1(id)||(rec.rows.length?`錄製資料 ${rec.from}～${rec.to} 沒涵蓋事故時段 ${D.incident.start}～${D.incident.end}`:"沒有效能錄製報表"));
  rec.why=W.length?"":noW("topas_summary");
  const RJ=`或事故時段最高 ≥ 前後中位數 ${RULES.rec_jump.yellow} 倍（黃）`,RR="topasout 5 分鐘平均（短於 5 分鐘的尖峰會被平均掉，綠燈只代表平均沒看到）；事故時段前後各放寬 5 分鐘（錄製時間標在區間頭或尾，IBM 文件未寫明）";
  // CPU
  if(!W.some(r=>isFinite(r.id)))gray("事故時段","事故時段 CPU（系統錄製）",noW("topas_summary"),evR);
  else{const idm=Math.min(...W.map(r=>r.id).filter(isFinite)),rq=max(W.map(r=>r.runq)),q=isFinite(lc)&&lc>0?rq/lc:NaN,jp=jump("physb"),stl=max(W.map(r=>r.stl)),ec=max(W.map(r=>r.entc)),shared=/Shared/i.test(ltype),capped=/^Capped$/i.test(lcap);
   const ecTxt=!shared?"":isFinite(ec)?`、配額用到最高 ${r1(ec)}%（${capped?"固定配額":"可超用"}）`:"、錄製裡沒有配額使用率欄";
   add("事故時段","事故時段 CPU（系統錄製）",worst([lvl(idm,RULES.cpu_idle,true),isFinite(q)?lvl(q,RULES.runq_per_lcpu):"green",jp.hit?"yellow":"green",shared&&capped&&ec>=RULES.entc_capped.red?"red":"green"]),
    `${W.length} 筆：最低閒置 ${r1(idm)}%、最多等 CPU ${r1(rq)} 個（邏輯 CPU ${isFinite(lc)?lc:"?"}）、被搶走 ${r1(stl)}%${ecTxt}；${jt("實體 CPU",jp," 顆")}`,
    `閒置紅 <${RULES.cpu_idle.red}%、黃 <${RULES.cpu_idle.yellow}%；等 CPU 紅 ≥${RULES.runq_per_lcpu.red}、黃 ≥${RULES.runq_per_lcpu.yellow} 倍邏輯 CPU；共享固定配額用到 ≥${RULES.entc_capped.red}% 紅；${RJ}，實體 CPU 至少 ${r1(fPhysb)} 顆才算（共享 LPAR 為配額一半、最多 ${RULES.rec_floor.physb} 顆）；被搶走（%stl）只列數字`,RR,evR.concat(["lparstat_t"]));}
  // 磁碟：延遲要有每顆磁碟的錄製（topas_adapter）才判；沒有就只看暴增，延遲列為盲區
  const WD=rec.disks.filter(x=>x.win);
  if(!W.some(r=>isFinite(r.tps))&&!WD.length)gray("事故時段","事故時段磁碟（系統錄製）",noW(K.length?"topas_adapter":"topas_disk"),evR);
  else{const jt1=jump("tps"),jm=jump("dmb"),jl=jt1.hit||jm.hit?"yellow":"green";
   const wd=WD.slice().sort((a,b)=>(b.lat||0)-(a.lat||0))[0],wb=WD.slice().sort((a,b)=>(b.busy||0)-(a.busy||0))[0];
   const lv=WD.length?worst([lvl(wd.lat,RULES.disk_serv_ms),wb&&wb.busy>=RULES.disk_busy_pct.yellow?"yellow":"green",jl]):jl==="green"?"gray":jl;
   add("事故時段","事故時段磁碟（系統錄製）",lv,
    `${wd?`最慢 ${wd.d}（${wd.time}）讀 ${r1(wd.art)}／寫 ${r1(wd.awt)}／佇列 ${r1(wd.aqw)}ms；最忙 ${wb.d}（${wb.time}）${r1(wb.busy)}%；`:`沒有每顆磁碟的錄製（${why1("topas_adapter")||"沒有事故時段的資料"}），延遲無法判斷；`}${jt("I/O 次數",jt1,"/秒")}；${jt("傳輸量",jm," MB/秒")}`,
    `讀／寫／佇列等待平均時間紅 ≥${RULES.disk_serv_ms.red}ms、黃 ≥${RULES.disk_serv_ms.yellow}ms；忙碌 ≥${RULES.disk_busy_pct.yellow}% 黃；${RJ}（I/O 至少 ${RULES.rec_floor.tps}/秒、傳輸至少 ${RULES.rec_floor.mbps} MB/秒才算）；最大時間（MRT／MWT）只列在明細`,RR+"；欄位依表頭對應",evR,
    WD.filter(x=>x.lat>=RULES.disk_serv_ms.yellow||x.busy>=RULES.disk_busy_pct.yellow).map(x=>`${x.time} ${x.d} 忙 ${r1(x.busy)}% 讀 ${r1(x.art)} 寫 ${r1(x.awt)} 佇列 ${r1(x.aqw)}ms（最大 讀 ${r1(x.mrt)} 寫 ${r1(x.mwt)}ms）`).join("\n"));}
  // 網路：Rcvdrp／Xmtdrp 是每秒平均，取最高，不加總
  if(!W.some(r=>isFinite(r.nmb)))gray("事故時段","事故時段網路（系統錄製）",noW("topas_lan"),evR);
  else{const dr=max(W.map(r=>Math.max(isFinite(r.rdrp)?r.rdrp:-1,isFinite(r.xdrp)?r.xdrp:-1))),jn=jump("nmb");
   add("事故時段","事故時段網路（系統錄製）",!isFinite(dr)||dr<0?"gray":dr>0||jn.hit?"yellow":"green",`丟包最高 ${isFinite(dr)&&dr>=0?r1(dr):"—"} 個/秒；${jt("傳輸量",jn," MB/秒")}`,`有丟包黃；${RJ}，至少 ${RULES.rec_floor.mbps} MB/秒才算`,RR,evR);}
  // 平常對照：同一台前幾天的錄製檔、同一時段（base_YYMMDD_*）。比「事故時段最高」與「平常各天同時段最高」。
  // 預設只拿同類型的日子比（事故在平日比平日、在假日比假日）；同類型不到 min_days 天就改拿全部可用的天（7 天內最多只有 2 個假日）。
  // 國定假日／結算日程式不知道，報告上可以自己排除。至少 min_days 天才判；這次 ≥ 平常最高 × cmp.yellow（CPU 使用率另加「高 busy_points 個百分點」，
  // 因為它最高只到 100%）且超過最低量＝黃。紅燈仍由「事故時段」的絕對門檻負責，這裡最高只給黃。磁碟回應時間逐顆跟自己比。
  {const dnum=y=>Date.UTC(2000+ +y.slice(0,2),+y.slice(2,4)-1,+y.slice(4,6)),dow=y=>new Date(dnum(y)).getUTCDay(),hol=y=>{const d=dow(y);return d===0||d===6};
   const valid=y=>{const d=new Date(dnum(y));return d.getUTCMonth()===+y.slice(2,4)-1&&d.getUTCDate()===+y.slice(4,6)};
   const iy=String(D.incident&&D.incident.date||"").slice(2),iok=/^\d{6}$/.test(iy),ihol=iok?hol(iy):false;
   const CF=RULES.cmp.floor,MIN=RULES.cmp.min_days,X=RULES.cmp.yellow;
   const MET=[{k:"busy",g:"CPU",name:"CPU 使用率",u:"%",fl:CF.busy,src:"summary"},{k:"runq",g:"CPU",name:"等 CPU 的程式數",u:" 個",fl:CF.runq_per_lcpu*(isFinite(lc)&&lc>0?lc:2),src:"summary"},{k:"physb",g:"CPU",name:"實體 CPU 用量",u:" 顆",fl:fPhysb,src:"summary"},
    {k:"tps",g:"磁碟",name:"磁碟 I/O 次數",u:"/秒",fl:RULES.rec_floor.tps,src:"disk"},{k:"dmb",g:"磁碟",name:"磁碟傳輸量",u:" MB/秒",fl:RULES.rec_floor.mbps,src:"disk"},{k:"lat",g:"磁碟",name:"最慢磁碟回應",u:"ms",fl:CF.lat_ms,src:"adapter"},
    {k:"nmb",g:"網路",name:"網路傳輸量",u:" MB/秒",fl:RULES.rec_floor.mbps,src:"lan"},{k:"drp",g:"網路",name:"網路丟包",u:" 個/秒",fl:0,src:"lan"}];
   const REP=["summary","disk","adapter","lan"],RN={summary:"總覽",disk:"磁碟",adapter:"每顆磁碟",lan:"網路"};
   const ser=rows=>rows.map(r=>({time:r.time,t:r.t,win:r.win,busy:isFinite(r.id)?100-r.id:NaN,runq:r.runq,physb:r.physb,tps:r.tps,dmb:r.dmb,nmb:r.nmb,drp:max([r.rdrp,r.xdrp])}));
   const pk=(s,k)=>max(s.filter(r=>r.win).map(r=>r[k]));
   const dpk=ds=>{const o={};ds.filter(x=>x.win&&isFinite(x.lat)).forEach(x=>o[x.d]=Math.max(o[x.d]==null?-1:o[x.d],x.lat));return o};   // 每顆磁碟在事故時段最慢的一筆
   cmp.today=ser(rec.rows);cmp.todayDisks=rec.disks;const nowD=dpk(rec.disks),nW=W.length;
   const ys=[...new Set(Object.keys(I).map(k=>(k.match(/^base_(\d{6})_/)||[])[1]).filter(Boolean))].sort().reverse();
   ys.forEach(y=>{const bad={};REP.forEach(r=>{const x=I[`base_${y}_${r}`];bad[r]=!x?"沒收到":x.truncated?"被截斷":x.rc===124?"逾時":x.rc!==0?`失敗（rc ${x.rc}）`:""});
    const s=ser(mk(tab(`base_${y}_summary`),tab(`base_${y}_disk`),tab(`base_${y}_lan`))),disks=adp(`base_${y}_adapter`),n=s.filter(r=>r.win).length;
    const age=iok&&valid(y)?Math.round((dnum(iy)-dnum(y))/864e5):NaN,part=REP.filter(r=>bad[r]).map(r=>RN[r]+"報表"+bad[r]).join("、");
    const why=I[`base_${y}_skip`]?String(I[`base_${y}_skip`].out).trim():!valid(y)?"檔名上的日期不合法":!(age>0)?"不是事故日之前的日子":age>RULES.cmp.max_age_days?`距事故日 ${age} 天，太舊不拿來比`:REP.every(r=>bad[r])?part:n<Math.max(1,Math.ceil(nW/2))?`這個時段只有 ${n} 筆（這次 ${nW} 筆），資料不完整`:"";
    const peak={};MET.forEach(m=>{if(m.k!=="lat")peak[m.k]=bad[m.src]?NaN:pk(s,m.k)});
    cmp.days.push({ymd:y,date:`20${y.slice(0,2)}/${y.slice(2,4)}/${y.slice(4,6)}`,dow:valid(y)?"日一二三四五六"[dow(y)]:"?",hol:valid(y)&&hol(y),n,ok:!why,use:false,why,part:why?"":part,s,disks:bad.adapter?[]:disks,peak,dp:bad.adapter?{}:dpk(disks)})});
   const same=cmp.days.filter(d=>d.ok&&d.hol===ihol);
   cmp.fallback=!opts.days&&same.length<MIN&&cmp.days.filter(d=>d.ok).length>same.length;
   cmp.days.forEach(d=>{const pick=opts.days?opts.days.includes(d.ymd):cmp.fallback||d.hol===ihol;d.use=d.ok&&pick;if(d.ok&&!pick)d.why=opts.days?"你選了不納入":ihol?"事故在假日，平日不納入":"事故在平日，假日不納入"});
   const U=cmp.days.filter(d=>d.use);
   const baseNote=["base_skip","base_stop"].filter(i=>I[i]).map(i=>String(I[i].out).trim()).join("；");
   cmp.why=!W.length?"事故時段沒有錄製資料，無法跟平常比":!ys.length?(baseNote||"這次沒有收前幾天的錄製（工具 v0.3.2 起才有），無法跟平常比"):!U.length?"前幾天的錄製都不能用（"+cmp.days.map(d=>d.date.slice(5)+" "+d.why).join("、")+"）":"";
   cmp.note=[baseNote,xm?"事故跨午夜：錄製只讀到 23:59，這裡只比到午夜之前":"",cmp.fallback?`${ihol?"假日":"平日"}可比的日子不到 ${MIN} 天，改拿全部可用的天來比（平日與假日混在一起，參考用）`:""].filter(Boolean).join("；");
   // 判定：level＋tag（報告上顯示的字）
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
   const fx=v=>isFinite(v)?r1(v):"—",EVG={CPU:["summary"],磁碟:["disk","adapter"],網路:["lan"]};
   ["CPU","磁碟","網路"].forEach(g=>{const ms=cmp.metrics.filter(m=>m.g===g),name=`跟平常比：${g}（系統錄製）`;
    const ev=["base_info","base_skip","base_stop"].concat(EVG[g].map(r=>"topas_"+r),U.flatMap(d=>EVG[g].map(r=>`base_${d.ymd}_${r}`)).filter(i=>I[i]&&I[i].rc===0&&!I[i].truncated));
    if(cmp.why)return gray("平常對照",name,cmp.why,ev);
    const got=ms.filter(m=>m.level!=="gray"),miss=ms.filter(m=>m.level==="gray"),few=got.filter(m=>m.tag==="天數不足");
    let lv=!got.length?"gray":worst(got.map(m=>m.level));
    if(lv==="green"&&g==="磁碟"&&miss.some(m=>m.k==="lat"))lv="gray";                 // 每顆磁碟的延遲沒比到，不給綠
    const more=m=>m.tag==="比平常高"?(m.hi>0?(m.now/m.hi>=X?`（${m.x} 倍）`:`（高 ${r1(m.now-m.hi)} 個百分點）`):"（平常是 0）"):"";
    const slow=m=>m.disks?m.disks.filter(x=>x.level==="yellow"&&x.d!==m.disk).map(x=>`${x.d} ${fx(x.now)}ms／平常最高 ${fx(x.hi)}ms`):[];
    add("平常對照",name,lv,
     (few.length?`${few.map(m=>m.name).join("、")}可比的平常日只有 ${Math.min(...few.map(m=>m.n))} 天（至少 ${MIN} 天才判），只列數字；`:"")+got.map(m=>`${m.name} 這次最高 ${fx(m.now)}${m.u}／平常 ${fx(m.lo)}～${fx(m.hi)}${m.u}${more(m)}${slow(m).length?"，另有 "+slow(m).join("、"):""}`).join("；")+(miss.length?`；沒比到：${miss.map(m=>m.name).join("、")}`:"")+got.filter(m=>m.hint).map(m=>`；${m.name}${m.hint}`).join(""),
     `這次事故時段最高 ≥ 平常同時段最高的 ${X} 倍（CPU 使用率另加：高出 ${RULES.cmp.busy_points} 個百分點）、且超過最低量＝黃（最低量：${ms.map(m=>(m.disk?"最慢磁碟回應":m.name)+" "+r1(m.fl)+m.u.trim()).join("、")}）；磁碟回應時間每顆跟自己比；可比天數 <${MIN} 只提醒；這項最高只給黃，紅燈看「事故時段」的絕對門檻`,
     `平常＝同一台前幾天同一時段（${U.map(d=>d.date.slice(5)+"（"+d.dow+"）").join("、")}）的 5 分鐘平均最高值；${cmp.custom?"基準日是自己選的":cmp.fallback?"同類型的日子不夠，平日假日一起比":"預設只拿"+(ihol?"假日":"平日")+"比"}；國定假日／結算日程式不知道，請到「平常對照」頁自己排除。每天同一時間都會出現的例行尖峰，這裡會是綠的（「事故時段」那項可能仍黃，兩邊一起看）`,ev,
     ms.map(m=>`${m.no} ${m.name}：這次 ${fx(m.now)}${m.u}；${m.per.map(p=>p.date.slice(5)+" "+fx(p.v)).join("、")||"沒有可比的天"}`).join("\n"));});}
 }
 // 誰在用 CPU：ps 兩次 CPU 時間相減
 const top=[];
 {const sec=t=>{const m=String(t).match(/^(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)$/);return m?(+(m[1]||0))*86400+(+(m[2]||0))*3600+(+m[3])*60+(+m[4]):NaN};
  const p=t=>{const o={};t.split("\n").slice(1).forEach(l=>{const r=l.trim().split(/\s+/);if(r.length<8)return;o[r[0]]={pid:r[0],user:r[2],cpu:sec(r[3]),pcpu:num(r[5]),vsz:num(r[6]),cmd:r.slice(7).join(" ")}});return o};
  const a=p(out("ps_t1")),b=p(out("ps_t2"));
  const secs=I.ps_t1&&I.ps_t2&&I.ps_t1.t1&&I.ps_t2.t1?(new Date(I.ps_t2.t1.slice(0,19))-new Date(I.ps_t1.t1.slice(0,19)))/1000:NaN;
  Object.values(b).forEach(x=>{const o=a[x.pid];if(o&&o.cmd===x.cmd&&x.cpu>=o.cpu)top.push({...x,used:x.cpu-o.cpu,secs,isNew:false});else if(!o&&isFinite(x.cpu))top.push({...x,used:x.cpu,secs,isNew:true})});
  top.sort((x,y)=>y.used-x.used||y.vsz-x.vsz);}
 // 事後收集提醒：收集開始距事故結束超過門檻
 const st=runStart(D),ie=incTime(D,D.incident&&D.incident.end);
 const lateMin=st&&ie&&D.incident.end?Math.round((st-ie)/60000):NaN;
 const blind=(D.items||[]).filter(it=>it.rc!==0||it.truncated).map(it=>({id:it.id,cmd:it.cmd,why:it.rc===124?"逾時":it.rc===127?"這台沒有這個指令":it.truncated?"輸出太大被截斷":"失敗（rc "+it.rc+"）"}));
 C.forEach((c,i)=>c.no="A"+(i+1));
 return{checks:C,top,conns,blind,lcpu,lateMin,rec,cmp,median,late:isFinite(lateMin)&&lateMin>=RULES.late_collect_min};
}
export { judge, RULES, RULE_NOTE }
