"""Timestamped USD evidence; missing or stale observations remain unknown."""
import json,os,time,urllib.parse
from decimal import Decimal as D

SOL='So11111111111111111111111111111111111111112'
USDC='EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v'

def migrate(s):
 s.db.execute("""CREATE TABLE IF NOT EXISTS historical_prices(
  mint TEXT NOT NULL,t INTEGER NOT NULL,usd TEXT NOT NULL,source TEXT NOT NULL,
  observed INTEGER NOT NULL,PRIMARY KEY(mint,t,source))""")
 s.db.commit()

def rate(s,mint,t,max_gap=3600):
 migrate(s)
 rows=s.rows('SELECT t,usd,source FROM historical_prices WHERE mint=? AND t BETWEEN ? AND ? ORDER BY ABS(t-?) LIMIT 1',
  (mint,int(t-max_gap),int(t+max_gap),int(t)))
 if not rows:return None
 x=rows[0]
 return {'usd':D(x['usd']),'source':x['source'],'time':x['t'],'gapSeconds':abs(t-x['t'])}

def record(s,mint,t,usd,source):
 value=D(str(usd))
 if not value.is_finite() or value<=0:raise ValueError('invalid historical price')
 migrate(s)
 s.execute('INSERT OR REPLACE INTO historical_prices VALUES(?,?,?,?,?)',
  (mint,int(t),str(value),source,int(time.time())))

def seed_from_trades(s,wallet):
 for x in s.rows('SELECT payload FROM trades WHERE wallet=?',(wallet,)):
  r=json.loads(x['payload'])
  if r.get('valid') and r.get('quote')==SOL:
   quantity=D(str(r.get('quoteAmount') or 0))
   if quantity>0:record(s,SOL,r['t'],D(str(r['usd']))/quantity,'bitquery_executed_quote')

def fetch_chart(s,c,mint,start,end):
 """One bounded CoinGecko range per 90-day scope; optional key, never a claim of completeness."""
 migrate(s)
 if not os.getenv('COINGECKO_DEMO_API_KEY'):return 0
 coin={SOL:'solana',USDC:'usd-coin'}.get(mint)
 if coin is None:raise ValueError('unsupported price asset')
 key='coingecko:'+coin+':'+str(start)+':'+str(end)
 if s.rows('SELECT 1 FROM meta WHERE k=?',(key,)):return 0
 url='https://api.coingecko.com/api/v3/coins/'+coin+'/market_chart/range?'+urllib.parse.urlencode(
  {'vs_currency':'usd','from':int(start),'to':int(end)})
 data=c.request('price',url,headers={'x-cg-demo-api-key':os.environ['COINGECKO_DEMO_API_KEY']})
 points=data.get('prices')
 if not isinstance(points,list) or not points:raise ValueError('historical price feed empty')
 for item in points:
  if not isinstance(item,list) or len(item)<2:raise ValueError('historical price schema')
  record(s,mint,int(item[0]/1000),item[1],'coingecko_'+coin+'_range')
 s.execute('INSERT OR REPLACE INTO meta VALUES(?,?)',(key,str(int(time.time()))))
 return len(points)

def fetch_sol_chart(s,c,start,end):return fetch_chart(s,c,SOL,start,end)
