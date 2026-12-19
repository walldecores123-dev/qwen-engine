'use strict'
// WalletScoutV2.cjs | Node 20+ | public data only
const fs=require('node:fs'), env=process.env
const models=['nvidia/nemotron-3.5-lightning-30b-a3b','nvidia/nemotron-3-ultra-550b-a55b','minimaxai/minimax-m3.1-flash']
const sol='So11111111111111111111111111111111111111112'
const usdc='EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v'
const cash=new Set([sol,usdc])
const addr=s=>/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(s||'')
const sum=a=>a.reduce((x,y)=>x+y,0)
const group=(a,key)=>{const m=new Map()
 for(const x of a){const k=key(x);if(!m.has(k))m.set(k,[]);m.get(k).push(x)}
 return m}
// Sequential dispatch. Charge every attempt, including retries.
const configuredRate=(key,fallback)=>{const v=Number(env[key]);return v>0&&Number.isFinite(v)?Math.max(1,Math.floor(v*.9)):fallback}
const budgets = {profiles:[54,2],pairs:[270,8],bitquery:[configuredRate('BITQUERY_PLAN_RPM',3),24],nvidia:[configuredRate('NVIDIA_PLAN_RPM',2),6]}
const usage = new Map()
async function admit(name){
 const [rpm,max]=budgets[name]
 const entry=usage.get(name)||{count:0,next:0}
 if(entry.count>=max)throw Error(name+' scan budget exhausted')
 const delay=entry.next-Date.now()
 if(delay>0)await new Promise(resolve=>setTimeout(resolve,delay))
 usage.set(name,{count:entry.count+1,next:Date.now()+Math.ceil(60000/rpm)})
}
async function post(url,key,body){
 if(!key)throw Error('Missing access key')
 for(let i=0;i<3;i++){
 await admit(url.includes('bitquery.io')?'bitquery':'nvidia')
 const res=await fetch(url,{method:'POST',headers:{Authorization:'Bearer '+key,'Content-Type':'application/json'},body:JSON.stringify(body),signal:AbortSignal.timeout(90000)})
 if(res.status===429){
 const bucket=url.includes('bitquery.io')?'bitquery':'nvidia'
 const retry=res.headers.get('retry-after')
 const seconds=Number(retry)
 const wait=retry?(Number.isFinite(seconds)?seconds*1000:Date.parse(retry)-Date.now()):60000
 usage.get(bucket).next=Math.max(usage.get(bucket).next,Date.now()+Math.max(1000,Number.isFinite(wait)?wait:60000))
}
 if((res.status===429||res.status>=500)&&i<2){await new Promise(r=>setTimeout(r,3000*(i+1)));continue}
 if(!res.ok)throw Error('HTTP '+res.status)
 const d=await res.json()
 if(d.errors)throw Error(d.errors[0].message)
 return d
 }}
async function trades(filter,minutes,n){
 const query='{ Trading { Trades(limit:{count:'+n+'} orderBy:{descending:Block_Time} where:{Block:{Time:{since_relative:{minutes_ago:'+minutes+'}}} Pair:{Market:{Network:{is:"Solana"}} '+filter.pair+'} '+filter.wallet+'}) { Block{Time} Trader{Address} Pair{Token{Address} QuoteToken{Address}} Side Amounts{Base Quote} AmountsInUsd{Quote Base} } } }'
 const d=await post('https://streaming.bitquery.io/graphql',env.BITQUERY_TOKEN,{query})
 return d.data.Trading.Trades.map(r=>{
 let m=r.Pair.Token.Address,q=r.Pair.QuoteToken.Address,b=r.Side==='Buy',a=+r.Amounts.Base,u=+r.AmountsInUsd.Quote
 if(cash.has(m)&&!cash.has(q)){[m,q]=[q,m];b=!b;a=+r.Amounts.Quote;u=+r.AmountsInUsd.Base}
 const t=Date.parse(r.Block.Time),w=r.Trader.Address
 return {m,w,t,b,a,u,valid:addr(w)&&addr(m)&&cash.has(q)&&!cash.has(m)&&['Buy','Sell'].includes(r.Side)&&a>0&&u>0&&Number.isFinite(a+u+t)}
 })
}
function score(rows,cap=false){
 const issues=[],tokens=[]
 if(cap)issues.push('history limit reached')
 if(rows.some(r=>!r.valid))issues.push('unsupported or missing trade data')
 for(const [mint,list] of group(rows.filter(x=>x.valid),x=>x.m)){
 let qty=0,cost=0,pnl=0,spent=0,last=null
 const times=new Map()
 for(const x of list.sort((a,b)=>a.t-b.t)){
 if(times.has(x.t)&&times.get(x.t)!==x.b)issues.push('ambiguous order')
 times.set(x.t,x.b)
 if(x.b){qty+=x.a;cost+=x.u;spent+=x.u}
 else{
 if(qty<=0||x.a>qty*(1+1e-9)){issues.push('unmatched sale');continue}
 const used=cost*Math.min(1,x.a/qty)
 pnl+=x.u-used;cost-=used;qty=Math.max(0,qty-x.a);last=x.t
 }}
 tokens.push({mint,pnl,spent,openCost:cost,lastSale:last})
 }
 const realized=sum(tokens.map(x=>x.pnl)),open=sum(tokens.map(x=>x.openCost))
 const closed=tokens.filter(x=>x.lastSale!==null&&x.openCost<0.01)
 const best=Math.max(0,...tokens.map(x=>x.pnl))
 const days=new Set(closed.map(x=>new Date(x.lastSale).toISOString().slice(0,10))).size
 const stress=realized-best-open
 const label=issues.length?'incomplete':closed.length>=10&&days>=5&&stress>0?'repeat candidate':realized>0?'other positive sample':'no profit shown'
 return {label,realized,open,best,stress,days,closed:closed.length,wins:closed.filter(x=>x.pnl>0).length,issues:[...new Set(issues)],tokens}
}
function test(){
 const x=(m,b,u,a=1,t=1)=>({m,b,u,a,t,valid:true})
 const lots=Array.from({length:10},(_,i)=>[x(i,true,100),x(i,false,120,1,(i+1)*86400000)]).flat()
 const checks=[score(lots).stress===180,score(lots).label==='repeat candidate',score(lots,true).label==='incomplete',score([x(1,false,200)]).label==='incomplete',score([x(1,true,100),x(1,false,90,1,2)]).realized===-10,score([x(1,true,100,2),x(1,false,80,1,2)]).open===50,score([x(1,true,1),x(1,false,10000,1,2)]).label!=='repeat candidate',score([...lots,x('bad',true,500)]).stress<0]
 if(checks.includes(false))throw Error('Failed checks '+checks)
 console.log(checks.length+' checks passed')
}
async function review(index,data){
 const model=models[index]
 try{
 const d=await post('https://integrate.api.nvidia.com/v1/chat/completions',env.NVIDIA_API_KEY,{model,max_tokens:1800,messages:[{role:'user',content:['Screen the token and wallet sample for weak evidence.','Investigate concentration and missing evidence for manipulation or connected wallets.','Independently challenge repeatability and identify alternative explanations.'][index]+' Use only supplied evidence. USD estimates exclude separate fees. Stress removes best token and open cost. No funding or creator links provided. Give observations and required checks in 100 words. '+JSON.stringify(data)}]})
 const note=d.choices[0].message.content
 if(!note?.trim())throw Error('No usable answer')
 return {model,note}
 }catch(e){return {model,error:e.message}}
}
async function dex(path){
 await admit(path.startsWith('token-profiles')?'profiles':'pairs')
 const r=await fetch('https://api.dexscreener.com/'+path,{signal:AbortSignal.timeout(20000)})
 if(!r.ok)throw Error('DEX '+r.status)
 const a=await r.json()
 if(!Array.isArray(a))throw Error('Unknown DEX response')
 return a
}
function observe(h,p,now){
 const price=+p.priceUsd
 if(!(price>0&&Number.isFinite(price)))return
 const pool=p.pairAddress
 if(h.pool!==pool){h.pool=pool;h.samples=[]}
 h.samples=h.samples.filter(x=>now-x[0]<27*86400000)
 h.samples.push([now,price])
 const high=Math.max(...h.samples.map(x=>x[1]))
 h.drop=1-price/high
 h.daily=Number.isFinite(p.priceChange?.h24)?p.priceChange.h24:null
 h.fallen=h.drop>=0.70||(h.daily!==null&&h.daily<=-70)
 h.checked=now
}
async function discover(report){
 const file='watch-v2.json',now=report.stamp
 const db=fs.existsSync(file)?JSON.parse(fs.readFileSync(file,'utf8')):{}
 const commit=()=>{fs.writeFileSync(file+'.tmp',JSON.stringify(db));fs.renameSync(file+'.tmp',file)}
 const active=[]
 function add(m){if(addr(m)&&!cash.has(m)&&Object.hasOwn(db,m)===false)db[m]={checked:0,sellers:{},first:now}}
 try{
 const recent=await trades({pair:'',wallet:''},30,1500)
 for(const [m,a] of group(recent.filter(x=>x.valid),x=>x.m)){
 const n=new Set(a.map(x=>x.w)).size
 if(n>=3)active.push([m,n])
 }
 active.sort((a,b)=>b[1]-a[1]);active.splice(12)
 for(const [m] of active)add(m)
 }catch(e){report.errors.push(['market',e.message])}
 try{for(const x of (await dex('token-profiles/latest/v1')).filter(x=>x.chainId==='solana').slice(0,12))add(x.tokenAddress)}
 catch(e){report.errors.push(['profiles',e.message])}
 const manual=(env.MINTS||'').split(',').map(s=>s.trim()).filter(m=>addr(m)&&!cash.has(m)).slice(0,4)
 manual.forEach(add)
 const todo=[...new Set([...manual,...active.map(x=>x[0]),...Object.keys(db).sort((a,b)=>(db[a].attempt||0)-(db[b].attempt||0))])].slice(0,120)
 for(let i=0;i<todo.length;i+=30){
 const batch=todo.slice(i,i+30)
 try{
 const pairs=await dex('tokens/v1/solana/'+batch.join(','))
 for(const m of batch){
 const h=db[m];h.attempt=now
 const ps=pairs.filter(p=>p.chainId==='solana'&&p.baseToken?.address===m&&p.liquidity?.usd>=5000).sort((a,b)=>b.liquidity.usd-a.liquidity.usd)
 const p=ps.find(x=>x.pairAddress===h.pool)||ps[0]
 if(p)observe(h,p,now)
 else report.missingPools.push(m)
 }
 }catch(e){report.errors.push(['pairs',e.message])}
 }
 const fallen=Object.keys(db).filter(m=>db[m].fallen&&now-db[m].checked<86400000).sort((a,b)=>(db[a].scanned||0)-(db[b].scanned||0))
 const chosen=[...new Set([...manual,...fallen.slice(0,3),...active.slice(0,2).map(x=>x[0]),...todo.filter(m=>db[m].checked===now).sort((a,b)=>(db[a].scanned||0)-(db[b].scanned||0)).slice(0,2)])]
 report.tracked=Object.keys(db).length
 commit()
 return {db,commit,seeds:chosen.map(mint=>{const h=db[mint];return {mint,fallen:!!h.fallen,observedDrop:h.drop,dailyChangePercent:h.daily,lastPriceCheck:h.checked}})}
}
async function scan(){
 for(const entry of usage.values())entry.count=0
 const stamp=Date.now(), report={stamp,scope:'Sample only. USD estimates before separate fees. No transfer reconciliation.',seeds:[],wallets:[],errors:[],reviews:[]}
 report.events=[]
 const event=message=>report.events.push({time:Date.now(),message})
 event("Market discovery started")
 const save=()=>fs.writeFileSync('scout-'+stamp+'.json',JSON.stringify(report,null,2))
 report.missingPools=[]
 const {db,commit,seeds}=await discover(report)
 event(report.tracked+" tracked, "+seeds.length+" selected, "+report.missingPools.length+" missing pools")
 save()
 if(!env.BITQUERY_TOKEN){console.log('Watchlist only. Tokens tracked '+report.tracked);return}
 const candidates=new Map()
 for(const seed of seeds){
 const h=db[seed.mint];h.scanned=stamp
 for(const [w,t] of Object.entries(h.sellers)){
 if(stamp-t>27*86400000){delete h.sellers[w];continue}
 if(seed.fallen&&!candidates.has(w))candidates.set(w,{w,salesAcross:0,matchedWins:0,priorSeller:true})
 }
 try{
 const a=await trades({pair:'Token:{Address:{is:"'+seed.mint+'"}}',wallet:''},seed.fallen?38880:1440,1000)
 const rows=a.filter(x=>x.valid&&x.m===seed.mint)
 const prices=rows.map(x=>x.u/x.a)
 seed.sample=rows.length;seed.capped=a.length===1000
 seed.dropFromSampleHigh=prices.length?1-prices[0]/Math.max(...prices):null
 report.seeds.push(seed)
 event("Token "+seed.mint+" • "+rows.length+" eligible rows"+(seed.capped?" • capped":""))
 for(const [w,list] of group(rows,x=>x.w)){
 const s=score(list)
 if(!list.some(x=>!x.b))continue
 h.sellers[w]=Math.max(h.sellers[w]||0,...list.filter(x=>!x.b).map(x=>x.t))
 const c=candidates.get(w)||{w,salesAcross:0,matchedWins:0}
 c.salesAcross++;if(!s.issues.length&&s.realized>0)c.matchedWins++
 candidates.set(w,c)
 }
 }catch(e){report.errors.push([seed.mint,e.message])}
 save()
 }
 commit()
 const ranked=[...candidates.values()].sort((a,b)=>b.matchedWins-a.matchedWins||b.salesAcross-a.salesAcross)
 const prior=ranked.filter(c=>c.priorSeller)
 const pos=(Math.floor(stamp/3600000)*3)%Math.max(1,prior.length)
 const picks=[...new Set([...prior.slice(pos).concat(prior.slice(0,pos)).slice(0,3),...ranked])].slice(0,10)
 event("Selected "+picks.length+" of "+candidates.size+" seller candidates")
 for(const c of picks){
 try{
 const a=await trades({pair:'',wallet:'Trader:{Address:{is:"'+c.w+'"}}'},27*1440,2000)
 if(!a.length||a.some(x=>x.w!==c.w))throw Error('Invalid wallet response')
 report.wallets.push({...c,...score(a,a.length===2000)})
 event("Wallet "+c.w+" • "+a.length+" trades • "+report.wallets.at(-1).label)
 }catch(e){report.errors.push([c.w,e.message])}
 save()
 }
 report.wallets.sort((a,b)=>Number(b.label==='repeat candidate')-Number(a.label==='repeat candidate')||b.stress-a.stress)
 save()
 if(env.NVIDIA_API_KEY&&report.wallets.length){
 const brief={seeds:report.seeds,wallets:report.wallets.map(({tokens,...x})=>x)}
 const investigate=async(i,input)=>{event("Requested "+models[i]);save();const result=await review(i,input);event(models[i]+(result.note?" answered":" unavailable"));return result}
 const first=await investigate(0,brief);report.reviews.push(first)
 const top=report.wallets.find(x=>x.label==='repeat candidate'||x.realized>=1000)||report.wallets[0]
 if(top){
 const detail={...brief,case:{...top,tokens:top.tokens.slice(0,40)}}
 for(const i of [1,2])report.reviews.push(await investigate(i,detail))
 }else if(first.error)report.reviews.push(await review(2,brief))
 save()
 }
 event("Scan finished • "+report.errors.length+" data errors • "+report.reviews.filter(x=>x.note).length+" reviews received")
 save()
 console.log('scout-'+stamp+'.json')
 console.table(report.wallets.map(({w,label,realized,stress})=>({w,label,realized,stress})))
 if(report.errors.length||!report.wallets.length)console.warn('Incomplete scan. See report.',report.errors)
}
async function main(){
 if(process.argv.includes('--test'))return test()
 if(process.argv.includes('--probe')){for(let i=0;i<3;i++)console.log(await review(i,{test:'Connectivity check only'}));return}
 do{
 try{await scan()}catch(e){console.error(e.message);if(!process.argv.includes('--loop'))throw e}
 if(!process.argv.includes('--loop'))break
 await new Promise(r=>setTimeout(r,3600000))
 }while(true)
}
main().catch(()=>{process.exitCode=1})