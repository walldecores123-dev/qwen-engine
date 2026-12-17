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
 # Oversized aggregates are split by evidence_bundles; never silently dropped.
 payload['coverage']['aggregateCoverage']='all observed positions and days'
 return payload

def evidence_bundles(s,w):
 full=evidence_bundle(s,w);limit=max(8000,min(200000,int(os.getenv('SCOUT_AI_INPUT_BYTES','60000'))))
 if len(json.dumps(full).encode())<=limit:return [full]
 agg=full['aggregates'];summary=agg['summary']
 # Include full accounting metadata once; each chunk links to the same immutable manifest.
 manifest=hashlib.sha256(json.dumps(full,sort_keys=True).encode()).hexdigest()
 items=[{'position':x} for x in agg['positions']]
 items += [{'day':k,'activity':v} for k,v in agg['days'].items()]
 items += [{'raw':x} for x in full['raw_examples']]
 bundles=[];current=[];size=0
 for item in items:
  n=len(json.dumps(item).encode())
  if n>limit//2:
   # Oversized individual records remain referenced, never claimed as analysed.
   item={'oversized_record_reference':hashlib.sha256(json.dumps(item).encode()).hexdigest(),'rawExcluded':True}
   n=len(json.dumps(item).encode())
  if current and size+n>limit//2:bundles.append(current);current=[];size=0
  current.append(item);size+=n
 if current:bundles.append(current)
 result=[]
 for i,chunk in enumerate(bundles):
  data={'manifest':manifest,'chunkIndex':i,'chunkCount':len(bundles),
   'summary':{'wallet':w['w'],'qualified':w.get('qualified',False),
    'netRealizedUSD':w.get('accounting',{}).get('netRealizedUSD'),
    'qualificationReasons':w.get('qualificationReasons',[])},
   'items':chunk,'coverage':full['coverage']}
  result.append(data)
 return result

def transaction_evidence(s,w,request):
 if not isinstance(request,dict) or set(request)-{'kind','signature','reason'}:
  raise ValueError('Invalid research request')
 if request.get('kind')!='transaction_detail' or not isinstance(request.get('signature'),str):
  raise ValueError('Unsupported research request')
 # Only retrieve already-authorized wallet evidence; no arbitrary network requests.
 rows=s.rows('SELECT e.id,e.payload FROM evidence e JOIN wallet_evidence we ON we.id=e.id WHERE we.wallet=? AND e.id=?',
  (w,'rpc:'+request['signature']))
 if not rows:return {'status':'unavailable','signature':request['signature']}
 item={'evidence_id':rows[0]['id'],'transaction':json.loads(rows[0]['payload'])}
 if len(json.dumps(item).encode())>20000:return {'status':'too_large','evidence_id':rows[0]['id']}
 return item
