"""The deployed helper bundle must close its local module dependency graph.

Only owned synthetic copies and a denied-effect host Node linker are used. No
Chromium configure input, Docker, SDK context, model, credentials or Original IO.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'skill/scripts'),str(ROOT/'skill/runtime')]
import application_client as client
import application_client_service as service

LEGACY_KEYS=frozenset(('runtime/application-browser-cdp.mjs','runtime/application_api.py',
    'runtime/application_browser.py','runtime/application_budget.py',
    'runtime/application_client_service.py','runtime/application_execution_service.py',
    'runtime/application_files.py','runtime/application_runtime_contracts.py',
    'runtime/native_budget_service.py','runtime/native_tool_contracts.py',
    'runtime/prompt_contract.py','runtime/release_contracts.py','scripts/application_contracts.py',
    'scripts/application_credentials.py','scripts/application_documents.py',
    'scripts/application_evidence.py','scripts/resources.py','scripts/secret_store.py',
    'scripts/stage_control.py','scripts/tool_budgets.py'))
BROWSER_OPTIONS='runtime/browser-options.mjs'
REGISTRY_DIAGNOSTICS='scripts/registry_diagnostics.py'
REASONS='scripts/reasons.py'
KEY_RULES='runtime/key_rules.py'
UNTRUSTED='runtime/untrusted.py'
DRIVER='runtime/application-browser-cdp.mjs'
NODE_LINKER=r"""
import cp from 'node:child_process';import net from 'node:net';
import http from 'node:http';import https from 'node:https';import tls from 'node:tls';
import {syncBuiltinESMExports} from 'node:module';import {pathToFileURL} from 'node:url';
let effects=0;const deny=()=>{effects++;throw new Error('INERT_EFFECT_DENIED');};
for(const name of ['spawn','spawnSync','exec','execSync','execFile','execFileSync','fork'])cp[name]=deny;
net.createServer=deny;net.connect=deny;net.createConnection=deny;
http.request=deny;http.get=deny;https.request=deny;https.get=deny;tls.connect=deny;
globalThis.fetch=deny;syncBuiltinESMExports();
try {
  const module=await import(pathToFileURL(process.argv[1]).href);
  const valid=process.argv[3]==='present'&&typeof module.RENDERER_CHECKPOINT==='string';
  process.stdout.write(JSON.stringify({status:valid?'BUNDLE_LINKED':'UNEXPECTED_LINK',effects})+'\n');
  process.exitCode=valid&&effects===0?0:2;
} catch(error) {
  const expected=process.argv[3]==='missing'&&error.code==='ERR_MODULE_NOT_FOUND'&&error.url===pathToFileURL(process.argv[2]).href;
  process.stdout.write(JSON.stringify({status:expected?'EXPECTED_MISSING_DEPENDENCY':'UNEXPECTED_ERROR',effects})+'\n');
  process.exitCode=expected&&effects===0?0:2;
}
"""


class BrowserBundleTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(prefix='inert-browser-bundle-')
        self.addCleanup(self.temporary.cleanup)
        self.root=Path(self.temporary.name).resolve();self.root.chmod(0o700)
        self.code=self.root/'code'
        # Genuine production freezer, not a full-tree test mount or hand-built map.
        self.identity=client.freeze_code(self.code)

    def link(self,expected):
        node=shutil.which('node');self.assertIsNotNone(node,'Node is required for the copied-bundle regression')
        env={'PATH':str(Path(node).parent)+':/usr/bin:/bin','HOME':os.environ['HOME'],
             'TMPDIR':str(self.root),'LANG':'C.UTF-8'}
        process=None
        try:
            process=subprocess.Popen([node,'--input-type=module','-e',NODE_LINKER,
                 str(self.code/DRIVER),str(self.code/BROWSER_OPTIONS),expected],
                 cwd=self.code,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                 stderr=subprocess.PIPE,start_new_session=False)
            output,error=process.communicate(timeout=120)
            self.assertLessEqual(len(output)+len(error),8192)
            self.assertEqual(error,b'','unexpected nonsecret linker stderr')
            self.assertEqual(process.returncode,0,'copied-bundle linker assertion failed')
            self.assertEqual(json.loads(output),{'status':'BUNDLE_LINKED'if expected=='present'else'EXPECTED_MISSING_DEPENDENCY','effects':0})
        finally:
            if process is not None:
                if process.poll()is None:
                    process.kill();process.wait(timeout=2)
                self.assertIsNotNone(process.returncode)
                process.stdout.close();process.stderr.close()
                self.assertTrue(process.stdout.closed and process.stderr.closed)

    def test_genuine_freezer_includes_every_local_javascript_dependency(self):
        self.assertEqual(set(self.identity),LEGACY_KEYS|{BROWSER_OPTIONS,REGISTRY_DIAGNOSTICS,REASONS,KEY_RULES,UNTRUSTED})
        self.assertEqual(set(client.TRUSTED_CODE),set(self.identity))
        self.assertEqual({str(p.relative_to(self.code))for p in self.code.rglob('*')if p.is_file()},set(self.identity))
        for name,expected in self.identity.items():
            self.assertEqual(hashlib.sha256((self.code/name).read_bytes()).hexdigest(),expected)
            if name.endswith('.mjs'):
                for dependency in re.findall(r"from\s+['\"]([^'\"]+)['\"]",(self.code/name).read_text()):
                    if dependency.startswith('.'):
                        target=os.path.normpath(str(Path(name).parent/dependency))
                        self.assertIn(target,self.identity,'copied ESM dependency omitted from trusted identity')

    def test_copied_bundle_links_with_spawn_network_denied_and_no_configure(self):
        self.link('present')

    def test_missing_dependency_regression_fails_in_copied_bundle_not_whole_tree(self):
        (self.code/BROWSER_OPTIONS).unlink()
        self.link('missing')

    def test_current_service_authenticates_added_dependency_without_weakening_hashes(self):
        # Genuine verifier checks the current public package paths. Legacy maps
        # remain historical SDK metadata, not acceptable current bootstraps.
        service.verify_code(self.identity)
        legacy={name:self.identity[name]for name in LEGACY_KEYS}
        with self.assertRaises(ValueError):service.verify_code(legacy)
        bad=copy.deepcopy(self.identity);bad[BROWSER_OPTIONS]='0'*64
        with self.assertRaises(ValueError):service.verify_code(bad)
        bad=copy.deepcopy(self.identity);bad[REGISTRY_DIAGNOSTICS]='0'*64
        with self.assertRaises(ValueError):service.verify_code(bad)
        browser={name:self.identity[name]for name in LEGACY_KEYS|{BROWSER_OPTIONS}}
        with self.assertRaises(ValueError):service.verify_code(browser)

    def test_copied_python_bundle_requires_frozen_diagnostics_dependency(self):
        source="import sys; from pathlib import Path; root=Path(sys.argv[1]); sys.path[:0]=[str(root/'scripts'),str(root/'runtime')]; import application_client_service, registry_diagnostics; assert Path(registry_diagnostics.__file__).parent==root/'scripts'; print('COPIED_BUNDLE_IMPORTED')"
        def run():
            return subprocess.run([sys.executable,'-I','-B','-c',source,str(self.code)],
                                  capture_output=True,text=True,timeout=120,cwd=self.code)
        result=run();self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(result.stdout.strip(),'COPIED_BUNDLE_IMPORTED')
        (self.code/REGISTRY_DIAGNOSTICS).unlink()
        result=run();self.assertNotEqual(result.returncode,0)
        self.assertIn("No module named 'registry_diagnostics'",result.stderr)


if __name__=='__main__':unittest.main()
