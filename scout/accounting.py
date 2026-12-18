"""Conservative raw-transaction swap decoding and account-level balance replay."""
import json,hashlib
from decimal import Decimal as D
from collections import defaultdict
from valuation import rate as historical_rate
SOL='So11111111111111111111111111111111111111112'
USDC='EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v'
# Explicit supported route. Other programs remain unresolved, never guessed.
JUPITER='JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4'
def keys(tx):
 k=[x.get('pubkey') if isinstance(x,dict) else x for x in tx['transaction']['message']['accountKeys']]
 loaded=(tx.get('meta') or {}).get('loadedAddresses',{})
 if all(isinstance(x,str) for x in tx['transaction']['message']['accountKeys']):
  k+=loaded.get('writable',[])+loaded.get('readonly',[])
 return k
def balances(tx,w,field):
 out={};ks=keys(tx)
 for x in (tx.get('meta') or {}).get(field,[]):
  if x.get('owner')!=w:continue
  a=x['uiTokenAmount'];out[ks[x['accountIndex']]]=(x['mint'],D(a['amount'])/D(10)**int(a['decimals']))
 return out
def portfolio_views(txs,w):
 """Carry untouched accounts; first encountered nonzero balance is opening inventory."""
 accounts={};views={}
 for tx in txs:
  pre=balances(tx,w,'preTokenBalances');post=balances(tx,w,'postTokenBalances')
  for account in set(pre)|set(post):
   if account not in accounts:accounts[account]=pre.get(account,(post[account][0],D(0))) if account not in pre else pre[account]
  before=defaultdict(D)
  for m,q in accounts.values():before[m]+=q
  mismatch=False
  for account,(m,q) in pre.items():
   if accounts.get(account)!=(m,q):mismatch=True
  for account in set(pre)|set(post):
   accounts[account]=post.get(account,(pre[account][0],D(0))) if account not in post else post[account]
  after=defaultdict(D)
  for m,q in accounts.values():after[m]+=q
  views[tx['transaction']['signatures'][0]]=(dict(before),dict(after),mismatch)
 return views

def enrich_trades(s,w,rows,scope):
 """Add supported raw swaps only when no indexer row already represents the signature.
 Unknown route, price, rent or token-to-token swaps are left for reconciliation.
 """
 records=s.rows('SELECT e.payload FROM evidence e JOIN wallet_evidence we ON we.id=e.id WHERE we.wallet=?',(w,))
 existing={r['signature'] for r in rows};derived=[];rates=[]
 for r in rows:
  if r.get('valid') and r.get('quote')==SOL and D(r.get('quoteAmount','0'))>0:
   rates.append((r['t'],D(r['usd'])/D(r['quoteAmount'])))
 for record in records:
  tx=json.loads(record['payload']);sig=tx['transaction']['signatures'][0];meta=tx.get('meta') or {};t=tx.get('blockTime')
  if sig in existing or meta.get('err') is not None or not isinstance(t,int):continue
  if not scope.get('scope_start',0)<=t<scope.get('scope_end',0):continue
  instructions=tx['transaction']['message'].get('instructions',[])
  if sum(i.get('programId')==JUPITER for i in instructions)!=1:continue
  if any(i.get('programId') not in (JUPITER,'ComputeBudget111111111111111111111111111111') for i in instructions):continue
  ks=keys(tx)
  if w not in ks:continue
  pre=balances(tx,w,'preTokenBalances');post=balances(tx,w,'postTokenBalances')
  changes=defaultdict(D)
  for m,q in pre.values():changes[m]-=q
  for m,q in post.values():changes[m]+=q
  i=ks.index(w);fee=D(meta.get('fee',0)) if i==0 else D(0)
  changes[SOL]+=(D(meta['postBalances'][i])-D(meta['preBalances'][i])+fee)/D(10**9)
  # Account create/close changes require explicit rent allocation; do not guess it.
  if set(pre)!=set(post):continue
  assets=[m for m,q in changes.items() if q and m not in (SOL,USDC)]
  cash=[m for m in (SOL,USDC) if changes[m]]
  if len(assets)!=1 or len(cash)!=1:continue
  m=assets[0];q=cash[0];delta=changes[m];payment=changes[q]
  if delta*payment>=0:continue
  # USD is only inferred from existing contemporaneous, indexed SOL pricing.
  # USDC valuation needs a separate verified historical price; leave unresolved.
  if q!=SOL:continue
  quote=historical_rate(s,SOL,t,300)
  if not quote:continue
  usd=abs(payment)*quote['usd']
  r={'id':'raw:'+sig+':'+w,'signature':sig,'index':0,'t':t,'w':w,'m':m,
   'quote':q,'quoteAmount':str(abs(payment)),'buy':delta>0,'amount':str(abs(delta)),
   'usd':str(usd),'valid':True,'source':'raw_jupiter_v1','valuation':quote['source']+'_within_300s'}
  derived.append(r)
  if s.rows("SELECT name FROM sqlite_master WHERE type='table' AND name='canonical_events'"):
   s.execute('INSERT OR REPLACE INTO canonical_events VALUES(?,?,?,?)',(r['id'],w,sig,json.dumps(r)))
 return rows+derived
