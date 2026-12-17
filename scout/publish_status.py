"""Publish aggregate telemetry only. Detailed reports remain encrypted."""
import os,json,urllib.request,urllib.error,base64
def main():
 if not os.path.exists('status.json'):return
 status=json.load(open('status.json'))
 required={'schemaVersion','runId','commit','stamp','updatedAt','executionStatus','researchStatus','tracked','totalWallets','selectedWallets','qualified','jobs','health','historyDays','reviewCount','errorCount'}
 if set(status)!=required:raise ValueError('Public status schema mismatch')
 # Health details must never contain arbitrary provider body or key.
 status['health']=[{k:h[k] for k in ('provider','status','t')} for h in status['health']]
 root='https://api.github.com/repos/'+os.environ['REPOSITORY']
 def api(path,method='GET',body=None):
  req=urllib.request.Request(root+path,data=json.dumps(body).encode() if body is not None else None,method=method,
    headers={'Authorization':'Bearer '+os.environ['GH_TOKEN'],'Accept':'application/vnd.github+json','Content-Type':'application/json'})
  with urllib.request.urlopen(req,timeout=30) as r:return json.load(r)
 try:api('/git/ref/heads/scout-status')
 except urllib.error.HTTPError as e:
  if e.code!=404:raise
  api('/git/refs','POST',{'ref':'refs/heads/scout-status','sha':os.environ['SOURCE_SHA']})
 path='/contents/scout/status.json';body={'branch':'scout-status','message':'Update aggregate scout status','content':base64.b64encode(json.dumps(status).encode()).decode()}
 try:body['sha']=api(path+'?ref=scout-status')['sha']
 except urllib.error.HTTPError as e:
  if e.code!=404:raise
 api(path,'PUT',body)
 print('Published aggregate telemetry; private reports remain encrypted.')
if __name__=='__main__':main()
