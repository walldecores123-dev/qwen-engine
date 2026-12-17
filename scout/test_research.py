import unittest,json
from unittest.mock import patch
from agent import Store,plan,coverage,parse_review,investigate,report_write
from research import gaps,queue_windows,qualify,reconcile,token_assessment,HISTORY_DAYS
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
   if model.endswith('flash'):raise ValueError('ai HTTP 404')
   return {'model':model,'note':'review','wallet':'w'}
  with patch.dict('os.environ',{'NVIDIA_API_KEY':'test'}),patch('agent.ai_review',side_effect=fake):
   reviews=investigate(s,None,[w])
  self.assertEqual(len(reviews),3)
  good=[r['model'] for r in reviews if r.get('note')]
  self.assertEqual(len(set(good)),3)
  self.assertTrue(reviews[0]['attempts'])
 def test_planner_bounded_and_stable(self):
  s=Store(':memory:')
  s.execute('insert into investigations(wallet,selected) values(?,?)',('w',0))
  with patch('agent.now',return_value=100*86400+400),patch('agent.wallets',return_value=[]):
   plan(s);n=len(s.rows('select * from jobs'));plan(s)
  self.assertEqual(len(s.rows('select * from jobs')),n)
  self.assertEqual(n,5)

if __name__=='__main__':unittest.main()
