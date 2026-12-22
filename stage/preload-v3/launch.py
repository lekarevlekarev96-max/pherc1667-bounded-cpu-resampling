import os,sys,time,json,subprocess
now=time.perf_counter()
p=subprocess.Popen([sys.executable,*sys.argv[1:]],stdout=subprocess.PIPE)
out=p.stdout.read()
pid,stat,usage=os.wait4(p.pid,0);p.returncode=os.waitstatus_to_exitcode(stat)
elapsed=time.perf_counter()-now
if p.returncode:sys.exit(p.returncode)
r=json.loads(out)
print(json.dumps(r|dict(rss_wait4_kib=usage.ru_maxrss,cold_seconds=elapsed)))
