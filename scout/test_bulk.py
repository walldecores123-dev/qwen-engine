import unittest,json
from unittest.mock import patch
from agent import Store,plan,Client
from history import get_scan,commit_page,request_options,validate_page
from accounting import portfolio_views,index_events
from valuation import record,rate,seed_from_trades
from analysis import evidence_bundle,evidence_bundles,transaction_evidence

def tx(sig,t=1,slot=1):
 return {'slot':slot,'blockTime':t,'transactionIndex':0,
 'transaction':{'signatures':[sig],'message':{'accountKeys':['w'],'instructions':[]}},
 'meta':{'err':None,'fee':0,'preBalances':[0],'postBalances':[0],
 'preTokenBalances':[],'postTokenBalances':[]}}

class BulkTests(unittest.TestCase):
 def test_page_resume_and_terminal(self):
  s=Store(':memory:');scan=get_scan(s,'w',0,100)
  commit_page(s,scan,{'data':[tx('a')],'paginationToken':'next'})
  scan=get_scan(s,'w',0,999)
  self.assertEqual(scan['scope_end'],100);self.assertEqual(scan['cursor'],'next')
  commit_page(s,scan,{'data':[tx('b',2,2)],'paginationToken':None})
  self.assertEqual(len(s.rows('select * from wallet_evidence')),2)
  state=json.loads(s.rows("select payload from evidence where id='rpc-history-v2:w'")[0]['payload'])
  self.assertTrue(state['done'])
 def test_replay_idempotent(self):
  s=Store(':memory:');scan=get_scan(s,'w',0,100)
  page={'data':[tx('a')],'paginationToken':'next'}
  self.assertTrue(commit_page(s,scan,page));self.assertFalse(commit_page(s,scan,page))
  self.assertEqual(len(s.rows('select * from wallet_evidence')),1)
 def test_invalid_page_atomic(self):
  s=Store(':memory:');scan=get_scan(s,'w',0,100)
  with self.assertRaises(ValueError):commit_page(s,scan,{'data':[tx('a'),tx('bad',101)],'paginationToken':None})
  self.assertEqual(s.rows('select * from wallet_evidence'),[])
  self.assertEqual(get_scan(s,'w',0,100)['pages'],0)
 def test_stalled_and_malformed(self):
  scan={'cursor':'x','scope_start':0,'scope_end':100}
  for page in ({'data':[],'paginationToken':'x'},{'error':'bad'}):
   with self.assertRaises(ValueError):validate_page(page,scan)
 def test_failed_transactions_not_filtered(self):
  options=request_options({'cursor':None,'scope_start':0,'scope_end':100},100)
  self.assertNotIn('status',options['filters'])
  self.assertEqual(options['filters']['tokenAccounts'],'all')
 def test_pinned_wallet(self):
  s=Store(':memory:');s.execute("insert into investigations(wallet,selected) values('old',0)")
  replacement={'w':'new','realized':999,'closed':1,'stress':999,'qualified':False}
  with patch('agent.wallets',return_value=[replacement]):plan(s)
  self.assertTrue(s.rows("select * from investigations where wallet='old'"))
 def test_credit_ceiling(self):
  s=Store(':memory:');c=Client(s);c.policy['rpc']=(1000000,10,100)
  c.admit('rpc',10)
  with self.assertRaises(Exception):c.admit('rpc',1)
 def test_untouched_account_preserved(self):
  a=tx('a');b=tx('b',2,2)
  for record in (a,b):record['transaction']['message']['accountKeys']=['w','A','B']
  def bal(i,amount):return {'owner':'w','mint':'m','accountIndex':i,'uiTokenAmount':{'amount':str(amount),'decimals':0}}
  a['meta']['preTokenBalances']=[bal(1,2),bal(2,3)]
  a['meta']['postTokenBalances']=[bal(1,2),bal(2,3)]
  b['meta']['preTokenBalances']=[bal(1,2)];b['meta']['postTokenBalances']=[bal(1,1)]
  views=portfolio_views([a,b],'w')
  self.assertEqual(views['b'][0]['m'],5);self.assertEqual(views['b'][1]['m'],4)
 def test_ai_all_positions(self):
  s=Store(':memory:');w={'w':'w','tokens':[{'mint':str(i)} for i in range(100)]}
  bundle=evidence_bundle(s,w)
  self.assertEqual(len(bundle['aggregates']['positions']),100)
 def test_canonical_event_is_not_assumed_profit(self):
  s=Store(':memory:');scan=get_scan(s,'w',0,100)
  commit_page(s,scan,{'data':[tx('a')],'paginationToken':None})
  self.assertEqual(index_events(s,'w')['native_or_other'],1)
  self.assertEqual(len(s.rows("select * from canonical_events where wallet='w'")),1)
 def test_historical_price_requires_close_timestamp(self):
  s=Store(':memory:');record(s,'SOL',1000,'100','fixture')
  self.assertEqual(rate(s,'SOL',1200)['usd'],100)
  self.assertIsNone(rate(s,'SOL',5000))
 def test_unknown_owner_retained_across_pages(self):
  s=Store(':memory:');scan=get_scan(s,'w',0,100);record=tx('a')
  record['meta']['preTokenBalances']=[{'mint':'x'}]
  commit_page(s,scan,{'data':[record],'paginationToken':'next'})
  scan=get_scan(s,'w',0,100);commit_page(s,scan,{'data':[tx('b',2,2)],'paginationToken':None})
  state=json.loads(s.rows("select payload from evidence where id='rpc-history-v2:w'")[0]['payload'])
  self.assertTrue(state['unresolved_accounts'])
 def test_ai_chunks_keep_position_coverage(self):
  s=Store(':memory:');w={'w':'w','tokens':[{'mint':str(i),'text':'x'*100} for i in range(200)]}
  with patch.dict('os.environ',{'SCOUT_AI_INPUT_BYTES':'8000'}):chunks=evidence_bundles(s,w)
  found=[x['position']['mint'] for c in chunks for x in c['items'] if 'position' in x]
  self.assertEqual(set(found),{str(i) for i in range(200)})
 def test_ai_request_scoped_to_wallet(self):
  s=Store(':memory:');scan=get_scan(s,'other',0,100)
  commit_page(s,scan,{'data':[tx('secret')],'paginationToken':None})
  result=transaction_evidence(s,'w',{'kind':'transaction_detail','signature':'secret'})
  self.assertEqual(result['status'],'unavailable')
  with self.assertRaises(ValueError):transaction_evidence(s,'w',{'kind':'shell','signature':'x'})
if __name__=='__main__':unittest.main()
