"""The registry commands a user needs, run on the campaign's own dedicated lease; no model is used.

A lane runs the real command line, writes one record to registry-lanes/<lane>.json and holds it to its
oracle, which reads nothing but that record. Released records leave the registry through the last lane,
so archived_records and require_known let the later cleanup checks account for them.
"""
import hashlib,json,os,stat,time
from pathlib import Path
import experiments,ownership_registry,parallel as predecessor,pi_lab as lab,resources
import stage_control as controls

LANES=('registry-inspect','registry-recover','registry-compact')
ARCHIVE=ownership_registry.ARCHIVE_NAME


def planned(lock_file):
    """Only a dedicated lease: compaction would archive the records of every other user of a shared one."""
    return list(LANES) if lock_file else []


def archived_records(folder):
    """The released records that compaction moved out of this registry, oldest first."""
    try:fd=os.open(Path(folder)/ARCHIVE,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:return []
    with os.fdopen(fd,'rb') as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):raise RuntimeError('Registry archive is not a regular file')
        # A torn last line belongs to an interrupted compaction, which removed none of its records.
        return [json.loads(line) for line in stream.read().split(b'\n')[:-1]]


def require_known(root,records):
    """Every record seen before the compaction is still in the registry or in its archive."""
    path=Path(root)/'registry-known.json'
    if path.exists() and not set(experiments.read_json(path)['launch_ids'])<=set(records):
        raise RuntimeError('A record is missing from the registry and from its archive')


def observe(folder):
    """The registry directory: identity and content of every entry, the committed records and the archive."""
    folder=Path(folder);files={}
    for path in (folder,*sorted(folder.iterdir())):
        info=path.lstat()
        files['.' if path==folder else path.name]={'mode':oct(info.st_mode),'inode':info.st_ino,'size':info.st_size,'mtime_ns':info.st_mtime_ns,
            'sha256':hashlib.sha256(path.read_bytes()).hexdigest() if stat.S_ISREG(info.st_mode) else None}
    return {'files':files,'records':{r['launch_id']:r for r in predecessor.registry_records()},'archive':archived_records(folder)}


def current():return observe(lab.default_lock_file()+'.registry')


def command(root,label,argv,environment):
    remaining=experiments.read_json(root/'budget.json')['phase_deadline']-time.monotonic()
    result=predecessor.invoke(root,label,[*argv,'--lock-file',lab.default_lock_file(),'--lock-wait-seconds','30'],min(60,remaining),environment)
    return {'exit_code':result['exit_code'],'report':experiments.read_json(root/'commands'/label/'stdout.json')}


def next_admission():
    """What the next client of the lease meets: admitted or refused, and the records it leaves unreleased."""
    try:
        with resources.admission_lock(lab.default_lock_file()) as registry:
            return {'admitted':True,'reason':None,'unreleased':[r['launch_id'] for r in registry.load() if r['status']!='released']}
    except resources.AdmissionError as exc:return {'admitted':False,'reason':exc.reason,'unreleased':None}


def absent(names):
    try:
        for name in names:predecessor.absence(name)
    except RuntimeError:return False
    return True


def inspect_lane(root,manifest,environment):
    before=current()
    return {'before':before,'command':command(root,'registry-inspect',['registry-inspect'],environment),'after':current()}


def recover_lane(root,manifest,environment):
    # The owner is killed while its writer runs: nothing but the command reconciles the record it leaves.
    with predecessor.owner_process(root,predecessor.primary_core_image(manifest),'registry-recover',1) as (process,ready):
        process.kill();process.wait(timeout=5)
        output=root/'registry-lanes/recovery';before=current()
        outcome=command(root,'registry-recover',['registry-recover','--output-dir',str(output)],environment)
        receipt=output/'recovery.json'
        return {'retained':ready['launch_ids'],'before':before,'command':outcome,'receipt':experiments.read_json(receipt) if receipt.exists() else None,
                'after':current(),'containers_absent':absent(ready['containers']),'admission':next_admission()}


def compact_lane(root,manifest,environment):
    # A second lost owner supplies the unreleased record that compaction has to leave alone.
    with predecessor.owner_process(root,predecessor.primary_core_image(manifest),'registry-compact',1) as (process,ready):
        process.kill();process.wait(timeout=5)
        before=current();controls.atomic(root/'registry-known.json',{'launch_ids':sorted({*before['records'],*(r['launch_id'] for r in before['archive'])})})
        dry=command(root,'registry-compact-dry-run',['registry-compact','--dry-run'],environment);after_dry_run=current()
        real=command(root,'registry-compact',['registry-compact'],environment);after=current()
        return {'retained':ready['launch_ids'],'before':before,'dry_run':dry,'after_dry_run':after_dry_run,'command':real,'after':after,
                'admission':next_admission(),'containers_absent':absent(ready['containers'])}


def require(condition,message):
    if not condition:raise RuntimeError(message)


def succeeded(outcome,document,status):
    report=outcome['report']
    require(outcome['exit_code']==0 and (report.get('document_type'),report.get('status'),report.get('exit_code'))==(document,status,0),
            'The registry command did not end as '+status)
    return report


def admits(record):
    require(record['admission']=={'admitted':True,'reason':None,'unreleased':[]},'The next admission did not succeed')
    require(record['containers_absent'] is True,'The container of the lost owner is still there')


def inspect_oracle(record):
    before=record['before'];report=succeeded(record['command'],'registry_inspection','OBSERVED')
    require(before['records'] and all(r['status']=='released' for r in before['records'].values()),'The inspected registry is empty or not healthy')
    require(report['before']['total']==len(before['records']) and report['pending_launch_ids']==[],'The inspection reports another registry')
    require(record['after']==before,'The inspection changed the registry')


def recover_oracle(record):
    before,after=record['before']['records'],record['after']['records'];retained=record['retained'];receipt=record['receipt']
    require(retained and all(before.get(i,{}).get('status') not in (None,'released') for i in retained),'No ownership was retained before the recovery')
    report=succeeded(record['command'],'registry_recovery','RECONCILED')
    require(isinstance(receipt,dict) and report.get('receipt_persistence')=='confirmed','The recovery receipt is missing')
    require(receipt.get('invocation_id')==report['invocation_id'] and receipt.get('status')=='RECONCILED' and receipt.get('reconciliation')=='completed',
            'The recovery receipt does not record this recovery')
    require(sorted(receipt.get('transitions',[]))==sorted([i,before[i]['status'],'released'] for i in retained),'The recovery receipt names other transitions')
    require(after=={**before,**{i:{**before[i],'status':'released'} for i in retained}},'The registry does not hold exactly the recovered records')
    admits(record)


def compact_oracle(record):
    before,after=record['before'],record['after']
    released={i:r for i,r in before['records'].items() if r['status']=='released'}
    kept={i:r for i,r in before['records'].items() if i not in released}
    require(released and set(kept)==set(record['retained']),'The registry did not hold released records and exactly the retained one')
    counts={'selected':len(released),'already_archived':0,'before':{'records':len(before['records'])}}
    report=succeeded(record['dry_run'],'registry_compaction','DRY_RUN')
    require({k:report.get(k) for k in counts}==counts and report.get('archived')==0,'The dry run counts other records')
    require(record['after_dry_run']==before,'The dry run changed the registry')
    report=succeeded(record['command'],'registry_compaction','COMPACTED')
    require({k:report.get(k) for k in counts}==counts and report.get('archived')==len(released) and report.get('after')=={'records':len(kept)},
            'The compaction counts other records')
    earlier=len(before['archive']);lines=after['archive'][earlier:]
    require(after['archive'][:earlier]==before['archive'],'The compaction changed earlier archive lines')
    archived={line['launch_id']:line for line in lines}
    require(set(released)<=set(archived),'The archive lacks a released record')
    require(len(lines)==len(released),'The archive holds a line that is not one released record')
    require(all(type(archived[i].get('archived_at')) is str and {k:v for k,v in archived[i].items() if k!='archived_at'}==r for i,r in released.items()),
            'An archived record differs from the released record')
    names={i+'.json' for i in kept}
    require(after['records']==kept and all(after['files'].get(n)==before['files'][n] for n in names),'The compaction touched an unreleased record')
    require(set(after['files'])=={'.',ARCHIVE,*names},'The compaction left or added another entry')
    require(after['files']['.']['mode']==before['files']['.']['mode'] and after['files'][ARCHIVE]['mode']==oct(stat.S_IFREG|0o600),'The registry or its archive is not owner-only')
    admits(record)


RUN={'registry-inspect':(inspect_lane,inspect_oracle),'registry-recover':(recover_lane,recover_oracle),'registry-compact':(compact_lane,compact_oracle)}


def run(lane,root,manifest,environment):
    collect,oracle=RUN[lane];folder=root/'registry-lanes';folder.mkdir(exist_ok=True)
    controls.atomic(folder/(lane+'.json'),collect(root,manifest,environment))
    oracle(experiments.read_json(folder/(lane+'.json')))
