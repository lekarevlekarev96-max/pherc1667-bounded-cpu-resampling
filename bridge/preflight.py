"""No network or installs. Abort before import, output, or timing on incomplete local input."""
import argparse, importlib.metadata as md, json, os, re, shutil, stat, subprocess, sys, tempfile
from pathlib import Path
from manifest import BACKEND, DEPS_KNOWN, FREEZE, SOURCE_PINS, WORKFLOW, digest, dump, need

HERE = Path(__file__).resolve().parent
RESTORE = '651edc11543185d06e7e6fee7a049657b12180eb12ae0b9199a9cec4ab4e7cba'
KNOWN_VERSIONS = DEPS_KNOWN | {'scikit-image':'0.26.0','Pillow':'13.0.0','fsspec':'2026.9.0','jsonschema':'4.26.0'}
OFFICIAL = Path('affine-v4/upstream-package/volreg/cores')
CODE_FLAGS = ['-O3','-shared','-fPIC','-ffp-contract=off','-fno-math-errno']
NATIVE = Path('affine-v4/fast-avx512.so')

def receipt():
    raw=(HERE/'RESTORE-4-99.json').read_bytes()
    need(digest(raw)==RESTORE, 'wrong two-window restoration receipt')
    return json.loads(raw)

def plain_file(path, root):
    root=root.resolve(strict=True)
    try: rel=path.relative_to(root)
    except ValueError: return False
    for i,part in enumerate(rel.parts):
        root=root/part
        try: s=root.lstat().st_mode
        except FileNotFoundError: return False
        if not (stat.S_ISDIR(s) if i<len(rel.parts)-1 else stat.S_ISREG(s)): return False
    return True

def preflight(root):
    root=root.resolve(strict=True)
    mf=receipt()
    verified={};bad={}; missing_official_stage=[]
    def check(rel, sha, n=None, alternative=None):
        rel=Path(rel)
        if not plain_file(root/rel,root):
            bad[str(rel)]='missing or not a plain file'
            if alternative:
                alt=root/alternative
                if plain_file(alt,root) and digest(alt.read_bytes())==sha:
                    missing_official_stage.append({'copy_from':str(alternative),'copy_to':str(rel)})
            return None
        if n is not None and (root/rel).stat().st_size!=n:
            bad[str(rel)]='incorrect length'
            return None
        raw=(root/rel).read_bytes()
        if digest(raw)!=sha: bad[str(rel)]='SHA256 mismatch';return None
        verified[str(rel)]={'sha256':sha,'bytes':len(raw)}
        return raw
    check('remote-workflow/FROZEN.json',FREEZE)
    check('remote-workflow/workflow.py',WORKFLOW)
    for k,v in BACKEND.items():check(k,v)
    for k,v in mf['metadata'].items():check(Path('remote-workflow')/k,v['sha256'])
    for rs in mf['payload_by_job'].values():
        for r in rs:check(Path(mf['local_payload_dir'])/r['file'],r['sha256'],r['bytes'])
    official=check('affine-v4/source-verification.json',SOURCE_PINS)
    if official is not None:
        for r in json.loads(official):
            name=r['factory_source'].rsplit('/',1)[1]
            check(OFFICIAL/name,r['sha256'],r['bytes'],Path('official-tests')/name)
        # Existing upstream-package __init__ files must be empty, not injected code.
        for parent in (OFFICIAL,OFFICIAL.parent):
            p=root/parent/'__init__.py'
            if p.exists() and (not plain_file(p,root) or p.read_bytes()):
                bad[str(parent/'__init__.py')]='expected absent/empty package initializer'
    dependencies={}
    for pkg, wanted in KNOWN_VERSIONS.items():
        try: installed=md.version(pkg)
        except md.PackageNotFoundError: installed=None
        dependencies[pkg]={'expected':wanted,'installed':installed}
    cpu_flags=re.findall(r'^flags\s*:\s*(.*)$',Path('/proc/cpuinfo').read_text(),re.M)
    isa=bool(cpu_flags) and all({'avx512f','fma'}<=set(x.split()) for x in cpu_flags)
    py=sys.version_info[:2]==(3,12) and not sys.flags.optimize
    cc=shutil.which('cc')
    ready=not bad and all(x['expected']==x['installed'] for x in dependencies.values()) and isa and py and bool(cc)
    return {'ready':ready,'bad_files':bad,'verified_files':verified,'staging_local_copies':missing_official_stage,
            'known_versions':dependencies,'python':sys.version,'python_expected':py,'cpu_avx512_fma':isa,'cc':cc,
            'missing_payloads':sum(k.endswith('.vc') for k in bad),'payload_count':138,
            'indexes_required_for_compute':0,'network_attempts':0}

def build_native(root):
    """Only runs after preflight. Use unchanged archived source and exact release flags."""
    with tempfile.TemporaryDirectory(dir=root/NATIVE.parent,prefix='native-') as name:
        compiled=Path(name)/NATIVE.name
        command=['cc',*CODE_FLAGS,'-o',str(compiled),str(root/'stretch/kernel.c'),str(root/'affine-v4/resampler.c'),'-lm']
        subprocess.run(command,check=True)
        desired=digest(compiled.read_bytes())
        out=root/NATIVE
        if out.exists() or out.is_symlink():
            need(plain_file(out,root) and digest(out.read_bytes())==desired, 'AVX512 target exists with different bytes; use a clean staging tree')
        else:
            # Link atomically without overwriting an existing file.
            os.link(compiled,out)
        return {'sha256':desired,'flags':CODE_FLAGS,'compiler':subprocess.check_output(['cc','--version'],text=True).splitlines()[0]}

def no_network():
    # An additional local check; Python socket APIs are denied, not a native sandbox.
    def security(event,args):
        if event.startswith('socket.'):
            raise RuntimeError('No network is permitted in the local CT runner')
    sys.addaudithook(security)

if __name__=='__main__':
    a=argparse.ArgumentParser()
    a.add_argument('stage',type=Path)
    opt=a.parse_args()
    no_network()
    r=preflight(opt.stage);print(dump(r),end='')
    sys.exit(0 if r['ready'] else 2)
