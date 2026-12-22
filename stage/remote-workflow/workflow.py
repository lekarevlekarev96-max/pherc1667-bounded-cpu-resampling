"""One actual official compressed-source workflow after bounded observed HTTP read; paired reference/candidate operations."""
from pathlib import Path
import sys,os,ctypes as C,types,time,resource,hashlib,contextlib,io,json,itertools
P=Path(__file__).parent.resolve();D=P.parent
sys.path.extend([str(D/'testdeps')]);sys.path.insert(0,str(D/'affine-v4/upstream-package'))
import numpy as np,zarr,vc_delta3d,numcodecs
import importlib.metadata as MM
assert MM.version('vc-delta3d')=='0.3.2' and np.__version__=='2.3.5'
from volreg.cores import dense_correlation as dc
from volreg.cores.deformable import correction_from_json
mode,roundid,output=sys.argv[1:4];assert mode in ('official','v4')
b=P/'encoded'/roundid;dest=Path(output)
assert not dest.exists() and dest.parent==P/'products'
frozen=(P/'FROZEN.json').read_bytes();protocol=hashlib.sha256(frozen).hexdigest();plan=json.loads(frozen)
cold=json.loads((P/(roundid+'-cold.json')).read_bytes())
index={(r['mode'],tuple(r['inner_zyx'])):r for r in cold['payload_pins']}
digest=lambda b:hashlib.sha256(b).hexdigest()
dest.mkdir(parents=True)
# Local writer is always lossless float32 Zarr with Blosc-Zstd; same settings on both arms.
outputcodec=numcodecs.Blosc(cname='zstd',clevel=3,shuffle=numcodecs.Blosc.BITSHUFFLE)
numcodecs.blosc.set_nthreads(1)
codec=vc_delta3d.Delta3D(predictor='fast',quant=1)
assert os.environ['OPENBLAS_NUM_THREADS']==os.environ['OMP_NUM_THREADS']=='1'
if mode=='v4':
 src=D/'affine-v4/v4.py';a=src.read_text().replace("def run(case, mode='preloaded'):","def run(case, mode='preloaded', *, pin, loader, sink):").replace("pins=json.loads((D/(case+'-pins.json')).read_text())","pins=pin").replace("(cache/k).read_bytes() for k in pins['pins']","loader(k) for k in pins['pins']")
 a=a[:a.index('if __name__')]+'    sink(memoryview(z).cast("B"))\n';mod=types.ModuleType('instrumented');mod.__file__=str(src);exec(compile(a,str(src),'exec'),mod.__dict__)
tjson=(P/'fit.json').read_bytes();assert digest(tjson)==plan['source_sha256_ref']['fit'];d=json.loads(tjson)
assert d['fixed_volume'].startswith('20251217075048-')
Q=np.eye(4)[[2,1,0,3]];M=np.vstack((np.array(d['transformation_matrix']),[0,0,0,1]));aff=Q@M@Q
tr=correction_from_json(d['transformation_matrix'],d['deformation']).inverted()
def to_fine(zyx):return tr.apply(np.asarray(zyx,float)[:,::-1])[:,::-1]
sh=json.loads((P/'moving.json').read_bytes())['shape']
def slices(a,z):return tuple(slice(x,y) for x,y in zip(a,z))
log=[]
tbatch=time.perf_counter()
for case in plan['cases']:
 st=time.perf_counter();tread=tdecode=tassembly=0.;nread=ndecode=0
 crops={}
 for space,n in [('fixed','fixed_roi'),('moving','moving_level1_roi')]:
  lo,hi=np.array(case[n]);roi=np.empty(tuple(hi-lo),dtype='u1')
  covered=0
  for c in case[space+'_inner_chunks']:
   meta=index[space,tuple(c)];ts=time.perf_counter();raw=(b/(space+'__'+'_'.join(map(str,c))+'.vc')).read_bytes();assert digest(raw)==meta['sha256']
   tread+=time.perf_counter()-ts;nread+=len(raw)
   ts=time.perf_counter();v=codec.decode(raw);assert len(v)==64**3
   tile=np.frombuffer(v,dtype='u1').reshape(64,64,64);tdecode+=time.perf_counter()-ts;ndecode+=tile.nbytes
   ts=time.perf_counter();xy=np.array(c)*64;aa=np.maximum(xy,lo);bb=np.minimum(xy+64,hi)
   assert np.all(bb>aa);roi[slices(aa-lo,bb-lo)]=tile[slices(aa-xy,bb-xy)]
   covered+=int(np.prod(bb-aa));tassembly+=time.perf_counter()-ts
  assert covered==roi.size
  crops[space]=roi
 ref=crops['fixed'];m=crops['moving'];lo,hi=np.array(case['moving_level1_roi'])
 assert np.std(ref)>0 and np.mean(ref==0)<=.2 and np.mean(m==0)<=.2,('blank-data refusal, no reselection',case['case'])
 # Reconfirm official ROI matches the exact preregistered source. Official class sees
 # no padded-only values: a different slice is rejected rather than filled.
 class Crop:
  shape=tuple(sh)
  def __getitem__(self,key):
   assert [(k.start,k.stop,k.step) for k in key]==[(int(a),int(b),None) for a,b in zip(lo,hi)]
   return m
 origin=np.array(case['fixed_origin_zyx']);prep=0.; ts=time.perf_counter()
 if mode=='official':
  out=dc.resample_fine(Crop(),2,aff,origin,128,to_fine=to_fine)
 else:
  # Zero outside official ROI is not touched. v4 rows cover exactly the crop and
  # must report its exact shape. Whole result compared independently afterwards.
  meta=dict(shape=sh,zarr_format=2,fill_value=0,dtype='|u1',order='C',dimension_separator='/',chunks=[128]*3,filters=None,compressor=None)
  items={'1/.zarray':json.dumps(meta).encode()};cover=0
  for k in itertools.product(*(range(a//128,(z-1)//128+1) for a,z in zip(lo,hi))):
   o=np.array(k)*128;u=np.maximum(lo,o);v=np.minimum(o+128,hi)
   tile=np.zeros((128,)*3,dtype='u1');tile[slices(u-o,v-o)]=m[slices(u-lo,v-lo)]
   items['1/'+'/'.join(map(str,k))]=tile.tobytes();cover+=int(np.prod(v-u))
  assert cover==m.size
  md={'level':1,'scale':2,'origin':origin.tolist(),'size':128,'transform_path':'remote-workflow/fit.json','pins':items}
  prep=time.perf_counter()-ts;ts=time.perf_counter()
  s=io.StringIO();seen=[]
  with contextlib.redirect_stdout(s):mod.run('not-used',pin=md,loader=items.__getitem__,sink=lambda a:seen.append(bytes(a)))
  j=json.loads(s.getvalue());assert j['patch_shape']==(hi-lo).tolist() and len(seen)==1 and j['sha256']==digest(seen[0])
  out=np.frombuffer(seen[0],dtype='<f4').reshape((128,)*3)
 elapsed_align=time.perf_counter()-ts
 assert out is not None and out.shape==(128,)*3 and out.dtype==np.dtype('<f4')
 ts=time.perf_counter();shift,err=dc.correlate(ref,out);tcorrelate=time.perf_counter()-ts
 assert np.isfinite(shift).all() and np.isfinite(err)
 ts=time.perf_counter();target=dest/(case['case']+'.zarr');z=zarr.open_array(str(target),mode='w-',shape=out.shape,dtype='<f4',chunks=(64,)*3,compressor=outputcodec)
 z.attrs.update({'fixed_origin_zyx':origin.tolist(),'mode':mode,'transform_sha256':digest(tjson),'protocol_sha256':protocol,'axes':'ZYX','fixed_id':'20251217075048','moving_id':'20260323082859','moving_level':1,'residual_fixed_voxels_zyx':shift.tolist()})
 z[:]=out;del z
 tstore=time.perf_counter()-ts;written=sum(f.stat().st_size for f in target.rglob('*') if f.is_file())
 ts=time.perf_counter();z=zarr.open_array(str(target),mode='r');qq=z[:]
 assert qq.tobytes()==out.tobytes() and z.attrs['fixed_origin_zyx']==origin.tolist();treopen=time.perf_counter()-ts
 hz=digest(qq)
 log.append(dict(case=case['case'],cold_payload_digest=hz,compressed_payload_bytes_read=nread,decoded_tile_bytes=ndecode,encoded_output_bytes=written,
   read_verify_s=tread,decode_s=tdecode,assemble_s=tassembly,repack_s=prep,align_s=elapsed_align,correlate_s=tcorrelate,store_s=tstore,reopen_s=treopen,
   whole_case_s=time.perf_counter()-st,residual_fixed_voxels_zyx=shift.tolist(),phase_error=float(err),moving_roi_zero=float(np.mean(m==0)),fixed_roi_zero=float(np.mean(ref==0))))
 if mode=='v4':del items
 del crops,ref,m,out,qq,z
elapsed=time.perf_counter()-tbatch
print(json.dumps(dict(mode=mode,encoded_cache=roundid,seconds=elapsed,rss_max_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,rows=log,numpy=np.__version__,codec=MM.version('vc-delta3d'))))
