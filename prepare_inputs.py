#!/usr/bin/env python3
"""Explicit preparation of exact PHerc.1667 files. No data are bundled; fail closed."""
import argparse, hashlib, json, pathlib, urllib.request
ROOT=pathlib.Path(__file__).resolve().parent
STAGE=ROOT/'stage'; HOST='https://vesuvius-challenge-open-data.s3.us-east-1.amazonaws.com/PHerc1667/'
MANIFEST=ROOT/'bridge/RESTORE-4-99.json'
def sha(b): return hashlib.sha256(b).hexdigest()
def main():
 p=argparse.ArgumentParser();g=p.add_mutually_exclusive_group(required=True);g.add_argument('--local',type=pathlib.Path,help='directory containing remote-workflow with exact source files');g.add_argument('--fetch',action='store_true',help='explicitly fetch pinned public ranges (about 9.6 MB)');a=p.parse_args()
 raw=MANIFEST.read_bytes();assert sha(raw)=='651edc11543185d06e7e6fee7a049657b12180eb12ae0b9199a9cec4ab4e7cba';m=json.loads(raw); rows=[]
 for name,x in m['metadata'].items():rows.append(('remote-workflow/'+name,x,150001))
 for group in m['payload_by_job'].values():
  for x in group:rows.append((m['local_payload_dir']+'/'+x['file'],x,x['bytes']))
 assert len(rows)==141 and len({n for n,_,_ in rows})==141 and sum(x['bytes'] for _,x,_ in rows if 'bytes' in x)==9585442
 for name,x,cap in rows:
  dest=STAGE/name;assert dest.resolve().is_relative_to(STAGE.resolve())
  if dest.exists():b=dest.read_bytes()
  elif a.local:b=(a.local/name).read_bytes()
  else:
   assert x['URL'].startswith(HOST);headers={'Accept-Encoding':'identity'}
   if 'range' in x:headers['Range']=x['range']
   with urllib.request.urlopen(urllib.request.Request(x['URL'],headers=headers),timeout=15) as response:
    assert response.geturl()==x['URL']
    if 'range' in x:assert response.status==206 and response.headers.get('Content-Range')==x['response_range'] and response.headers.get('ETag')==x['etag']
    else:assert response.status==200
    b=response.read(cap+1)
  assert len(b)<=cap and ('bytes' not in x or len(b)==x['bytes']) and sha(b)==x['sha256'],name
  if not dest.exists():dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(b)
 print('Verified 3 metadata files and 138 encoded chunks; no substitutions.')
if __name__=='__main__':main()
