"""Native frozen web-tool proof using a tiny synthetic React fixture, never product source."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid

ROOT=Path(__file__).resolve().parents[2]
TMP_ROOT=Path('/private/tmp') if Path('/private/tmp').is_dir() else Path(tempfile.gettempdir())
sys.path[:0]=[str(ROOT/'demo'),str(ROOT/'demo/app')]
from factory.product_checks import ProductCheckRunner


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--require-lock-match',action='store_true')
    opts=parser.parse_args()
    runner=ProductCheckRunner(ROOT)
    override=os.environ.get('AEION_CHECKER_IMAGE_OVERRIDE')
    if override:runner.verifier_image=override
    checker=ROOT/'demo/factory/checker-tools'
    with tempfile.TemporaryDirectory(prefix='aeion-synthetic-web-tool-') as directory:
        workspace=Path(directory);web=workspace/'demo/forum-web';(web/'src').mkdir(parents=True)
        (web/'package.json').write_text('{"type":"module","scripts":{"build":"exit 99"}}\n')
        (web/'index.html').write_text('<div id="root"></div><script type="module" src="/src/main.tsx"></script>')
        (web/'src/main.tsx').write_text("import React from 'react'; import {createRoot} from 'react-dom/client';\n"
            "import './style.css';createRoot(document.getElementById('root')!).render(<h1>Synthetic tool fixture</h1>);\n")
        (web/'src/style.css').write_text('h1 { color: #164c38; }\n')
        (web/'src/types.d.ts').write_text("declare module '*.css';\n")
        trap="require('node:fs').writeFileSync('/workspace/untrusted-config-ran','forbidden');throw Error('UNTRUSTED_CONFIG');"
        for name in ('vite.config.cjs','postcss.config.cjs'):(web/name).write_text(trap)
        (web/'tsconfig.json').write_text('deliberately invalid candidate configuration')
        (web/'node_modules').symlink_to('/opt/aeion-checker/node_modules')
        # Linux runners own tempdirs as UID != 1000; make the disposable fixture writable by container UID 1000.
        for folder in (workspace, workspace/'demo', web, web/'src'):
            os.chmod(folder, 0o777)
        for item in web.rglob('*'):
            if item.is_file() and not item.is_symlink():
                os.chmod(item, 0o644)
        args=['run','--rm','--network','none','--read-only','--user','1000:1000','-e','HOME=/tmp',
            '--cap-drop','ALL','--security-opt','no-new-privileges','--memory','1g','--cpus','2',
            '--pids-limit','128','--tmpfs','/tmp:rw,exec,size=512m',
            '-v',str(workspace)+':/workspace','-v',str(checker/'build-web.mjs')+':/opt/aeion-checker/build-web.mjs:ro']
        config=checker/'tsconfig.web.json'
        if config.is_file():args+=['-v',str(config)+':/opt/aeion-checker/tsconfig.web.json:ro']
        args+=['-v',str(checker/'vitest.config.mjs')+':/opt/aeion-checker/vitest.config.mjs:ro']
        def execute(command,**kwargs):
            name='aeion-web-proof-'+uuid.uuid4().hex[:12]
            try:return runner._call(args[:1]+['--name',name]+args[1:]+command,**kwargs)
            finally:runner._kill(name)
        digest=("require('node:crypto').createHash('sha256').update(require('node:fs').readFileSync("
            "'/opt/aeion-checker/package-lock.json')).digest('hex')")  # The lock the Dockerfile copied.
        probe=execute(['-w','/opt/aeion-checker',runner.verifier_image,'node','-p',digest],timeout=60)
        lock_current=probe.returncode==0 and probe.stdout.strip()==hashlib.sha256(
            (checker/'package-lock.json').read_bytes()).hexdigest()
        if not lock_current:
            print('WARNING: the pinned checker image was not built from the committed lockfile; '
                'rebuild it from demo/factory/checker-tools and update CHECKER_IMAGE',file=sys.stderr)
            if opts.require_lock_match:
                raise AssertionError('Checker image /opt/aeion-checker/package-lock.json does not match committed lockfile')
        result=execute(['-w','/opt/aeion-checker',runner.verifier_image,'node','build-web.mjs'],timeout=120)
        assert result.returncode==0,('Trusted web compilation failed with poisoned candidate configs: '
            +(result.stdout+result.stderr)[-3000:])
        assert not (workspace/'untrusted-config-ran').exists(),'Untrusted configuration executed'
        assert (web/'dist/index.html').is_file()
        assert list((web/'dist/assets').glob('*.js')) and list((web/'dist/assets').glob('*.css'))
        for expected in (True,False):
            (web/'src/fixture.test.ts').write_text("import {test,expect} from 'vitest';\n"
                "test('public fixture',()=>expect(1).toBe("+('1' if expected else '2')+"));\n")
            result=execute(['-w','/workspace/demo/forum-web',runner.verifier_image,'node',
                '/opt/aeion-checker/node_modules/vitest/vitest.mjs','run',
                '--config','/opt/aeion-checker/vitest.config.mjs','--configLoader','native'],timeout=60)
            assert (result.returncode==0) is expected, ('Fixed Vitest outcome did not match the assertion: '
                + (result.stdout+result.stderr)[-5000:])  # Public synthetic fixture only.
    proof={'status':'passed','kind':'frozen_web_build_tools','synthetic':True,'real_model_requests':0,
        'product_delivery_claimed':False,'react_typescript_production_build':True,
        'candidate_vite_postcss_and_typescript_configs_ignored':True,'candidate_npm_script_ignored':True,
        'vitest_positive_and_deliberate_failure':True,
        'checker_image_lock_matches_commit':lock_current,'network':'none'}
    folder=Path(tempfile.mkdtemp(prefix='aeion-frozen-web-proof-',dir=str(TMP_ROOT)))
    (folder/'proof.json').write_text(json.dumps(proof,indent=2)+'\n')
    print(json.dumps({'evidence':str(folder/'proof.json'),**proof}))


if __name__=='__main__':main()
