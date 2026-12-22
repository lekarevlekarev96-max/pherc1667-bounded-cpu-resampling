"""Experimental single-process 128³ resampler; stdlib, pinned OpenBLAS for the reference affine inverse, and a native AVX-512 kernel.
Bounded scope: Zarr v2 uncompressed uint8 C-order, slash-separated chunks, local chunk cache.
No approximation and no NumPy, SciPy, scikit-image or external worker in this process.
"""
from pathlib import Path
import ctypes as C
import itertools,math,sys,time,json,resource,hashlib
D=Path(__file__).resolve().parent.parent/'stretch'
def require(cond, msg):
    if not cond: raise ValueError(msg)
def arr(ctype,x):
    seq=list(x)
    return (ctype*len(seq))(*seq)
def bindings():
    # Explicit AVX2 override is also exercised on the AVX-512 host.
    # No native work runs until the chosen library's CPU check succeeds.
    import os
    forced=os.getenv('VESUVIUS_ISA','auto')
    require(forced in ('auto','avx2','avx512'),'unknown instruction set')
    options=['avx512','avx2'] if forced=='auto' else [forced]
    for isa in options:
        lib=C.CDLL(str(Path(__file__).with_name(f'fast-{isa}.so')))
        if lib.volreg_kernel_supports(): break
    else: raise RuntimeError('No supported AVX-512 or AVX2+FMA backend; use v1.')

    p=C.c_void_p
    def add(name,out,*params):
        f=getattr(lib,name);f.restype=out;f.argtypes=list(params)
    add('volreg_kernel_supports',C.c_int)
    if not lib.volreg_kernel_supports():raise RuntimeError('Unsupported native path')
    add('init_rows',C.c_size_t,p,p,p,p)
    add('zeros',C.c_size_t,p,C.c_size_t)
    add('map_probes',None,p,p,p,C.c_size_t,C.c_uint,p,p,p)
    add('native_resample',None,p,p,p,p,C.c_int,C.c_int,C.c_uint,p,p,p,p)
    return lib
def run(case, mode='preloaded'):
    sys.path.insert(0,str(D.parent/'recovery-check'))
    from inverse_lapack import invert
    require(mode in ('preloaded','file'), 'invalid timing mode')
    lib=bindings()
    pins=json.loads((D/(case+'-pins.json')).read_text())
    cache=D/'test-inputs'/case
    # Freeze input payloads before the timed scan stage, like Zarr's in-memory mapping.
    held={k:(cache/k).read_bytes() for k in pins['pins']} if mode=='preloaded' else None
    def chunk(k,limit):
        if held is not None:return held[k]
        with (cache/k).open('rb') as f:return f.read(limit)
    scope_st=time.perf_counter()
    d=json.loads((D.parent/pins['transform_path']).read_text())
    level=pins['level']; scale=pins['scale']; size=pins['size']; origin=pins['origin']
    require(size==128 and scale in (2,4) and len(origin)==3 and all(isinstance(v,int) and 0<=v<=10**7 for v in origin),"unsupported geometry")
    a=json.loads(chunk(f'{level}/.zarray',8193))
    require(len(a['shape'])==3 and all(isinstance(v,int) and 0<v<2**31 for v in a['shape']) and a['zarr_format']==2 and a['fill_value']==0 and a['dtype']=='|u1' and a['order']=='C' and a['dimension_separator']=='/' and a['chunks']==[128]*3 and a['filters'] is None and a['compressor'] is None,'unsupported storage layout')
    d1=d['deformation']; require(d1['model']=='thin-plate-spline' and d1['kernel']=='-r','unsupported model')
    t=d1['inverse'];pc=t['control_points'];w=t['weights'];center=t['centre'];scl=t['scale']
    require(len(pc)==len(w) and 8<=len(pc)<=4096 and 1e-100<=scl<=1e100 and len(center)==3, 'unsupported controls')
    require(len(d['transformation_matrix'])==3 and all(len(r)==4 for r in d['transformation_matrix']) and len(t['affine'])==4 and all(len(r)==3 for r in t['affine']) and all(len(r)==3 for r in pc+w), 'invalid model shapes')
    require(all(math.isfinite(v) and abs(v)<=1e10 for v in [scl,*center,*[v for r in pc+w+t['affine']+d['transformation_matrix'] for v in r]]), 'nonfinite or oversize model coefficients')
    m=len(pc)
    controls=arr(C.c_double,((r[k]-center[k])/scl for k in range(3) for r in pc))
    weights=arr(C.c_double,(r[k] for k in range(3) for r in w))
    inverse=invert(d['transformation_matrix'])
    fit=arr(C.c_double,[v for r in inverse for v in r]+center+[scl]+[v for r in t['affine'] for v in r])
    base=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    st=time.perf_counter()
    # Match upstream nine probes along each axis and level pixel-centre convention.
    steps=[i*((size-1)/8) for i in range(9)]
    probes=arr(C.c_double,(C.c_float(p).value for z,y,x in itertools.product(*( [o+v for v in steps] for o in origin)) for p in (x,y,z)))
    Q=(C.c_double*len(probes))();Y=(C.c_double*len(probes))()
    lib.map_probes(probes,Q,Y,len(probes)//3,m,controls,weights,fit)
    vals=[[(v+.5)/scale-.5 for v in Y[k::3]] for k in (2,1,0)]
    lo0=[math.floor(min(v))-3 for v in vals];hi0=[math.ceil(max(v))+3 for v in vals]
    require(all(0<=l<h<=n for l,h,n in zip(lo0,hi0,a['shape'])), 'window outside array')
    lo=[max(0,l-8) for l in lo0];hi=[min(n,h+8) for h,n in zip(hi0,a['shape'])]
    dims=[h-l for l,h in zip(lo,hi)]
    span=math.prod(dims)
    # Do not let unvalidated external metadata trigger unbounded allocations.
    require(0<span<=16*1024**2, 'oversize patch')
    require(mode=='preloaded', 'direct read requires resident buffers')
    counts=[(h-1)//128-l//128+1 for l,h in zip(lo,hi)]
    rows=(C.c_void_p*(dims[0]*dims[1]*counts[2]))()
    tiles=(C.c_char_p*math.prod(counts))()
    vlo,vhi=arr(C.c_int,lo),arr(C.c_int,hi)
    keys=[]
    for ijk in itertools.product(*(range(l//128,(h-1)//128+1) for l,h in zip(lo,hi))):
        k=str(level)+'/'+'/'.join(map(str,ijk));keys.append(k)
        require(k in pins['pins'], 'unpinned chunk')
        raw=chunk(k,128**3+1)
        require(len(raw)==128**3, 'truncated/oversize chunk')
        tiles[len(keys)-1]=raw
        del raw
    require(lib.init_rows(rows,tiles,vlo,arr(C.c_int,dims))/span <=0.2, 'empty patch')
    z=(C.c_float*(size**3))()
    lib.native_resample(rows,arr(C.c_int,dims),vlo,arr(C.c_int,origin),size,scale,m,controls,weights,fit,z)
    elapsed=time.perf_counter()-st;peak=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(json.dumps(dict(case=case,mode=f'v4_{mode}',seconds=elapsed,local_file_scope_seconds=time.perf_counter()-scope_st if mode=='file' else None,rss_max_kib=peak,rss_before_kib=base,
                          sha256=hashlib.sha256(z).hexdigest(),voxels=len(z),chunks=len(keys),patch_shape=dims)))
if __name__=='__main__':run(*sys.argv[1:])
