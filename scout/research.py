"""Evidence-based research and accounting. Unknown evidence never becomes zero cost."""
import json, os, hashlib
from decimal import Decimal as D
from collections import defaultdict
from accounting import keys as canonical_keys,portfolio_views
SOL='So11111111111111111111111111111111111111112'
USDC='EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v'
CASH={SOL,USDC}
HISTORY_DAYS=90

def merge_ranges(ranges):
 out=[]
 for a,b in sorted(ranges):
  if b<=a:continue
  if out and a<=out[-1][1]:out[-1][1]=max(b,out[-1][1])
  else:out.append([a,b])
 return out

def gaps(start,end,ranges):
 cursor=start;out=[]
 for a,b in merge_ranges(ranges):
  if b<=cursor:continue
  if a>=end:break
  if a>cursor:out.append([cursor,min(a,end)])
  cursor=max(cursor,b)
 if cursor<end:out.append([cursor,end])
 return out

def queue_windows(s,kind,address,start,end,width,limit):
 # Pending and split intervals already own their work; never resubmit them.
 existing=s.rows("SELECT start,end FROM jobs WHERE kind=? AND address=? AND status!='superseded'",(kind,address))
 missing=gaps(start,end,[(x['start'],x['end']) for x in existing])
 created=0
 for a,b in missing:
  while a<b and created<limit:
   edge=min(b,(a//width+1)*width)
   s.job(kind,address,a,edge);created+=1;a=edge
  if created>=limit:break
 return created

def owner_balances(tx,w,field):
 out=defaultdict(D);known=set()
 for x in (tx.get('meta') or {}).get(field,[]):
  if x.get('owner')==w:
   m=x['mint'];known.add(m)
   amount=x['uiTokenAmount']
   out[m]+=D(str(amount['amount']))/(D(10)**int(amount['decimals']))
 return dict(out),known

def account_keys(tx):
 return canonical_keys(tx)

def creator_evidence(tx,w):
 out=[]
 msg=tx['transaction']['message']
 instructions=list(msg.get('instructions',[]))
 for group in (tx.get('meta') or {}).get('innerInstructions',[]):instructions+=group.get('instructions',[])
 for ins in instructions:
  parsed=ins.get('parsed')
  if not isinstance(parsed,dict):continue
  info=parsed.get('info',{})
  if parsed.get('type') in ('initializeMint','initializeMint2') and info.get('mintAuthority')==w:
   out.append({'mint':info.get('mint'),'role':'initial mint authority','signature':tx['transaction']['signatures'][0]})
 return out

def reconcile(s,w,trades,history):
 """Match indexed swaps to finalized balance deltas; reject unresolved movements.
 USD trade valuations remain indexer estimates. No whole-wallet claim without
 completed owner/account history and zero unknown opening token inventory.
 """
 records=s.rows("SELECT e.payload FROM evidence e JOIN wallet_evidence we ON we.id=e.id WHERE we.wallet=?",(w,))
 txs=[json.loads(r['payload']) for r in records]
 txs.sort(key=lambda x:(x.get('slot',0),x.get('transactionIndex',0),x.get('transaction',{}).get('signatures',[''])[0]))
 groups=defaultdict(list)
 for r in trades:groups[r['signature']].append(r)
 issues=set();fees=D(0);realized=D(0);lots={};positions={};creators=[];checked=0
 seen=set();sol_rates=[]
 for r in trades:
  if r.get('quote')==SOL and D(str(r.get('quoteAmount','0')))>0:
   sol_rates.append((r['t'],D(r['usd'])/D(r['quoteAmount'])))
 scope_start=history.get('scope_start',0);scope_end=history.get('scope_end',0)
 used_txs=[t for t in txs if scope_start <= (t.get('blockTime') or 0) < scope_end]
 views=portfolio_views(used_txs,w)
 if not history.get('done'):issues.add('rpc_history_incomplete')
 if history.get('unresolved_accounts'):issues.add('closed_or_external_token_accounts_unresolved')
 if not used_txs:issues.add('no_finalized_transactions')
 for tx in used_txs:
  sig=tx['transaction']['signatures'][0]
  if sig in seen:continue
  seen.add(sig);meta=tx.get('meta')
  if not meta:issues.add('transaction_metadata_missing');continue
  keys=account_keys(tx)
  pre,post,continuity_gap=views[sig]
  if continuity_gap:issues.add('account_balance_continuity_gap')
  creators+=creator_evidence(tx,w)
  fee_lamports=D(str(meta.get('fee',0))) if keys and keys[0]==w else D(0)
  if fee_lamports:
   nearby=[(abs(t-(tx.get('blockTime') or 0)),p) for t,p in sol_rates if abs(t-(tx.get('blockTime') or 0))<=3600]
   if nearby:fees+=fee_lamports/D(10**9)*min(nearby,key=lambda x:x[0])[1]
   else:issues.add('fee_usd_conversion_missing')
  if meta.get('err') is not None:continue
  rows=groups.get(sig,[])
  invalid=[r for r in rows if not r.get('valid')]
  if invalid:issues.add('unsupported_trade')
  expected=defaultdict(D)
  for r in rows:
   if r.get('valid'):expected[r['m']]+=D(r['amount'])*(1 if r['buy'] else -1)
  assets=(set(pre)|set(post)|set(expected))-CASH
  for m in assets:
   before=pre.get(m,D(0));after=post.get(m,D(0));delta=after-before
   if m not in lots:
    lots[m]=[before,D(0)]
    if before:issues.add('opening_cost_unknown')
   if lots[m][0]!=before:issues.add('balance_continuity_gap')
   if abs(delta-expected.get(m,D(0)))>D('0.000000001'):
    issues.add('transfer_or_unindexed_swap');lots[m][0]=after
    continue
   asset_rows=[r for r in rows if r.get('valid') and r['m']==m]
   # Multiple legs in a transaction require route-aware accounting, not signature sorting.
   if len(asset_rows)>1:issues.add('multi_leg_swap_unresolved');lots[m][0]=after;continue
   for r in asset_rows:
    amount=D(r['amount']);usd=D(r['usd']);qty,cost=lots[m]
    p=positions.setdefault(m,{'spent':D(0),'pnl':D(0),'cycles':0,'wins':0,'days':set(),'cyclePnl':D(0)})
    if r['buy']:lots[m]=[qty+amount,cost+usd];p['spent']+=usd
    elif qty<amount or qty<=0:issues.add('acquisition_cost_missing');lots[m][0]=after
    else:
     basis=cost*amount/qty;gain=usd-basis
     realized+=gain;p['pnl']+=gain;p['cyclePnl']+=gain
     lots[m]=[qty-amount,cost-basis]
     if qty==amount:
      p['cycles']+=1;p['wins']+=p['cyclePnl']>0
      if p['cyclePnl']>0:p['days'].add(r['t']//86400)
      p['cyclePnl']=D(0)
   if lots[m][0]!=after:issues.add('post_balance_mismatch')
  if rows:
   checked+=1
   expected_cash=defaultdict(D)
   for r in rows:
    if r.get('valid'):
     if not r.get('quoteAmount'):issues.add('quote_amount_missing')
     expected_cash[r.get('quote')]+=D(str(r.get('quoteAmount',0)))*(-1 if r['buy'] else 1)
   if post.get(USDC,D(0))-pre.get(USDC,D(0))!=expected_cash.get(USDC,D(0)):
    issues.add('cash_balance_mismatch')
   if w in keys:
    i=keys.index(w)
    sol_change=(D(meta['postBalances'][i])-D(meta['preBalances'][i])+fee_lamports)/D(10**9)
    sol_change+=post.get(SOL,D(0))-pre.get(SOL,D(0))
    if abs(sol_change-expected_cash.get(SOL,D(0)))>D('0.000000001'):issues.add('native_cash_or_rent_mismatch')
   else:issues.add('wallet_native_balance_unavailable')
  # Unknown non-swap instructions can move SOL, rent or other inventory.
  instructions=tx['transaction']['message'].get('instructions',[])
  if not rows and w in keys:
   i=keys.index(w);change=D(meta['postBalances'][i])-D(meta['preBalances'][i])+fee_lamports
   if change:issues.add('native_transfer_or_rent_unresolved')
 for sig,rows in groups.items():
  if any(scope_start<=r['t']<scope_end for r in rows) and sig not in seen:issues.add('indexed_transaction_not_verified')
 slots=[x.get('slot') for x in used_txs if x['transaction']['signatures'][0] in groups]
 if len(slots)!=len(set(slots)) and any('transactionIndex' not in x for x in used_txs if x.get('slot') in slots):issues.add('same_slot_execution_order_unresolved')
 gross=float(realized);net=float(realized-fees) if not issues else None
 return {'status':'reconciled' if not issues else 'incomplete','netRealizedUSD':net,'grossMatchedUSD':gross,
         'feesUSD':float(fees),'issues':sorted(issues),'verifiedSwapTransactions':checked,'transactions':len(used_txs),
         'creators':creators,'completedCycles':sum(p['cycles'] for p in positions.values()),
         'winningCycles':sum(p['wins'] for p in positions.values()),
         'profitableDays':len(set().union(*(p['days'] for p in positions.values()))) if positions else 0,
         'scopeStart':scope_start,'scopeEnd':scope_end,'valuation':'Indexer USD values; fees converted using nearby observed SOL trades'}

def qualify(score,accounting,history):
 reasons=list(accounting['issues'])
 if not history.get('done'):reasons.append('history_incomplete')
 if history.get('scope_end',0)-history.get('scope_start',0)<HISTORY_DAYS*86400:reasons.append('history_shorter_than_90_days')
 net=accounting.get('netRealizedUSD')
 if net is None:reasons.append('net_profit_unavailable')
 elif net<=0:reasons.append('not_net_profitable')
 if accounting.get('completedCycles',0)<5:reasons.append('fewer_than_five_completed_cycles')
 return {'qualified':not reasons,'qualificationReasons':sorted(set(reasons)),
         'label':'qualified in stated observation window' if not reasons else 'incomplete evidence' if net is None else 'criteria not met'}

def token_assessment(rows,observations):
 valid=[r for r in rows if r.get('valid')]
 volume=sum(float(r['usd']) for r in valid);by=defaultdict(float);buys=set();sells=set()
 for r in valid:
  by[r['w']]+=float(r['usd']);(buys if r['buy'] else sells).add(r['w'])
 concentration=max(by.values(),default=0)/volume if volume else None
 span=max((r['t'] for r in valid),default=0)-min((r['t'] for r in valid),default=0)
 flags=[]
 if concentration is not None and concentration>.25:flags.append('single_wallet_over_25pct_sample_volume')
 if len(buys)<20:flags.append('limited_buyer_diversity')
 if span<86400:flags.append('less_than_one_day_observed')
 if not observations:flags.append('no_liquidity_history')
 elif min(x['liquidity'] for x in observations)<5000:flags.append('low_observed_liquidity')
 # Sample checks never certify organic growth or rule out linked wallets.
 return {'classification':'risk flags' if flags else 'diverse trading sample; ownership checks pending',
         'flags':flags,'sampleTrades':len(valid),'sampleWallets':len(by),'sampleBuyers':len(buys),
         'topWalletVolumeShare':concentration,'observedSeconds':span,'organicVerified':False}
