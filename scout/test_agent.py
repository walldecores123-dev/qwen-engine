import unittest,tempfile,os
from agent import Store,Client,ledger,normalize,coverage,collect,D,Deferred
from unittest.mock import patch
def row(i,buy,usd,amount=1,m='mint',t=1):
 return dict(id=str(i),signature=str(i),index=0,t=t,w='wallet',m=m,buy=buy,usd=str(usd),amount=str(amount),valid=True)
class Tests(unittest.TestCase):
 def test_partial(self):
  x=ledger([row(1,True,100,2),row(2,False,80,1,t=2)])
  self.assertEqual(x['realized'],30);self.assertEqual(x['open'],50)
 def test_duplicate(self):
  a=row(1,True,100);self.assertEqual(ledger([a,a,row(2,False,120,t=2)])['realized'],20)
 def test_basis(self):self.assertIn('missing acquisition or transfer basis',ledger([row(2,False,120)])['issues'])
 def test_big_win(self):
  x=ledger([row(1,True,1),row(2,False,10000,t=2)])
  self.assertEqual(x['stress'],0)
 def test_loss(self):self.assertEqual(ledger([row(1,True,100),row(2,False,90,t=2)])['realized'],-10)
 def test_open_loss(self):
  x=ledger([row(1,True,100,m='a'),row(2,False,150,m='a',t=2),row(3,True,500,m='b')])
  self.assertEqual(x['stress'],-500)
 def test_precision(self):
  x=ledger([row(1,True,'0.3','0.3'),row(2,False,'0.1','0.1',t=2),row(3,False,'0.2','0.2',t=3)])
  self.assertEqual(x['open'],0);self.assertEqual(x['realized'],0)
 def test_order(self):
  x=ledger([row(1,True,1),row(2,False,2)])
  self.assertIn('ambiguous same-second trade order',x['issues'])
 def test_restart(self):
  with tempfile.TemporaryDirectory() as d:
   p=os.path.join(d,'s.db');s=Store(p);s.job('wallet','w',0,86400)
   j=s.rows('select * from jobs')[0];r=row(1,True,1)
   s.commit_page(j,[r]);s.commit_page(j,[r]);s.db.close()
   s=Store(p);self.assertEqual(len(s.rows('select * from trades')),1)
   with patch('agent.now',return_value=86400+300):self.assertEqual(coverage(s,'w')['days'],1)
   s.db.close()
 def test_split(self):
  s=Store(':memory:');s.job('market','',0,100);j=s.rows('select * from jobs')[0]
  class C:
   def gql(self,q):return {'Trading':{'Trades':[None]*500}}
  with patch('agent.normalize',side_effect=[row(i,True,1,m='B'*32) for i in range(500)]):
   collect(s,C(),j)
  self.assertEqual(len(s.rows('select * from trades')),500)
  self.assertEqual(len(s.rows('select * from tokens')),1)
  self.assertEqual(len(s.rows("select * from jobs where status='pending'")),2)
  self.assertEqual(coverage(s,'w')['days'],0)
 def test_saturation(self):
  s=Store(':memory:');s.job('market','',0,1)
  class C:
   def gql(self,q):return {'Trading':{'Trades':[None]*500}}
  with patch('agent.normalize',side_effect=[row(i,True,1) for i in range(500)]):
   collect(s,C(),s.rows('select * from jobs')[0])
  self.assertEqual(len(s.rows('select * from trades')),500)
  self.assertEqual(s.rows('select status from jobs')[0]['status'],'blocked')
 def test_rollback(self):
  s=Store(':memory:');s.job('wallet','w',0,10);j=s.rows('select * from jobs')[0]
  with self.assertRaises(KeyError):s.commit_page(j,[row(1,True,1),{}])
  self.assertEqual(len(s.rows('select * from trades')),0)
  self.assertEqual(s.rows('select status from jobs')[0]['status'],'pending')
 def test_coverage_overlap(self):
  s=Store(':memory:')
  for a,b in [(0,86400),(0,86400),(43200,129600)]:
   s.job('wallet','w',a,b)
  s.execute("update jobs set status='complete'")
  with patch('agent.now',return_value=2*86400+300):self.assertEqual(coverage(s,'w')['days'],1.5)

class BudgetTests(unittest.TestCase):
 def test_persisted_budget(self):
  s=Store(':memory:');c=Client(s)
  c.policy['bq']=(999999,1,1);c.admit('bq')
  with self.assertRaises(Deferred):c.admit('bq')
  other=Client(s);other.policy['bq']=(999999,1,1)
  with self.assertRaises(Deferred):other.admit('bq')
 def test_blank_configuration(self):
  with patch.dict(os.environ,{'BITQUERY_PLAN_RPM':'','NVIDIA_PLAN_RPM':''}):
   self.assertGreater(Client(Store(':memory:')).policy['bq'][0],0)
 def test_market_identity(self):
  r={'TradeIndex':1,'TransactionHeader':{'Hash':'tx'},'Pair':{'Token':{'Address':'B'*32},'QuoteToken':{'Address':'So11111111111111111111111111111111111111112'}},'Side':'Buy','Amounts':{'Base':'1','Quote':'2'},'AmountsInUsd':{'Base':'5','Quote':'5'},'Trader':{'Address':'A'*32},'Block':{'Time':'2026-12-15T00:00:00Z'}}
  a=normalize(r);self.assertTrue(a['valid']);self.assertEqual(a['id'],normalize(r)['id'])
  r['TradeIndex']=2;self.assertNotEqual(a['id'],normalize(r)['id'])
class DiscoveryTests(unittest.TestCase):
 def test_rotation_and_recovery(self):
  import agent
  s=agent.Store(':memory:')
  self.addCleanup(s.db.close)
  for c in 'ABCDEFGHJKLM':
   s.add(c*32)
   s.execute('insert into prices values(?,?,?,?,?,?)',(c,agent.now(),c*32,1,6000,'{"priceChange":{"h24":"-70"}}'))
  agent.plan_tokens(s)
  self.assertEqual(len(s.rows('select * from token_targets')),12)
  self.assertEqual(len(s.rows('select * from jobs')),10)
  s.execute('delete from prices')
  s.execute("update jobs set status='complete'")
  agent.plan_tokens(s)
  self.assertEqual(s.rows('select count(distinct address) n from jobs')[0]['n'],12)
  self.assertEqual(s.rows("select count(*) n from jobs where status='pending'")[0]['n'],10)
 def test_two_assets_one_trade(self):
  import agent
  s=agent.Store(':memory:')
  self.addCleanup(s.db.close)
  s.job('market','',0,2)
  j=s.rows('select * from jobs')[0]
  row=dict(id='id',t=1,w='w',m='A'*32,quote='B'*32)
  for _ in range(2):s.commit_page(j,[row])
  self.assertEqual(len(s.rows('select * from trades')),1)
  self.assertEqual(len(s.rows('select * from tokens')),2)
  agent.plan_tokens(s)
  self.assertFalse(s.rows('select * from token_targets'))

class CrashTests(unittest.TestCase):
 def test_calendar_and_crash(self):
  import agent
  end=int(agent.datetime.datetime.fromisoformat('2026-07-31T00:00:00+00:00').timestamp())
  self.assertEqual(agent.iso(agent.five_month_start(end))[:10],'2026-02-28')
  s=agent.Store(':memory:');self.addCleanup(s.db.close)
  s.job('archive','',end-86400,end)
  j=s.rows('select * from jobs')[0]
  def save(prices):
   rows=[]
   for i,price in enumerate(prices):
    for c in 'ABC':
     key=c+str(i)
     rows.append(dict(id=key,signature=key,index=0,t=end-(6-i)*3600,w=c*32,m='D'*32,
      valid=True,buy=i in (0,3),amount='1',usd=str(price)))
   s.commit_page(j,rows)
  save([1,1000,1])
  self.assertFalse(agent.collapse_signals(s,end))
  save([1,1100,1100,11,1200])
  signals=agent.collapse_signals(s,end)
  self.assertEqual(signals['D'*32]['drop'],.99)
  result=agent.crash_report(s,end,signals)
  self.assertEqual(result['uniqueTraders'],3)
  self.assertEqual(len(result['positiveWallets']),3)
  self.assertFalse(result['positiveWallets'][0]['repeatSample'])
  self.assertFalse(result['positiveWallets'][0]['largeSample'])
 def test_archive_resume(self):
  import agent
  s=agent.Store(':memory:');self.addCleanup(s.db.close)
  agent.historical_sample(s);agent.historical_sample(s)
  self.assertEqual(len(s.rows('select * from jobs')),1)

if __name__=='__main__':
 unittest.main()

