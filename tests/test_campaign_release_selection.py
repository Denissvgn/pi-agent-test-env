"""Release selection of the native campaign planners: default, 'all', repeats and old manifests.

Planning only: no Docker, no model endpoint and no secret store is touched. Every
command line runs with a temporary HOME and without PI_LAB_* variables.
"""
import argparse,hashlib,json,os,shutil,subprocess,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'tools/qualification'),str(ROOT/'skill/scripts'),str(ROOT/'skill/runtime')]
import experiments,indexed,parallel,pi_release,release_contracts

NEWEST=release_contracts.RELEASES[-1]
ALL=tuple(release_contracts.RELEASES)
ROOT_QUAL=ROOT/'tools/qualification'
# Counts of one reviewed release, read from the planners; every count of a selection is that count times the releases in it.
PER_CELLS=len(pi_release.cells([NEWEST]))
PER_SEGMENTS=sum(c['segments_max'] for c in pi_release.cells([NEWEST]))
PER_PARALLEL=sum(r['cells'] for r in parallel.matrix([NEWEST]))
PER_PARALLEL_SEGMENTS=sum(r['segments_ceiling'] for r in parallel.matrix([NEWEST]))
BAD_SELECTIONS=([],['all','all'],['all',NEWEST],[NEWEST,NEWEST],['9.9.9'],[NEWEST,'9.9.9'])


class SelectionTests(unittest.TestCase):
    def test_default_selects_only_the_newest_reviewed_release_in_every_planner(self):
        self.assertGreater(len(ALL),1)
        self.assertEqual(pi_release.selected_releases(),(NEWEST,))
        self.assertEqual(indexed.selected_releases(),(NEWEST,))
        self.assertEqual(parallel.pi_release.selected_releases(None),(NEWEST,))
        self.assertEqual({row['release'] for row in indexed.matrix()},{NEWEST})
        self.assertEqual({row['release'] for row in parallel.matrix()},{NEWEST})
        self.assertEqual({cell['release'] for cell in pi_release.cells()},{NEWEST})

    def test_all_selects_every_reviewed_release_in_contract_order_for_every_planner(self):
        self.assertEqual(pi_release.selected_releases(['all']),ALL)
        self.assertEqual(indexed.selected_releases(['all']),ALL)
        self.assertEqual({row['release'] for row in parallel.matrix(['all'])},set(ALL))
        self.assertEqual({cell['release'] for cell in pi_release.cells(['all'])},set(ALL))

    def test_named_releases_keep_contract_order_whatever_the_order_given(self):
        self.assertEqual(indexed.selected_releases([ALL[-1],ALL[0]]),(ALL[0],ALL[-1]))
        self.assertEqual(parallel.matrix([ALL[-1],ALL[0]]),parallel.matrix([ALL[0],ALL[-1]]))

    def test_invalid_selections_are_refused_by_every_planner(self):
        for value in BAD_SELECTIONS:
            with self.subTest(value=value):
                for function in (pi_release.selected_releases,indexed.selected_releases,parallel.matrix,pi_release.cells):
                    with self.assertRaises(ValueError):function(value)

    def test_manifest_without_the_field_keeps_the_release_span_it_was_frozen_with(self):
        # Before the field existed, every planner spanned every reviewed release; such manifests read as before.
        old={'batches':[],'images':{},'planned_cells':330}
        self.assertEqual(pi_release.frozen_releases(old),ALL)
        self.assertEqual(indexed.manifest_releases(old),ALL)
        self.assertEqual(indexed.matrix(indexed.manifest_releases(old)),indexed.matrix(ALL))
        self.assertEqual(len(pi_release.cells(pi_release.frozen_releases(old))),PER_CELLS*len(ALL))
        self.assertEqual(sum(row['cells'] for row in parallel.matrix(pi_release.frozen_releases(old))),PER_PARALLEL*len(ALL))

    def test_manifest_with_the_field_reads_its_recorded_selection(self):
        recorded={'releases':[NEWEST]}
        self.assertEqual(indexed.manifest_releases(recorded),(NEWEST,))
        self.assertEqual(pi_release.frozen_releases(recorded),(NEWEST,))
        self.assertEqual(indexed.matrix(indexed.manifest_releases(recorded)),indexed.matrix())


class RecordedFieldTests(unittest.TestCase):
    """A recorded 'releases' value is read exactly: missing or null is every reviewed release, anything else is an exact list."""
    def test_recorded_values_are_read_exactly_or_refused(self):
        cases=[({},ALL),({'releases':None},ALL),
               ({'releases':[]},ValueError),({'releases':['all']},ValueError),({'releases':['all',NEWEST]},ValueError),
               ({'releases':NEWEST},ValueError),({'releases':['9.9.9']},ValueError),
               ({'releases':[NEWEST,NEWEST]},ValueError),({'releases':[ALL[-1],ALL[0]]},ValueError),
               ({'releases':[ALL[0],ALL[-1]]},(ALL[0],ALL[-1])),({'releases':[NEWEST]},(NEWEST,))]
        for manifest,expected in cases:
            with self.subTest(manifest=manifest):
                for reader in (pi_release.frozen_releases,indexed.manifest_releases):
                    if expected is ValueError:
                        with self.assertRaises(ValueError):reader(manifest)
                    else:
                        self.assertEqual(reader(manifest),expected)

    def test_recorded_selection_is_read_only_through_the_frozen_release_reader(self):
        import inspect,re
        for module in (indexed,parallel):
            # Every occurrence of the field name is a write of the freeze, a reader's own key, or the reader call.
            for line in inspect.getsource(module).splitlines():
                if "'releases'" not in line: continue
                with self.subTest(module=module.__name__,line=line.strip()[:80]):
                    self.assertTrue(re.search(r"'releases':list\(releases\)|frozen_releases\(|manifest_releases\(|'releases':list", line) or 'selected_releases' in line,
                                    'unexpected direct read of the recorded selection')


class RecordedSelectionUseTests(unittest.TestCase):
    """Each place that uses the selection takes it from the frozen record, not from every reviewed release."""
    def setUp(self):
        self.tmp=tempfile.mkdtemp();self.addCleanup(shutil.rmtree,self.tmp,ignore_errors=True)
        self.root=Path(self.tmp);self.endpoint=self.root/'endpoint.json'
        self.endpoint.write_text(json.dumps({'base_url':'http://example.invalid/v1','model':'fixture','api_key_env':'MODEL_API_KEY',
                                             'context_window':32768,'max_tokens':1024}))
        self.images_file=self.root/'images.json'
        self.images_file.write_text(json.dumps({p+'-'+r:{'id':'sha256:'+'a'*64} for p in ('core','browser') for r in ALL}))

    def frozen_native(self):
        with patch.object(pi_release.lab,'resolve_endpoint_path',return_value=self.endpoint):
            pi_release.freeze(self.root/'native','synthetic-confirmed-session')
        return self.root/'native'

    def test_native_browser_admission_runs_only_for_the_selected_release(self):
        root=self.frozen_native();labels=[]
        def fake_invoke(root,label,arguments,*,timeout=800,control=None):
            if label.startswith('N01-'):
                receipt=Path(arguments[arguments.index('--receipt')+1])
                pi_release.atomic(receipt,{'id':'sha256:'+'b'*64,'platform':'linux/arm64'},0o600)
            labels.append(label);return {'exit_code':0}
        with patch.object(pi_release,'invoke',side_effect=fake_invoke),patch.object(pi_release,'native',return_value={}),\
             patch.object(pi_release.lab,'admit_image',return_value=None):
            pi_release.images(root,'synthetic-confirmed-session')
        self.assertEqual(sorted(l for l in labels if l.startswith('N02-')),['N02-'+NEWEST])
        self.assertEqual(len([l for l in labels if l.startswith('N01-')]),2)

    def test_recorded_reuse_identities_are_checked_against_the_selection_only(self):
        root=self.frozen_native()
        manifest=experiments.read_json(root/'manifest.json')
        manifest['reusable_images']={'core-'+NEWEST:'sha256:'+'c'*64,'browser-'+NEWEST:'sha256:'+'d'*64}
        pi_release.atomic(root/'manifest.json',manifest,0o600)
        pi_release.atomic(root/'integrity.json',{'manifest_sha256':hashlib.sha256((root/'manifest.json').read_bytes()).hexdigest()},0o600)
        pi_release.verify(root)

    def test_collection_services_run_on_the_core_image_of_the_selected_release(self):
        manifest={'releases':[NEWEST]};state={'images':{'core-'+NEWEST:{'id':'sha256:'+'e'*64},'core-'+ALL[0]:{'id':'sha256:'+'f'*64}}}
        self.assertEqual(pi_release.core_image(manifest,state),'sha256:'+'e'*64)
        self.assertEqual(pi_release.core_image({},state),'sha256:'+'f'*64)

    def test_parallel_and_indexed_browser_gates_follow_the_selection(self):
        manifest={'releases':[NEWEST],'images':{'browser-'+NEWEST:{'id':'sha256:'+'1'*64}}}
        self.assertEqual(parallel.browser_gates(manifest),[('dom-'+NEWEST,'sha256:'+'1'*64)])
        self.assertEqual(indexed.browser_gates(manifest),[('dom-'+NEWEST,'sha256:'+'1'*64)])
        every={'images':{'browser-'+r:{'id':'sha256:'+str(i)*64} for i,r in enumerate(ALL)}}
        self.assertEqual([label for label,_ in parallel.browser_gates(every)],['dom-'+r for r in ALL])


class CallSiteTests(unittest.TestCase):
    """The helpers that hold the selection are used where the campaign runs them, and not replaced by a loop."""
    @staticmethod
    def called_in(path,function):
        import ast
        tree=ast.parse(Path(path).read_text())
        bodies=[node for node in ast.walk(tree) if isinstance(node,ast.FunctionDef) and node.name==function]
        if len(bodies)!=1:raise AssertionError(f'{function} not found once in {path}')
        names=set()
        for node in ast.walk(bodies[0]):
            if isinstance(node,ast.Call):
                target=node.func
                if isinstance(target,ast.Name):names.add(target.id)
                elif isinstance(target,ast.Attribute):names.add(target.attr)
        return names

    def test_admission_targets_and_the_admission_run_follow_the_selection(self):
        self.assertEqual(indexed.admission_targets({'releases':[NEWEST]}),[{'id':'admission-'+NEWEST,'release':NEWEST}])
        self.assertEqual([t['release'] for t in indexed.admission_targets({})],list(ALL))
        with patch.object(indexed,'admission_oracles') as oracles:
            indexed.admit_selected_releases('root',{'releases':[NEWEST]})
        oracles.assert_called_once_with('root',{'id':'admission-'+NEWEST,'release':NEWEST},{'releases':[NEWEST]})

    def test_collect_phase_admits_through_the_helper(self):
        self.assertIn('admit_selected_releases',self.called_in(ROOT_QUAL/'indexed.py','collect_phase'))
        self.assertNotIn('admission_oracles',self.called_in(ROOT_QUAL/'indexed.py','collect_phase'))

    def test_collection_services_take_their_core_image_from_the_helper(self):
        self.assertIn('core_image',self.called_in(ROOT_QUAL/'pi_release.py','collect'))
        import ast
        tree=ast.parse((ROOT_QUAL/'pi_release.py').read_text())
        collect=[node for node in ast.walk(tree) if isinstance(node,ast.FunctionDef) and node.name=='collect']
        self.assertEqual(len(collect),1)
        self.assertNotIn("'core-'",ast.get_source_segment((ROOT_QUAL/'pi_release.py').read_text(),collect[0]))

    def test_the_dom_gates_are_built_by_the_helpers_at_their_call_sites(self):
        self.assertIn('browser_gates',self.called_in(ROOT_QUAL/'indexed.py','infrastructure'))
        self.assertIn('browser_gates',self.called_in(ROOT_QUAL/'parallel.py','infrastructure'))


class CountTests(unittest.TestCase):
    def test_planned_counts_per_selection_are_computed_from_the_planners(self):
        self.assertEqual((len(pi_release.cells()),sum(c['segments_max'] for c in pi_release.cells())),(PER_CELLS,PER_SEGMENTS))
        self.assertEqual((len(pi_release.cells(['all'])),sum(c['segments_max'] for c in pi_release.cells(['all']))),
                         (PER_CELLS*len(ALL),PER_SEGMENTS*len(ALL)))
        self.assertEqual((sum(r['cells'] for r in parallel.matrix()),sum(r['segments_ceiling'] for r in parallel.matrix())),
                         (PER_PARALLEL,PER_PARALLEL_SEGMENTS))
        self.assertEqual((sum(r['cells'] for r in parallel.matrix(['all'])),sum(r['segments_ceiling'] for r in parallel.matrix(['all']))),
                         (PER_PARALLEL*len(ALL),PER_PARALLEL_SEGMENTS*len(ALL)))
        # The default is the newest release alone, so its counts equal the counts of that selection.
        counts=indexed.campaign_counts(indexed.matrix())
        self.assertEqual(counts,indexed.campaign_counts(indexed.matrix([NEWEST])))
        self.assertEqual(indexed.launch_derivation(indexed.matrix())['whole'],indexed.launch_derivation(indexed.matrix([NEWEST]))['whole'])


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.mkdtemp();self.addCleanup(shutil.rmtree,self.tmp,ignore_errors=True)
        self.env={k:v for k,v in os.environ.items() if not k.startswith('PI_LAB_')}
        self.env.update(HOME=self.tmp,PYTHONDONTWRITEBYTECODE='1')

    def tool(self,name,*args):
        return subprocess.run([sys.executable,str(ROOT/'tools/qualification'/name),*args],capture_output=True,text=True,
                              env=self.env,cwd=self.tmp,timeout=120)

    def test_help_documents_the_default_and_all_for_every_tool_that_selects(self):
        for name,command in (('indexed.py','freeze'),('parallel.py','freeze'),('pi_release.py','freeze')):
            with self.subTest(tool=name):
                result=self.tool(name,command,'--help')
                self.assertEqual(result.returncode,0,result.stderr)
                text=' '.join(result.stdout.split())
                self.assertIn('--release RELEASE',text)
                self.assertIn('default: the newest reviewed release',text)
                self.assertIn("'all' selects every reviewed release",text)

    def test_repeated_named_release_is_refused_by_every_tool(self):
        cases={'indexed.py':['freeze','--root',str(Path(self.tmp)/'r'),'--profiles','p.json','--images','i.json','--session','s'],
               'parallel.py':['freeze','--root',str(Path(self.tmp)/'r'),'--images','i.json','--endpoint','e.json','--session','s'],
               'pi_release.py':['freeze','--evidence',str(Path(self.tmp)/'r'),'--session','s']}
        for name,base in cases.items():
            with self.subTest(tool=name):
                result=self.tool(name,*base,'--release',NEWEST,'--release',NEWEST)
                self.assertEqual(result.returncode,2,result.stdout+result.stderr)
                self.assertIn('Select the newest reviewed Pi release',result.stderr)
                self.assertFalse((Path(self.tmp)/'r').exists())

    def test_all_combined_with_a_name_is_refused_by_every_tool(self):
        cases={'indexed.py':['freeze','--root',str(Path(self.tmp)/'r'),'--profiles','p.json','--images','i.json','--session','s'],
               'parallel.py':['freeze','--root',str(Path(self.tmp)/'r'),'--images','i.json','--endpoint','e.json','--session','s'],
               'pi_release.py':['freeze','--evidence',str(Path(self.tmp)/'r'),'--session','s']}
        for name,base in cases.items():
            with self.subTest(tool=name):
                result=self.tool(name,*base,'--release','all','--release',NEWEST)
                self.assertEqual(result.returncode,2,result.stderr)
                self.assertIn('Select the newest reviewed Pi release',result.stderr)
                self.assertFalse((Path(self.tmp)/'r').exists())

    def test_unknown_release_is_refused_by_every_tool_before_anything_is_written(self):
        cases={'indexed.py':['freeze','--root',str(Path(self.tmp)/'r'),'--profiles','p.json','--images','i.json','--session','s'],
               'parallel.py':['freeze','--root',str(Path(self.tmp)/'r'),'--images','i.json','--endpoint','e.json','--session','s'],
               'pi_release.py':['freeze','--evidence',str(Path(self.tmp)/'r'),'--session','s']}
        for name,base in cases.items():
            with self.subTest(tool=name):
                result=self.tool(name,*base,'--release','9.9.9')
                self.assertEqual(result.returncode,2,result.stderr)
                self.assertIn('Select the newest reviewed Pi release',result.stderr)
                self.assertFalse((Path(self.tmp)/'r').exists())

    def test_only_a_selection_error_is_a_usage_error_for_indexed(self):
        base=['indexed.py','freeze','--root','r','--profiles','p','--images','i','--session','s']
        with patch.object(sys,'argv',[*base,'--release','9.9.9']),patch.object(indexed,'freeze',side_effect=AssertionError('not reached')):
            with self.assertRaises(SystemExit) as refused:indexed.main()
            self.assertEqual(refused.exception.code,2)
        with patch.object(sys,'argv',base),patch.object(indexed,'freeze',side_effect=ValueError('Fresh qualification root required')):
            with self.assertRaisesRegex(ValueError,'Fresh qualification root'):indexed.main()

    def test_release_is_a_freeze_input_for_pi_release(self):
        result=self.tool('pi_release.py','status','--evidence',str(Path(self.tmp)/'r'),'--release',NEWEST)
        self.assertEqual(result.returncode,2)
        self.assertIn('--release is a freeze input',result.stderr)


class InProcessCommandLineTests(unittest.TestCase):
    """The parsed command line reaches each freeze with the selection the user typed."""
    def test_indexed_passes_no_selection_by_default_and_every_repeated_name(self):
        base=['freeze','--root','r','--profiles','p','--images','i','--session','s']
        with patch.object(indexed,'freeze',return_value={}) as frozen:
            with patch.object(sys,'argv',['indexed.py',*base]):indexed.main()
            self.assertIsNone(frozen.call_args[0][5])
            with patch.object(sys,'argv',['indexed.py',*base,'--release',ALL[0],'--release',ALL[-1]]):indexed.main()
            self.assertEqual(frozen.call_args[0][5],[ALL[0],ALL[-1]])
            with patch.object(sys,'argv',['indexed.py',*base,'--release','all']):indexed.main()
            self.assertEqual(frozen.call_args[0][5],['all'])
        self.assertEqual(indexed.selected_releases(frozen.call_args[0][5]),ALL)

    def test_parallel_passes_the_selection_to_its_freeze(self):
        base=['freeze','--root','r','--images','i','--endpoint','e','--session','s']
        with patch.object(parallel,'freeze',return_value={}) as frozen:
            with patch.object(sys,'argv',['parallel.py',*base]):parallel.main()
            self.assertIsNone(frozen.call_args[0][-1])
            with patch.object(sys,'argv',['parallel.py',*base,'--release','all']):parallel.main()
            self.assertEqual(frozen.call_args[0][-1],['all'])

    def test_pi_release_passes_the_selection_to_its_freeze(self):
        base=['pi_release.py','freeze','--evidence','r','--session','s']
        with patch.object(pi_release,'freeze',return_value='r') as frozen:
            with patch.object(sys,'argv',base):pi_release.main()
            self.assertIsNone(frozen.call_args[0][3])
            with patch.object(sys,'argv',[*base,'--release',ALL[0],'--release',ALL[1]]):pi_release.main()
            self.assertEqual(frozen.call_args[0][3],[ALL[0],ALL[1]])

class RecordedSelectionTests(unittest.TestCase):
    """A freeze writes its selection, and only that selection's cells and images, into the manifest it verifies."""
    def setUp(self):
        self.tmp=tempfile.mkdtemp();self.addCleanup(shutil.rmtree,self.tmp,ignore_errors=True)
        self.root=Path(self.tmp)
        self.endpoint=self.root/'endpoint.json'
        self.endpoint.write_text(json.dumps({'base_url':'http://example.invalid/v1','model':'fixture','api_key_env':'MODEL_API_KEY',
                                             'context_window':32768,'max_tokens':1024}))
        self.images=self.root/'images.json'
        self.images.write_text(json.dumps({p+'-'+r:{'id':'sha256:'+'a'*64} for p in ('core','browser') for r in ALL}))

    def test_parallel_freeze_records_the_newest_selection_and_matches_its_matrix(self):
        def native(image=None):return image or {'NCPU':18,'MemTotal':8*1024**3,'OSType':'linux','Architecture':'arm64'}
        with patch.object(parallel.pi_release,'native',side_effect=native):
            parallel.freeze(str(self.root/'parallel'),str(self.images),str(self.endpoint),session='synthetic-confirmed-session')
            manifest=experiments.read_json(self.root/'parallel/manifest.json')
            self.assertEqual(manifest['releases'],[NEWEST])
            self.assertEqual(set(manifest['images']),{'core-'+NEWEST,'browser-'+NEWEST})
            self.assertEqual(manifest['planned_cells'],PER_PARALLEL)
            parallel.verify(self.root/'parallel')
            with patch.object(parallel.pi_release,'native',side_effect=native):
                parallel.freeze(str(self.root/'parallel-all'),str(self.images),str(self.endpoint),session='synthetic-confirmed-session',releases=['all'])
            every=experiments.read_json(self.root/'parallel-all/manifest.json')
            self.assertEqual((every['releases'],every['planned_cells'],len(every['images'])),(list(ALL),PER_PARALLEL*len(ALL),2*len(ALL)))
            parallel.verify(self.root/'parallel-all')

    def test_pi_release_freeze_records_the_newest_selection_and_its_cells(self):
        with patch.object(pi_release.lab,'resolve_endpoint_path',return_value=self.endpoint):
            pi_release.freeze(self.root/'native','synthetic-confirmed-session')
            manifest=experiments.read_json(self.root/'native/manifest.json')
            self.assertEqual((manifest['releases'],len(manifest['cells'])),([NEWEST],PER_CELLS))
            pi_release.verify(self.root/'native')
            pi_release.freeze(self.root/'native-all','synthetic-confirmed-session',None,['all'])
            every=experiments.read_json(self.root/'native-all/manifest.json')
            self.assertEqual((every['releases'],len(every['cells'])),(list(ALL),PER_CELLS*len(ALL)))
            self.assertEqual(sum(c['segments_max'] for c in every['cells']),PER_SEGMENTS*len(ALL))
            pi_release.verify(self.root/'native-all')



if __name__=='__main__':
    unittest.main()
