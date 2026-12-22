#!/usr/bin/env python3
"""Bridge the archived single-arm launcher into warm6. Dry-run only at CLI."""
import argparse
import hashlib
import math
import os
import stat
import sys
from pathlib import Path
import balanced_warm_gate as gate

PINS = {
 'remote-workflow/workflow.py':'bf6466b63a298d7a29dd017067ec5cf0eee317037c620784123e903927cec2cb',
 'remote-workflow/FROZEN.json':'63a6bfd7645689e444bfc57a9bd48653aef921b50f17a32c9f5596c3654641ca',
 'preload-v3/launch.py':'0d1eb6260a84944bf7a548bd56dbcec46950d9c97b7bd42485f306c10ea14000',
 'remote-workflow/cold1-cold.json':'f7fac820bde948e25707cd09588bb935e2d8686f2353aa5ad804a531e685ac90',
}
ENV = dict.fromkeys(('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS','BLIS_NUM_THREADS',
                     'NUMEXPR_NUM_THREADS','PYTHONNOUSERSITE','PYTHONDONTWRITEBYTECODE'),'1')
ENV['VESUVIUS_ISA'] = 'avx512'
SCOPE = 'warm-local-fresh-process'
CASES = ('primary','holdout')
NATIVE_KEYS = frozenset('mode encoded_cache seconds rss_max_kib rows numpy codec rss_wait4_kib cold_seconds'.split())


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def plain(root, relative, leaf=stat.S_ISREG):
    p = root
    for i, part in enumerate(Path(relative).parts):
        require(part not in (os.sep, '..'), 'path outside stage')
        p /= part
        s = p.lstat().st_mode
        require((leaf if i == len(Path(relative).parts)-1 else stat.S_ISDIR)(s),
                f'wrong type, missing file or symlink: {relative}')
    return p


def check_sources(stage):
    root = Path(stage).resolve(strict=True)
    for rel, expected in PINS.items():
        require(gate.hexdigest(plain(root,rel).read_bytes()) == expected, f'changed runner input: {rel}')
    return root


def setup(stage, python, plan_raw, anchor, manifest_raw, preflight_raw, runtime_raw):
    require(gate.sha(anchor) and gate.hexdigest(plan_raw) == anchor, 'plan commitment differs')
    p = gate.strict(plan_raw)
    runtime_sha = gate.hexdigest(runtime_raw)
    q = gate.plan(p['seed'], runtime_sha, manifest_raw, preflight_raw, p['committed_ns'])
    require(gate.pack(q) == plan_raw, 'altered or noncanonical plan')
    root = check_sources(stage)
    work = root / 'remote-workflow'
    slots = []
    for i, label in enumerate(p['order'], 1):
        for j, method in enumerate(gate.ARMS[label], 1):
            ident = f'warm6-{anchor[:16]}-p{i}-l{j}-{method}'
            out = work/'products'/ident
            slots.append({'pair':i,'leg':j,'method':method,'run_id':ident,'out':str(out),
                          'argv':[str(python),str(root/'preload-v3/launch.py'),
                                  str(work/'workflow.py'),method,'cold1',str(out)]})
    return p, slots


def native(stdout_raw, method, outputs):
    r = gate.strict(stdout_raw)
    require(set(r) == NATIVE_KEYS and r['mode'] == method and r['encoded_cache'] == 'cold1',
            'not the pinned launcher warm-local stdout format')
    require(r['numpy'] == '2.3.5' and r['codec'] == '0.3.2' and
            gate.digits(r['rss_wait4_kib']) and gate.digits(r['rss_max_kib']),
            'different or missing pinned runtime observation')
    rows = r['rows']
    require(isinstance(rows,list) and [x['case'] for x in rows] == list(CASES),
            'missing or unexpected 4/99 windows')
    for x in rows:
        meta = outputs[x['case']]
        require(x['compressed_payload_bytes_read'] == meta['bytes_in'],
                'wrong encoded bytes for window')
        require(x['cold_payload_digest'] == meta['cold_payload_digest'],
                'workflow internal reopen digest does not match')
    total, child = r['cold_seconds'], r['seconds']
    require(type(total) in (float,int) and type(child) in (float,int) and
            math.isfinite(total) and math.isfinite(child) and 0 < child <= total,
            'malformed fresh-process elapsed')
    # cold_seconds is the pinned LAUNCHER field for fresh-process elapsed.
    # It includes no fetch; cold1 is the local encoded-cache name, not a cold-network run.
    return total, r


def zarr_read(path):
    import zarr
    z = zarr.open_array(str(path), mode='r')
    return {'shape':list(z.shape),'dtype':z.dtype.str,'chunks':list(z.chunks),'attrs':dict(z.attrs)}, \
            z[:].tobytes(order='C')


def independently_reopen(slot, manifest, reader=zarr_read):
    root = Path(slot['out'])
    require(stat.S_ISDIR(root.lstat().st_mode),'missing output directory or stale symlink')
    require({p.name for p in root.iterdir()} == {f'{c}.zarr' for c in CASES},
            'unexpected output directory set')
    results = {}
    for c in CASES:
        case = manifest['outputs'][c]
        product = plain(root, case['zarr'], stat.S_ISDIR)
        info, raw = reader(product)
        expected = {'fixed_origin_zyx':case['origin_zyx'],'mode':slot['method'],
                    'transform_sha256':manifest['metadata']['fit.json']['sha256'],
                    'protocol_sha256':manifest['freeze_sha256'],'axes':'ZYX',
                    'fixed_id':'20251217075048','moving_id':'20260323082859','moving_level':1,
                    'residual_fixed_voxels_zyx':case['residual_fixed_voxels_zyx']}
        require(info == {'shape':case['shape'],'dtype':'<f4','chunks':[64,64,64],'attrs':expected},
                f'different metadata on independent reopen: {c}')
        digest = hashlib.sha256(raw).hexdigest()
        require(len(raw) == 4*gate.N and digest == case['cold_payload_digest'],
                f'wrong independent output bytes: {c}')
        results[c] = {'shape':info['shape'],'dtype':info['dtype'],'sha256':digest,'values':len(raw)//4}
    return results


def collect(p, slots, anchor, manifest_raw, events, read_output=None):
    """Produce a warm receipt from captured execution events, not from dry-run summaries."""
    m = gate.strict(manifest_raw)
    require(len(events) == len(slots) == 12, 'all twelve captured legs are required')
    if read_output is None:
        read_output = independently_reopen
    pairs = []
    event_fields = {'scope','source','plan_sha256','pair','leg','run_id','argv','exit_code',
                    'start_ns','end_ns','stdout_raw','network_attempts','preflight_sha256',
                    'runtime_sha256'}
    ended = p['committed_ns']
    for slot, e in zip(slots, events):
        require(set(e) == event_fields and e['scope'] == SCOPE and e['source'] == 'fresh-process-capture',
                'dry-run, preexisting or cold evidence is not admissible')
        require(type(e['network_attempts']) is int and e['network_attempts'] == 0,
                'network events not allowed in warm receipt')
        require(e['plan_sha256'] == anchor and e['preflight_sha256'] == p['preflight_sha256'] and
                e['runtime_sha256'] == p['runtime_sha256'], 'capture is not bound to precommit inputs')
        require(all(e[k] == slot[k] for k in ('pair','leg','run_id','argv')), 'wrong slot or stale capture')
        require(type(e['exit_code']) is int and e['exit_code'] == 0, 'captured arm failed; stop series')
        require(gate.digits(e['start_ns']) and gate.digits(e['end_ns']) and ended < e['start_ns'] < e['end_ns'],
                'unordered, overlapping or precommit capture')
        ended = e['end_ns']
        wall, _ = native(e['stdout_raw'],slot['method'],m['outputs'])
        require(wall <= (e['end_ns']-e['start_ns'])/1e9, 'launcher time exceeds capture interval')
        reopen = read_output(slot,m)
        if slot['leg'] == 1:
            pairs.append({'pair':slot['pair'],'legs':[]})
        pairs[-1]['legs'].append({'method':slot['method'],'run_id':slot['run_id'],'exit_code':0,
                                 'start_ns':e['start_ns'],'end_ns':e['end_ns'],'wall_seconds':wall,
                                 'preflight_sha256':p['preflight_sha256'],'runtime_sha256':p['runtime_sha256'],
                                 'pinned_manifest':gate.MANIFEST,'independent_reopen':reopen})
    return {'plan_sha256':anchor,'mode':'warm_local','network_attempts':0,'pairs':pairs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage',type=Path)
    parser.add_argument('--python',type=Path,required=True,help='pinned benchmark interpreter')
    for arg in ('plan','manifest','preflight','runtime'):
        parser.add_argument(f'--{arg}',type=Path,required=True)
    parser.add_argument('--anchor',required=True)
    opts = parser.parse_args()
    try:
        p, slots = setup(opts.stage,opts.python,opts.plan.read_bytes(),opts.anchor,
                         opts.manifest.read_bytes(),opts.preflight.read_bytes(),opts.runtime.read_bytes())
        products = opts.stage.resolve()/'remote-workflow'/'products'
        if products.exists() or products.is_symlink():
            require(stat.S_ISDIR(products.lstat().st_mode),'products must be a plain directory')
        require(not any(os.path.lexists(s['out']) for s in slots),'pre-existing arm output; use fresh plan')
        sys.stdout.buffer.write(gate.pack({'dry_run':True,'executed':False,'benchmark_claim':False,
                                 'scope':SCOPE,'plan_sha256':opts.anchor,'order':p['order'],
                                 'required_environment':ENV,'commands':slots}))
    except (OSError,ValueError,TypeError,KeyError) as exc:
        print(f'Dry-run rejected; no benchmark: {exc}',file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
