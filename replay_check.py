#!/usr/bin/env python3
"""Run one offline reference/candidate reproduction and compare both output arrays."""
import hashlib,json,os,pathlib,subprocess,sys,struct
ROOT=pathlib.Path(__file__).resolve().parent; STAGE=ROOT/'stage'; sys.path[:0]=[str(ROOT/'bridge'),str(ROOT/'protocol')]
import preflight, balanced_warm_controller as controller, balanced_warm_runner_adapter as adapter

def main():
 controller.linux_offline()
 import numpy as np, zarr
 p=preflight.preflight(STAGE);assert p['ready'] and not p['bad_files']; assert len(p['verified_files'])==155
 native=preflight.build_native(STAGE);assert native['sha256']=='504f943c6933cf6e66082b7ca58c482f3f5d7ead353a47776e8c434e7b9f8444'
 libs=list((pathlib.Path(np.__file__).resolve().parent.parent/'numpy.libs').glob('libscipy_openblas64_*.so'));assert len(libs)==1 and hashlib.sha256(libs[0].read_bytes()).hexdigest()=='ee2039cf13a45e1e89f04d0cea9585657d93ffaa425594e1935161013fdf4e12'
 os.sched_setaffinity(0,{min(os.sched_getaffinity(0))});env={'PATH':'/usr/bin:/bin','LANG':'C','TZ':'UTC','VOLREG_LAPACK':str(libs[0]),**adapter.ENV};m=preflight.receipt();adapter.check_sources(STAGE); products=STAGE/'remote-workflow/products';products.mkdir(exist_ok=True)
 results={};logs={}
 for mode in ('official','v4'):
  out=products/('replay-check-'+mode);assert not out.exists(),'use a fresh directory, never overwrite a previous result'
  command=[sys.executable,str(STAGE/'preload-v3/launch.py'),str(STAGE/'remote-workflow/workflow.py'),mode,'cold1',str(out)]
  run=controller.run_arm(command,timeout=600,cwd=STAGE,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,close_fds=True);assert run.returncode==0,run.stderr.decode(errors='replace');_,logs[mode]=adapter.native(run.stdout,mode,m['outputs']);results[mode]=adapter.independently_reopen({'out':str(out),'method':mode},m)
 for case in ('primary','holdout'):
  arr=[zarr.open_array(str(products/('replay-check-'+mode)/(case+'.zarr')),mode='r')[:] for mode in ('official','v4')];assert arr[0].tobytes()==arr[1].tobytes();assert np.array_equal(*arr)
  records=[next(r for r in logs[mode]['rows'] if r['case']==case) for mode in ('official','v4')];assert struct.pack('<4d',*records[0]['residual_fixed_voxels_zyx'],records[0]['phase_error'])==struct.pack('<4d',*records[1]['residual_fixed_voxels_zyx'],records[1]['phase_error'])
 print(json.dumps({'status':'PASS','arrays_reopened':4,'exact_float32_values':4194304,'output_digests':{k:v['sha256'] for k,v in results['official'].items()},'native_sha256':native['sha256'],'scope':'one reproduction pair; not a new speed benchmark'},indent=2))
if __name__=='__main__':main()
