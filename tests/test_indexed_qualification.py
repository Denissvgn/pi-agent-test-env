"""Frozen maintainer intent/launch accounting, synthetic stores and no Docker/model."""
import copy,json,os,shutil,sys,tempfile,time,unittest,uuid
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'tools/qualification'),str(ROOT/'skill/scripts'),str(ROOT/'skill/runtime')]
import indexed,indexed_budget,experiments,release_contracts,secret_store
from test_indexed_contract import config
from test_transient_retries import retry_trace
from scripted_direct_retries import qualification_check, qualification_receipt
# The totals below describe this two-release plan. The default selection is every
# reviewed release, which a third release would grow past the hard launch ceiling.
CHARACTERIZED=('0.87.1','1.2.0')

class IntentTests(unittest.TestCase):
    def coding_inspection_fixture(self):
        import uuid
        manifest={'batches':[{'id':'serial','kind':'coding'},{'id':'parallel','kind':'coding'}],'releases':list(CHARACTERIZED)};runs=[]
        for number in range(36):
            parent=(self.root/'batches/serial/standalone-runs'/str(number)/'runs') if number<24 else self.root/'batches/parallel/experiment/runs'
            run=parent/str(uuid.uuid4());run.mkdir(parents=True);workspace=self.root/('workspace-'+str(number));workspace.mkdir();(workspace/'slug.py').write_text('synthetic=True\n')
            reviewer=run/'logs/reviewer';reviewer.mkdir(parents=True);(reviewer/'final.txt').write_text('Synthetic inspection fixture.\n')
            indexed.controls.atomic(run/'result.json',{'run_id':run.name,'workspace':str(workspace),'agents':[{}, {'logs':'logs/reviewer'}],'protected_inputs':{'status':'unchanged'}})
            alias=parent/'latest'
            if alias.is_symlink():alias.unlink()
            alias.symlink_to(run);runs.append(run)
        return manifest,runs
    def test_coding_inspection_collects_exactly_36_canonical_pipelines_with_latest_aliases(self):
        manifest,runs=self.coding_inspection_fixture();targets=indexed.inspection_targets(self.root,manifest)
        self.assertEqual(len(targets),36);self.assertEqual({r['run_id'] for r in targets},{run.name for run in runs})
    def test_coding_inspection_rejects_run_identity_mismatch_and_foreign_alias(self):
        manifest,runs=self.coding_inspection_fixture();path=runs[0]/'result.json';record=experiments.read_json(path);record['run_id']='foreign';indexed.controls.atomic(path,record)
        with self.assertRaises(RuntimeError):indexed.inspection_targets(self.root,manifest)
        record['run_id']=runs[0].name;indexed.controls.atomic(path,record)
        alias=runs[-1].parent/'latest';alias.unlink();alias.symlink_to(runs[0])
        with self.assertRaises(RuntimeError):indexed.inspection_targets(self.root,manifest)
    def test_coding_inspection_rejects_linked_experiment_and_batch_ancestors(self):
        manifest,runs=self.coding_inspection_fixture();folder=self.root/'batches/parallel';experiment=folder/'experiment';real=folder/'experiment-real';experiment.rename(real);experiment.symlink_to(real)
        with self.assertRaises(RuntimeError):indexed.inspection_targets(self.root,manifest)
        experiment.unlink();real.rename(experiment);batch_real=self.root/'parallel-real';folder.rename(batch_real);folder.symlink_to(batch_real)
        with self.assertRaises(RuntimeError):indexed.inspection_targets(self.root,manifest)
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name).resolve()
        self.store=self.root/'operator-store'
        secret_store.write_secret('SYNTHETIC_A_API_KEY','synthetic-qualification-a',self.store);secret_store.write_secret('SYNTHETIC_B_API_KEY','synthetic-qualification-b',self.store)
        a=config();a['credential']['name']='SYNTHETIC_A_API_KEY';b=config();b['credential']['name']='SYNTHETIC_B_API_KEY'
        profiles={'a':a,'b':b,'scope':'Synthetic same-backend authority fixtures; no live qualification','deployment_limits':'unknown'}
        self.write('profiles.json',profiles);self.write('images.json',{kind+'-'+release:{'id':'sha256:'+'a'*64,'platform':'linux/arm64'} for release in CHARACTERIZED for kind in ('core','browser')})
    def write(self,name,value):
        path=self.root/name;path.write_text(json.dumps(value));return path
    def frozen(self):
        with patch.object(secret_store,'default_store',return_value=self.store),patch.object(indexed.lab,'command',side_effect=AssertionError('No Docker permitted')),patch.object(indexed.pi_release,'native',side_effect=AssertionError('No native execution permitted')):
            result=indexed.freeze(self.root/'intent',self.root/'profiles.json',self.root/'images.json','fixture',releases=CHARACTERIZED)
        manifest=experiments.read_json(self.root/'intent/manifest.json');self.addCleanup(shutil.rmtree,manifest['private_root'],ignore_errors=True)
        return result,manifest
    def test_matrix_and_launch_envelope_exactly_match_ordered_plan(self):
        rows=indexed.matrix(CHARACTERIZED)
        self.assertEqual([(sum(r['cells'] for r in rows if r['collection']==p),sum(r['segments_ceiling'] for r in rows if r['collection']==p)) for p in ('A','B')],[(84,108),(144,210)])
        self.assertEqual([r['collection'] for r in rows],sorted(r['collection'] for r in rows))
        derivation=indexed.launch_derivation(rows);self.assertLessEqual(derivation['whole']['containers'],1600);self.assertLessEqual(derivation['whole']['networks'],256)
        self.assertEqual(derivation['whole']['containers'],sum(derivation[p]['containers'] for p in ('infrastructure','A','B')))
        paths={row['id']:row['containers'] for row in derivation['batches']}
        self.assertEqual(paths['b-0.87.1-coding'],44)
        self.assertEqual(paths['b-0.87.1-credentials'],110)
        self.assertEqual(paths['b-0.87.1-crash'],24)
        self.assertEqual(paths['b-0.87.1-discovery'],26)
        self.assertEqual(derivation['A']['containers'],527)
        self.assertEqual(derivation['whole']['containers'],1470)
        for release in CHARACTERIZED:
            self.assertEqual(paths['a-'+release+'-indexed-serial'],37)
            self.assertEqual(paths['a-'+release+'-legacy-serial'],31)
            self.assertEqual(paths['a-'+release+'-serial-roles'],49)

    def test_registry_headroom_rejection_precedes_all_native_or_model_work(self):
        import contextlib,types
        unused,manifest=self.frozen();root=self.root/'intent'
        capacity=indexed.predecessor.ownership_registry.RegistryCapacityError('synthetic capacity refusal')
        from unittest.mock import Mock
        fake=types.SimpleNamespace(root=self.root/'registry',load=lambda:[],require_capacity=Mock(side_effect=capacity),close=Mock())
        @contextlib.contextmanager
        def lease(*args,**kwargs):yield fake
        with patch.dict(os.environ),patch.object(indexed.shutil,'which',return_value='/synthetic/docker'),patch.object(indexed.resources,'admission_lock',lease),patch.object(indexed.predecessor,'registry_records',return_value=[]),patch.object(indexed.lab,'command',side_effect=AssertionError('No Docker/model calls')),patch.object(indexed.pi_release,'native',side_effect=AssertionError('No native gate')):
            with self.assertRaises(type(capacity)):indexed.infrastructure(root)
        fake.require_capacity.assert_called_once_with(1470+196)
        state=experiments.read_json(root/'state.json');self.assertEqual(state['phase'],'blocked')
        budget=experiments.read_json(root/'budget.json');self.assertTrue(all(not any(value.values()) for value in budget['counts'].values()))
        self.assertFalse((root/'live-health.json').exists());self.assertFalse((root/'core-0.87.1.json').exists())

    def test_predecessor_format_oracle_uses_paired_bounded_witnesses_not_large_inventory(self):
        import contextlib,types,legacy_registry_v1
        ownership=indexed.predecessor.ownership_registry
        registry=ownership.Registry(self.root/'large-registry')
        record=registry.network_intent('synthetic-network');record.update(schema=2,binding={'indexed_host_generation':2});registry.write(record)
        # The parent inventory is deliberately too large for the predecessor;
        # only bounded shadow records may be fed to its format oracle.
        fake=types.SimpleNamespace(root=registry.root,load=lambda:[record]*4097)
        @contextlib.contextmanager
        def lease(*args,**kwargs):yield fake
        old_load=legacy_registry_v1.Registry.load;seen=[]
        def checked_load(old,*args,**kwargs):
            self.assertNotEqual(old.root,registry.root);self.assertEqual(len(list(old.root.iterdir())),1)
            seen.append(old.root.name);return old_load(old,*args,**kwargs)
        folder=self.root/'old-client-gate';folder.mkdir()
        with patch.object(indexed.resources,'admission_lock',lease),patch.object(legacy_registry_v1.Registry,'load',checked_load),patch.object(indexed.predecessor,'command',side_effect=AssertionError('No Docker dispatch')):
            indexed.infrastructure_old_client(folder)
        self.assertEqual(seen,['1','2'])
        receipt=experiments.read_json(folder/'older-client-negative.json')
        self.assertTrue(receipt['schema1_positive_control']);self.assertEqual(receipt['bounded_records_per_witness'],1)
        self.assertEqual(registry.load(),[record])
    def test_real_serial_admission_dispatch_has_one_parent_probe_before_trials(self):
        import contextlib,socket,subprocess,types,indexed_experiments
        class BeforeTrial(RuntimeError):pass
        for release in release_contracts.RELEASES:
            for lane,schema in (('indexed-serial',3),('legacy-serial',1),('serial-roles',3)):
                with self.subTest(release=release,lane=lane),tempfile.TemporaryDirectory() as temp,contextlib.ExitStack() as stack:
                    root=Path(temp).resolve();contract={'release':release};probes=[]
                    metadata={'schema':schema,'mode':'serial','execution':{'platform':'linux/arm64','image':'synthetic-image'},'runner_content_sha256':'fixture-runner','release_contracts':{release:contract},'prepared_root':str(root),'policies':{'max_attempts':1,'on_failure':'stop'}}
                    matrix={'cells':[{'trial_id':'fixture-trial','endpoint_origin':'explicit_endpoint','endpoint':'endpoint.json','agent_profile':'profile.json'}]}
                    def stop(*args,**kwargs):raise BeforeTrial()
                    fake=types.SimpleNamespace(ROOT=Path('/synthetic-root'),norm_arch=lambda value:'arm64',require_host=lambda args:None,
                        probe_image=lambda args,image:(probes.append(image) or {'id':image}),admit_image=lambda receipt:contract,
                        load_endpoint=lambda path,**unused:{'base_url':'http://synthetic.invalid/v1','model':'fixture-model'},
                        pi_contract=types.SimpleNamespace(model_configuration=lambda *args:None),run_suite=stop)
                    mocks=[patch.object(experiments,'verify',return_value=(metadata,matrix)),patch.object(experiments,'read_json',return_value=metadata),
                        patch.object(experiments,'controller_lock',side_effect=lambda *args:contextlib.nullcontext()),patch.object(experiments,'attempt_intents',return_value=[]),
                        patch.object(experiments,'controller_state',return_value={'status':'prepared'}),patch.object(experiments,'stop_from_history',return_value=False),
                        patch.object(experiments.provenance,'execution',return_value={'runner_content_sha256':'fixture-runner'}),patch.object(experiments.release_contracts,'snapshot',return_value={release:contract}),
                        patch.object(experiments,'trial_args',return_value=types.SimpleNamespace(lock_file=root/'unused.lock',lock_wait_seconds=0)),
                        patch.object(experiments.resources,'admission_lock',side_effect=lambda *args:contextlib.nullcontext()),patch.object(experiments.agent_profiles,'load',return_value={}),patch.object(experiments.agent_profiles,'admit',return_value=None),
                        patch.object(indexed_experiments,'admit_work',return_value=None),patch.object(experiments,'reserve_attempt',return_value=({'attempt_id':'fixture-attempt','initial_record':{}},root/'unused-intent.json')),
                        patch.object(subprocess,'run',side_effect=AssertionError('No subprocess')),patch.object(subprocess,'Popen',side_effect=AssertionError('No subprocess')),
                        patch.object(socket,'create_connection',side_effect=AssertionError('No network')),patch.object(secret_store,'default_store',side_effect=AssertionError('No operator store'))]
                    for item in mocks:stack.enter_context(item)
                    with self.assertRaises(BeforeTrial):experiments.execute(root,fake,'fixture-session')
                    self.assertEqual(probes,['synthetic-image'])
    def test_corrected_phase_and_whole_caps_still_charge_before_launch(self):
        self.frozen();root=self.root/'intent';now=time.monotonic()
        counts={p:{'containers':0,'networks':0,'segments':0} for p in ('infrastructure','A','B')}
        counts['infrastructure']['containers']=19;counts['A']['containers']=526;counts['B']['containers']=924
        indexed.controls.atomic(root/'budget.json',{'phase':'A','whole_deadline':now+100,'phase_deadline':now+50,'docker':'/synthetic/docker','counts':counts})
        indexed_budget.charge(root,'A',['run','--platform','linux/arm64'])
        with self.assertRaises(ValueError):indexed_budget.charge(root,'A',['run','--platform','linux/arm64'])
        current=experiments.read_json(root/'budget.json');self.assertEqual(current['counts']['A']['containers'],527)
        self.assertEqual(sum(x['containers'] for x in current['counts'].values()),1470)
    def test_freeze_is_offline_private_and_tamper_rejects(self):
        result,manifest=self.frozen();self.assertEqual(result['planned_cells'],228);self.assertEqual(len({c['id'] for c in manifest['cell_oracles']}),228)
        text=(self.root/'intent/manifest.json').read_text();self.assertNotIn('synthetic-qualification-a',text);self.assertNotIn('synthetic-qualification-b',text)
        indexed.verify(self.root/'intent')
        path=self.root/'intent/worker.json';path.chmod(0o600);path.write_text('{}')
        with self.assertRaises(ValueError):indexed.verify(self.root/'intent')
    def test_direct_policy_is_frozen_and_leaves_existing_launch_limits_intact(self):
        result,manifest=self.frozen();root=self.root/'intent'
        policy=manifest['direct_provider_retries']
        self.assertEqual((result['direct_retry_requests_ceiling'],policy['additional_requests_ceiling']), (12,12))
        self.assertEqual({name: row['per_cell'] for name,row in policy['batches'].items()},
                         {'a-'+release+'-'+lane:int(release=='1.2.0') for release in CHARACTERIZED
                          for lane in indexed.DIRECT_MODEL_LANES})
        self.assertEqual((policy['preflight_retries'],policy['sdk_retries'],policy['base_delay_ms']), (0,0,2000))
        self.assertEqual(manifest['launch_derivation']['whole'], {'containers':1470,'networks':196,'segments':318})
        self.assertEqual((manifest['A_seconds'],manifest['B_seconds'],manifest['whole_seconds']), (10800,14400,26880))
        self.assertNotIn('transient_retries',json.dumps(manifest['profiles']))
        manifest['direct_provider_retries']['additional_requests_ceiling']+=1
        path=root/'manifest.json'
        indexed.controls.atomic(path,manifest)
        integrity=experiments.read_json(root/'integrity.json')
        integrity['manifest_sha256']=indexed.hashlib.sha256(path.read_bytes()).hexdigest()
        indexed.controls.atomic(root/'integrity.json',integrity)
        with self.assertRaisesRegex(ValueError,'Frozen retry policy'):
            indexed.verify(root)
    def test_private_namespace_cannot_merge_distinct_same_name_sources(self):
        value=experiments.read_json(self.root/'profiles.json')
        value['a']['credential']={'source':'env','name':'SYNTHETIC_B_API_KEY'}
        self.write('profiles.json',value)
        with patch.dict(os.environ,{'SYNTHETIC_B_API_KEY':'synthetic-different-env-authority'}),patch.object(secret_store,'default_store',return_value=self.store):
            with self.assertRaises(ValueError):indexed.freeze(self.root/'intent',self.root/'profiles.json',self.root/'images.json','fixture',releases=CHARACTERIZED)
        self.assertFalse((self.root/'intent').exists())
    def frozen_with_lease(self,lease):
        with patch.object(secret_store,'default_store',return_value=self.store),patch.object(indexed.lab,'command',side_effect=AssertionError('No Docker permitted')),patch.object(indexed.pi_release,'native',side_effect=AssertionError('No native execution permitted')):
            indexed.freeze(self.root/'intent',self.root/'profiles.json',self.root/'images.json','fixture',str(lease),releases=CHARACTERIZED)
        manifest=experiments.read_json(self.root/'intent/manifest.json');self.addCleanup(shutil.rmtree,manifest['private_root'],ignore_errors=True)
        return manifest
    def test_dedicated_lease_is_frozen_and_exported_over_any_ambient_override(self):
        lease=self.root/'campaign-lease/operation.lock'
        manifest=self.frozen_with_lease(lease);self.assertEqual(manifest['lock_file'],str(lease))
        self.assertFalse(lease.exists());self.assertFalse(Path(str(lease)+'.registry').exists())
        with patch.dict(os.environ,{'PI_LAB_LOCK_FILE':'/ambient/other.lock'}):
            unused,verified,unused_state=indexed.verify(self.root/'intent')
            self.assertEqual(os.environ['PI_LAB_LOCK_FILE'],str(lease))
            self.assertEqual(indexed.lab.default_lock_file(),str(lease))
            self.assertEqual(indexed.predecessor.lab.default_lock_file(),str(lease))
            self.assertEqual(indexed.qualification_environment(self.root/'intent',verified,'A')['PI_LAB_LOCK_FILE'],str(lease))
    def test_shared_lease_manifest_clears_an_ambient_override(self):
        unused,manifest=self.frozen();self.assertIsNone(manifest['lock_file'])
        with patch.dict(os.environ,{'PI_LAB_LOCK_FILE':'/ambient/other.lock'}):
            indexed.verify(self.root/'intent')
            self.assertNotIn('PI_LAB_LOCK_FILE',os.environ)
            self.assertNotIn('PI_LAB_LOCK_FILE',indexed.qualification_environment(self.root/'intent',manifest,'A'))
    def test_dedicated_lease_must_be_fresh_absolute_outside_root_and_not_shared(self):
        existing=self.root/'used/operation.lock';existing.parent.mkdir();existing.write_text('')
        registry=self.root/'stale/operation.lock';Path(str(registry)+'.registry').mkdir(parents=True)
        host=self.root/'host/operation.lock'
        for lease in ('relative/operation.lock',existing,registry,host,self.root/'intent/operation.lock'):
            with self.subTest(lease=lease),patch.object(indexed.lab,'host_lock_file',return_value=str(host)):
                with self.assertRaises(ValueError):self.frozen_with_lease(lease)
                self.assertFalse((self.root/'intent').exists())
    def test_release_selection_derives_matrix_totals_and_infrastructure_paths(self):
        both=indexed.campaign_counts(indexed.matrix(CHARACTERIZED))
        self.assertEqual((both['planned_cells'],both['segments_ceiling'],both['expected_segments'],
                          both['expected_real_segments'],both['expected_scripted_segments'],both['coding_pipelines']),(228,318,298,240,58,36))
        rows=indexed.matrix(['1.2.0']);self.assertEqual({r['release'] for r in rows},{'1.2.0'})
        one=indexed.campaign_counts(rows)
        self.assertEqual((one['planned_cells'],one['segments_ceiling'],one['expected_segments'],one['coding_pipelines']),(115,160,150,18))
        self.assertEqual(one['expected_scripted_segments'],sum(indexed.predecessor.expected_fault_segments(k) for k in indexed.predecessor.FAULTS)+4)
        paths=indexed.launch_derivation(rows)['infrastructure_paths']
        self.assertEqual((paths['image_admission'],paths['dom_image_probes'],paths['dom_workers']),(2,1,1))
        self.assertEqual(indexed.matrix(['1.2.0','0.87.1']),indexed.matrix(CHARACTERIZED))
        self.assertEqual(indexed.matrix(),indexed.matrix(release_contracts.RELEASES[-1:]))
        self.assertEqual(indexed.matrix(['all']),indexed.matrix(release_contracts.RELEASES))
    def test_release_selection_rejects_empty_duplicate_or_unreviewed_releases(self):
        for value in ([],['1.2.0','1.2.0'],['9.9.9']):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):indexed.selected_releases(value)
                with patch.object(secret_store,'default_store',return_value=self.store),self.assertRaises(ValueError):
                    indexed.freeze(self.root/'intent',self.root/'profiles.json',self.root/'images.json','fixture',releases=value)
                self.assertFalse((self.root/'intent').exists())
    def test_single_release_freeze_needs_only_its_images_and_selects_its_core_image(self):
        images={kind+'-1.2.0':{'id':'sha256:'+digit*64,'platform':'linux/arm64'} for kind,digit in (('core','b'),('browser','c'))}
        self.write('images.json',images)
        with patch.object(secret_store,'default_store',return_value=self.store),patch.object(indexed.lab,'command',side_effect=AssertionError('No Docker permitted')),patch.object(indexed.pi_release,'native',side_effect=AssertionError('No native execution permitted')):
            result=indexed.freeze(self.root/'intent',self.root/'profiles.json',self.root/'images.json','fixture',releases=['1.2.0'])
        manifest=experiments.read_json(self.root/'intent/manifest.json');self.addCleanup(shutil.rmtree,manifest['private_root'],ignore_errors=True)
        self.assertEqual((result['releases'],result['planned_cells'],result['segments_ceiling']),(['1.2.0'],115,160))
        self.assertEqual(manifest['releases'],['1.2.0']);self.assertEqual(set(manifest['images']),{'core-1.2.0','browser-1.2.0'})
        self.assertEqual((manifest['planned_cells'],manifest['expected_segments']),(115,150))
        self.assertEqual(manifest['registry_capacity']['new_records_ceiling'],747+98)
        indexed.verify(self.root/'intent')
        self.assertEqual(indexed.predecessor.primary_core_image(manifest),'sha256:'+'b'*64)
        self.assertEqual(indexed.manifest_releases(manifest),('1.2.0',))
    def test_all_releases_are_refused_by_the_launch_ceiling_before_anything_is_written(self):
        images={kind+'-'+release:{'id':'sha256:'+'a'*64,'platform':'linux/arm64'} for release in release_contracts.RELEASES for kind in ('core','browser')}
        self.write('images-all.json',images)
        with patch.object(secret_store,'default_store',return_value=self.store),patch.object(indexed.lab,'command',side_effect=AssertionError('No Docker permitted')),patch.object(indexed.pi_release,'native',side_effect=AssertionError('No native execution permitted')):
            with self.assertRaisesRegex(ValueError,'Planning hard launch ceiling'):
                indexed.freeze(self.root/'intent',self.root/'profiles.json',self.root/'images-all.json','fixture',releases=['all'])
        self.assertFalse((self.root/'intent').exists())
    def test_all_releases_refused_on_the_command_line_with_a_usage_error_and_nothing_written(self):
        self.write('images-all.json',{kind+'-'+release:{'id':'sha256:'+'a'*64,'platform':'linux/arm64'} for release in release_contracts.RELEASES for kind in ('core','browser')})
        home=self.root/'home';home.mkdir();temp=self.root/'tmp';temp.mkdir();config=self.root/'config'
        env={**os.environ,'HOME':str(home),'XDG_CONFIG_HOME':str(config),'TMPDIR':str(temp),'PYTHONDONTWRITEBYTECODE':'1'}
        env.pop('PI_LAB_SECRETS_DIR',None)
        import subprocess
        result=subprocess.run([sys.executable,str(ROOT/'tools/qualification/indexed.py'),'freeze','--root',str(self.root/'intent'),'--profiles',str(self.root/'profiles.json'),
            '--images',str(self.root/'images-all.json'),'--session','fixture','--release','all'],capture_output=True,text=True,env=env,timeout=120)
        self.assertEqual(result.returncode,2,result.stderr)
        self.assertNotIn('Traceback',result.stderr)
        self.assertIn('Planning hard launch ceiling exceeded',result.stderr);self.assertIn('one or two',result.stderr)
        self.assertFalse((self.root/'intent').exists())
        self.assertFalse(config.exists());self.assertEqual(list(temp.iterdir()),[])
    def test_unselected_parallel_manifests_keep_the_first_reviewed_core_image(self):
        manifest={'images':{'core-0.87.1':{'id':'sha256:'+'1'*64},'core-1.2.0':{'id':'sha256:'+'2'*64}}}
        self.assertEqual(indexed.predecessor.primary_core_image(manifest),'sha256:'+'1'*64)
        self.assertEqual([indexed.predecessor.expected_fault_segments(k) for k in ('recovery','crash','abort')],[6,4,2])
    def test_counter_charges_before_launch_and_rejects_architecture_caps_cleanup(self):
        self.frozen();root=self.root/'intent';now=time.monotonic()
        value={'phase':'A','whole_deadline':now+100,'phase_deadline':now+50,'docker':'/synthetic/docker','counts':{p:{'containers':0,'networks':0} for p in ('infrastructure','A','B')}}
        self.write('unused.json',{})
        indexed.controls.atomic(root/'budget.json',value)
        with self.assertRaises(ValueError):indexed_budget.charge(root,'A',['run','--platform','linux/amd64'])
        indexed_budget.charge(root,'A',['run','--platform','linux/arm64'])
        recorded=experiments.read_json(root/'budget.json');self.assertEqual(recorded['counts']['A']['containers'],1)
        recorded['cleanup']=True;indexed.controls.atomic(root/'budget.json',recorded)
        with self.assertRaises(ValueError):indexed_budget.charge(root,'A',['network','create','namespace'])
        with self.assertRaises(TimeoutError):indexed_budget.charge(root,'A',['rm','owned'],now=now+101)
    def test_segment_ceiling_is_atomic_with_container_charge(self):
        self.frozen();root=self.root/'intent';now=time.monotonic()
        value={'phase':'A','whole_deadline':now+100,'phase_deadline':now+50,'docker':'/synthetic/docker','counts':{p:{'containers':0,'networks':0,'segments':0} for p in ('infrastructure','A','B')}}
        value['counts']['A']['segments']=108;indexed.controls.atomic(root/'budget.json',value)
        with self.assertRaises(ValueError):indexed_budget.charge(root,'A',['run','--platform','linux/arm64','/opt/pi-lab/worker.py','agent','--task','/synthetic/task.json'])
        self.assertEqual(experiments.read_json(root/'budget.json')['counts']['A']['containers'],0)
    def test_failed_or_unapproved_collection_never_dispatches(self):
        self.frozen();root=self.root/'intent';indexed.controls.atomic(root/'state.json',{'phase':'blocked'})
        with patch.object(indexed.predecessor,'command',side_effect=AssertionError('No dispatch')):
            with self.assertRaises(ValueError):indexed.infrastructure(root)
            with self.assertRaises(ValueError):indexed.collect_phase(root,'A')
    def test_campaign_refuses_started_root_and_requires_new_manifest_approval(self):
        unused,manifest=self.frozen();root=self.root/'intent'
        integrity=experiments.read_json(root/'integrity.json')
        approval=self.write('approval.json',{'approved_manifest_sha256':integrity['manifest_sha256'],
                                              'older_clients_quiesced':True})
        original_freeze=(root/'manifest.json').read_bytes()
        with patch.object(indexed,'infrastructure',side_effect=TimeoutError('synthetic endpoint deadline')) as dispatch:
            with self.assertRaises(TimeoutError):indexed.run_campaign(root,approval)
            failed=(root/'state.json').read_bytes()
            self.assertEqual(json.loads(failed)['phase'],'blocked')
            self.assertEqual(json.loads(failed)['approved_manifest_sha256'],integrity['manifest_sha256'])
            with self.assertRaisesRegex(ValueError,'already started'):indexed.run_campaign(root,approval)
            dispatch.assert_called_once()
            self.assertEqual((root/'state.json').read_bytes(),failed)
            state=json.loads(failed);state['phase']='B_qualified'
            indexed.controls.atomic(root/'state.json',state);started=(root/'state.json').read_bytes()
            with self.assertRaisesRegex(ValueError,'already started'):indexed.run_campaign(root,approval)
            self.assertEqual((root/'state.json').read_bytes(),started)
        self.assertEqual((root/'manifest.json').read_bytes(),original_freeze)
        self.assertTrue(Path(manifest['private_root']).exists())
        with patch.object(secret_store,'default_store',return_value=self.store):
            with self.assertRaisesRegex(ValueError,'Fresh qualification root'):
                indexed.freeze(root,self.root/'profiles.json',self.root/'images.json','fixture',releases=CHARACTERIZED)
            new=self.root/'new-intent'
            indexed.freeze(new,self.root/'profiles.json',self.root/'images.json','fixture',releases=CHARACTERIZED)
        fresh=experiments.read_json(new/'manifest.json')
        self.addCleanup(shutil.rmtree,fresh['private_root'],ignore_errors=True)
        with patch.object(indexed,'infrastructure') as dispatch:
            with self.assertRaisesRegex(ValueError,'Exact frozen approval'):indexed.run_campaign(new,approval)
            dispatch.assert_not_called()
        self.assertEqual(experiments.read_json(new/'state.json')['phase'],'frozen')
    def test_finish_requires_all_inspections_and_removes_only_private_fixture_namespace(self):
        result,manifest=self.frozen();root=self.root/'intent';now=time.monotonic()
        targets=[]
        for number in range(36):
            target=root/('implementation-'+str(number)+'.py');target.write_text('synthetic_fixture=True\n')
            reviewer=root/('reviewer-'+str(number)+'.txt');reviewer.write_text('Synthetic fixture inspection only.\n')
            targets.append({'run_id':str(number),'implementation_sha256':indexed.hashlib.sha256(target.read_bytes()).hexdigest(),'reviewer_sha256':indexed.hashlib.sha256(reviewer.read_bytes()).hexdigest()})
        accounted={batch: [{'run_id':batch,'attempts':0}] for batch in manifest['direct_provider_retries']['batches']}
        state={'phase':'B_qualified','remaining_not_run':[],'segments':298,'observed_segments':298,
               'batches':[{'id':batch,'direct_provider_retries':rows} for batch,rows in accounted.items()]}
        indexed.controls.atomic(root/'state.json',state)
        indexed.controls.atomic(root/'budget.json',{'whole_deadline':now+100})
        inspection=self.write('inspection.json',[{**target,'reviewed':True} for target in targets])
        with patch.object(indexed,'inspection_targets',return_value=targets),patch.object(
                indexed,'direct_retry_accounting',side_effect=lambda root,batch,manifest:accounted[batch['id']]):
            changed=copy.deepcopy(state)
            changed['batches'][0]['direct_provider_retries'][0]['attempts']=1
            indexed.controls.atomic(root/'state.json',changed)
            with self.assertRaisesRegex(RuntimeError,'accounting changed'):indexed.finish(root,inspection)
            self.assertTrue(Path(manifest['private_root']).exists())
            indexed.controls.atomic(root/'state.json',state)
            finished=indexed.finish(root,inspection)
        self.assertEqual((finished['phase'],finished['direct_retry_requests']),('qualified',0));self.assertFalse(Path(manifest['private_root']).exists())
        self.assertTrue(self.store.exists());self.assertEqual(secret_store.read_secret('SYNTHETIC_A_API_KEY',self.store),'synthetic-qualification-a')
    def test_required_usage_and_effective_caps_cannot_be_replaced_with_unknown(self):
        record={'measurement':{'usage':{'categories':{'total':{'reported':100}}}},'agents':[{'process':{'stage_reported_tokens':100,'stage_turns':2}}]}
        indexed.positive_usage(record)
        for field,value in (('stage_reported_tokens',None),('stage_reported_tokens',128001),('stage_turns',13)):
            changed=copy.deepcopy(record);changed['agents'][0]['process'][field]=value
            with self.assertRaises(RuntimeError):indexed.positive_usage(changed)
        record['measurement']['usage']['categories']['total']['reported']=0
        with self.assertRaises(RuntimeError):indexed.positive_usage(record)
    def test_all_fixture_definitions_prepare_with_exhaustive_bindings(self):
        result,manifest=self.frozen();root=self.root/'intent'
        class Authority:
            endpoint=manifest['profiles']['a']['configuration']['endpoint'];store=Path(manifest['store'])
            child='http://fixture.invalid:12345';host='http://127.0.0.1:12345';inference='synthetic-fault-a';second_inference='synthetic-fault-b';issued=[];config={}
            def write(self):pass
            def actors(self,case,nonce):
                refs={}
                for role in ('A','B'):
                    reference='SYNTHETIC_'+case.upper()+'_'+role;secret_store.write_secret(reference,'synthetic-actor-'+case+'-'+role,self.store);refs[role]=reference
                return refs
        authority=Authority()
        for batch in indexed.matrix(CHARACTERIZED):
            if batch['lane'] in indexed.GUARD_CELLS:continue # direct runs or a refusal, not built from a definition
            with self.subTest(batch=batch['id']):
                folder,prepared=indexed.builder(root,batch,manifest,authority)
                if prepared.name=='standalone':
                    definition=experiments.read_json(prepared/'definition.json');self.assertEqual(len(definition['variants'])*definition['repetitions'],batch['cells'])
                    endpoints=[Path(variant['endpoint']) for variant in definition['variants'] if 'endpoint' in variant]
                else:
                    metadata,matrix=experiments.verify(prepared,indexed.lab);self.assertEqual(len(matrix['cells']),batch['cells'])
                    endpoints={prepared/cell['endpoint'] for cell in matrix['cells'] if metadata['schema']!=3}
                    if metadata['schema']==3:
                        for cell in matrix['cells']:self.assertTrue(experiments.read_json(prepared/cell['inference_bindings']))
                for path in endpoints:
                    endpoint=experiments.read_json(path)
                    expected=batch['release']=='1.2.0' and batch['lane'] in indexed.DIRECT_MODEL_LANES
                    self.assertEqual('transient_retries' in endpoint,expected)
                    if expected:self.assertEqual(endpoint['transient_retries'],1)

    def test_direct_oracle_checks_trace_and_sealed_retry_evidence(self):
        run=self.root/str(uuid.uuid4())
        endpoint=indexed.lab.normalize_endpoint(dict(base_url='http://fixture.invalid/v1',model='test-model',
            context_window=32768,max_tokens=1024,api_key_env='SYNTHETIC_A_API_KEY',transient_retries=1))
        trace=self.root/'stdout.jsonl';settings_path=self.root/'settings.json';events=retry_trace()
        next(e for e in events if e['type']=='auto_retry_start')['maxAttempts']=1
        stopped=next(e['message'] for e in events if e['type']=='message_end' and e['message'].get('stopReason')=='stop')
        stopped['usage'].update(input=12,output=1,totalTokens=13)
        trace.write_text(''.join(json.dumps(event)+'\n' for event in events))
        _,settings,_,_=indexed.pi_contract.model_configuration(endpoint,'1.2.0')
        indexed.controls.atomic(settings_path,settings)
        evidence=indexed.analyze(trace,'test-model',[],0,release='1.2.0',provider_retries=1)
        result=qualification_receipt(run,endpoint,trace,settings_path,evidence)
        totals=result['measurement']['usage']['categories']['total']
        self.assertEqual(totals,{'known_sum':13,'missing_messages':1,'reported':None})
        process=result['agents'][0]['process']
        self.assertIsNone(process['stage_reported_tokens'])
        self.assertEqual(indexed.direct_retry_record(run,result,endpoint,'1.2.0')['attempts'],1)
        finished=qualification_check(self.root/'finish','1.2.0',endpoint,trace,settings_path,evidence)
        self.assertEqual(finished,{'retries':1,'reported_total_tokens':None,'counted_tokens':13})
        changed=copy.deepcopy(result)
        changed['agents'][0]['process']['stage_reported_tokens']=13
        with self.assertRaisesRegex(RuntimeError,'stage accounting differs'):
            indexed.direct_retry_record(run,changed,endpoint,'1.2.0')
        for value in (None,0,2,True):
            with self.subTest(value=value):
                changed=copy.deepcopy(result)
                if value is None:del changed['agents'][0]['provider_retries']
                else:changed['agents'][0]['provider_retries']=value
                with self.assertRaises(RuntimeError):indexed.direct_retry_record(run,changed,endpoint,'1.2.0')
        saved_trace=next(run.glob('*/segments/*/stdout.jsonl'))
        for mutant in ([e for e in events if e['type']!='auto_retry_start'],
                       [e for event in events for e in [event]*(2 if event['type']=='auto_retry_start' else 1)]):
            saved_trace.write_text(''.join(json.dumps(e)+'\n' for e in mutant))
            with self.assertRaisesRegex(RuntimeError,'retry evidence is inconsistent'):
                indexed.direct_retry_record(run,result,endpoint,'1.2.0')

    def test_direct_recovery_requires_usage_for_replacement_and_checks_the_token_cap(self):
        endpoint=indexed.lab.normalize_endpoint(dict(base_url='http://fixture.invalid/v1',model='test-model',
            context_window=32768,max_tokens=1024,api_key_env='SYNTHETIC_A_API_KEY',transient_retries=1))
        trace=self.root/'stdout.jsonl';settings_path=self.root/'settings.json'
        events=retry_trace()
        next(e for e in events if e['type']=='auto_retry_start')['maxAttempts']=1
        failed=next(e['message'] for e in events if e['type']=='message_end' and e['message'].get('stopReason')=='error')
        stopped=next(e['message'] for e in events if e['type']=='message_end' and e['message'].get('stopReason')=='stop')
        for release in indexed.pi_contract.TRANSIENT_RETRY_RELEASES:
            _,settings,_,_=indexed.pi_contract.model_configuration(endpoint,release)
            indexed.controls.atomic(settings_path,settings)
            for failed_tokens,tokens,error in ((0,13,None),(0,0,'outside a replaced request'),
                                              (0,128001,'stage token/turn'),(1,128000,'stage token/turn')):
                with self.subTest(release=release,failed_tokens=failed_tokens,tokens=tokens):
                    failed['usage'].update(input=failed_tokens,totalTokens=failed_tokens)
                    stopped['usage'].update(input=tokens,totalTokens=tokens)
                    trace.write_text(''.join(json.dumps(e)+'\n' for e in events))
                    evidence=indexed.analyze(trace,'test-model',[],0,release=release,provider_retries=1)
                    self.assertTrue(evidence['agent_invocation_verified'],evidence['errors'])
                    run=self.root/str(uuid.uuid4())
                    result=qualification_receipt(run,endpoint,trace,settings_path,evidence)
                    if error:
                        with self.assertRaisesRegex(RuntimeError,error):
                            indexed.direct_retry_record(run,result,endpoint,release)
                    else:
                        self.assertEqual(indexed.direct_retry_record(run,result,endpoint,release)['attempts'],1)

if __name__=='__main__':unittest.main()
