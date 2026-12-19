import unittest,json
from unittest.mock import patch
from agent import Store,plan,coverage,parse_review,investigate,report_write
from research import gaps,queue_windows,qualify,reconcile,token_assessment,HISTORY_DAYS,SOL
from agent import encode
from valuation import record as record_price
class ResearchTests(unittest.TestCase):
 def test_gaps(self):
  self.assertEqual(gaps(0,100,[(0,20),(10,40),(60,80)]),[[40,60],[80,100]])
 def test_queue_idempotent(self):
  s=Store(':memory:')
  queue_windows(s,'wallet','w',0,90*86400,86400,4)
  queue_windows(s,'wallet','w',0,4*86400,86400,4)
  self.assertEqual(len(s.rows('select * from jobs')),4)
 def test_pending_does_not_count_as_coverage(self):
  s=Store(':memory:')
  with patch('agent.now',return_value=100*86400+300):
   s.job('wallet','w',10*86400,100*86400)
   self.assertEqual(coverage(s,'w')['days'],0)
   s.execute("update jobs set status='complete'")
   self.assertEqual(coverage(s,'w')['days'],90)
 def test_dynamic_qualification(self):
  a={'issues':[],'netRealizedUSD':100,'completedCycles':5}
  h={'done':True,'scope_start':0,'scope_end':90*86400}
  self.assertTrue(qualify({},a,h)['qualified'])
  a['issues']=['opening_cost_unknown']
  self.assertFalse(qualify({},a,h)['qualified'])
 def test_cannot_qualify_short_history(self):
  a={'issues':[],'netRealizedUSD':100,'completedCycles':5}
  self.assertFalse(qualify({},a,{'done':True,'scope_start':0,'scope_end':27*86400})['qualified'])
 def test_no_records_not_zero_profit(self):
  a=reconcile(Store(':memory:'),'w',[],{'done':True,'scope_start':0,'scope_end':90*86400})
  self.assertIsNone(a['netRealizedUSD'])
  self.assertIn('no_finalized_transactions',a['issues'])
 def test_response_evidence(self):
  self.assertEqual(parse_review('{"note":"insufficient evidence","evidence_ids":["id"],"request":null}',['id'])['note'],'insufficient evidence')
  with self.assertRaises(ValueError):parse_review('{"note":"x","evidence_ids":["invented"]}',['id'])
 def test_organic_not_inferred_from_price(self):
  self.assertFalse(token_assessment([],[])['organicVerified'])
 def test_model_fallback_and_distinct_reviewers(self):
  s=Store(':memory:');w={'w':'w','tokens':[]};called=[]
  def fake(s,c,w,model,role):
   called.append(model)
   if model.endswith('30b-a3b'):raise ValueError('ai HTTP 404')
   return {'model':model,'note':'review','wallet':'w'}
  with patch.dict('os.environ',{'NVIDIA_API_KEY':'test'}),patch('agent.ai_review',side_effect=fake),patch('agent.available_models',return_value=['nvidia/nemotron-3.5-lightning-30b-a3b','nvidia/nemotron-3-ultra-550b-a55b','minimaxai/minimax-m3.1-flash','test/fallback']):
   reviews=investigate(s,None,[w])
  self.assertEqual(len(reviews),3)
  good=[r['model'] for r in reviews if r.get('note')]
  self.assertEqual(len(set(good)),3)
  self.assertTrue(reviews[0]['attempts'])
 def test_completed_investigation_releases_slot(self):
  s=Store(':memory:')
  s.execute('insert into investigations(wallet,selected) values(?,?)',('old',0))
  with patch('agent.now',return_value=100*86400+400),patch('agent.wallets',return_value=[{'w':'new','tradeCount':3,'realized':200,'best':200,'closed':2,'stress':100,'qualified':False}]),patch('agent.history_state',return_value={'done':True}),patch('agent.coverage',return_value={'missingRanges':[]}):
   plan(s)
  self.assertTrue(s.rows("select * from meta where k='investigated:old'"))
  self.assertTrue(s.rows("select * from investigations where wallet='new'"))
 def test_planner_bounded_and_stable(self):
  s=Store(':memory:')
  s.execute('insert into investigations(wallet,selected) values(?,?)',('w',0))
  with patch('agent.now',return_value=100*86400+400),patch('agent.wallets',return_value=[{'w':'w','tradeCount':3,'realized':200,'best':200,'closed':2,'stress':100,'qualified':False}]):
   plan(s);n=len(s.rows('select * from jobs'));plan(s)
  self.assertEqual(len(s.rows('select * from jobs')),n)
  self.assertEqual(n,5)

class AccountingIntegrationTests(unittest.TestCase):
 def fixture(self,transfer=False):
  s=Store(':memory:');w='wallet';m='mint'
  def tx(sig,slot,pre,post,solpre,solpost):
   balance=lambda amount:{'accountIndex':1,'mint':m,'owner':w,'uiTokenAmount':{'amount':str(amount),'decimals':0}}
   return {'slot':slot,'blockTime':1000+slot,'transaction':{'signatures':[sig],'message':{'accountKeys':[w,'account'],'instructions':[]}},
    'meta':{'err':None,'fee':5000,'preBalances':[solpre,2039280],'postBalances':[solpost,2039280],
            'preTokenBalances':[balance(pre)],'postTokenBalances':[balance(post)]}}
  a=tx('buy',1,0,2,10000000000,8999995000)
  b=tx('sell',2,2,0,8999995000,10499990000)
  records=[a,b]
  rows=[{'id':'a','signature':'buy','index':0,'t':1001,'w':w,'m':m,'quote':SOL,'quoteAmount':'1','buy':True,'amount':'2','usd':'100','valid':True},
        {'id':'b','signature':'sell','index':0,'t':1002,'w':w,'m':m,'quote':SOL,'quoteAmount':'1.5','buy':False,'amount':'2','usd':'150','valid':True}]
  if transfer:records.append(tx('transfer',3,0,1,10499990000,10499985000))
  for record in records:
   key='rpc:'+record['transaction']['signatures'][0]
   s.execute('insert into evidence values(?,?,?,?)',(key,w,encode(record),0))
   s.execute('insert into wallet_evidence values(?,?)',(w,key))
  record_price(s,SOL,1001,100,'fixture_executed_quote')
  record_price(s,SOL,1002,100,'fixture_executed_quote')
  return s,w,rows,{'done':True,'scope_start':0,'scope_end':90*86400}
 def test_net_profit_deducts_fees(self):
  s,w,rows,h=self.fixture();result=reconcile(s,w,rows,h)
  self.assertEqual(result['issues'],[])
  self.assertAlmostEqual(result['netRealizedUSD'],49.999)
  self.assertEqual(result['completedCycles'],1)
 def test_transfer_blocks_qualification(self):
  s,w,rows,h=self.fixture(True);result=reconcile(s,w,rows,h)
  self.assertIn('transfer_or_unindexed_swap',result['issues'])
  self.assertIsNone(result['netRealizedUSD'])
 def test_missing_quote_amount_blocks(self):
  s,w,rows,h=self.fixture();del rows[0]['quoteAmount']
  self.assertIsNone(reconcile(s,w,rows,h)['netRealizedUSD'])
 def test_missing_finalized_transaction_blocks(self):
  s,w,rows,h=self.fixture();s.execute("delete from wallet_evidence where id='rpc:sell'")
  self.assertIn('indexed_transaction_not_verified',reconcile(s,w,rows,h)['issues'])

if __name__=='__main__':unittest.main()

