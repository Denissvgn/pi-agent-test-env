#!/usr/bin/env python3
"""Frozen indexed ARM64 campaign: offline intent, infrastructure, A, cleanup, B.

No native action occurs during freeze. Collection is a separate explicit command;
failed or begun campaigns cannot repeat. All operator data is private and keys
live solely in a disposable owner-only namespace outside projects/evidence.
"""
import argparse,copy,hashlib,json,os,secrets,shutil,sys,tempfile,time,uuid
from pathlib import Path
HERE=Path(__file__).resolve().parent;REPO=HERE.parents[1];SKILL=REPO/'skill'
sys.path[:0]=[str(SKILL/'scripts'),str(SKILL/'runtime'),str(HERE)]
import application_credentials,experiments,fixtures,indexed_contract,indexed_experiments
import inference_catalog,parallel as predecessor,pi_contract,pi_lab as lab,pi_release,provenance,registry_lanes
import release_contracts,resources,secret_store,service,stage_control as controls
from evidence import analyze
from tool_repetition import REPEATED_TOOL_CALL_LIMIT

WORKER=predecessor.WORKER
CONCURRENCY={**copy.deepcopy(predecessor.CONCURRENCY),'scheduler':'parallel-trials-v2','host_generation':2}
# Scripted cells of the repeated-tool-call guard and of direct-endpoint transient retries. Each but the
# last is one direct run against a mode of service.py; an indexed profile carrying the field launches nothing.
GUARD_CELLS=('repeated-tool-call','changing-results','retry-recovered','retry-exhausted','indexed-retries-refused')
RETRY_CELLS=('retry-recovered','retry-exhausted')
DIRECT_MODEL_LANES=('legacy-saved','legacy-explicit','legacy-serial')
LEGACY_LANES=(*DIRECT_MODEL_LANES,'legacy-parallel')
SERVICE_MODES={'repeated-tool-call':'repeated-tool-call','changing-results':'changing-results',
               'retry-recovered':'drop-first-stream','retry-exhausted':'drop-two-streams'}


def selected_releases(value=None):
    """Reviewed Pi releases to qualify: the newest by default, 'all' for every one."""
    return pi_release.selected_releases(value)


def manifest_releases(manifest):return pi_release.frozen_releases(manifest)


def admission_targets(manifest):
    """Admission oracle target of each selected release."""
    return [{'id':'admission-'+release,'release':release} for release in manifest_releases(manifest)]


def admit_selected_releases(root,manifest):
    for target in admission_targets(manifest):admission_oracles(root,target,manifest)


def browser_gates(manifest):
    """Sandboxed DOM gate label and browser image of each selected release."""
    return [('dom-'+release,manifest['images']['browser-'+release]['id']) for release in manifest_releases(manifest)]


def guard_cells(release):
    """The guard and retry cells of one release; a Pi release without reviewed retries has no retry runs."""
    return [kind for kind in GUARD_CELLS if kind not in RETRY_CELLS or release in pi_contract.TRANSIENT_RETRY_RELEASES]


def direct_retry_policy(rows):
    batches = {
        row['id']: {
            'per_cell': int(row['release'] in pi_contract.TRANSIENT_RETRY_RELEASES),
            'cells': row['cells'],
        }
        for row in rows if row['real_model'] and row['lane'] in DIRECT_MODEL_LANES
    }
    return {
        'batches': batches,
        'additional_requests_ceiling': sum(row['per_cell'] * row['cells'] for row in batches.values()),
        'preflight_retries': 0,
        'sdk_retries': 0,
        'base_delay_ms': pi_contract.TRANSIENT_RETRY_BASE_DELAY_MS,
    }


def matrix(releases=None):
    rows=[];releases=selected_releases(releases)
    for release in releases:
        for lane,cells,stages in (('indexed-single',6,1),('indexed-serial',6,1),('legacy-saved',3,1),('legacy-explicit',3,1),('legacy-serial',6,1),('legacy-parallel',6,1),('standalone-roles',6,2),('serial-roles',6,2)):
            rows.append({'id':'a-'+release+'-'+lane,'collection':'A','release':release,'lane':lane,'kind':'coding' if stages==2 else 'smoke',
                'cells':cells,'segments_ceiling':cells*stages,'real_model':True,'repetitions':3})
    for release in releases:
        for lane,kind,cells,stages in (('coding','coding',6,2),('lookup-builtin','lookup',6,1),('lookup-fixture','lookup',6,1),('credentials','credentials',12,3),('browser','browser',6,1)):
            rows.append({'id':'b-'+release+'-'+lane,'collection':'B','release':release,'lane':lane,'kind':kind,
                'cells':cells,'segments_ceiling':cells*stages,'real_model':True,'repetitions':3})
        for kind in predecessor.FAULTS:
            rows.append({'id':'b-'+release+'-'+kind,'collection':'B','release':release,'lane':kind,'kind':kind,
                'cells':4,'segments_ceiling':8 if kind=='recovery' else 4,'real_model':False,'repetitions':1})
        for kind in guard_cells(release):
            rows.append({'id':'b-'+release+'-'+kind,'collection':'B','release':release,'lane':kind,'kind':kind,
                'cells':1,'segments_ceiling':0 if kind=='indexed-retries-refused' else 1,'real_model':False,'repetitions':1})
    return rows


class CeilingRefused(ValueError):
    """The selected releases would exceed the planning hard launch ceiling; freeze refuses them before writing anything."""


def launch_derivation(rows=None):
    """Count every potential started cell, continuation, helper and preflight.

    Per trial: image probe + boundary + initial preflight + scorer;
    browser adds a browser gate. Every additional role has a preflight. Fault
    continuations are counted from the full segment ceiling, including halted
    cells that normally stay pending. Serial indexed trials own one helper/network;
    parallel batches share a helper. Every experiment execution also has a
    parent image-admission probe before its trial loop. A guard or retry cell is
    one direct run, and collection B starts one scripted service for those runs.
    """
    count=len({row['release'] for row in rows or matrix()})
    infrastructure={'image_admission':2*count,'dom_image_probes':count,'dom_workers':count,'overlap_fifo_workers':3,'cancel_workers':2,'owner_loss_workers':2,'registry_lane_workers':2,'routing_authority':1,'routing_broker':1}
    scripted=1 if any(row['lane'] in SERVICE_MODES for row in rows or matrix()) else 0
    totals={'infrastructure':{'containers':sum(infrastructure.values()),'networks':0},'A':{'containers':1,'networks':0},'B':{'containers':1+scripted,'networks':0}}
    details=[]
    for row in rows or matrix():
        if row['lane']=='admission':details.append({'id':row['id'],'containers':0,'networks':0});continue
        if row['lane'] in GUARD_CELLS:
            containers=row['cells']*4+row['segments_ceiling'] if row['lane'] in SERVICE_MODES else 0
            totals[row['collection']]['containers']+=containers
            details.append({'id':row['id'],'containers':containers,'networks':0,'broker_mode':'legacy-direct'});continue
        stages=3 if row['kind']=='credentials' else 2 if row['kind']=='coding' else 1
        parallel=row['collection']=='B' or row['lane']=='legacy-parallel'
        indexed=row['lane'] not in LEGACY_LANES
        # Discovery/boundary explicitly add one setup stage per cell.
        setup=1 if row['kind'] in ('discovery','boundary') else 0
        containers=row['cells']*(4+setup+(stages-1)+(1 if row['kind']=='browser' else 0))+row['segments_ceiling']
        if parallel:containers+=2 # parent image probe and one broker
        else:
            if indexed:containers+=row['cells']
            # Serial experiment execution also admits the image once before
            # reserving trials; direct standalone invocations do not.
            if row['lane'] not in ('indexed-single','legacy-saved','legacy-explicit','standalone-roles'):containers+=1
        if row['kind']=='crash':containers+=2 # independently admitted resume probe/broker
        networks=row['cells'] if indexed or parallel else 0
        totals[row['collection']]['containers']+=containers;totals[row['collection']]['networks']+=networks
        details.append({'id':row['id'],'containers':containers,'networks':networks,'broker_mode':'shared-multiroute' if parallel else 'immutable-per-trial' if indexed else 'legacy-direct'})
    for phase in ('infrastructure','A','B'):totals[phase]['segments']=0 if phase=='infrastructure' else sum(r['segments_ceiling'] for r in rows or matrix() if r['collection']==phase)
    totals['whole']={k:sum(v[k] for v in totals.values()) for k in ('containers','networks','segments')}
    if totals['whole']['containers']>1600 or totals['whole']['networks']>256:raise CeilingRefused('Planning hard launch ceiling exceeded: the selected releases need more launches than the campaign allows; select one or two reviewed releases with --release (one or two fit)')
    return {**totals,'infrastructure_paths':infrastructure,'batches':details}


def campaign_counts(rows):
    """Cells, segment ceilings/expectations and coding pipelines for exactly these rows."""
    real=[r for r in rows if r['real_model']];scripted=[r for r in rows if not r['real_model']]
    expected_real=sum(r['segments_ceiling'] for r in real)
    expected_scripted=sum(r['segments_ceiling'] if r['lane'] in GUARD_CELLS else predecessor.expected_fault_segments(r['lane']) for r in scripted)
    return {'planned_cells':sum(r['cells'] for r in rows),'segments_ceiling':sum(r['segments_ceiling'] for r in rows),
            'expected_segments':expected_real+expected_scripted,'expected_real_segments':expected_real,
            'expected_scripted_segments':expected_scripted,
            'coding_pipelines':sum(r['cells'] for r in rows if r['kind']=='coding')}


def store_inventory(path):
    result={}
    for file in Path(path).glob('*'):
        info=file.lstat()
        result[file.name]={name:getattr(info,'st_'+name) for name in ('mode','uid','gid','size','mtime_ns','ctime_ns','nlink','dev','ino')}
    return result


def original_inventory(manifest):return store_inventory(manifest['original_store_path'])


def positive_usage(record):
    total=record.get('measurement',{}).get('usage',{}).get('categories',{}).get('total',{}).get('reported')
    if type(total) is not int or total<=0:raise RuntimeError('Required provider usage is missing or placeholder')
    for agent in record.get('agents',[]):
        process=agent['process']
        positive_stage_limits(process.get('stage_reported_tokens'),process.get('stage_turns'))


def positive_stage_limits(tokens,turns):
    if type(tokens) is not int or not 0<tokens<=128000 or type(turns) is not int or not 0<turns<=12:
        raise RuntimeError('Frozen positive stage token/turn limits unverified')


def dedicated_lease(lock_file,root):
    """Validate an explicit fresh campaign lease; None keeps the shared host lease.

    A dedicated lease starts an empty adjacent registry. It never reads, resolves
    or bypasses retained ownership in the shared registry, which stays blocked for
    ordinary runs until its own recovery gates pass.
    """
    if lock_file is None:return None
    path=Path(lock_file)
    if not path.is_absolute():raise ValueError('Dedicated campaign lease must be an absolute path')
    if str(path)==lab.host_lock_file():raise ValueError('Dedicated campaign lease must differ from the shared host lease')
    if path.resolve().is_relative_to(root):raise ValueError('Dedicated campaign lease must be outside the qualification root')
    registry=Path(str(path)+'.registry')
    if any(p.exists() or p.is_symlink() for p in (path,registry)):raise ValueError('Dedicated campaign lease and registry must not exist yet')
    return str(path)


def freeze(root,profiles_file,images_file,session,lock_file=None,releases=None):
    root=Path(root).resolve()
    if root.exists():raise ValueError('Fresh qualification root required')
    lease=dedicated_lease(lock_file,root);releases=selected_releases(releases)
    raw=experiments.read_json(profiles_file);indexed_contract.fields(raw,('a','b','scope','deployment_limits'))
    configurations={name:indexed_contract.configuration(raw[name],lab.normalize_endpoint) for name in ('a','b')}
    if configurations['a']['credential'].get('name')==configurations['b']['credential'].get('name') and configurations['a']['credential']!=configurations['b']['credential']:
        raise indexed_contract.IndexedError('selection-conflict')
    images=experiments.read_json(images_file)
    selected={}
    for release in releases:
        for kind in ('core','browser'):
            name=kind+'-'+release;entry=images[name]
            if entry.get('platform')!='linux/arm64' or not isinstance(entry.get('id'),str) or not __import__('re').fullmatch('sha256:[a-f0-9]{64}',entry['id']):raise ValueError('Recorded native ARM64 image identity required')
            selected[name]={'id':entry['id'],'platform':'linux/arm64'}
    rows=matrix(releases);counts=campaign_counts(rows);launches=launch_derivation(rows);identity=str(uuid.uuid4());root.mkdir(mode=0o700,parents=True)
    private=Path(tempfile.mkdtemp(prefix='pi-indexed-qualification-')).resolve();store=private/'store';store.mkdir(mode=0o700)
    catalog=inference_catalog.Catalog(lab.normalize_endpoint,private/'catalog',store)
    original=inference_catalog.Catalog(lab.normalize_endpoint,private/'source-catalog')
    try:
        bindings={}
        for name,configuration in configurations.items():
            source=configuration['credential'];key=original._secret(configuration)
            if source['source']=='none':raise ValueError('Native credential-profile campaign requires explicit real sources')
            secret_store.write_secret(source['name'],key,store)
            canonical={**configuration,'endpoint':{k:v for k,v in configuration['endpoint'].items() if k!='api_key_env'},'credential':{'source':'store','name':source['name']}}
            catalog.register(name,canonical);catalog.confirm(name,session);bindings[name]=catalog.freeze(name,session)
        manifest={'schema':1,'qualification_id':identity,'source':pi_release.source_identity(),'images':selected,'releases':list(releases),'session':session,'lock_file':lease,
            'private_root':str(private),'catalog':str(catalog.root),'store':str(store),'profiles':bindings,
            'scope':raw['scope'],'deployment_limits':raw['deployment_limits'],'worker_resources':WORKER,'concurrency':CONCURRENCY,
            'batches':rows,**{k:v for k,v in counts.items() if k!='coding_pipelines'},
            'launch_derivation':launches,'docker_launches_ceiling':launches['whole']['containers'],
            'direct_provider_retries':direct_retry_policy(rows),
            'registry_capacity':{'committed_records_limit':predecessor.ownership_registry.MAX_RECORDS,
                'transient_records_limit':predecessor.ownership_registry.MAX_TRANSIENT_RECORDS,
                'new_records_ceiling':sum(launches['whole'][key] for key in ('containers','networks'))},
            'registry_lanes':registry_lanes.planned(lease),
            'infrastructure_seconds_ceiling':1200,'infrastructure_active_seconds':960,'A_seconds':10800,'B_seconds':14400,
            'cleanup_seconds_ceiling':240,'whole_seconds':26880,'automatic_retries':0,
            'standalone_invocation_seconds':1800,'batch_invocation_seconds':3600,'resume_invocation_seconds':240,
            'live_health_http_ceiling':8,'scripted_direct_http_ceiling':64,'coding_max_total_tokens':128000,'other_positive_max_total_tokens':128000,
            'original_store_path':str(secret_store.default_store()),
            'original_store_inventory':store_inventory(secret_store.default_store()),
            'cell_oracles':[{'id':str(uuid.uuid5(uuid.UUID(identity),row['id']+':'+str(i))),'batch':row['id'],'ordinal':i,'expected':'positive' if row['real_model'] else 'negative','status':'planned'} for row in rows for i in range(row['cells'])]}
        controls.atomic(root/'worker.json',WORKER,0o444);controls.atomic(root/'manifest.json',manifest,0o444)
        controls.atomic(root/'integrity.json',{'manifest_sha256':hashlib.sha256((root/'manifest.json').read_bytes()).hexdigest(),'worker_sha256':hashlib.sha256((root/'worker.json').read_bytes()).hexdigest()})
        controls.atomic(root/'state.json',{'phase':'frozen','attempted_batches':[],'batches':[],'segments':0,'remaining_not_run':[r['id'] for r in rows]})
        return {'qualification':str(root),'releases':list(releases),'planned_cells':counts['planned_cells'],'segments_ceiling':counts['segments_ceiling'],'launches':launches['whole'],'registry_lanes':manifest['registry_lanes'],'source':manifest['source']['runner'],'scope':raw['scope'],
                'direct_retry_requests_ceiling':manifest['direct_provider_retries']['additional_requests_ceiling']}
    except BaseException:
        shutil.rmtree(private);raise


def verify(root):
    root=Path(root).resolve();manifest=experiments.read_json(root/'manifest.json');integrity=experiments.read_json(root/'integrity.json')
    if integrity['manifest_sha256']!=hashlib.sha256((root/'manifest.json').read_bytes()).hexdigest() or integrity['worker_sha256']!=hashlib.sha256((root/'worker.json').read_bytes()).hexdigest():raise ValueError('Frozen intent changed')
    state=experiments.read_json(root/'state.json')
    if 'approved_manifest_sha256' in state and state['approved_manifest_sha256']!=integrity['manifest_sha256']:
        raise ValueError('Campaign manifest differs from its approval')
    rows=matrix(manifest_releases(manifest))
    launches=launch_derivation(rows)
    if manifest['source']!=pi_release.source_identity() or manifest['batches']!=rows or manifest['launch_derivation']!=launches:raise ValueError('Frozen source or matrix changed')
    if (type(manifest.get('automatic_retries')) is not int or manifest['automatic_retries']!=0
            or provenance.digest(manifest.get('direct_provider_retries'))!=provenance.digest(direct_retry_policy(rows))):
        raise ValueError('Frozen retry policy changed')
    expected_capacity={'committed_records_limit':predecessor.ownership_registry.MAX_RECORDS,
        'transient_records_limit':predecessor.ownership_registry.MAX_TRANSIENT_RECORDS,
        'new_records_ceiling':sum(launches['whole'][key] for key in ('containers','networks'))}
    if manifest.get('registry_capacity')!=expected_capacity:raise ValueError('Frozen registry capacity changed')
    if manifest.get('registry_lanes')!=registry_lanes.planned(manifest.get('lock_file')):raise ValueError('Frozen registry lanes changed')
    if original_inventory(manifest)!=manifest['original_store_inventory']:raise ValueError('Operator credential store changed')
    if manifest['worker_resources']!=WORKER or manifest['concurrency']!=CONCURRENCY:raise ValueError('Frozen limits changed')
    # Select exactly the frozen lease in-process; an ambient override cannot redirect it.
    if manifest.get('lock_file'):os.environ['PI_LAB_LOCK_FILE']=manifest['lock_file']
    else:os.environ.pop('PI_LAB_LOCK_FILE',None)
    return root,manifest,state


def helper(workers,scripted=False):
    value={'contract':indexed_contract.EXECUTION,'host_generation':2,'max_workers':workers,'aggregate':CONCURRENCY['aggregate'],'gateway':copy.deepcopy(CONCURRENCY['gateway'])}
    if scripted:value['gateway'].update(queue_wait_seconds=10,request_timeout_seconds=30)
    return value


def direct_endpoint(manifest,batch):
    entry = manifest['direct_provider_retries']['batches'][batch['id']]
    chosen = 'b' if batch['lane']=='legacy-explicit' else 'a'
    endpoint = copy.deepcopy(manifest['profiles'][chosen]['configuration']['endpoint'])
    if entry['per_cell']:
        endpoint['transient_retries'] = entry['per_cell']
    return endpoint


def builder(root,batch,manifest,authority):
    lane=batch['lane'];parallel=batch['collection']=='B' or lane=='legacy-parallel'
    indexed=lane not in LEGACY_LANES
    catalog=inference_catalog.Catalog(lab.normalize_endpoint,manifest['catalog'],manifest['store'])
    if not batch['real_model']:
        endpoint={'base_url':authority.child+'/v1','host_base_url':authority.host+'/v1','model':'qualification-diagnostic','context_window':32768,'max_tokens':1024,'reasoning':False}
        for name in ('fault-a','fault-b'):
            key=authority.inference if name=='fault-a' else authority.second_inference
            secret_store.write_secret(name.upper().replace('-','_')+'_API_KEY',key,catalog.store)
            configuration={'api':indexed_contract.API,'adapter_contract':indexed_contract.ADAPTER,'endpoint':endpoint,'credential':{'source':'store','name':name.upper().replace('-','_')+'_API_KEY'},'capacity_group':'scripted-shared','request_limits':{'queue_wait_seconds':10,'request_timeout_seconds':30}}
            old=next((e for e in catalog.list()['entries'] if e['id']==name),None)
            catalog.register(name,configuration,old['revision'] if old else None);catalog.confirm(name,manifest['session'])
    ids=('a','b') if batch['real_model'] else ('fault-a','fault-b')
    def transform(value,folder):
        value['budgets'].update(timeout_seconds=600,max_turns=12,max_total_tokens=128000) if batch['real_model'] else None
        value['schema']=3 if indexed else 2 if parallel else 1
        if indexed:
            value.update(mode='parallel' if parallel else 'serial',indexed_execution=helper(2 if parallel else 1,not batch['real_model']))
            if parallel:value['concurrency'].update(scheduler=indexed_contract.SCHEDULER,host_generation=2)
            else:value.pop('concurrency')
        elif not parallel:value.pop('concurrency')
        if lane=='lookup-builtin':
            for variant in value['variants']:variant.pop('agent_profile',None)
        elif lane=='lookup-fixture':
            profile=value['variants'][1]['agent_profile']
            for variant in value['variants']:variant['agent_profile']=profile
        for number,variant in enumerate(value['variants']):
            variant.pop('prompt_suffix',None)
            chosen=ids[number]
            if indexed:
                maps={}
                for case in value['cases']:
                    plan=experiments.read_json(case['plan']);names=[t['name'] for t in plan['agents']]
                    mapping={name:ids[(number+i)%2] for i,name in enumerate(names)} if len(names)>1 else {names[0]:chosen}
                    maps[case['name']]=mapping
                    if len(names)>1:plan.update(schema=2,inference_bindings='external');controls.atomic(Path(case['plan']),plan)
                if len(next(iter(maps.values())))>1:variant['inference_bindings']=maps
                else:variant['inference_env']=chosen
            else:
                endpoint=(direct_endpoint(manifest,batch) if lane in DIRECT_MODEL_LANES
                          else catalog.select('a')['configuration']['endpoint'])
                path=folder/('legacy-'+str(number)+'.json');controls.atomic(path,endpoint);variant['endpoint']=str(path)
        if batch['cells']==3:value['variants']=value['variants'][:1]
        return value
    direct=lane in ('indexed-single','legacy-saved','legacy-explicit','standalone-roles')
    def prepared(folder):
        if direct:
            target=folder/'standalone';target.mkdir()
            controls.atomic(target/'definition.json',experiments.read_json(folder/'definition.json'),0o444)
            return {'planned':batch['cells'],'experiment':str(target)}
        return experiments.prepare(folder/'definition.json',folder/'experiment',lab,session=manifest['session'],catalog=catalog) if indexed else experiments.prepare(folder/'definition.json',folder/'experiment',lab)
    return predecessor.definition(root,batch,manifest,authority,transform,prepared)


def run_standalone(root,batch,manifest,authority,deadline):
    folder,frozen=builder(root,batch,manifest,authority);definition=experiments.read_json(frozen/'definition.json')
    catalog=inference_catalog.Catalog(lab.normalize_endpoint,manifest['catalog'],manifest['store']);results=[]
    import lab_env
    for variant in definition['variants']:
        for repetition in range(3):
            if time.monotonic()>=deadline:raise TimeoutError('Collection A deadline')
            case=definition['cases'][0];plan=lab.validate_plan(experiments.read_json(case['plan']),Path(case['plan']).parent,external_bindings=True)
            for task in plan['agents']:task.update(definition['budgets'])
            inline=copy.deepcopy(plan)
            if batch['lane']=='standalone-roles':inline.update(schema=2,inference_bindings=variant['inference_bindings'][case['name']])
            label=batch['id']+'-'+variant['name']+'-'+str(repetition)
            planpath=folder/(label+'.plan.json');controls.atomic(planpath,inline,0o444)
            argv=['run','--image',definition['execution']['image'],'--platform','linux/arm64','--resources',str(root/'worker.json'),
                '--project',case['project'],'--plan',str(planpath),'--results-dir',str(folder/'standalone-runs'/label/'runs'),
                '--secrets-dir',manifest['store'],'--session',manifest['session']]
            if batch['lane']=='indexed-single':argv+=['--inference-env',variant['inference_env'],'--catalog-dir',manifest['catalog']]
            elif batch['lane']=='standalone-roles':argv+=['--catalog-dir',manifest['catalog']]
            elif batch['lane']=='legacy-explicit':argv+=['--endpoint',variant['endpoint']]
            else:
                # Only the disposable legacy namespace is mutated. Preserve the
                # operator default and prove indexed catalog mutations cannot reroute it.
                endpoint=experiments.read_json(variant['endpoint']);lab_env.save_environment(endpoint)
                lab_env.confirm_session(manifest['session'],lab_env.fingerprint_of(endpoint))
            invoked=predecessor.invoke(root,label,argv,min(1800,deadline-time.monotonic()),qualification_environment(root,manifest,'A'))
            run,result=pi_release.run_result(folder/'standalone-runs'/label)
            if invoked['exit_code']!=0 or result['status']!='PASS' or result.get('invocation',{}).get('status')!='verified':raise RuntimeError('Standalone positive invocation failed')
            if result['protected_inputs']['status']!='unchanged' or result['task_result']['status']!='pass':raise RuntimeError('Standalone independent oracle failed')
            if batch['id'] in manifest['direct_provider_retries']['batches']:
                direct_retry_record(run,result,direct_endpoint(manifest,batch),batch['release'])
            else:
                positive_usage(result)
            count=len(list((run/'stages').glob('*/segments/*.json')))
            expected=2 if batch['lane']=='standalone-roles' else 1
            if count!=expected or len(result['agents'])!=expected:raise RuntimeError('Standalone segment accounting mismatch')
            for number,agent in enumerate(result['agents']):
                if batch['lane'].startswith(('indexed','standalone')):
                    name=inline['agents'][number]['name'];identifier=variant.get('inference_env') or inline['inference_bindings'][name]
                    binding=catalog.freeze(identifier,manifest['session'])
                    import indexed_reporting
                    if agent.get('inference_binding')!=indexed_reporting.identity(binding):raise RuntimeError('Standalone binding mismatch')
            if list((run/'stages').glob('*/application-credentials.json')):pi_release.sensitive_clean(run,authority.issued)
            results.append({'status':result['status'],'segments':count,'run':str(run)})
    if len(results)!=batch['cells']:raise RuntimeError('Standalone fixed matrix incomplete')
    return {'id':batch['id'],'passed':True,'real_model':True,'planned':batch['cells'],'attempted':len(results),'segments':sum(x['segments'] for x in results),'statuses':[x['status'] for x in results]}


def qualification_environment(root,manifest,phase):
    private=Path(manifest['private_root']);env=pi_release.checker_env({'PI_LAB_CONFIG_DIR':str(private/'legacy-config'),
        'PI_LAB_STATE_DIR':str(private/'legacy-state'),'PI_LAB_SECRETS_DIR':manifest['store'],'PI_LAB_CATALOG_DIR':manifest['catalog'],
        'PI_INDEXED_QUALIFICATION_ROOT':str(root),'PI_INDEXED_QUALIFICATION_PHASE':phase})
    env['PATH']=str(private/'bin')+os.pathsep+os.environ['PATH']
    if manifest.get('lock_file'):env['PI_LAB_LOCK_FILE']=manifest['lock_file']
    else:env.pop('PI_LAB_LOCK_FILE',None)
    return env


def enter_phase(root,manifest,phase,seconds,first=False):
    now=time.monotonic();path=root/'budget.json'
    if first:
        real=shutil.which('docker')
        if not real:raise ValueError('Docker CLI unavailable')
        value={'whole_deadline':now+manifest['whole_seconds'],'docker':real,'counts':{p:{'containers':0,'networks':0,'segments':0} for p in ('infrastructure','A','B')}}
        private=Path(manifest['private_root']);(private/'bin').mkdir()
        shim=private/'bin/docker';shim.write_text('#!'+sys.executable+'\nimport sys\nsys.path.insert(0,'+repr(str(HERE))+')\nimport indexed_budget\nsys.exit(indexed_budget.main())\n');shim.chmod(0o700)
    else:value=experiments.read_json(path)
    value.update(cleanup=False,phase=phase,phase_deadline=min(now+seconds,value['whole_deadline']))
    controls.atomic(path,value)
    os.environ.update(qualification_environment(root,manifest,phase))


def verify_cleanup(root,manifest,authority):
    started=time.monotonic()
    with resources.admission_lock(lab.default_lock_file(),min(120,manifest['cleanup_seconds_ceiling'])) as registry:
        registry.command=lambda argv:predecessor.command(argv,required=False)
        registry.close()
    # Compaction moves released records into the archive; they stay owned and are checked like the others.
    records={r['launch_id']:r for r in [*registry_lanes.archived_records(lab.default_lock_file()+'.registry'),*predecessor.registry_records()]}
    registry_lanes.require_known(root,records)
    baseline=set(experiments.read_json(root/'registry-baseline.json')['launch_ids'])
    owned=[r for launch_id,r in records.items() if launch_id not in baseline]
    for record in owned:
        predecessor.absence(record['container'],record.get('kind')=='network')
        if record.get('private_store') and Path(record['private_store']).exists():raise RuntimeError('Broker private store retained')
    if authority is not None:authority.close()
    if time.monotonic()-started>manifest['cleanup_seconds_ceiling']:raise TimeoutError('Cleanup ceiling')
    return {'confirmed_absent':True,'registered_resources':len(owned),'broker_private_stores_removed':True}


def admission_oracles(root,batch,manifest):
    """Real parent admission negatives with a Docker-command trap; zero Pi."""
    import unittest.mock as mock
    folder=root/'batches'/batch['id'];folder.mkdir(parents=True)
    catalog=inference_catalog.Catalog(lab.normalize_endpoint,manifest['catalog'],manifest['store'])
    config=copy.deepcopy(manifest['profiles']['a']['configuration']);config['endpoint'].pop('api_key_env')
    source=Path(manifest['private_root'])/'negative-store';source.mkdir(exist_ok=True,mode=0o700)
    negative=inference_catalog.Catalog(lab.normalize_endpoint,Path(manifest['private_root'])/('negative-'+batch['release']),source)
    config['credential']={'source':'store','name':'SYNTHETIC_NEGATIVE_API_KEY'};secret_store.write_secret('SYNTHETIC_NEGATIVE_API_KEY','synthetic-negative-one',source)
    negative.register('selected',config);negative.confirm('selected',manifest['session']);binding=negative.freeze('selected',manifest['session'])
    results=[]
    def reject(name,call,reason):
        with mock.patch.object(lab,'command',side_effect=AssertionError('No Docker/network dispatch permitted')):
            try:call()
            except indexed_contract.IndexedError as exc:
                if exc.reason!=reason:raise RuntimeError('Wrong negative admission reason')
                results.append({'oracle':name,'passed':True,'reason':exc.reason,'pi_segments':0})
            else:raise RuntimeError('Negative fixture was admitted')
    reject('unknown-profile',lambda:negative.freeze('missing',manifest['session']),'environment-not-found')
    reject('stale-index',lambda:negative.select(index=1,revision=0),'environment-index-stale')
    unsupported=copy.deepcopy(config);unsupported['api']='unreviewed-api'
    reject('unsupported-adapter',lambda:negative.register('other',unsupported),'unsupported-api-adapter')
    reject('partial-map',lambda:indexed_contract.stage_map({'implementer':'selected'},['implementer','reviewer']),'selection-conflict')
    secret_store.write_secret('SYNTHETIC_NEGATIVE_API_KEY','synthetic-negative-two',source)
    reject('rotation',lambda:negative.admit(binding,manifest['session']),'inference-authority-changed')
    negative.revoke('selected',1)
    reject('revocation',lambda:negative.admit(binding,manifest['session']),'environment-revoked')
    controls.atomic(folder/'oracles.json',results)
    return {'id':batch['id'],'passed':True,'planned':6,'attempted':6,'segments':0,'real_model':False}


class ScriptedService(predecessor.AuthorityOwner):
    """service.py in an owned container published on loopback; its modes drive the guard and retry runs."""
    SERVICE=('/qualification/service.py','--control','/private/config.json','--observations','/observations/observations.json')
    def mode(self,value):
        import urllib.request
        self.config['mode']=value;self.write()
        request=urllib.request.Request(self.host+'/reset',data=b'{}',headers={'X-Qualification-Observer':self.observer,'Content-Type':'application/json'})
        with urllib.request.urlopen(request,timeout=3) as reply:json.load(reply)


def guard_endpoint(kind,child,host):
    """The direct endpoint of a guard or retry run; only the retry cells opt into one transient retry."""
    endpoint={'base_url':child+'/v1','host_base_url':host+'/v1','model':'qualification-diagnostic','api_key_env':'QUALIFICATION_INFERENCE_API_KEY',
              'context_window':32768,'max_tokens':1024,'reasoning':False}
    if kind in RETRY_CELLS:endpoint['transient_retries']=1
    return endpoint


def one_stage(record):
    agents=record.get('agents') or []
    if len(agents)!=1:raise RuntimeError('A guard cell has exactly one agent stage')
    process=agents[0].get('process') or {};segments=process.get('segments') or []
    if process.get('cleanup_confirmed') is not True or not segments or any((s.get('process') or {}).get('cleanup_confirmed') is not True for s in segments):
        raise RuntimeError('Guard cell cleanup was not confirmed')
    # The runner runs the checks after every launched stage; each check container must be confirmed gone too.
    checks=record.get('checks') or []
    if not checks or any((row.get('process') or {}).get('cleanup_confirmed') is not True for row in checks):
        raise RuntimeError('Guard cell check cleanup was not confirmed')
    return agents[0],process,[s.get('evidence') or {} for s in segments]


def retries(agent,evidence):
    """The provider retries of the stage: (allowed and attempted per segment, the agent row's count); booleans are not counts."""
    budgets=[e.get('provider_retries') for e in evidence]
    if any(not isinstance(b,dict) or type(b.get('allowed')) is not int or type(b.get('attempts')) is not int for b in budgets):
        raise RuntimeError('Provider retry counts are missing or not integers')
    count=agent.get('provider_retries',0)
    if type(count) is not int:raise RuntimeError('Provider retry count is not an integer')
    return [(b['allowed'],b['attempts']) for b in budgets],count


def direct_retry_record(run,record,endpoint,release):
    """Recount provider retries from the sole primary segment's trace."""
    if (record.get('run_id')!=run.name or record.get('sealed') is not True
            or record.get('status')!='PASS' or record.get('exit_code')!=0
            or record['invocation']['status']!='verified' or record.get('inference_admission')):
        raise RuntimeError('Direct primary did not pass with verified direct invocation')
    expected=copy.deepcopy(endpoint)
    observed=copy.deepcopy(record['endpoint'])
    routes=observed.pop('routes',{})
    expected_routes={name:expected.pop(name) for name in ('base_url','host_base_url')}
    if ({name:routes.get(name,{}).get('url') for name in expected_routes}!=expected_routes or observed!=expected):
        raise RuntimeError('Direct primary endpoint differs from the frozen endpoint')
    agent,process,evidence=one_stage(record)
    segment,=process['segments']
    if (agent['logs']!='agent-1-smoke' or segment.get('ordinal')!=1
            or segment.get('command_id') is not None or segment.get('continues_segment_id') is not None
            or not controls.valid_id(segment.get('segment_id')) or not controls.valid_id(segment.get('stage_id'))):
        raise RuntimeError('Direct primary must contain one original smoke segment')
    stage=run/'stages'/segment['stage_id']/'segments'
    receipt=stage/(segment['segment_id']+'.json')
    trace=run/agent['logs']/'segments'/segment['segment_id']/'stdout.jsonl'
    settings=trace.with_name('emitted-agent-settings.json')
    for path in (receipt,trace,settings):
        if not path.is_file() or any(parent.is_symlink() for parent in (path,*path.parents) if parent.is_relative_to(run)):
            raise RuntimeError('Direct primary segment evidence missing or linked')
    if list((run/'stages').glob('*/segments/*.json'))!=[receipt] or experiments.read_json(receipt)!=segment:
        raise RuntimeError('Direct primary segment evidence differs from the sealed result')
    limit=endpoint.get('transient_retries',0)
    _,configured,_,_=pi_contract.model_configuration(endpoint,release)
    if provenance.digest(experiments.read_json(settings).get('retry'))!=provenance.digest(configured['retry']):
        raise RuntimeError('Direct primary emitted retry settings differ from the frozen policy')
    recounted=analyze(trace,endpoint['model'],[],segment['process']['exit_code'],release=release,provider_retries=limit)
    retained,=evidence
    fields=('provider_retries','provider_retry_replays','provider_retry_unreported_totals',
            'unsuccessful_messages','events','usage')
    budgets,count=retries(agent,evidence)
    if (not recounted['agent_invocation_verified'] or not 0<=count<=limit
            or budgets!=[(limit,count)] or process.get('evidence',{}).get('provider_retries')!=count
            or (limit and ('provider_retries' not in agent or recounted['provider_retry_replays']!=count))
            or any(retained.get(key)!=recounted.get(key) for key in fields)):
        raise RuntimeError('Direct primary provider retry evidence is inconsistent')
    totals=recounted['usage']['categories']['total']
    if totals['missing_messages']!=recounted.get('provider_retry_unreported_totals',0):
        raise RuntimeError('Required provider usage is missing outside a replaced request')
    for measurement in (record.get('measurement',{}),process):
        if measurement.get('usage',{}).get('categories',{}).get('total')!=totals:
            raise RuntimeError('Direct primary usage differs from its trace')
    turns=recounted['events'].get('turn_start')
    expected={'stage_reported_tokens':totals['reported'],'reported_tokens_counted':totals['known_sum'],'stage_turns':turns}
    if provenance.digest({key:process[key] for key in expected if key in process})!=provenance.digest(expected):
        raise RuntimeError('Direct primary stage accounting differs from its trace')
    positive_stage_limits(totals['known_sum'],turns)
    return {'run_id':run.name,'attempts':count,'trace_sha256':hashlib.sha256(trace.read_bytes()).hexdigest(),
            'result_sha256':hashlib.sha256((run/'result.json').read_bytes()).hexdigest()}


def direct_retry_accounting(root,batch,manifest):
    folder=root/'batches'/batch['id']
    if folder.is_symlink() or folder.parent.is_symlink():
        raise RuntimeError('Linked direct batch inventory')
    if batch['lane']=='legacy-serial':
        exp=folder/'experiment'
        rows=experiments.ledger_rows(exp,lab)
        if len(rows)!=batch['cells'] or any(len(row['attempts'])!=1 for row in rows):
            raise RuntimeError('Direct serial requires one primary attempt per frozen cell')
        attempts=[row['attempts'][0] for row in rows]
        if any(a['attempt_index']!=1 or a['retry_of_attempt_id'] is not None or a['result'] is None for a in attempts):
            raise RuntimeError('Direct serial attempt is missing or replayed')
        records={a['result']['run_id']:a['result'] for a in attempts}
        runs=predecessor.canonical_runs(exp/'runs')
        if set(records)!={run.name for run in runs}:
            raise RuntimeError('Direct serial retained run inventory differs from its ledger')
    else:
        runs=[]
        folders=folder/'standalone-runs'
        if folders.is_symlink():
            raise RuntimeError('Linked direct standalone inventory')
        groups={batch['id']+'-baseline-'+str(i) for i in range(batch['cells'])}
        if {path.name for path in folders.iterdir()}!=groups:
            raise RuntimeError('Direct standalone run groups differ from the frozen cells')
        for group in sorted(groups):
            primary=predecessor.canonical_runs(folders/group/'runs')
            if len(primary)!=1:
                raise RuntimeError('Direct standalone requires one primary per frozen cell')
            runs.extend(primary)
        if any((run/'result.json').is_symlink() for run in runs):
            raise RuntimeError('Linked direct standalone result')
        records={run.name:experiments.read_json(run/'result.json') for run in runs}
    if len(runs)!=batch['cells'] or len(records)!=len(runs) or any((run/'result.json').is_symlink() for run in runs):
        raise RuntimeError('Direct primary run inventory is incomplete or linked')
    endpoint=direct_endpoint(manifest,batch)
    return [direct_retry_record(run,records[run.name],endpoint,batch['release']) for run in runs]


def finish_direct_retries(root,manifest,state):
    batches=manifest['direct_provider_retries']['batches']
    retained=[result for result in state.get('batches',[]) if result['id'] in batches]
    saved={result['id']:result.get('direct_provider_retries') for result in retained}
    if len(retained)!=len(batches) or set(saved)!=set(batches):
        raise RuntimeError('Missing or duplicate direct retry batch evidence')
    total=0
    for batch in manifest['batches']:
        if batch['id'] not in batches:
            continue
        accounting=direct_retry_accounting(root,batch,manifest)
        if provenance.digest(saved[batch['id']])!=provenance.digest(accounting):
            raise RuntimeError('Retained direct retry accounting changed after collection')
        total+=sum(row['attempts'] for row in accounting)
    if total>manifest['direct_provider_retries']['additional_requests_ceiling']:
        raise RuntimeError('Frozen direct provider retry ceiling exceeded')
    return total


def guard_oracle(kind,record,observation):
    """Accept the sealed record of a guard or retry run only with its designed outcome; raise otherwise."""
    status=record.get('status')
    if record.get('exit_code')!={'PASS':0,'FAIL':1}.get(status,-1):raise RuntimeError('Guard cell sealed status and exit code disagree')
    agent,process,evidence=one_stage(record)
    reason=record['termination']['reason'];invocation=record['invocation']['status']
    passed=status=='PASS' and record['scoring']['status']=='completed' and record['task_result']['status']=='pass'
    budgets,count=retries(agent,evidence)
    if kind not in RETRY_CELLS and (count or any(budget!=(0,0) for budget in budgets)):
        raise RuntimeError('A run whose endpoint allows no retry used a provider retry')
    if kind=='repeated-tool-call':
        if reason!='repeated_tool_call' or process.get('termination_reason')!='repeated_tool_call' or record['verdict']['outcome']!='repeated_tool_call':
            raise RuntimeError('The repeated call did not end the stage with repeated_tool_call')
        run=(process.get('observed_budget_counts') or {}).get('longest_identical_tool_run')
        if type(run) is not int or run<=REPEATED_TOOL_CALL_LIMIT:raise RuntimeError('The loop stop does not record the observed identical run')
        if status!='FAIL' or invocation=='verified':raise RuntimeError('A loop stop was scored as a passing run')
    elif kind=='changing-results':
        longest=max((e.get('tool_repetition') or {}).get('longest_identical_run',0) for e in evidence)
        if reason!='completed' or longest>REPEATED_TOOL_CALL_LIMIT:raise RuntimeError('Polling with changing results was stopped early')
        if (process.get('evidence') or {}).get('successful_tools',{}).get('bash')!=service.POLLS:
            raise RuntimeError('The control did not repeat its call more often than the guard allows identical calls')
        if invocation!='verified' or not passed:raise RuntimeError('The changing-results control did not pass its check')
    elif kind in RETRY_CELLS:
        if count!=1 or sum(attempts for allowed,attempts in budgets)!=1 or any(allowed!=1 for allowed,attempts in budgets):
            raise RuntimeError('Provider retry count differs from the one allowed retry')
        dropped=observation.get('dropped_streams')
        if type(dropped) is not int:raise RuntimeError('The scripted service did not count its dropped streams')
        if kind=='retry-recovered':
            if dropped!=1:raise RuntimeError('The scripted service did not drop exactly the first stream')
            if reason!='completed' or invocation!='verified' or not passed:raise RuntimeError('A recovered retry did not give a verified, passing stage')
        else:
            if dropped!=2:raise RuntimeError('The scripted service did not drop both streams')
            if not any('Provider retries exhausted' in e.get('policy_errors',[]) for e in evidence):raise RuntimeError('Exhausted retries were not recorded')
            if invocation!='invalid' or status!='FAIL' or record['verdict']['outcome']!='endpoint_error':
                raise RuntimeError('A stage with exhausted retries was not an invalid endpoint error')
            # Pi in JSON mode exits 0 after its run ends with an error stop, so the supervisor records `completed`;
            # the runner then still runs the checks, and the diagnostic check passes on the untouched workspace.
            if reason!='completed' or process.get('termination_reason')!='completed':
                raise RuntimeError('A stage with exhausted retries ended for another reason')
            if record['scoring']['status']!='completed' or record['task_result']['status']!='pass':
                raise RuntimeError('A stage with exhausted retries has another scoring state than the runner records')
    else:raise ValueError('Unknown guard cell '+kind)


def refusal_oracle(record):
    """Accept the refusal of an indexed profile carrying transient_retries only for that reason and with nothing launched."""
    if record.get('reason')!='transient-retries-unsupported':raise RuntimeError('The indexed profile with transient_retries was not refused for that reason')
    if record.get('launches')!=0:raise RuntimeError('Something was launched before the refusal')


def retries_refusal(root,batch,manifest,folder):
    import unittest.mock as mock
    configuration=copy.deepcopy(manifest['profiles']['a']['configuration'])
    configuration['endpoint'].pop('api_key_env',None);configuration['endpoint']['transient_retries']=1
    catalog=inference_catalog.Catalog(lab.normalize_endpoint,Path(manifest['private_root'])/('retries-'+batch['release']),manifest['store'])
    def launched():return sum(sum(counts.values()) for counts in experiments.read_json(root/'budget.json')['counts'].values())
    before=launched();reason=None
    with mock.patch.object(lab,'command',side_effect=AssertionError('No Docker/network dispatch permitted')):
        try:catalog.register('retrying',configuration)
        except indexed_contract.IndexedError as exc:reason=exc.reason
    record={'reason':reason,'launches':launched()-before};controls.atomic(folder/'refusal.json',record)
    refusal_oracle(record)
    return {'id':batch['id'],'passed':True,'real_model':False,'planned':1,'attempted':1,'segments':0,'statuses':['refused']}


def guard_cell(root,batch,manifest,scripted,deadline):
    """One guard or retry cell: a direct run against its service mode, held to guard_oracle."""
    kind=batch['kind'];folder=root/'batches'/batch['id'];folder.mkdir(parents=True)
    if kind not in SERVICE_MODES:return retries_refusal(root,batch,manifest,folder)
    if time.monotonic()>=deadline:raise TimeoutError('Collection B deadline')
    scripted.mode(SERVICE_MODES[kind])
    controls.atomic(folder/'endpoint.json',guard_endpoint(kind,scripted.child,scripted.host))
    project,plan=fixtures.prepare(folder/'fixture',kind,uuid.uuid4().hex)
    argv=['run','--image',manifest['images']['core-'+batch['release']]['id'],'--platform','linux/arm64','--resources',str(root/'worker.json'),
          '--project',str(project),'--plan',str(plan),'--endpoint',str(folder/'endpoint.json'),'--secrets-dir',str(scripted.store),
          '--results-dir',str(folder/'runs')]
    invoked=predecessor.invoke(root,batch['id'],argv,min(600,deadline-time.monotonic()),qualification_environment(root,manifest,'B'))
    run,record=pi_release.run_result(folder)
    observation=scripted.snapshot();controls.atomic(folder/'service-observation.json',observation)
    if invoked['exit_code']!=record['exit_code']:raise RuntimeError('Guard cell controller exit and sealed outcome disagree')
    guard_oracle(kind,record,observation)
    segments=len(list((run/'stages').glob('*/segments/*.json')))
    if segments!=batch['segments_ceiling']:raise RuntimeError('Guard cell segment accounting mismatch')
    return {'id':batch['id'],'passed':True,'real_model':False,'planned':1,'attempted':1,'segments':segments,'statuses':[record['status']]}


def authority_owner(root,manifest):
    owner=predecessor.AuthorityOwner(root,predecessor.primary_core_image(manifest),manifest['profiles']['a']['configuration']['endpoint'],read_model_key=False)
    owner.store=Path(manifest['store']);owner.second_inference=secrets.token_hex(32)
    owner.config['inference_keys']=[owner.inference,owner.second_inference];owner.write()
    original_close=owner.close;closed=False
    def close():
        nonlocal closed
        if not closed:original_close();closed=True
    owner.close=close
    return owner


def infrastructure_routes(root,manifest):
    """A real ARM64 helper, two controlled URL paths and one global slot."""
    import http.client,threading
    import inference_broker
    from parallel_allocator import Allocator
    folder=root/'routing-gate';folder.mkdir();authority=authority_owner(folder,manifest)
    prefix=secrets.token_hex(16);tokens=[prefix+secrets.token_hex(16) for _ in range(2)]
    authority.config.update(routing_fixture=True,route_keys={'route-a':authority.inference,'route-b':authority.second_inference},opaque_tokens=tokens);authority.write()
    try:
        authority.start()
        args=lab.parser().parse_args(['run','--image',predecessor.primary_core_image(manifest),'--platform','linux/arm64','--resources',str(root/'worker.json')])
        routes={name:{'endpoint':{'base_url':authority.child+'/'+name+'/v1','host_base_url':authority.host+'/'+name+'/v1','model':'qualification-diagnostic','max_tokens':1024},
            'upstream_key':authority.config['route_keys'][name],'limits':{'queue_wait_seconds':10,'request_timeout_seconds':30}} for name in ('route-a','route-b')}
        config={'routes':routes,'tokens':{token:{'route':name} for token,name in zip(tokens,routes)},'token_prefix':prefix,'active_tokens_file':True}
        observed=[];calls=0;http_observations=[];http_lock=threading.Lock()
        with resources.admission_lock(lab.default_lock_file()) as registry:
            registry.command=lambda argv:predecessor.command(argv,required=False);registry.binding={'indexed_host_generation':2};lab.require_host(args)
            pool=Allocator(CONCURRENCY['aggregate']);weight=__import__('parallel_contract').worker_weight(resources.validate_policy(WORKER))
            try:
                with inference_broker.owner(lab,args,folder,registry,pool,weight,config,args.image,helper(2,True)['gateway']) as (broker,factory,cleanup):
                    budget=experiments.read_json(root/'budget.json');broker['control_deadline']=min(budget['phase_deadline'],budget['whole_deadline'])
                    broker['activate'](tokens)
                    route=__import__('urllib.parse',fromlist=['urlsplit']).urlsplit(broker['host_base_url'])
                    def request(token,method='POST',extra=None):
                        nonlocal calls
                        with http_lock:
                            if calls>=64:raise RuntimeError('Direct scripted HTTP ceiling')
                            calls+=1;ordinal=calls
                        connection=http.client.HTTPConnection(route.hostname,route.port,timeout=45)
                        body=json.dumps({'model':'qualification-diagnostic','messages':[],'max_tokens':16,**(extra or {})}) if method=='POST' else None
                        connection.request(method,'/v1/models' if method=='GET' else '/v1/chat/completions',body,{'Authorization':'Bearer '+token})
                        response=connection.getresponse();status=response.status
                        observation={'ordinal':ordinal,'method':method,'status':status,'completion':'reading','request_fields':sorted(extra or {})}
                        with http_lock:
                            http_observations.append(observation);controls.atomic(folder/'http-observations.json',http_observations)
                        try:
                            raw=response.read();headers=str(response.getheaders());observation['completion']='http_complete'
                        except (OSError,http.client.HTTPException):
                            observation['completion']='framing_or_transport_error';raise
                        finally:
                            connection.close()
                            with http_lock:controls.atomic(folder/'http-observations.json',http_observations)
                        redactor=application_credentials.Redactor([authority.inference,authority.second_inference,*tokens])
                        if redactor.contains(raw) or redactor.contains(headers.encode()):raise RuntimeError('Response boundary leaked a held key/token')
                        return status,json.loads(raw)
                    concurrent=[];errors=[]
                    barrier=threading.Barrier(2)
                    def simultaneous(token):
                        try:barrier.wait(timeout=2);concurrent.append(request(token))
                        except BaseException as exc:errors.append(type(exc).__name__)
                    threads=[threading.Thread(target=simultaneous,args=(token,)) for token in tokens]
                    for thread in threads:thread.start()
                    for thread in threads:thread.join(45)
                    if errors or any(t.is_alive() for t in threads) or len(concurrent)!=2 or any(status!=200 for status,value in concurrent):raise RuntimeError('Concurrent route admission failed')
                    for number,token in enumerate(tokens):
                        for method in ('GET','POST'):
                            status,value=request(token,method)
                            if status!=200 or method=='POST' and value['reply']!=list(routes)[number]:raise RuntimeError('Wrong token-bound route')
                    for token in tokens:
                        for extra in ({'model':'foreign'},{'route':'route-b'},{'api_key':'synthetic-override'},{'base_url':'http://foreign.invalid/v1'}):
                            if request(token,extra=extra)[0]!=400:raise RuntimeError('Spoofed request admitted')
                    broker['activate']([tokens[1]])
                    if request(tokens[0])[0]!=401:raise RuntimeError('Revoked stage capability admitted')
                    observed=authority.snapshot().get('route_observations',[])
                    if len(observed)!=6 or not all(row['key_matched'] for row in observed):raise RuntimeError('Controlled route observer mismatch')
                    if {r['route'] for r in observed}!={'route-a','route-b'}:raise RuntimeError('Both controlled routes were not observed')
                    broker['activate'](tokens)
                    # Select the malformed fixture in this controlled request;
                    # another host file replacement is not a delivery barrier.
                    from parallel_service import TRUNCATION_MESSAGES
                    try:request(tokens[0],extra={'messages':TRUNCATION_MESSAGES})
                    except (ValueError,http.client.HTTPException):
                        if http_observations[-1]['status']!=200:raise RuntimeError('Truncation fixture was rejected before forwarding')
                    else:
                        if http_observations[-1]['status']!=200:raise RuntimeError('Truncation fixture was rejected before forwarding')
                        raise RuntimeError('Incomplete response did not fail')
                    for token in tokens:
                        if request(token)[0]!=429:raise RuntimeError('Uncertainty did not quarantine every route')
                    broker['activate']([])
            except __import__('parallel_contract').ParallelError:
                uncertain=[r for r in registry.load() if r.get('runroot')==str(folder) and r.get('inference_uncertain') and r['status']=='quarantined']
                if len(uncertain)!=1:raise
                # These are controlled routes on this exact disposable authority;
                # stopping that owned upstream proves its requests are terminated.
                authority.close()
                for record in uncertain:
                    if not registry.confirm_absent(record):raise RuntimeError('Quarantined fixture helper remains')
                    registry.release(record,True)
                controls.atomic(folder/'controlled-quarantine-cleanup.json',{'scripted_upstream_confirmed_absent':True,'gateway_confirmed_absent':True,'only_controlled_fixture_routes':True,'real_model_requests':0})
        receipt=experiments.read_json(folder/'gateway-receipt.json')
        if receipt['observed']['observed_max_inflight']!=1 or receipt['observed']['observed_max_pending']<1 or receipt['observed']['uncertain'] is not True:raise RuntimeError('One-slot broker observation failed')
        controls.atomic(folder/'qualification.json',{'passed':True,'direct_scripted_http':calls,'pi_segments':0,'route_observations':observed,
            'limits_applied':True,'all_key_and_header_redaction':True,'revoked_token_rejected':True,'all_routes_quarantined_on_incomplete_response':True})
    finally:authority.close()


def infrastructure_old_client(root):
    import legacy_registry_v1
    with resources.admission_lock(lab.default_lock_file()) as registry:
        registry.command=lambda argv:predecessor.command(argv,required=False)
        record=next((r for r in registry.load() if r['schema']==2),None)
        if record is None:raise RuntimeError('No generation-2 registry witness')
        # Isolate the format predicate from the predecessor's smaller inventory
        # bound. These metadata-only witnesses can never dispatch Docker.
        witness_root=Path(root)/'older-client-witness';witness_root.mkdir(mode=0o700)
        def no_dispatch(argv):raise AssertionError('Predecessor witness cannot dispatch')
        for schema in (1,2):
            current=predecessor.ownership_registry.Registry(witness_root/str(schema),command=no_dispatch)
            witness={**copy.deepcopy(record),'schema':schema,'registry':current.registry_id};current.write(witness)
            if current.load()!=[witness]:raise RuntimeError('Current reader rejected bounded format witness')
            old=legacy_registry_v1.Registry(current.root,command=no_dispatch)
            if schema==1:
                if old.load()!=[witness]:raise RuntimeError('Predecessor positive control rejected')
            else:
                try:old.load()
                except legacy_registry_v1.RegistryError:pass
                else:raise RuntimeError('Unqualified older host reader accepted indexed generation')
        controls.atomic(Path(root)/'older-client-negative.json',{'passed':True,'new_registry_rejected_before_dispatch':True,
            'schema1_positive_control':True,'bounded_records_per_witness':1,'schema2_source':'actual generation-2 registry record',
            'witness_changes':'registry location identity and paired schema field only','pi_segments':0,
            'predecessor_contract':'released generation-1 reader'})


def begin_cleanup(root,manifest):
    value=experiments.read_json(root/'budget.json');value.update(cleanup=True,phase_deadline=min(time.monotonic()+240,value['whole_deadline']))
    controls.atomic(root/'budget.json',value)


def live_health(root,manifest):
    """Four separately counted finite requests, under the global writer lease."""
    import http.client,threading
    from urllib.parse import urlsplit
    import inference_gateway
    observations=[]
    catalog=inference_catalog.Catalog(lab.normalize_endpoint,manifest['catalog'],manifest['store'])
    with resources.admission_lock(lab.default_lock_file()) as registry:
        registry.command=lambda argv:predecessor.command(argv,required=False)
        for name,binding in manifest['profiles'].items():
            endpoint=binding['configuration']['endpoint'];key=catalog.admit(binding,manifest['session']);route=urlsplit(endpoint['host_base_url'])
            for method in ('GET','POST'):
                deadline=min(time.monotonic()+15,experiments.read_json(root/'budget.json')['phase_deadline'])
                cls=http.client.HTTPSConnection if route.scheme=='https' else http.client.HTTPConnection
                connection=cls(route.hostname,route.port,timeout=max(.01,deadline-time.monotonic()));connection.response_class=inference_gateway.StrictResponse
                connection._create_connection=lambda address,timeout,source_address:inference_gateway.deadline_connection(address,deadline,source_address)
                expired=threading.Event()
                def cancel():
                    expired.set()
                    if connection.sock is not None:
                        try:connection.sock.shutdown(2)
                        except OSError:pass
                timer=threading.Timer(max(.01,deadline-time.monotonic()),cancel);timer.daemon=True;timer.start()
                try:
                    body={'model':endpoint['model'],'messages':[{'role':'user','content':'Reply with OK.'}],endpoint.get('compat',{}).get('maxTokensField','max_tokens'):16,'stream':False} if method=='POST' else None
                    connection.connect();sock=connection.sock
                    connection.request(method,route.path.rstrip('/')+('/models' if method=='GET' else '/chat/completions'),body=json.dumps(body) if body else None,
                        headers={'Authorization':'Bearer '+key,'Content-Type':'application/json','Accept-Encoding':'identity'})
                    response=connection.getresponse();raw=b''.join(inference_gateway.response_chunks(response,sock,deadline,2*1024*1024))
                    result=json.loads(raw)
                    if expired.is_set() or time.monotonic()>=deadline or response.status!=200:raise RuntimeError('Approved bounded health request failed')
                    if method=='GET' and endpoint['model'] not in [m.get('id') for m in result.get('data',[])]:raise RuntimeError('Exact real model unavailable')
                    if method=='POST' and not result.get('choices'):raise RuntimeError('Tiny health reply missing')
                    observations.append({'profile':name,'method':method,'passed':True,'deadline_seconds':15,'reply_cap':16 if body else None})
                finally:timer.cancel();timer.join();connection.close()
    if len(observations)>8:raise RuntimeError('Live health allowance')
    controls.atomic(root/'live-health.json',{'requests':observations,'count':len(observations),'pi_segments':0})


def infrastructure(root):
    root,manifest,state=verify(root)
    if state['phase']!='frozen':raise ValueError('Infrastructure cannot repeat')
    state['phase']='infrastructure';controls.atomic(root/'state.json',state)
    enter_phase(root,manifest,'infrastructure',960,first=True)
    import lab_env
    endpoint=manifest['profiles']['a']['configuration']['endpoint']
    try:
        with resources.admission_lock(lab.default_lock_file(),120) as registry:
            controls.atomic(root/'registry-baseline.json',{'launch_ids':[r['launch_id'] for r in [*registry_lanes.archived_records(registry.root),*registry.load()]]})
            headroom=registry.require_capacity(manifest['registry_capacity']['new_records_ceiling'])
            controls.atomic(root/'registry-capacity.json',headroom)
        lab_env.save_environment(endpoint);lab_env.confirm_session(manifest['session'],lab_env.fingerprint_of(endpoint))
        host=pi_release.native()
        __import__('parallel_contract').admit_capacity(predecessor.CONCURRENCY,resources.validate_policy(WORKER),host)
        for name in manifest['images']:
            image=pi_release.native(manifest['images'][name]['id'])
            remaining=experiments.read_json(root/'budget.json')['phase_deadline']-time.monotonic()
            result=predecessor.invoke(root,'image-'+name,predecessor.image_arguments(root,manifest,name),min(180,remaining),qualification_environment(root,manifest,'infrastructure'))
            if result['exit_code']:raise RuntimeError('Exact ARM64 image admission failed')
            lab.admit_image(experiments.read_json(root/(name+'.json')),name.rsplit('-',1)[1])
        live_health(root,manifest)
        infrastructure_routes(root,manifest)
        infrastructure_old_client(root)
        predecessor.infrastructure_overlap(root,manifest);predecessor.infrastructure_cancel(root,manifest);predecessor.infrastructure_owner_loss(root,manifest)
        for lane in manifest['registry_lanes']:registry_lanes.run(lane,root,manifest,qualification_environment(root,manifest,'infrastructure'))
        for label,image in browser_gates(manifest):
            result=predecessor.invoke(root,label,['browser-check','--image',image,'--profile','browser',
                '--platform','linux/arm64','--browser-sandbox-policy','chromium-userns','--resources',str(root/'worker.json'),'--results-dir',str(root/'dom')],
                min(240,experiments.read_json(root/'budget.json')['phase_deadline']-time.monotonic()),qualification_environment(root,manifest,'infrastructure'))
            if result['exit_code']:raise RuntimeError('Sandboxed DOM admission failed')
        state['phase']='infrastructure_qualified'
    except BaseException as exc:state.update(phase='blocked',reason=type(exc).__name__);raise
    finally:
        begin_cleanup(root,manifest)
        try:
            if (root/'registry-baseline.json').exists():state['infrastructure_cleanup']=verify_cleanup(root,manifest,None)
            else:
                counts=experiments.read_json(root/'budget.json')['counts']
                if any(sum(value.get(key,0) for key in ('containers','networks','segments')) for value in counts.values()):raise RuntimeError('Missing baseline after dispatch')
                state['infrastructure_cleanup']={'no_owned_dispatch':True,'registry_admission_failed':True}
        except BaseException as exc:state.update(phase='blocked',cleanup_error=type(exc).__name__)
        controls.atomic(root/'state.json',state)
    if state['phase']!='infrastructure_qualified':raise RuntimeError('Infrastructure cleanup incomplete')


def collect_phase(root,collection):
    root,manifest,state=verify(root);expected='infrastructure_qualified' if collection=='A' else 'A_qualified'
    if state['phase']!=expected:raise ValueError('Fixed order or no-retry gate')
    state['phase']=collection+'_collecting';state.setdefault('cell_outcomes',[]);controls.atomic(root/'state.json',state)
    enter_phase(root,manifest,collection,manifest[collection+'_seconds']);deadline=experiments.read_json(root/'budget.json')['phase_deadline']
    folder=root/('authority-'+collection);folder.mkdir();authority=authority_owner(folder,manifest);scripted=None
    try:
        authority.start()
        for batch in [r for r in manifest['batches'] if r['collection']==collection]:
            verify(root);state['active_batch']=batch['id'];state['attempted_batches'].append(batch['id']);controls.atomic(root/'state.json',state)
            if batch['lane'] in ('indexed-single','legacy-saved','legacy-explicit','standalone-roles'):
                result=run_standalone(root,batch,manifest,authority,deadline)
            elif batch['lane'] in GUARD_CELLS:
                if scripted is None and batch['lane'] in SERVICE_MODES:
                    (root/('scripted-'+collection)).mkdir()
                    scripted=ScriptedService(root/('scripted-'+collection),predecessor.primary_core_image(manifest),{},read_model_key=False);scripted.start()
                result=guard_cell(root,batch,manifest,scripted,deadline)
            elif collection=='A':
                batchfolder,exp=builder(root,batch,manifest,authority)
                invocation=predecessor.invoke(root,batch['id'],['experiment-run','--experiment',str(exp),'--session',manifest['session']],min(3600,deadline-time.monotonic()),qualification_environment(root,manifest,collection))
                metadata,matrix=experiments.verify(exp,lab);rows=experiments.ledger_rows(exp,lab)
                predecessor.validate_positive(exp,metadata,rows,invocation,batch)
                result={'id':batch['id'],'passed':True,'real_model':True,'planned':batch['cells'],'attempted':batch['cells'],'segments':predecessor.count_segments(exp)}
            else:
                result=predecessor.run_batch(root,batch,manifest,authority,deadline,definition_builder=builder,session=manifest['session'])
            if batch['id'] in manifest['direct_provider_retries']['batches']:
                result['direct_provider_retries']=direct_retry_accounting(root,batch,manifest)
            elif batch['real_model'] and batch['lane'] not in ('indexed-single','legacy-saved','legacy-explicit','standalone-roles'):
                exp=root/'batches'/batch['id']/'experiment'
                for row in experiments.ledger_rows(exp,lab):positive_usage(row['attempts'][0]['result'])
            if result['segments']>batch['segments_ceiling']:raise RuntimeError('Batch segment ceiling')
            for oracle in [o for o in manifest['cell_oracles'] if o['batch']==batch['id']]:
                state['cell_outcomes'].append({**oracle,'status':'oracle_passed','real_model':batch['real_model']})
            state['batches'].append(result);state['segments']+=result['segments'];state['active_batch']=None
            state['remaining_not_run'].remove(batch['id']);controls.atomic(root/'state.json',state)
            print(json.dumps({'collection':collection,'batch':batch['id'],'passed':True,'segments':state['segments']}),flush=True)
        if collection=='B':admit_selected_releases(root,manifest)
        state['phase']=collection+'_qualified'
    except BaseException as exc:state.update(phase='blocked',reason=type(exc).__name__);raise
    finally:
        begin_cleanup(root,manifest)
        try:state[collection+'_cleanup']=verify_cleanup(root,manifest,authority)
        except BaseException as exc:state.update(phase='blocked',cleanup_error=type(exc).__name__)
        if scripted is not None:
            try:scripted.close()
            except BaseException as exc:state.update(phase='blocked',cleanup_error=type(exc).__name__)
        redactor=application_credentials.Redactor([*authority.issued,authority.inference,authority.second_inference,*([scripted.inference] if scripted else []),*[inference_catalog.Catalog(lab.normalize_endpoint,manifest['catalog'],manifest['store']).admit(b,manifest['session']) for b in manifest['profiles'].values()]])
        if any(redactor.contains(p.read_bytes()) for p in root.rglob('*') if p.is_file() and not p.is_symlink()):state.update(phase='blocked',privacy_error=True)
        counter=experiments.read_json(root/'budget.json');state['observed_segments']=sum(counts.get('segments',0) for counts in counter['counts'].values())
        state['unrun_oracles']=[{**o,'status':'not_run_blocked'} for o in manifest['cell_oracles'] if o['id'] not in {c['id'] for c in state.get('cell_outcomes',[])} and o['batch'] not in state['attempted_batches']]
        if state['phase']=='blocked' and state.get('active_batch'):state['failed_batch_oracles']=[{**o,'status':'failed_or_partial','evidence':'batches/'+o['batch']} for o in manifest['cell_oracles'] if o['batch']==state['active_batch']]
        controls.atomic(root/'state.json',state)
    if state['phase']!=collection+'_qualified':raise RuntimeError('Subcollection cleanup incomplete')


def inspection_targets(root,manifest):
    root=Path(root)
    if root.is_symlink() or (root/'batches').is_symlink():raise RuntimeError('Linked coding batch inventory')
    targets=[]
    for batch in manifest['batches']:
        if batch['kind']!='coding':continue
        folder=Path(root)/'batches'/batch['id']
        if folder.is_symlink():raise RuntimeError('Linked coding batch')
        runs=predecessor.canonical_runs(folder/'experiment/runs')
        standalone=folder/'standalone-runs'
        if standalone.is_symlink():raise RuntimeError('Linked standalone inventory')
        if standalone.exists():
            for group in standalone.iterdir():
                if group.is_symlink() or not group.is_dir():raise RuntimeError('Invalid standalone run group')
                runs+=predecessor.canonical_runs(group/'runs')
        candidates=[run/'result.json' for run in runs]
        for path in candidates:
            if path.is_symlink():raise RuntimeError('Linked coding result')
            record=experiments.read_json(path)
            if record['run_id']!=path.parent.name:raise RuntimeError('Coding run identity mismatch')
            workspace=Path(record['workspace']);reviewer=record['agents'][1]
            target=workspace/'slug.py';final=path.parent/reviewer['logs']/'final.txt'
            if not target.is_file() or not final.is_file() or record['protected_inputs']['status']!='unchanged':raise RuntimeError('Coding inspection artifacts missing')
            targets.append({'run_id':record['run_id'],'implementation':str(target),'reviewer':str(final),
                'implementation_sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'reviewer_sha256':hashlib.sha256(final.read_bytes()).hexdigest()})
    expected=campaign_counts(matrix(manifest_releases(manifest)))['coding_pipelines']
    if len(targets)!=expected or len({row['run_id'] for row in targets})!=expected:raise RuntimeError('Expected '+str(expected)+' independent coding/reviewer inspections')
    return targets


def finish(root,inspection):
    root,manifest,state=verify(root)
    if state['phase']!='B_qualified' or state['remaining_not_run']:raise ValueError('Complete A/B qualification required')
    targets=inspection_targets(root,manifest);reviews=experiments.read_json(inspection)
    if not isinstance(reviews,list) or len(reviews)!=len(targets):raise RuntimeError('All coding pipelines require independent inspection')
    expected={row['run_id']:row for row in targets}
    for review in reviews:
        target=expected.pop(review.get('run_id'),None)
        if target is None or review.get('reviewed') is not True or any(review.get(k)!=target[k] for k in ('implementation_sha256','reviewer_sha256')):raise RuntimeError('Coding inspection identity mismatch')
    if expected:raise RuntimeError('Coding inspection incomplete')
    if time.monotonic()>=experiments.read_json(root/'budget.json')['whole_deadline']:raise TimeoutError('Whole qualification deadline')
    if state['segments']!=state.get('observed_segments'):raise RuntimeError('Budget counter and retained segments differ')
    if state['segments']!=manifest['expected_segments'] or state['segments']>manifest['segments_ceiling']:raise RuntimeError('Expected real/scripted segment accounting not established')
    direct_retries=finish_direct_retries(root,manifest,state)
    catalog=inference_catalog.Catalog(lab.normalize_endpoint,manifest['catalog'],manifest['store'])
    keys=[catalog.admit(binding,manifest['session']) for binding in manifest['profiles'].values()]
    # Scan only retained evidence; private authority/store is outside it.
    redactor=application_credentials.Redactor(keys)
    matches=[str(p.relative_to(root)) for p in root.rglob('*') if p.is_file() and not p.is_symlink() and redactor.contains(p.read_bytes())]
    if matches:raise RuntimeError('Known inference authority found in retained evidence')
    inventory=original_inventory(manifest)
    if inventory!=manifest['original_store_inventory']:raise RuntimeError('Operator credential store changed')
    shutil.rmtree(manifest['private_root']);state.update(phase='qualified',private_namespace_removed=True,known_key_matches=0,direct_retry_requests=direct_retries)
    controls.atomic(root/'state.json',state)
    return {'phase':'qualified','releases':list(manifest_releases(manifest)),'cells':manifest['planned_cells'],'segments':state['segments'],'scope':manifest['scope'],'direct_retry_requests':direct_retries}


def run_campaign(root,approval_path):
    root,_,state=verify(root)
    if state['phase']!='frozen' or 'approved_manifest_sha256' in state:
        raise ValueError('Campaign already started. Freeze a new root and obtain new approval')
    with experiments.controller_lock(root):
        root,manifest,state=verify(root)
        if state['phase']!='frozen' or 'approved_manifest_sha256' in state:
            raise ValueError('Campaign already started. Freeze a new root and obtain new approval')
        approval=experiments.read_json(approval_path)
        manifest_sha256=hashlib.sha256((root/'manifest.json').read_bytes()).hexdigest()
        if approval.get('approved_manifest_sha256')!=manifest_sha256 or approval.get('older_clients_quiesced') is not True:
            raise ValueError('Exact frozen approval and quiescence required')
        state['approved_manifest_sha256']=manifest_sha256
        controls.atomic(root/'state.json',state)
        phase='infrastructure'
        try:
            infrastructure(root)
            phase='A';collect_phase(root,phase)
            phase='B';collect_phase(root,phase)
            targets=inspection_targets(root,manifest)
            controls.atomic(root/'coding-inspection-targets.json',targets)
            return {'phase':'B_qualified','requires_independent_coding_inspection':True,'targets':str(root/'coding-inspection-targets.json')}
        except BaseException as exc:
            # A failed campaign retains its ledger. Remove disposable authorities
            # only after the registry-matched physical cleanup confirms absence.
            root,manifest,state=verify(root)
            state.update(phase='blocked',reason=type(exc).__name__)
            cleanup=state.get(phase+'_cleanup',{})
            if (state.get('cleanup_error') is None
                    and (cleanup.get('confirmed_absent') or cleanup.get('no_owned_dispatch'))
                    and Path(manifest['private_root']).exists()):
                shutil.rmtree(manifest['private_root']);state['private_namespace_removed']=True
            controls.atomic(root/'state.json',state);raise


def main():
    parser=argparse.ArgumentParser(description=__doc__);commands=parser.add_subparsers(dest='op',required=True)
    freeze_parser=commands.add_parser('freeze');freeze_parser.add_argument('--root',required=True);freeze_parser.add_argument('--profiles',required=True);freeze_parser.add_argument('--images',required=True);freeze_parser.add_argument('--session',required=True)
    freeze_parser.add_argument('--lock-file',help='Fresh absolute dedicated lease for this campaign; defaults to the shared host lease')
    freeze_parser.add_argument('--release',action='append',help="Reviewed Pi release to qualify (repeatable); default: the newest reviewed release; 'all' selects every reviewed release")
    run=commands.add_parser('run');run.add_argument('--root',required=True);run.add_argument('--approval',required=True)
    inspect=commands.add_parser('inspect');inspect.add_argument('--root',required=True)
    final=commands.add_parser('finish');final.add_argument('--root',required=True);final.add_argument('--inspection',required=True)
    args=parser.parse_args()
    if args.op=='freeze':
        try:selected_releases(args.release)
        except ValueError as exc:freeze_parser.error(str(exc))
        try:value=freeze(args.root,args.profiles,args.images,args.session,args.lock_file,args.release)
        except CeilingRefused as exc:freeze_parser.error(str(exc))
    elif args.op=='finish':value=finish(args.root,args.inspection)
    elif args.op=='inspect':
        root,manifest,state=verify(args.root);value={'phase':state['phase'],'cells':manifest['planned_cells'],'segments_ceiling':manifest['segments_ceiling'],'launches':manifest['launch_derivation']['whole'],'scope':manifest['scope'],
            'direct_retry_requests_ceiling':manifest['direct_provider_retries']['additional_requests_ceiling']}
    else:value=run_campaign(args.root,args.approval)
    print(json.dumps(value,indent=2))

if __name__=='__main__':
    resources.install_interrupt_handlers()
    try:main()
    except KeyboardInterrupt:
        print('INTERRUPTED',file=sys.stderr);sys.exit(130)
