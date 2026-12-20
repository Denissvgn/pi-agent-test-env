"""Evidence counter and the run-directory glob sites, on fixture trees built in a temporary directory.

Nothing reads real campaign evidence and nothing contacts Docker, a model or a network.
"""
import copy,json,os,shutil,stat,subprocess,sys,tempfile,unittest,uuid
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'tools/qualification'),str(ROOT/'skill/scripts'),str(ROOT/'skill/runtime')]
import campaign_runs,parallel,pi_release,usage

RUN1=str(uuid.UUID(int=1));RUN2=str(uuid.UUID(int=2))
SEG1=str(uuid.UUID(int=11));SEG2=str(uuid.UUID(int=12));SEG3=str(uuid.UUID(int=13));SEG4=str(uuid.UUID(int=14))
EXPECTED_TOOLS={'bash':{'ok':1,'error':1},'read':{'ok':3,'error':0},'write':{'ok':4,'error':2}}


def segment(successful,failed,retries,longest):
    return {'segment_id':'x','process':{'exit_code':0},'evidence':{'successful_tools':successful,'failed_tools':failed,
            'provider_retries':{'allowed':0,'attempts':retries,'retried_errors':[]},'tool_repetition':{'longest_identical_run':longest,'limit':5}}}


def write(path,value):
    path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(value))


def build(root,latest=False):
    """Two runs under one experiment: four segments, three agent and one lookup."""
    runs=root/'batches'/'b1'/'experiment'/'runs'
    for name,stages in ((RUN1,{'s1':('agent',{SEG1:segment({'read':2,'bash':1},['bash'],1,3),SEG2:segment({'read':1},[],0,1)}),
                               's3':('lookup',{SEG4:segment({},[],0,1)})}),
                        (RUN2,{'s2':('agent',{SEG3:segment({'write':4},['write','write'],0,2)})})):
        run=runs/name;write(run/'result.json',{'run_id':name,'status':'PASS'})
        for stage,(kind,segments) in stages.items():
            write(run/'stages'/stage/'descriptor.json',{'kind':kind,'container':'c-'+name[-4:]+stage,'run_id':name,'attempt_id':name})
            for seg,body in segments.items():write(run/'stages'/stage/'segments'/(seg+'.json'),{**body,'run_id':name,'attempt_id':name})
    if latest:os.symlink(runs/RUN2,runs/'latest')
    # Three gateway receipts, one inside a run, one in an experiment root, one in a gate directory.
    write(runs/RUN1/'gateway-receipt.json',receipt('L1',5,4))
    write(root/'batches/b1/experiment/gateway-receipt.json',receipt('L2',2,2))
    write(root/'batches/b1/routing/gateway-receipt.json',receipt('L3',1,1))
    return root


def receipt(launch,forwarded,completed):
    return {'schema':1,'observed':{'launch_id':launch,'forwarded_requests':forwarded,'completed_requests':completed,'uncertain':False}}


class CounterTests(unittest.TestCase):
    def setUp(self):
        self.tmp=Path(tempfile.mkdtemp());self.addCleanup(shutil.rmtree,self.tmp,ignore_errors=True)

    def test_latest_alias_changes_no_count(self):
        with_link=usage.collect(build(self.tmp/'linked',latest=True))
        without=usage.collect(build(self.tmp/'plain'))
        self.assertEqual(with_link['latest_aliases_skipped'],1)
        self.assertEqual(without['gateway'],{'receipts':3,'forwarded_requests':8,'completed_requests':7,'duplicates':[]})
        self.assertEqual(without['latest_aliases_skipped'],0)
        for report in (with_link,without):report.pop('latest_aliases_skipped')
        self.assertEqual(with_link,without)
        self.assertEqual(without['runs_counted'],2);self.assertEqual(without['errors'],[])

    def test_json_output_prints_the_five_groups_for_the_fixture(self):
        root=build(self.tmp/'c',latest=True)
        result=subprocess.run([sys.executable,str(ROOT/'tools/qualification/usage.py'),'--root',str(root),'--format','json'],
                              capture_output=True,text=True,env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'},timeout=120)
        self.assertEqual(result.returncode,0,result.stderr)
        document=json.loads(result.stdout)
        self.assertEqual(document['tool_calls'],EXPECTED_TOOLS)
        self.assertEqual(document['provider_retries'],1)
        self.assertEqual(document['repeated_calls'],{'longest_run':3,'limit':5,'segments_analysed':4})
        self.assertEqual(document['gateway'],{'receipts':3,'forwarded_requests':8,'completed_requests':7,'duplicates':[]})
        self.assertEqual(document['segments_by_kind'],{'agent':3,'lookup':1})
        self.assertEqual(document['segments_without_evidence'],{'count':0,'by_kind':{},'paths':[]})

    def test_help_says_what_each_number_means(self):
        result=subprocess.run([sys.executable,str(ROOT/'tools/qualification/usage.py'),'--help'],capture_output=True,text=True,
                              env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'},timeout=120)
        self.assertEqual(result.returncode,0)
        for phrase in ('ok: Pi reported no error','error: Pi reported an error','provider_retries','longest_run','limit',
                       'receipts','forwarded_requests','completed_requests','duplicates','segments_without_evidence'):
            self.assertIn(phrase,result.stdout)

    def test_gateway_receipts_are_counted_once_by_launch_and_file(self):
        root=build(self.tmp/'receipts')
        (root/'batches/b2/copy').mkdir(parents=True)
        shutil.copy(root/'batches/b1/experiment/gateway-receipt.json',root/'batches/b2/copy/gateway-receipt.json')
        report=usage.collect(root)
        self.assertEqual(report['gateway']['receipts'],3);self.assertEqual(report['gateway']['forwarded_requests'],8)
        self.assertEqual([d['path'] for d in report['gateway']['duplicates']],[str(root/'batches/b2/copy/gateway-receipt.json')])
        self.assertEqual(report['errors'],[])
        self.assertEqual(usage.main(['--root',str(root)]),0)

    def test_gateway_receipt_with_a_different_count_for_one_launch_is_named(self):
        root=build(self.tmp/'conflict')
        write(root/'batches/b2/gateway-receipt.json',receipt('L2',9,9))
        report=usage.collect(root)
        self.assertTrue(any('different counts' in e['reason'] for e in report['errors']))
        self.assertEqual(usage.main(['--root',str(root)]),1)

    def test_malformed_or_incomplete_gateway_receipt_is_named(self):
        root=build(self.tmp/'badreceipt')
        (root/'batches/b2').mkdir(parents=True);(root/'batches/b2/gateway-receipt.json').write_text('{not json')
        write(root/'batches/b3/gateway-receipt.json',{'observed':{'launch_id':'L9','completed_requests':1}})
        report=usage.collect(root)
        reasons=[e['reason'] for e in report['errors']]
        self.assertTrue(any('unreadable record' in r for r in reasons))
        self.assertTrue(any('observed.forwarded_requests is missing' in r for r in reasons))
        self.assertEqual(report['gateway']['receipts'],3)
        self.assertEqual(usage.main(['--root',str(root)]),1)

    def test_linked_gateway_receipt_is_refused_and_named(self):
        root=build(self.tmp/'linkreceipt')
        (root/'batches/b2').mkdir(parents=True);os.symlink(root/'batches/b1/experiment/gateway-receipt.json',root/'batches/b2/gateway-receipt.json')
        report=usage.collect(root)
        self.assertTrue(any(e['reason']=='link refused' and e['path'].endswith('gateway-receipt.json') for e in report['errors']))
        self.assertEqual(report['gateway']['receipts'],3)

    def test_segment_without_evidence_is_reported_by_kind_and_is_not_an_error(self):
        root=build(self.tmp/'noevidence')
        path=root/'batches/b1/experiment/runs'/RUN1/'stages/s1/segments'/(SEG2+'.json')
        body=json.loads(path.read_text());del body['evidence'];write(path,body)
        report=usage.collect(root)
        self.assertEqual(report['errors'],[])
        self.assertEqual(report['segments_without_evidence'],{'count':1,'by_kind':{'agent':1},'paths':[str(path)]})
        self.assertEqual(report['repeated_calls']['segments_analysed'],3)
        self.assertEqual(report['segments_by_kind'],{'agent':3,'lookup':1})
        self.assertEqual(usage.main(['--root',str(root)]),0)

    def test_malformed_evidence_stays_an_error(self):
        root=build(self.tmp/'badevidence')
        path=root/'batches/b1/experiment/runs'/RUN1/'stages/s1/segments'/(SEG2+'.json')
        body=json.loads(path.read_text());body['evidence']='not an object';write(path,body)
        report=usage.collect(root)
        self.assertTrue(any('not an object' in e['reason'] for e in report['errors']))
        self.assertEqual(report['segments_without_evidence']['count'],0)
        self.assertEqual(usage.main(['--root',str(root)]),1)

    def test_read_only_root_is_read_and_left_unchanged(self):
        root=build(self.tmp/'ro',latest=True)
        def snapshot():return sorted((str(p),p.lstat().st_mtime_ns,p.is_symlink()) for p in root.rglob('*'))
        before=snapshot()
        for path in sorted(root.rglob('*'),reverse=True):
            if path.is_symlink():continue
            os.chmod(path,stat.S_IRUSR|stat.S_IXUSR if path.is_dir() else stat.S_IRUSR)
        os.chmod(root,stat.S_IRUSR|stat.S_IXUSR)
        self.addCleanup(lambda:[os.chmod(p,0o700) for p in [root,*root.rglob('*')] if p.is_dir() and not p.is_symlink()])
        try:
            report=usage.collect(root)
            self.assertEqual(report['errors'],[]);self.assertEqual(report['runs_counted'],2)
            self.assertEqual(snapshot(),before)
        finally:
            for path in [root,*root.rglob('*')]:
                if path.is_dir() and not path.is_symlink():os.chmod(path,0o700)

    def test_a_run_reached_by_a_second_path_is_counted_once_and_named(self):
        root=build(self.tmp/'copy')
        shutil.copytree(root/'batches/b1/experiment/runs'/RUN1,root/'batches/b2/experiment/runs'/RUN1,symlinks=True)
        report=usage.collect(root)
        self.assertEqual(report['runs_counted'],2)
        self.assertEqual([d['path'] for d in report['run_duplicates']],[str(root/'batches/b2/experiment/runs'/RUN1)])
        self.assertEqual(report['errors'],[])
        self.assertEqual(report['repeated_calls']['segments_analysed'],4)
        self.assertEqual(usage.main(['--root',str(root)]),0)

    def test_an_unsealed_copy_under_another_name_is_counted_once(self):
        root=build(self.tmp/'unsealed-copy')
        runs=root/'batches/b1/experiment/runs';other=str(uuid.UUID(int=255))
        shutil.copytree(runs/RUN1,runs/other);(runs/other/'result.json').unlink()
        report=usage.collect(root)
        self.assertEqual(report['runs_counted'],2)
        self.assertEqual(report['repeated_calls']['segments_analysed'],4)
        self.assertEqual([d['path'] for d in report['run_duplicates']],[str(runs/other)])
        self.assertEqual(report['errors'],[])
        self.assertEqual(usage.main(['--root',str(root)]),0)

    def test_linked_stage_and_linked_record_are_refused_and_named(self):
        root=build(self.tmp/'links')
        run=root/'batches/b1/experiment/runs'/RUN2
        shutil.rmtree(run/'stages');os.symlink(root/'batches/b1/experiment/runs'/RUN1/'stages',run/'stages')
        report=usage.collect(root)
        self.assertTrue(any(e['reason']=='link refused' and e['path'].endswith('stages') for e in report['errors']))
        self.assertEqual(report['runs_counted'],2)

    def test_unreadable_record_is_named_and_not_counted(self):
        root=build(self.tmp/'bad')
        (root/'batches/b1/experiment/runs'/RUN1/'stages/s1/segments'/(SEG2+'.json')).write_text('{not json')
        report=usage.collect(root)
        self.assertTrue(any(e['reason']=='unreadable record: JSONDecodeError' and e['path'].endswith(SEG2+'.json') for e in report['errors']))
        self.assertEqual(report['repeated_calls']['segments_analysed'],3)
        self.assertEqual(usage.main(['--root',str(root)]),1)

    def test_missing_provider_retry_count_is_named_not_zero(self):
        root=build(self.tmp/'retry')
        body=json.loads((root/'batches/b1/experiment/runs'/RUN1/'stages/s1/segments'/(SEG1+'.json')).read_text())
        del body['evidence']['provider_retries']
        write(root/'batches/b1/experiment/runs'/RUN1/'stages/s1/segments'/(SEG1+'.json'),body)
        report=usage.collect(root)
        self.assertTrue(any('provider_retries is missing' in e['reason'] for e in report['errors']))

    def test_invalid_latest_alias_is_named(self):
        root=build(self.tmp/'alias')
        runs=root/'batches/b1/experiment/runs'
        os.symlink(str(self.tmp/'elsewhere'),runs/'latest')
        report=usage.collect(root)
        self.assertTrue(any('Invalid latest run alias' in e['reason'] for e in report['errors']))

    def test_bad_command_line_exits_two(self):
        result=subprocess.run([sys.executable,str(ROOT/'tools/qualification/usage.py'),'--root',str(self.tmp/'absent')],
                              capture_output=True,text=True,env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'},timeout=120)
        self.assertEqual(result.returncode,2)


# Every field the counter reads: the record that holds it, its path in that record, a valid value, and
# every value of a JSON type that the field must refuse. null is allowed where the record may omit the field.
ANY=[None,True,-1,1.5,'text','',[],[1],{},{'a':1}]
FIELDS=[
    ('result.json','run_id',('run_id',),RUN1,[True,-1,1.5,'text','',[],[1],{},{'a':1}]),
    ('identity.json','run_id',('run_id',),RUN1,[True,-1,1.5,'text','',[],[1],{},{'a':1}]),
    ('descriptor.json','kind',('kind',),'agent',[True,-1,1.5,'',[],[1],{},{'a':1}]),
    ('descriptor.json','run_id',('run_id',),RUN1,[True,-1,1.5,'text','',[],[1],{},{'a':1}]),
    ('segment','run_id',('run_id',),RUN1,[True,-1,1.5,'text','',[],[1],{},{'a':1}]),
    ('segment','evidence',('evidence',),None,ANY),
    ('segment','successful_tools',('evidence','successful_tools'),{'read':2},[None,True,-1,1.5,'text','',[],[1],{'a':'x'},{'a':-1}]),
    ('segment','failed_tools',('evidence','failed_tools'),['bash'],[None,True,-1,1.5,'text','',{},{'a':1},[1],[None]]),
    ('segment','provider_retries',('evidence','provider_retries'),{'attempts':1,'retried_errors':[]},ANY),
    ('segment','attempts',('evidence','provider_retries','attempts'),1,ANY),
    ('segment','tool_repetition',('evidence','tool_repetition'),{'longest_identical_run':3,'limit':5},ANY),
    ('segment','longest_identical_run',('evidence','tool_repetition','longest_identical_run'),3,ANY),
    ('receipt','observed',('observed',),{'launch_id':'L2','forwarded_requests':2,'completed_requests':2},ANY),
    ('receipt','launch_id',('observed','launch_id'),'L2',[None,True,-1,1.5,'',[],[1],{},{'a':1}]),
    ('receipt','forwarded_requests',('observed','forwarded_requests'),2,ANY),
    ('receipt','completed_requests',('observed','completed_requests'),2,ANY),
]


def target_path(root,which):
    run=root/'batches/b1/experiment/runs'/RUN1
    return {'result.json':run/'result.json','identity.json':run/'identity.json',
            'descriptor.json':run/'stages/s1/descriptor.json','segment':run/'stages/s1/segments'/(SEG1+'.json'),
            'receipt':root/'batches/b1/experiment/gateway-receipt.json'}[which]


def set_nested(body,path,value):
    cursor=body
    for key in path[:-1]:cursor=cursor[key]
    cursor[path[-1]]=value


class TypedFieldTests(unittest.TestCase):
    """Every field the counter reads, with every JSON type it must refuse: named under its path, never a crash."""
    def setUp(self):
        self.tmp=Path(tempfile.mkdtemp());self.addCleanup(shutil.rmtree,self.tmp,ignore_errors=True)

    def test_every_field_accepts_its_valid_value(self):
        for which,label,path,valid,_ in FIELDS:
            with self.subTest(field=label,file=which):
                root=build(self.tmp/f'ok-{which}-{label}')
                target=target_path(root,which)
                if which=='identity.json':write(target,{'run_id':RUN1})
                if valid is not None:
                    body=json.loads(target.read_text());set_nested(body,path,valid);target.write_text(json.dumps(body))
                self.assertEqual(usage.collect(root)['errors'],[])

    def test_every_field_with_every_json_type_is_named_and_never_crashes(self):
        for which,label,path,valid,refused in FIELDS:
            for bad in refused:
                with self.subTest(field=label,file=which,value=repr(bad)):
                    root=build(self.tmp/f'bad-{which}-{label}-{abs(hash(repr(bad)))}')
                    target=target_path(root,which)
                    if which=='identity.json':write(target,{'run_id':RUN1})
                    body=json.loads(target.read_text())
                    set_nested(body,path,bad);target.write_text(json.dumps(body))
                    report=usage.collect(root)
                    named=[e for e in report['errors'] if e['path']==str(target)]
                    self.assertTrue(named,f'{label} = {bad!r} was not named under its path: {report["errors"]}')
                    self.assertEqual(usage.main(['--root',str(root)]),1)

    def test_a_truncated_record_is_named(self):
        root=build(self.tmp/'truncated')
        target=target_path(root,'segment');text=target.read_text();target.write_text(text[:len(text)//2])
        report=usage.collect(root)
        self.assertTrue(any(e['path']==str(target) and 'unreadable record' in e['reason'] for e in report['errors']))

    def test_a_very_deep_record_is_named_not_a_crash(self):
        root=build(self.tmp/'deep')
        target=target_path(root,'segment');target.write_text('['*200000+']'*200000)
        report=usage.collect(root)
        self.assertTrue(any(e['path']==str(target) and 'nested too deeply' in e['reason'] for e in report['errors']))

    def test_a_directory_that_cannot_be_listed_is_named_and_the_walk_goes_on(self):
        root=build(self.tmp/'unlistable')
        blocked=root/'batches/b1/experiment/runs'/RUN2/'stages/s2/segments'
        os.chmod(blocked,0)
        self.addCleanup(os.chmod,blocked,0o700)
        report=usage.collect(root)
        self.assertTrue(any(e['path']==str(blocked) and 'cannot be listed' in e['reason'] for e in report['errors']))
        self.assertEqual(report['runs_counted'],2)
        self.assertEqual(usage.main(['--root',str(root)]),1)

    def test_a_gateway_directory_that_cannot_be_listed_is_named(self):
        root=build(self.tmp/'unlistable-gateway')
        blocked=root/'batches/b1/routing'
        os.chmod(blocked,0)
        self.addCleanup(os.chmod,blocked,0o700)
        report=usage.collect(root)
        self.assertTrue(any(e['path']==str(blocked) and 'cannot be listed' in e['reason'] for e in report['errors']))
        self.assertEqual(report['gateway']['receipts'],2)

    def test_a_file_that_disappears_during_the_walk_is_named(self):
        root=build(self.tmp/'vanishing')
        target=target_path(root,'segment');real=usage.read_record
        def vanish(path):
            if Path(path)==target:target.unlink()
            return real(path)
        with patch.object(usage,'read_record',side_effect=vanish):
            report=usage.collect(root)
        self.assertTrue(any(e['path']==str(target) for e in report['errors']))

    def test_identities_that_disagree_inside_one_directory_are_named(self):
        root=build(self.tmp/'disagree')
        target=root/'batches/b1/experiment/runs'/RUN1/'identity.json';write(target,{'run_id':RUN2})
        report=usage.collect(root)
        self.assertTrue(any('disagree inside this directory' in e['reason'] for e in report['errors']))
        self.assertEqual(report['runs_counted'],2)


class VanishingEntryTests(unittest.TestCase):
    """The runner replaces the latest alias while a campaign runs; the enumeration decides on the entries as they are when checked."""
    def setUp(self):
        self.tmp=Path(tempfile.mkdtemp());self.addCleanup(shutil.rmtree,self.tmp,ignore_errors=True)
        self.root=build(self.tmp/'tree',latest=True);self.runs=self.root/'batches/b1/experiment/runs'

    def hooked(self,action):
        with patch.object(campaign_runs,'_between_listing_and_checks',side_effect=lambda directory:action(directory)):
            return campaign_runs.canonical_runs(self.runs)

    def test_latest_removed_while_listing_is_gone_not_an_invalid_run(self):
        def remove(directory):(directory/'latest').unlink()
        self.assertEqual([p.name for p in self.hooked(remove)],[RUN1,RUN2])

    def test_latest_removed_and_put_back_while_listing_is_a_run_alias_again(self):
        def replace(directory):
            (directory/'latest').unlink();os.symlink(directory/RUN2,directory/'latest')
        self.assertEqual([p.name for p in self.hooked(replace)],[RUN1,RUN2])

    def test_a_run_removed_while_listing_is_gone_not_an_invalid_run(self):
        def remove(directory):shutil.rmtree(directory/RUN1)
        self.assertEqual([p.name for p in self.hooked(remove)],[RUN2])

    def test_a_link_pointing_to_the_wrong_place_stays_refused(self):
        def misdirect(directory):
            (directory/'latest').unlink();os.symlink(self.tmp,directory/'latest')
        with self.assertRaisesRegex(RuntimeError,'Invalid latest run alias'):self.hooked(misdirect)

    def test_a_dangling_latest_is_refused(self):
        (self.runs/'latest').unlink();os.symlink(self.runs/str(uuid.UUID(int=999)),self.runs/'latest')
        with self.assertRaisesRegex(RuntimeError,'Invalid latest run alias'):campaign_runs.canonical_runs(self.runs)


class IdentityAndCampaignTests(unittest.TestCase):
    def setUp(self):
        self.tmp=Path(tempfile.mkdtemp());self.addCleanup(shutil.rmtree,self.tmp,ignore_errors=True)

    def test_a_run_that_declares_no_identity_is_named(self):
        root=build(self.tmp/'anonymous')
        runs=root/'batches/b1/experiment/runs';anon=runs/str(uuid.UUID(int=77))
        shutil.copytree(runs/RUN2,anon);(anon/'result.json').unlink()
        for path in list(anon.rglob('*.json')):
            body=json.loads(path.read_text());body.pop('run_id',None);body.pop('attempt_id',None);path.write_text(json.dumps(body))
        report=usage.collect(root)
        self.assertEqual(report['runs_without_identity'],[str(anon)])
        self.assertEqual(report['errors'],[])
        self.assertIn('run without identity',usage.text(report))

    def test_a_copy_with_different_numbers_is_an_error_and_not_a_duplicate(self):
        root=build(self.tmp/'different')
        runs=root/'batches/b1/experiment/runs';copy=root/'batches/b2/experiment/runs'/RUN1
        shutil.copytree(runs/RUN1,copy)
        path=copy/'stages/s1/segments'/(SEG1+'.json');body=json.loads(path.read_text());body['evidence']['successful_tools']['read']=50;path.write_text(json.dumps(body))
        report=usage.collect(root)
        self.assertEqual(report['run_duplicates'],[])
        self.assertTrue(any(e['path']==str(copy) and 'different counts' in e['reason'] for e in report['errors']))
        self.assertEqual(usage.main(['--root',str(root)]),1)

    def test_each_campaign_root_is_listed_and_the_numbers_are_their_sum(self):
        root=build(self.tmp/'campaigns')
        def campaign(folder,identifier):
            write(folder/'manifest.json',{'qualification_id':identifier});write(folder/'integrity.json',{})
        campaign(root,'11111111-1111-1111-1111-111111111111')
        self.assertEqual(usage.collect(root)['campaign_manifests'],[str(root/'manifest.json')])
        second=root/'second';campaign(second,'22222222-2222-2222-2222-222222222222')
        write(root/'elsewhere/manifest.json',{'qualification_id':'x'})
        report=usage.collect(root)
        self.assertEqual(report['campaign_manifests'],sorted([str(root/'manifest.json'),str(second/'manifest.json')]))
        self.assertIn('sum over all of them',usage.text(report))
        self.assertEqual(report['repeated_calls']['segments_analysed'],4)
        self.assertIn('every number is the sum over all of them',usage.__doc__)

class GlobSiteTests(unittest.TestCase):
    """Each former single-star glob matched the latest alias as a second run; the shared enumeration does not."""
    def setUp(self):
        self.tmp=Path(tempfile.mkdtemp());self.addCleanup(shutil.rmtree,self.tmp,ignore_errors=True)
        self.plain=build(self.tmp/'plain')/'batches/b1/experiment'
        self.linked=build(self.tmp/'linked',latest=True)/'batches/b1/experiment'

    def test_live_agents_counts_each_running_agent_once(self):
        def command(argv,timeout=30,required=True):
            return subprocess.CompletedProcess(argv,0,json.dumps([{'State':{'Running':True}}]),'')
        with patch.object(parallel,'command',side_effect=command):
            plain=parallel.live_agents(self.plain);linked=parallel.live_agents(self.linked)
        self.assertEqual(len(plain),2);self.assertEqual(len(linked),2)
        # The former glob read the alias as a second run: the aliased agent stage was listed twice.
        former=[p for p in (self.linked/'runs').glob('*/stages/*/descriptor.json') if json.loads(p.read_text())['kind']=='agent']
        self.assertEqual(len(former),len(linked)+1)

    def test_a_refused_run_inventory_is_observed_by_the_monitor_and_still_fails_the_batch(self):
        (self.plain/'runs'/'not-a-run').mkdir()
        observed={}
        with patch.object(parallel,'command',side_effect=AssertionError('no docker in a fixture')):
            self.assertEqual(parallel.live_agents_observed(self.plain,observed),[])
        self.assertIn('Invalid canonical run directory',observed['inventory_refused'])
        with self.assertRaises(RuntimeError):parallel.count_segments(self.plain)

    def batch_after_refused_inventory(self,root):
        class Authority:
            store=self.tmp/'store';config={}
            def snapshot(self):return {'effects':[],'requests':[]}
        refused={'exit_code':0,'observation':{'inventory_refused':'Invalid latest run alias'}}
        batch={'id':'b1','kind':'coding','real_model':True,'release':'1.5.2','cells':1}
        with patch.object(parallel,'invoke',return_value=refused),\
             patch.object(parallel.experiments,'verify',side_effect=RuntimeError('reached the batch end')):
            return parallel.run_batch(self.tmp/'root',batch,{},Authority(),definition_builder=lambda *a:(self.tmp/'folder',root))

    def test_a_momentary_refusal_does_not_fail_the_batch(self):
        # The fresh look at the same tree finds no refusal: the batch goes on to its end.
        with self.assertRaisesRegex(RuntimeError,'reached the batch end'):
            self.batch_after_refused_inventory(self.plain)

    def test_a_lasting_refusal_fails_the_batch_at_its_end(self):
        (self.plain/'runs'/'not-a-run').mkdir()
        with self.assertRaisesRegex(RuntimeError,'Run inventory refused during the batch: Invalid canonical run directory'):
            self.batch_after_refused_inventory(self.plain)

    def test_the_helper_returns_momentary_refusals_and_raises_only_for_a_lasting_one(self):
        self.assertEqual(parallel.inventory_after_run(self.plain,{}),[])
        self.assertEqual(parallel.inventory_after_run(self.plain,{'inventory_refused':'seen'}),['seen'])
        (self.plain/'runs'/'not-a-run').mkdir()
        with self.assertRaises(RuntimeError):parallel.inventory_after_run(self.plain,{'inventory_refused':'seen'})

    def test_sealed_primaries_resume_check_lists_each_run_once(self):
        self.assertEqual(len(parallel.sealed_results(self.plain)),2)
        self.assertEqual([p.relative_to(self.linked.parent) for p in parallel.sealed_results(self.linked)],
                         [p.relative_to(self.plain.parent) for p in parallel.sealed_results(self.plain)])
        self.assertEqual(len(list((self.linked/'runs').glob('*/result.json'))),3,'the former glob matched the latest alias too')

    def test_crash_oracle_session_list_is_unchanged_by_the_alias(self):
        for exp in (self.plain,self.linked):
            for run in [p for p in (exp/'runs').iterdir() if p.is_dir()]:
                write(run/'children/c/sessions/s.jsonl',{'type':'session'})
        self.assertEqual(len(pi_release.persisted_sessions(self.plain.parent)),2)
        self.assertEqual(len(pi_release.persisted_sessions(self.linked.parent)),2)
        self.assertEqual(len(list((self.linked/'runs').glob('*/children/**/sessions/*.jsonl'))),3)
        self.assertEqual(len(list((self.linked/'runs').glob('*/children/**/sessions/*.jsonl'))),len(pi_release.persisted_sessions(self.linked.parent))+1)


if __name__=='__main__':
    unittest.main()
