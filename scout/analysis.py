"""Deterministic evidence bundles with complete aggregate coverage and bounded raw pages."""
import json,hashlib,os
def evidence_bundle(s,w):
 rows=[json.loads(x['payload']) for x in s.rows('SELECT payload FROM trades WHERE wallet=? ORDER BY t',(w['w'],))]
 positions=w.get('tokens',[]);days={}
 for r in rows:
  day=r['t']//86400
  d=days.setdefault(str(day),{'trades':0,'buys':0,'sells':0,'signatures':[]})
  d['trades']+=1;d['buys']+=bool(r['buy']);d['sells']+=not r['buy']
 # Entire aggregate stream, split into deterministic chunks when necessary.
 aggregates={'summary':{k:v for k,v in w.items() if k!='tokens'},'positions':positions,'days':days}
 raw=s.rows('SELECT e.id,e.payload FROM evidence e JOIN wallet_evidence we ON we.id=e.id WHERE we.wallet=? ORDER BY e.t,e.id',(w['w'],))
 budget=max(8000,min(200000,int(os.getenv('SCOUT_AI_INPUT_BYTES','60000'))))
 payload={'aggregates':aggregates,'raw_examples':[],'coverage':{'indexedTrades':len(rows),'rawTransactions':len(raw),'rawIncluded':0,'rawExcluded':0}}
 # Largest activity plus both ends of history, retaining raw references.
 selected=sorted(rows,key=lambda r:float(r.get('usd',0)),reverse=True)[:12]+rows[:6]+rows[-6:]
 wanted={'rpc:'+r['signature'] for r in selected}
 ordered=[x for x in raw if x['id'] in wanted]+[x for x in raw if x['id'] not in wanted]
 for x in ordered:
  item={'id':x['id'],'transaction':json.loads(x['payload'])}
  if len(json.dumps(payload).encode())+len(json.dumps(item).encode())>budget:continue
  payload['raw_examples'].append(item)
 payload['coverage']['rawIncluded']=len(payload['raw_examples'])
 payload['coverage']['rawExcluded']=len(raw)-len(payload['raw_examples'])
 # Avoid silent aggregate truncation. Defer overly large bundles for chunk processing.
 if len(json.dumps(payload).encode())>budget:raise ValueError('ai_aggregate_bundle_requires_chunking')
 payload['coverage']['aggregateCoverage']='all observed positions and days'
 return payload
