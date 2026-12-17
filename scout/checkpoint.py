"""Checkpoint manifest verification without exposing keys or wallet records."""
import hashlib,json,os,sqlite3,sys
SCHEMA=3
def checksum(path):
 h=hashlib.sha256()
 with open(path,'rb') as f:
  for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
 return h.hexdigest()
def verify(path='scout.db'):
 db=sqlite3.connect(path)
 try:
  if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise ValueError('Checkpoint integrity failure')
  tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
  if not {'meta','trades','evidence','investigations'}<=tables:raise ValueError('Incompatible checkpoint schema')
 finally:db.close()
 if os.path.exists('checkpoint.json'):
  manifest=json.load(open('checkpoint.json'))
  if manifest['sha256']!=checksum(path):raise ValueError('Checkpoint checksum mismatch')
  if manifest['schemaVersion']>SCHEMA:raise ValueError('Checkpoint requires newer code')
  if manifest['branch']!=os.getenv('GITHUB_REF_NAME',manifest['branch']):raise ValueError('Checkpoint branch mismatch')
 return True
def write(path='scout.db'):
 db=sqlite3.connect(path);db.execute('PRAGMA wal_checkpoint(TRUNCATE)');db.close()
 data={'schemaVersion':SCHEMA,'branch':os.getenv('GITHUB_REF_NAME','local'),
 'commit':os.getenv('GITHUB_SHA'),'runId':os.getenv('GITHUB_RUN_ID'),'sha256':checksum(path)}
 with open('checkpoint.json.tmp','w') as f:json.dump(data,f)
 os.replace('checkpoint.json.tmp','checkpoint.json')
if __name__=='__main__':
 if sys.argv[1]=='verify':verify()
 elif sys.argv[1]=='write' and os.path.exists('scout.db'):write()
