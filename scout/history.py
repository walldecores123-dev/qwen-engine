"""Atomic bulk history scans; preserves the legacy archive for accounting."""
import hashlib,json,os,time
from dataclasses import dataclass

def encoded(x):return json.dumps(x,sort_keys=True,separators=(',',':'))
def digest(x):return hashlib.sha256(encoded(x).encode()).hexdigest()

def migrate(s):
 s.db.executescript("""
 CREATE TABLE IF NOT EXISTS history_scans(
 id TEXT PRIMARY KEY,wallet TEXT NOT NULL,provider TEXT NOT NULL,
 scope_start INTEGER NOT NULL,scope_end INTEGER NOT NULL,cursor TEXT,
 state TEXT NOT NULL DEFAULT 'fetching',pages INTEGER NOT NULL DEFAULT 0,
 tx_count INTEGER NOT NULL DEFAULT 0,updated INTEGER NOT NULL DEFAULT 0,
 UNIQUE(wallet,provider,scope_start,scope_end));
 CREATE TABLE IF NOT EXISTS history_pages(
 scan_id TEXT,cursor_key TEXT,next_cursor TEXT,response_hash TEXT,
 PRIMARY KEY(scan_id,cursor_key));
 CREATE TABLE IF NOT EXISTS canonical_events(
 id TEXT PRIMARY KEY,wallet TEXT,signature TEXT,payload TEXT);
 CREATE TABLE IF NOT EXISTS analysis_tasks(
 id TEXT PRIMARY KEY,wallet TEXT,evidence_version TEXT,role TEXT,state TEXT,payload TEXT);
 """)
 s.db.commit()

def get_scan(s,w,start,end,provider='helius'):
 migrate(s)
 rows=s.rows("SELECT * FROM history_scans WHERE wallet=? AND provider=? ORDER BY scope_end DESC LIMIT 1",(w,provider))
 if rows and (rows[0]['state']!='complete' or rows[0]['scope_end']>=end):return rows[0]
 # Completed scopes are retained. Replaying an expanded window is safe and conservative.
 sid=digest([w,provider,start,end])
 s.execute('INSERT OR IGNORE INTO history_scans(id,wallet,provider,scope_start,scope_end) VALUES(?,?,?,?,?)',(sid,w,provider,start,end))
 return s.rows('SELECT * FROM history_scans WHERE id=?',(sid,))[0]

def request_options(scan,limit):
 options={'transactionDetails':'full','encoding':'jsonParsed',
  'maxSupportedTransactionVersion':1,'commitment':'finalized','sortOrder':'asc',
  'limit':limit,'filters':{'tokenAccounts':'all',
  'blockTime':{'gte':scan['scope_start'],'lt':scan['scope_end']}}}
 if scan['cursor']:options['paginationToken']=scan['cursor']
 return options

def validate_page(result,scan):
 if not isinstance(result,dict) or not isinstance(result.get('data'),list):
  raise ValueError('bulk_history_schema_invalid')
 cursor=result.get('paginationToken')
 if cursor is not None and (not isinstance(cursor,str) or not cursor):
  raise ValueError('bulk_history_cursor_invalid')
 if cursor is not None and cursor==scan['cursor']:raise ValueError('bulk_history_cursor_stalled')
 records=result['data'];last=None;seen=set()
 for tx in records:
  if not isinstance(tx,dict) or not isinstance(tx.get('meta'),dict):raise ValueError('bulk_history_metadata_missing')
  sig=tx.get('transaction',{}).get('signatures',[None])[0]
  if not isinstance(sig,str) or not sig:raise ValueError('bulk_history_signature_missing')
  if sig in seen:raise ValueError('bulk_history_duplicate_in_page')
  seen.add(sig)
  t=tx.get('blockTime');slot=tx.get('slot')
  if not isinstance(t,int) or not scan['scope_start']<=t<scan['scope_end']:raise ValueError('bulk_history_scope_invalid')
  if not isinstance(slot,int):raise ValueError('bulk_history_slot_missing')
  order=(slot,tx.get('transactionIndex',0))
  if last is not None and order<last:raise ValueError('bulk_history_order_invalid')
  last=order
  if not isinstance(tx['transaction'].get('message',{}).get('accountKeys'),list):raise ValueError('bulk_history_keys_missing')
 return records,cursor

def commit_page(s,scan,result):
 records,cursor=validate_page(result,scan);key=scan['cursor'] or '<first>'
 previous=s.rows('SELECT response_hash FROM history_pages WHERE scan_id=? AND cursor_key=?',(scan['id'],key))
 fingerprint=digest(result)
 if previous:
  if previous[0]['response_hash']!=fingerprint:raise ValueError('bulk_history_replay_conflict')
  return False
 if cursor and s.rows('SELECT 1 FROM history_pages WHERE scan_id=? AND cursor_key=?',(scan['id'],cursor)):
  raise ValueError('bulk_history_cursor_cycle')
 with s.db:
  for tx in records:
   sig=tx['transaction']['signatures'][0];eid='rpc:'+sig
   s.db.execute('INSERT OR IGNORE INTO evidence VALUES(?,?,?,?)',(eid,scan['wallet'],encoded(tx),int(time.time())))
   # Prefer bulk metadata when a legacy archive did not retain execution order.
   old=s.db.execute('SELECT payload FROM evidence WHERE id=?',(eid,)).fetchone()
   if old and 'transactionIndex' in tx and 'transactionIndex' not in json.loads(old[0]):
    s.db.execute('UPDATE evidence SET payload=? WHERE id=?',(encoded(tx),eid))
   s.db.execute('INSERT OR IGNORE INTO wallet_evidence VALUES(?,?)',(scan['wallet'],eid))
  s.db.execute('INSERT INTO history_pages VALUES(?,?,?,?)',(scan['id'],key,cursor,fingerprint))
  count=s.db.execute('SELECT COUNT(*) FROM wallet_evidence WHERE wallet=?',(scan['wallet'],)).fetchone()[0]
  prior=s.db.execute('SELECT payload FROM evidence WHERE id=?',('rpc-history-v2:'+scan['wallet'],)).fetchone()
  prior_unknown=json.loads(prior[0]).get('unresolved_accounts',False) if prior else False
  state={'done':cursor is None,'scope_start':scan['scope_start'],'scope_end':scan['scope_end'],
   'transactions':count,'provider':scan['provider'],'pages':scan['pages']+1,
   'account_scope':'provider-indexed owner and token accounts','unresolved_accounts':prior_unknown or any(not b.get('owner') for tx in records for field in ('preTokenBalances','postTokenBalances') for b in tx['meta'].get(field,[])),
   'limits':'Provider-indexed token-account history; external wallet ownership and acquisition basis require separate evidence.'}
  s.db.execute('INSERT OR REPLACE INTO evidence VALUES(?,?,?,?)',('rpc-history-v2:'+scan['wallet'],scan['wallet'],encoded(state),int(time.time())))
  s.db.execute('UPDATE history_scans SET cursor=?,state=?,pages=pages+1,tx_count=?,updated=? WHERE id=?',
   (cursor,'complete' if cursor is None else 'fetching',count,int(time.time()),scan['id']))
 return True

def bulk_step(s,c,w,start,end):
 scan=get_scan(s,w,start,end)
 if scan['state']=='complete':return False
 limit=max(1,min(1000,int(os.getenv('SCOUT_HISTORY_PAGE_SIZE','100'))))
 result=c.rpc('getTransactionsForAddress',[w,request_options(scan,limit)],cost=max(10,((limit+99)//100)*10))
 commit_page(s,scan,result)
 s.event('history_page',encoded({'wallet':w,'provider':'helius','records':len(result['data']),
  'pages':scan['pages']+1,'firstTime':result['data'][0]['blockTime'] if result['data'] else None,'lastTime':result['data'][-1]['blockTime'] if result['data'] else None,'done':result.get('paginationToken') is None}))
 return True

def unavailable(error):
 msg=str(error).lower()
 return any(x in msg for x in ('-32601','method not found','not available','not supported','paid plan','upgrade','http 403','http 401'))

def collect_history(s,c,wallets,legacy,days=90):
 migrate(s);end=(int(time.time())-300)//86400*86400;start=end-days*86400
 blocked=set();rounds=0
 while time.time()+8<c.deadline and rounds<1000:
  progress=False;rounds+=1
  for w in wallets:
   if w in blocked or time.time()+8>=c.deadline:continue
   try:
    flag=s.rows("SELECT v FROM meta WHERE k='bulk_unavailable_until'")
    use_bulk=not flag or int(flag[0]['v'])<int(time.time())
    if use_bulk:
     try:changed=bulk_step(s,c,w,start,end)
     except Exception as e:
      if not unavailable(e):raise
      s.execute("INSERT OR REPLACE INTO meta VALUES('bulk_unavailable_until',?)",(str(int(time.time())+3600),))
      s.event('bulk_access',str(e));use_bulk=False
    if not use_bulk:
     before=s.rows('SELECT payload FROM evidence WHERE id=?',('rpc-history-v2:'+w,))
     # Never overwrite an unfinished bulk scan with a legacy cursor state.
     if before and json.loads(before[0]['payload']).get('provider')=='helius':
      blocked.add(w);s.event('history_deferred','bulk access unavailable; retained bulk cursor');continue
     previous=before[0]['payload'] if before else None
     state=legacy(s,c,w);changed=encoded(state)!=previous and not state.get('done')
    progress=progress or changed
    if use_bulk and changed:
     s.execute('UPDATE investigations SET last_rpc=? WHERE wallet=?',(int(time.time()),w))
     break
    s.execute('UPDATE investigations SET last_rpc=? WHERE wallet=?',(int(time.time()),w))
   except Exception as e:
    s.event('history_deferred',w+' '+str(e)[:180]);blocked.add(w)
    if 'budget' in str(e).lower() or 'run time' in str(e).lower():return
  if not progress:return
