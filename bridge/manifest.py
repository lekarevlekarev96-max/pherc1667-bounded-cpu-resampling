"""Reconstruct the two-window local-input receipt from pinned historical evidence; never fetch."""
import hashlib, json, re, sys, zipfile
from pathlib import Path

ARCHIVE = '08b29dc3d99b3224403b9239c1f2d24445b3ced3755a34ec1df04d4df531a8c9'
FREEZE = '63a6bfd7645689e444bfc57a9bd48653aef921b50f17a32c9f5596c3654641ca'
WORKFLOW = 'bf6466b63a298d7a29dd017067ec5cf0eee317037c620784123e903927cec2cb'
SOURCE_PINS = 'd06b4003e2295dd254047e0feff1e2ac176a74cdf72b01dcafe3cf494da89a6d'
BACKEND = {
    'affine-v4/v4.py': '9577f627067e2cad6ff87f55f2b0efac9c1ae741d787c4cfa9fd9dbe36620fdb',
    'affine-v4/resampler.c': '84970486b11f14a1daa09178897e65096810e14cab3ec2aceba004919987efbf',
    'stretch/kernel.c': '6b3f7729c24ddead9be0c3348375a6f8521cdb22038165417990e7c9fdf30f61',
    'recovery-check/inverse_lapack.py': 'cc792900c00fc56eca254ee94528d9cee1b84590e7729fa638e29f9785604c8b',
}
CASES = {'primary': (4, [23036,6021,8060]), 'holdout': (99, [24450,6005,6261])}
DEPS_KNOWN = {'numpy':'2.3.5','scipy':'1.17.0','zarr':'2.18.7','numcodecs':'0.15.1','vc-delta3d':'0.3.2'}

def need(ok, msg):
    if not ok: raise ValueError(msg)

def digest(b): return hashlib.sha256(b).hexdigest()
def dump(obj): return json.dumps(obj,indent=2,sort_keys=True)+'\n'

def make(archive):
    need(digest(archive.read_bytes())==ARCHIVE, 'wrong compressed-workflow archive')
    with zipfile.ZipFile(archive) as z:
        def load(name): return z.read('remote-workflow/'+name)
        freeze = load('FROZEN.json')
        need(digest(freeze)==FREEZE and digest(load('workflow.py'))==WORKFLOW,'archived protocol or workflow changed')
        original = json.loads(load('cold-before-reset.json'))
        restored = json.loads(load('cold1-cold.json'))
        pairs = json.loads(load('process-pairs.json'))
        p = json.loads(freeze)
        for side in ('fixed','moving'):
            need(digest(load(side+'.json'))==p['source_sha256_ref'][side], 'archived metadata changed')
    need([c['case'] for c in p['cases']]==list(CASES), 'unexpected two-window protocol')
    by_case={c['case']:{(m,tuple(k)) for m in ['fixed','moving'] for k in c[m+'_inner_chunks']} for c in p['cases']}
    need(not by_case['primary']&by_case['holdout'], 'shared encoded inputs')
    shard_names={(m,tuple(x//16 for x in k)) for m,k in set.union(*by_case.values())}
    def url(m,s):return p['base']+p['prefix'][m]+'c/'+'/'.join(map(str,s))
    def receipt(r):
        return {k:r[k] for k in ('URL','range','response_range','bytes','sha256','etag','status')}
    def valid(r):
        need(r['status']==206 and r['etag'] and re.fullmatch('[a-f0-9]{64}',r['sha256']), 'missing historical evidence')
        a,b,total=map(int,re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)',r['response_range']).groups())
        need(0<=a<=b<total and r['bytes']==b-a+1,'malformed historical range')
        return a,b,total
    def rows(d): return {(r['mode'],tuple(r['inner_zyx'])):receipt(r) for r in d['payload_pins']}
    chunks=rows(original)
    need(len(original['payload_pins'])==len(restored['payload_pins'])==len(chunks)==138 and set(chunks)==set.union(*by_case.values()) and chunks==rows(restored),'payload sets disagree')
    idxs={r['URL']:receipt(r) for r in original['transport_rows'] if r['kind']=='index'}
    need(len(shard_names)==len(idxs)==7 and set(idxs)=={url(m,s) for m,s in shard_names},'unexpected index set')
    need(len(original['transport_rows'])==145 and original['HTTP_206_calls']==145,'incomplete original receipt')
    need({(r['URL'],r['range']):receipt(r) for r in original['transport_rows'] if r['kind']=='payload'}=={(r['URL'],r['range']):r for r in chunks.values()},'original transport receipt disagreement')
    idx_list=[]
    for mode,s in sorted(shard_names):
        r=idxs[url(mode,s)]
        a,b,n=valid(r)
        need(r['range']=='bytes=-65540' and r['bytes']==65540 and (a,b)==(n-65540,n-1),'unexpected index range')
        idx_list.append(r|{'mode':mode,'shard_zyx':list(s),'file':mode+'__'+'_'.join(map(str,s))+'.idx'})
    payload={}
    for m in CASES:
        payload[m]=[]
        for side,k in sorted(by_case[m]):
            r=chunks[side,k]
            a,b,n=valid(r)
            sh=url(side,tuple(x//16 for x in k)); idx=idxs[sh]
            need(r['URL']==sh and r['etag']==idx['etag'] and r['range']==f'bytes={a}-{b}' and n==valid(idx)[2] and b<n-65540 and r['bytes']<=294912,'payload outside pinned shard')
            payload[m].append(r|{'mode':side,'inner_zyx':list(k),'file':side+'__'+'_'.join(map(str,k))+'.vc'})
    nbytes=sum(r['bytes'] for rs in payload.values() for r in rs)
    need(nbytes==original['payload_encoded_bytes']==9585442 and nbytes+7*65540==10044222,'incomplete byte accounting')
    outputs={}
    for c in p['cases']:
        name=c['case']; landmark,origin=CASES[name]
        need(c['fixed_origin_zyx']==origin,'window moved')
        records=[next(w for w in v['rows'][arm]['rows'] if w['case']==name) for v in pairs for arm in ('official','v4')]
        need(len(pairs)==3 and all(v['independent_reopen_comparison'][name]['byte_match'] for v in pairs),'historical exactness not established')
        wanted=sum(r['bytes'] for r in payload[name])
        need(all(w['compressed_payload_bytes_read']==wanted for w in records),'per-window bytes disagree')
        output_keys=['cold_payload_digest','residual_fixed_voxels_zyx','phase_error']
        output={k:records[0][k] for k in output_keys}
        need(all(all(w[k]==output[k] for k in output_keys) for w in records),'historical outputs disagree')
        outputs[name]=output|{'landmark':landmark,'origin_zyx':origin,'zarr':name+'.zarr','shape':[128]*3,'dtype':'<f4','bytes_in':wanted}
    return {'scope':'PHerc.1667 warm encoded local cache, exactly 4/99; no Range fetching by this bridge',
            'archive_sha256':ARCHIVE,'freeze_sha256':FREEZE,'workflow_sha256':WORKFLOW,
            'payload_mandatory_bytes':nbytes,'local_payload_dir':'remote-workflow/encoded/cold1',
            'metadata':{k+'.json':{'sha256':v,'URL':p['base']+(p['transform_path'] if k=='fit' else p['prefix'][k]+'zarr.json')} for k,v in p['source_sha256_ref'].items()},
            'payload_by_job':payload,'provenance_only_indexes':idx_list,
            'outputs':outputs}

if __name__=='__main__':
    print(dump(make(Path(sys.argv[1]))),end='')
