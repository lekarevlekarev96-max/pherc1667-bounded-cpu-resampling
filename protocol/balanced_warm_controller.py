#!/usr/bin/env python3
"""Execution-only completion of the warm6 protocol. Linux; offline; explicit --run."""
import argparse
import base64
import ctypes
import errno
import fcntl
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import balanced_warm_gate as gate
import balanced_warm_runner_adapter as adapter

PRE = {'preflight.py':'91baece77a97918232b3f79a8f0972c34394ff8f6d6ea40399b2be5c9f56fbce',
       'manifest.py':'6b76933b97e68509739328a09f6be911c1974cf74d7b840e557d86bf2cc5eb87'}


def need(ok, what):
    if not ok:
        raise ValueError(what)


def linux_offline():
    """Fail closed: seccomp survives exec, covers descendant socket and io_uring syscalls."""
    need(sys.platform == 'linux' and os.uname().machine == 'x86_64', 'Linux x86_64 required')
    lib = ctypes.CDLL('libseccomp.so.2')
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p,ctypes.c_uint32,ctypes.c_int,ctypes.c_uint]
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    allow, deny = 0x7fff0000, 0x00050000 | errno.EPERM
    ctx = lib.seccomp_init(allow)
    need(ctx, 'could not initialize network syscall filter')
    try:
        # The trusted pinned arms do not need any sockets, including AF_UNIX.
        blocked = ('socket','socketpair','connect','bind','listen','accept','accept4',
                   'sendto','sendmsg','sendmmsg','recvfrom','recvmsg','recvmmsg',
                   'io_uring_setup','io_uring_enter','io_uring_register',
                   'pidfd_getfd','ptrace')
        for syscall in blocked:
            number = lib.seccomp_syscall_resolve_name(syscall.encode())
            need(number >= 0 and lib.seccomp_rule_add(ctx,deny,number,0) == 0,
                 f'could not filter syscall {syscall}')
        need(lib.seccomp_load(ctx) == 0, 'could not activate offline filter')
    finally:
        lib.seccomp_release(ctx)


def raw_field(data):
    return base64.b64encode(data).decode('ascii')


def raw_value(data):
    return base64.b64decode(data,validate=True)


def sync_dir(p):
    fd = os.open(p,os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)


def atomic_new(path, data):
    if os.path.lexists(path):
        raise FileExistsError(path)
    fd,tmp = tempfile.mkstemp(prefix='.pending-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp,path,follow_symlinks=False)  # Atomic, same directory, does not replace.
        sync_dir(path.parent)
    finally:
        os.unlink(tmp)
        sync_dir(path.parent)


class Journal:
    def __init__(self,path):
        self.path=path

    def _p(self,slot,state):
        return self.path/(slot['run_id']+'.'+state+'.json')

    def started(self,slot):
        return os.path.lexists(self._p(slot,'started'))

    def start(self,slot,record):
        atomic_new(self._p(slot,'started'),gate.pack(record))

    def result(self,slot):
        p=self._p(slot,'result')
        if not os.path.lexists(p):
            return None
        return gate.strict(adapter.plain(p.parent,p.name).read_bytes())

    def finish(self,slot,row):
        atomic_new(self._p(slot,'result'),gate.pack(row))


def run_arm(argv, *, timeout, **kwargs):
    # The pinned launcher has a child. Kill the whole private process group on timeout.
    with subprocess.Popen(argv,start_new_session=True,**kwargs) as proc:
        try:
            stdout,stderr=proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try: os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError: pass
            stdout,stderr=proc.communicate()
            raise subprocess.TimeoutExpired(argv,timeout,output=stdout,stderr=stderr) from None
        return subprocess.CompletedProcess(argv,proc.returncode,stdout,stderr)


def capture(slot, p, anchor, env, stage, now=time.time_ns, runner=run_arm):
    begin=now()
    error=None
    try:
        r=runner(slot['argv'], cwd=stage, env=env, stdin=subprocess.DEVNULL,
                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, close_fds=True, timeout=600)
        rc, stdout, stderr = r.returncode,r.stdout,r.stderr
    except subprocess.TimeoutExpired as e:
        rc, stdout, stderr = 124,e.stdout or b'',e.stderr or b''
        error='subprocess timeout; series stopped'
    except OSError as e:
        rc, stdout, stderr = 125,b'',str(e).encode('utf-8','replace')
        error='subprocess launch failed; series stopped'
    end=now()
    return {'event':{'scope':adapter.SCOPE,'source':'fresh-process-capture',
                     'plan_sha256':anchor,'pair':slot['pair'],'leg':slot['leg'],
                     'run_id':slot['run_id'],'argv':slot['argv'],'exit_code':rc,
                     'start_ns':begin,'end_ns':end,
                     'preflight_sha256':p['preflight_sha256'],'runtime_sha256':p['runtime_sha256'],
                     'network_attempts':0},
            'stdout_b64':raw_field(stdout),'stderr_b64':raw_field(stderr),'error':error}


def event_from(row, slot, p, anchor, manifest, last_end, reopen):
    e=dict(row['event'])
    need(e['plan_sha256']==anchor and e['preflight_sha256']==p['preflight_sha256']
         and e['runtime_sha256']==p['runtime_sha256']
         and all(e[k]==slot[k] for k in ('pair','leg','run_id','argv')), 'stale capture')
    need(row['error'] is None and type(e['exit_code']) is int and e['exit_code']==0,
         f"recorded failure on {slot['run_id']}; series cannot be resumed")
    need(e['scope']==adapter.SCOPE and e['source']=='fresh-process-capture'
         and type(e['network_attempts']) is int and e['network_attempts']==0,'not an offline live capture')
    need(gate.digits(e['start_ns']) and gate.digits(e['end_ns']) and last_end<e['start_ns']<e['end_ns'],
         'stale or overlapping captured interval')
    need(e['start_ns']-last_end<=p['max_gap_ns'], 'preregistered resume gap exceeded')
    e['stdout_raw']=raw_value(row['stdout_b64'])
    raw_value(row['stderr_b64'])
    seconds,_=adapter.native(e['stdout_raw'],slot['method'],manifest['outputs'])
    need(seconds<=(e['end_ns']-e['start_ns'])/1e9,'native duration exceeds recorded interval')
    reopen(slot,manifest)
    return e


def execute(p, slots, anchor, manifest, journal, launch, reopen, exists, max_new=12, now=time.time_ns):
    """Continue only an unbroken, independently verified prefix. No hidden retries."""
    need(type(max_new) is int and 0<=max_new<=12,'invalid slot limit')
    events=[]
    saved=[journal.result(slot) for slot in slots]
    missing_seen=False
    for slot,row in zip(slots,saved):
        if row is None:
            missing_seen=True
            need(not journal.started(slot) and not exists(slot['out']),
                 f"interrupted/stale slot {slot['run_id']}; refusing to overwrite or guess")
        else:
            need(not missing_seen and journal.started(slot),'non-prefix or unclaimed result')
    end=p['committed_ns']
    launched=0
    for slot,row in zip(slots,saved):
        if row is None:
            if launched==max_new:
                break
            need(0 < now()-end <= p['max_gap_ns'], 'clock or preregistered resume-gap violation')
            journal.start(slot,{'run_id':slot['run_id'],'plan_sha256':anchor,'claimed_ns':now()})
            row=launch(slot)
            journal.finish(slot,row)  # Includes stderr and errors; never overwrite.
            launched+=1
        e=event_from(row,slot,p,anchor,manifest,end,reopen)
        events.append(e)
        end=e['end_ns']
    return events


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',action='store_true',required=True)
    for arg in ('stage','bridge','plan','manifest','preflight','runtime'):
        parser.add_argument(f'--{arg}',type=Path,required=True)
    parser.add_argument('--anchor',required=True)
    parser.add_argument('--max-new',type=int,default=12)
    opt=parser.parse_args()
    try:
        # Must precede any preflight or arm subprocess.
        linux_offline()
        stage=opt.stage.resolve(strict=True)
        bridge=opt.bridge.resolve(strict=True)
        manifest_raw=opt.manifest.read_bytes()
        manifest=gate.strict(manifest_raw)
        runtime_raw=opt.runtime.read_bytes()
        runtime=gate.strict(runtime_raw)
        py, lapack=Path(runtime['python_path']),Path(runtime['lapack_path'])
        need(py.is_absolute() and lapack.is_absolute() and Path(sys.executable)==py,
             'run controller using the exact pinned benchmark Python')
        for path,key in ((py,'python_sha256'),(lapack,'lapack_sha256')):
            with path.open('rb') as f:
                need(__import__('hashlib').file_digest(f,'sha256').hexdigest()==runtime[key],
                     f'changed pinned {key}')
        need(not sys.flags.optimize and type(runtime['cpu']) is int and runtime['cpu'] in os.sched_getaffinity(0),
             'pinned CPU unavailable, or Python is optimized')
        need(runtime['host']==os.uname().nodename,'not the preregistered host')
        gap=runtime['max_gap_ns']
        need(type(gap) is int and 0<gap<=3600*10**9,'invalid preregistered pause limit')
        os.sched_setaffinity(0,{runtime['cpu']})
        env={'PATH':'/usr/bin:/bin','LANG':'C','TZ':'UTC','VOLREG_LAPACK':str(lapack),**adapter.ENV}
        for name,digest in PRE.items():
            need(gate.hexdigest(adapter.plain(bridge,name).read_bytes())==digest,f'wrong {name} source')
        need(adapter.plain(bridge,'RESTORE-4-99.json').read_bytes()==manifest_raw,'bridge manifest differs')
        pre_raw=opt.preflight.read_bytes()
        fresh=subprocess.run([str(py),'-B',str(bridge/'preflight.py'),str(stage)],cwd=stage,env=env,
               stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,close_fds=True,timeout=60)
        need(fresh.returncode==0 and fresh.stdout==pre_raw, 'fresh exact preflight changed or failed; no arms started')
        plan_raw=opt.plan.read_bytes()
        p,slots=adapter.setup(stage,py,plan_raw,opt.anchor,manifest_raw,pre_raw,runtime_raw)
        p['max_gap_ns']=gap
        work=stage/'remote-workflow'
        products=work/'products'
        journal_path=work/('warm6-journal-'+opt.anchor)
        for directory in (products,journal_path):
            directory.mkdir(exist_ok=True,mode=0o700)
            need(stat.S_ISDIR(directory.lstat().st_mode),'journal/products must not be a symlink')
        journal=Journal(journal_path)
        fd=os.open(journal_path/'lock',os.O_CREAT|os.O_NOFOLLOW|os.O_RDWR,0o600)
        with os.fdopen(fd,'rb') as hold:
            fcntl.flock(hold,fcntl.LOCK_EX | fcntl.LOCK_NB)
            events=execute(p,slots,opt.anchor,manifest,journal,
                           lambda slot:capture(slot,p,opt.anchor,env,stage),
                           adapter.independently_reopen,os.path.lexists,opt.max_new)
            if len(events)!=12:
                print(json.dumps({'status':'paused','valid_slots':len(events),'benchmark_claim':False}))
                return 0
            receipt=adapter.collect(p,slots,opt.anchor,manifest_raw,events)
            result=gate.check(plan_raw,opt.anchor,manifest_raw,pre_raw,gate.hexdigest(runtime_raw),receipt)
            package=gate.pack({'receipt':receipt,'result':result})
            output=journal_path/'complete.json'
            if os.path.lexists(output):
                need(adapter.plain(journal_path,output.name).read_bytes()==package,'complete result conflict')
            else:
                atomic_new(output,package)
            print(json.dumps({'status':'complete','slots':12,'result_file':str(output)}))
    except (OSError,ValueError,TypeError,KeyError,subprocess.TimeoutExpired) as e:
        print(f'No complete benchmark: {e}',file=sys.stderr)
        return 2
    return 0


if __name__=='__main__':
    sys.exit(main())
