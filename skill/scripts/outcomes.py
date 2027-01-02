"""Versioned attempt records and one-way finalization, independent of Docker."""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

import stage_control as controls
from diagnostics import ContainerStartError, ENVIRONMENT_STATE_CODES, LabError, default_remedy, failure_text
import reasons
import lab_env
import secret_store
from resources import admission_diagnostic
from application_credentials import CredentialError, Redactor
import key_rules
import run_store


def _budget_cause(exc):
    """A budget or contract error names its own cause: a document that is not valid is the plan's fault,
    an accounting that is unavailable is the runner's, and any other answer is not a blocker."""
    reason = getattr(exc, 'reason', None)
    if reason in ('contract_invalid', 'request_invalid'):
        return 'invalid-plan'
    return 'accounting-unavailable' if reason == 'accounting_unavailable' else reasons.INTERNAL_ERROR


# Classes the runner defines, by what went wrong. Matched by name along the class hierarchy, so a
# subclass follows its parent; a class that mixes causes has a subclass for each, made where the
# error is raised. A class not listed here is internal-error. A value may be a function of the error.
CAUSES={'ProfileError':'unsupported-agent-profile','ScorerError':'invalid-plan','ContractError':_budget_cause,
        'PreparationError':'invalid-plan','VariantError':'invalid-experiment','ApplicationExecutionError':'accounting-unavailable',
        'ApplicationExperimentError':'invalid-experiment','ExperimentError':'invalid-experiment',
        'ExperimentBusy':'experiment-busy','ExperimentStateError':'experiment-state-unsafe',
        'BudgetError':_budget_cause,'PatchError':'unsafe-workspace-patch','EndpointResponseError':'endpoint-error',
        'BuildError':'image-build-failed','BrowserPolicySelectionError':'browser-policy-invalid',
        'BrowserPolicyFileError':'runtime-modified','DeclaredOutputError':'invalid-plan',
        'GatewayStateError':'gateway-state-unusable'}
CLASS_NAME=re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}')
COMMAND_FAILURE_EXITS = {'missing-secret': 3, reasons.INTERNAL_ERROR: 70}


# The output state of the running command, shared with pi_lab (which reads and updates this object).
OUTPUT = {'format': 'text', 'op': None, 'document': False, 'short_key': False, 'kernel_filters': False, 'moved': None}


def reason_of(exc):
    """The reason code of any exception: always a code from reasons.py, never a class name.

    A LabError, EnvError, SecretError or ControlError names its own code; any other class is mapped by
    what it says went wrong, and what the runner does not expect is internal-error."""
    if isinstance(exc, (LabError, lab_env.EnvError, secret_store.SecretError, controls.ControlError)):
        code = exc.reason if isinstance(exc.reason, str) else ''
        if code in reasons.CODES:
            return code
        if isinstance(exc, lab_env.EnvError):
            return ENVIRONMENT_STATE_CODES.get(exc.state, reasons.INTERNAL_ERROR)
        return reasons.INTERNAL_ERROR
    if isinstance(exc, CredentialError):
        return CredentialError.reason
    for kind in type(exc).__mro__:
        cause = CAUSES.get(kind.__name__)
        if callable(cause) and kind.__module__ != 'builtins':
            cause = cause(exc)
        if cause in reasons.CODES and kind.__module__ != 'builtins':
            return cause
    return reasons.INTERNAL_ERROR


def own_remedy(exc):
    """The remedy that a raise site wrote for its own cause, '' when it wrote none.

    A LabError and a SecretError carry `remedy`, an EnvError `advice`, and an experiment error the remedy of its
    input file; the table's text for the code is the default. An exception of any other class is not trusted to name
    its remedy, whatever attributes it has: the class is matched by name, as CAUSES does for the experiment errors."""
    if not (isinstance(exc, (LabError, lab_env.EnvError, secret_store.SecretError))
            or any(kind.__name__ == 'ExperimentError' and kind.__module__ != 'builtins' for kind in type(exc).__mro__)):
        return ''
    text = getattr(exc, 'remedy', '') or getattr(exc, 'advice', '')
    return text if isinstance(text, str) else ''


def failure_fields(exc, admission):
    """Only the admission catalog and runner-owned errors supply diagnostic fields."""
    if admission is not None:
        return admission
    code = reason_of(exc)
    remedy = own_remedy(exc) or default_remedy(code)
    return {'reason': code, 'remedy': remedy}


def error_digest(exc):
    return hashlib.sha256(str(exc).encode('utf-8', 'backslashreplace')).hexdigest()


def initial():
    return {'schema':2,'document_type':'run_result','run_id':str(uuid.uuid4()),
            'attempt_id':str(uuid.uuid4()),'experiment_id':None,'trial_id':None,
            'attempt_index':1,'retry_of_attempt_id':None,'status':'RUNNING',
            'started_at':controls.now(),'run_dir':None,'workspace':None,
            'infrastructure':{'status':'not_started','phase':'evidence_destination','reason':None},
            'invocation':{'status':'not_started','attempted_stages':0},
            'termination':{'reason':'not_started','trigger':None,'process_exit_code':None},
            'scoring':{'status':'not_started','reason':None,'results':[]},
            'task_result':{'status':'unknown','score':None,'test_counts':None},
            'assistance':{'status':'autonomous','intervention_ids':[]},
            'protected_inputs':{'status':'unknown'},'changes':None,'agents':[],'checks':[],'sealed':False,'disk_bytes':None}


def status(record):
    """Derive the run status and command exit from the recorded facts."""
    outcome, code = _stage_status(record)
    infrastructure = record['infrastructure']
    if 'command_failure' not in infrastructure:
        return outcome, code
    failure = infrastructure['command_failure']
    digest = infrastructure.get('error_digest')
    if (infrastructure['status'] != 'failed' or not isinstance(failure, str)
            or failure not in COMMAND_FAILURE_EXITS or infrastructure.get('reason') != failure
            or not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest)):
        raise ValueError('Inconsistent command failure classification')
    return outcome, COMMAND_FAILURE_EXITS[failure]


def _stage_status(record):
    if record['termination']['reason']=='cancelled':return 'INTERRUPTED',2
    if record['infrastructure']['status']!='ready' and record['invocation']['status']=='not_started':return 'BLOCKED',2
    native_ok=True
    import native_budget_reporting
    declared=record.get('native_tool_budgets')
    try:
        required=[]
        if declared is not None:
            if (type(declared) is not dict or set(declared)!={'schema','scope','stages'}
                    or type(declared['schema']) is not int or declared['schema']!=1
                    or declared['scope']!=native_budget_reporting.SCOPE
                    or type(declared['stages']) is not list or not 1<=len(declared['stages'])<=8):raise ValueError()
            required=[stage['stage'] for stage in declared['stages']]
        native=native_budget_reporting.record_projection(record,required_stages=required)
        if native is not None:
            native_ok=all(stage['accounting']=='available' and stage['error'] is None for stage in native['stages'])
        if declared is not None and native!=declared:native_ok=False
    except (KeyError,ValueError,TypeError):native_ok=False
    application_ok=True
    if 'application_execution' in record or 'application_completion' in record:
        import application_completion
        try:
            marker=record.get('application_execution')
            if (type(marker) is not dict or set(marker)!={'schema','plan_sha256','required_stages'}
                    or type(marker['schema']) is not int or marker['schema']!=1):raise ValueError()
            import application_contracts
            application_contracts.sha256(marker['plan_sha256'],'/application_execution/plan_sha256')
            application_contracts.unique_strings(marker['required_stages'],'/application_execution/required_stages',8,1)
            application_ok=application_completion.gate(record.get('application_completion'),required_stages=marker['required_stages'])
        except (ValueError,TypeError,KeyError):application_ok=False
    gates=(native_ok and application_ok and record['infrastructure']['status']=='ready' and record['termination']['reason']=='completed'
           and record['invocation']['status'] in ('verified','recovered')
           and record['scoring']['status']=='completed' and record['task_result']['status']=='pass'
           and record['protected_inputs']['status']=='unchanged')
    if not gates:return 'FAIL',1
    if record['invocation']['status']=='recovered':return 'RECOVERED',1
    if record['assistance']['status']=='assisted':return 'ASSISTED',1
    return 'PASS',0


# One closed outcome for callers. Derived from recorded fields and retained trace
# evidence only; never from log text. EVALUATION-CONTRACT.md lists the precedence.
VERDICT_OUTCOMES=('pass','pass_recovered','pass_assisted','check_failed','agent_incomplete','protected_input_changed',
                  'turn_limit','token_limit','repeated_tool_call','agent_timeout','log_limit','out_of_memory',
                  'endpoint_unreachable','endpoint_auth_failed','endpoint_error','setup_failed','blocked',
                  'infrastructure_fault','cancelled')
VERDICT_ATTRIBUTIONS=('none','model','endpoint','configuration','infrastructure','operator')
VERDICT_PHASES=('admission','image','preflight','setup','agent','check','cleanup')
OUTCOME_ATTRIBUTION={'pass':'none','pass_recovered':'none','pass_assisted':'none',
    'check_failed':'model','agent_incomplete':'model','protected_input_changed':'model','turn_limit':'model',
    'token_limit':'model','repeated_tool_call':'model','agent_timeout':'model','log_limit':'model',
    'endpoint_unreachable':'endpoint','endpoint_auth_failed':'endpoint','endpoint_error':'endpoint',
    'setup_failed':'configuration','out_of_memory':'configuration',
    'infrastructure_fault':'infrastructure','cancelled':'operator'}
# Attribution of a blocked run by its recorded infrastructure reason. Configuration is the
# caller's input (plan, project, endpoint, key, image choice, options); infrastructure is the
# host (Docker, admission lock, launch registry, inference queue, the runner itself). A reason
# absent from this closed table, including any other exception class name, is infrastructure.
# Both sets come from reasons.py. The class names are what records of earlier releases carry for
# errors without a code; they stay configuration so that those records keep their attribution.
BLOCKED_CONFIGURATION=reasons.codes_with(reasons.CONFIGURATION)|{'LabError','ScorerError','ProfileError','JSONDecodeError'}
BLOCKED_INFRASTRUCTURE=reasons.codes_with(reasons.INFRASTRUCTURE)
# Reason codes that name the model endpoint; either spelling of the separator is read.
ENDPOINT_REASONS={'endpoint-unreachable':'endpoint_unreachable','endpoint-auth-failed':'endpoint_auth_failed',
                  'endpoint-error':'endpoint_error','chat-failed':'endpoint_error',
                  'endpoint-redirected':'endpoint_error','preflight-failed':'endpoint_error'}
# What a preflight can find wrong in the endpoint file although the server answered: before any agent such a run is
# blocked, as the caller has to act.
PREFLIGHT_INPUT_REASONS=('model-not-found','context-too-small')
LIMIT_OUTCOMES={'turn_limit':'turn_limit','token_limit':'token_limit','repeated_tool_call':'repeated_tool_call',
                'timeout':'agent_timeout','log_limit':'log_limit'}
INFRASTRUCTURE_PHASES={'image':'image','preflight':'preflight','setup':'setup','agents':'agent','finished':'check'}
# Fields a supervisor or the parent sets on a stage result when its own machinery failed.
SUPERVISOR_FAULTS=('native_tool_budget_error','recovery_error','observation_error','budget_error','capture_errors')
BUDGET_LIMITS=('timeout_seconds','max_turns','max_total_tokens')


def blocked_attribution(reason):
    return 'configuration' if isinstance(reason,str) and reason in BLOCKED_CONFIGURATION else 'infrastructure'


def _section(record,name):
    value=record.get(name) if isinstance(record,dict) else None
    return value if isinstance(value,dict) else {}


def _rows(record,name):
    value=record.get(name) if isinstance(record,dict) else None
    return [row for row in value if isinstance(row,dict)] if isinstance(value,list) else []


def _text(value):return value if isinstance(value,str) else None


def _label(row):return _text(row.get('logs')) or _text(row.get('name')) if row else None


def _trace(process):
    """Evidence of the last Pi process of a stage: the final segment, else the stage itself."""
    segments=_rows(process,'segments')
    if segments and isinstance(segments[-1].get('evidence'),dict):return segments[-1]['evidence']
    return _section(process,'evidence')


def _completed(process):
    evidence=_section(process,'evidence')
    return evidence.get('completion_verified',evidence.get('agent_invocation_verified')) is True


def _stopped_on_request(process):
    """An interrupt that was asked for reached the agent of this stage before it had finished.

    An agent that had ended by itself, well or not, was not stopped: its trace is settled without an abort."""
    if not process.get('interrupts_applied') or _completed(process):return False
    trace=_trace(process)
    if not _section(trace,'events').get('agent_settled'):return True
    return ('aborted' in (trace.get('unsuccessful_messages') or [])
            or 'Pi settled with aborted work; no clean completion' in (trace.get('policy_errors') or []))


def _provider_errors(process):
    """Provider error stops the retry policy did not absorb, counted as evidence.analyze() counts them."""
    trace=_trace(process);stops=trace.get('unsuccessful_messages')
    errors=stops.count('error') if isinstance(stops,list) else 0
    retries=trace.get('provider_retries')
    if isinstance(retries,dict) and retries.get('allowed') and type(retries.get('attempts')) is int:
        replays=trace.get('provider_retry_replays',retries['attempts'])
        if type(replays) is int:
            errors-=min(max(replays,0),errors)
    return errors


def _provider_failure_reason(process):
    """The provider stop that ends the stage: an unabsorbed `error`, never a later `length` or `aborted`."""
    return 'error' if _provider_errors(process)>0 else None


def _unconfirmed(process):
    """A supervisor receipt whose container removal was not confirmed."""
    receipt='termination_reason' in process or 'started' in process
    return process.get('termination_reason')=='cleanup_error' or (receipt and process.get('cleanup_confirmed') is not True)


def _unstarted(process):
    """The placeholder recorded when a check stage raised before any supervisor receipt existed."""
    return (bool(process) and process.get('cleanup_confirmed') is not True
            and 'termination_reason' not in process and 'started' not in process)


def _target_missing(row):return _section(row,'scorer').get('reason')=='check-target-missing'


def _out_of_memory(process):
    return ('oom' in (process.get('termination_reason'),process.get('termination_trigger'))
            or _section(process,'container_state').get('OOMKilled') is True)


def _derive(record):
    term=_section(record,'termination');infra=_section(record,'infrastructure');invocation=_section(record,'invocation')
    scoring=_section(record,'scoring');reason=_text(term.get('reason'));trigger=_text(term.get('trigger'))
    agents=_rows(record,'agents');checks=_rows(record,'checks')
    ran=_rows(_section(record,'usage_summary'),'stages');last=ran[-1] if ran else {}
    def process(row):return _section(row,'process')
    def latest(kind):return _text(last.get('stage')) if last.get('kind')==kind else None
    launched=invocation.get('status') not in (None,'not_started') or bool(invocation.get('attempted_stages'))
    prelaunch=infra.get('status')!='ready' and not launched
    failed_process=reason not in (None,'not_started','completed','cancelled')
    code=_text(infra.get('reason'))
    before=INFRASTRUCTURE_PHASES.get(infra.get('phase'),'admission')
    if before in ('admission','image') and last.get('kind') in ('preflight','setup'):before=last['kind']
    here='agent' if launched else before
    # 1. Explicit cancellation.
    if reason=='cancelled':
        phase='check' if launched and scoring.get('status')=='cancelled' else here
        return 'cancelled',phase,latest(phase),'cancelled'
    refusal = _section(record, 'last_process')
    if refusal.get('started') is False and code and refusal.get('launch_failure') == code:
        outcome = 'blocked' if prelaunch and refusal.get('cleanup_confirmed') is True else 'infrastructure_fault'
        return outcome, _text(infra.get('phase')), _text(infra.get('stage')), code
    # Stage failures that a later row names; a run they stopped before launch is not `blocked`.
    unconfirmed=next((row for row in agents+checks if _unconfirmed(process(row))),None)
    cleanup=(unconfirmed is not None or 'cleanup_error' in (reason,trigger)
             or (scoring.get('status')=='skipped' and scoring.get('reason')=='cleanup_unconfirmed'))
    endpoint=ENDPOINT_REASONS.get((code or '').replace('_','-')) if infra.get('status')=='failed' else None
    stage=_text(last.get('stage')) or ''
    preflight=(infra.get('status')=='failed' and failed_process and last.get('kind')=='preflight'
               and (stage=='preflight' or stage.startswith('preflight-'))
               and not (prelaunch and code in PREFLIGHT_INPUT_REASONS))
    lost=trigger=='controller_lost' or code=='controller_lost' or 'controller_interruption' in record
    setup=prelaunch and failed_process and infra.get('phase')=='setup'
    # 2. Blocked before any agent stage was launched.
    if prelaunch and not (cleanup or endpoint or preflight or lost or setup):
        return 'blocked',before,_text(last.get('stage')) if failed_process else None,code
    # 3. A removal that was not confirmed, in any stage.
    if cleanup:
        return 'infrastructure_fault','cleanup',_label(unconfirmed) or _text(last.get('stage')) or _label((agents or [None])[-1]),'cleanup_error'
    # 4. The model endpoint: a failed preflight, or provider errors the retry policy did not absorb.
    if endpoint or preflight:
        named=endpoint or code in PREFLIGHT_INPUT_REASONS
        return endpoint or 'endpoint_error','preflight',stage if preflight else latest('preflight'),code if named else reason
    provider=next((row for row in agents if _provider_errors(process(row))>0 and not _completed(process(row))),None)
    if provider is not None:
        return 'endpoint_error','agent',_label(provider),_provider_failure_reason(process(provider)) or _text(process(provider).get('termination_reason')) or reason
    # 5. The runner, a supervisor, a check launch or a scorer failed.
    if lost:
        phase='check' if launched and scoring.get('status')=='error' else here
        return 'infrastructure_fault',phase,latest(phase),'controller_lost'
    if launched and infra.get('status')=='failed':
        phase='check' if scoring.get('reason')=='scorer_execution_failed' else 'agent'
        return 'infrastructure_fault',phase,latest(phase),code
    for phase,rows in (('agent',agents),('check',checks)):
        for row in rows:
            # A stage that an interrupt stopped may have no session to continue from: the interrupt is its cause.
            fault=next((name for name in SUPERVISOR_FAULTS if process(row).get(name)
                        and not (name=='recovery_error' and _stopped_on_request(process(row)))),None)
            if fault:return 'infrastructure_fault',phase,_label(row),fault
    unstarted=next((row for row in checks if _unstarted(process(row)) and not _target_missing(row)),None)
    if unstarted is not None:return 'infrastructure_fault','check',_label(unstarted),'check_not_started'
    if scoring.get('status')=='error':
        errors=[row for row in checks if _section(row,'scorer').get('status')=='error']
        broken=next((row for row in errors if not _target_missing(row)),None)
        if broken is not None:
            return 'infrastructure_fault','check',_label(broken),_text(_section(broken,'scorer').get('reason')) or _text(scoring.get('reason'))
        if not errors and scoring.get('reason')!='check-target-missing':
            return 'infrastructure_fault','check',None,_text(scoring.get('reason'))
    if scoring.get('status')=='skipped' and scoring.get('reason') in ('workspace_missing','workspace_snapshot_failed'):
        return 'infrastructure_fault','check',None,scoring['reason']
    # 6. A setup command failed.
    if setup:return 'setup_failed','setup',latest('setup'),reason
    # 7. The memory limit killed a stage.
    for phase,rows in (('agent',agents),('check',checks)):
        killed=next((row for row in rows if _out_of_memory(process(row))),None)
        if killed is not None:return 'out_of_memory',phase,_label(killed),'oom'
    if 'oom' in (reason,trigger):return 'out_of_memory',here,latest(here),'oom'
    # 8. An agent stage ran into one of its limits.
    if launched and reason in LIMIT_OUTCOMES:
        limited=next((row for row in agents if process(row).get('termination_reason')==reason),None)
        return LIMIT_OUTCOMES[reason],'agent',_label(limited) or _label((agents or [None])[-1]) or latest('agent'),reason
    # 9. Protected inputs changed.
    if _section(record,'protected_inputs').get('status')=='changed':
        return 'protected_input_changed','agent',_label(agents[0]) if len(agents)==1 else None,'protected_inputs_changed'
    # 10. An interrupt that a person or program asked for stopped the agent.
    unfinished=launched and invocation.get('status') not in ('verified','recovered')
    stopped=next((row for row in agents if _stopped_on_request(process(row))),None)
    if unfinished and stopped is not None:return 'cancelled','agent',_label(stopped),'interrupted'
    # 11. The agent process ended without a verified completion.
    if unfinished:
        open_stage=next((row for row in agents if not _completed(process(row))),None)
        # An interrupt that came after the agent had ended by itself is not what stopped it.
        ended='process_error' if reason=='interrupted' else reason
        return 'agent_incomplete','agent',_label(open_stage) or _label((agents or [None])[-1]) or latest('agent'),ended
    unreported=next((row for row in _rows(_section(record,'application_completion'),'stages')
                     if row.get('status') in ('incomplete','invalid')),None)
    if launched and unreported is not None:
        owner=next((row for row in agents if row.get('name')==unreported.get('stage')),None)
        return 'agent_incomplete','agent',_label(owner),'application_completion_'+unreported['status']
    # 12. A check ran and failed, or the agent removed what the check needs.
    missing=next((row for row in checks if _target_missing(row)),None)
    if missing is not None or scoring.get('reason')=='check-target-missing':
        return 'check_failed','check',_label(missing),'check-target-missing'
    task=_section(record,'task_result').get('status')
    if scoring.get('status')=='completed' and task in ('fail','partial'):
        failing=next((row for row in checks if _section(row,'scorer').get('task_status') in ('fail','partial')),None)
        return 'check_failed','check',_label(failing),'task_'+task
    # 13. The pass outcomes follow the sealed status.
    passed={'PASS':'pass','RECOVERED':'pass_recovered','ASSISTED':'pass_assisted'}.get(record.get('status'))
    if passed:return passed,None,None,reason
    # A failed gate that no row names is never billed to the model.
    return 'infrastructure_fault',here,None,'unclassified'


def verdict(record):
    """Pure. What a caller should act on, as one closed outcome with its attribution.

    The record must already carry the derived status and exit code. Rows are tried
    in the documented order and the first match wins.
    """
    try:outcome,phase,stage,reason=_derive(record)
    except (KeyError,TypeError,ValueError,AttributeError,IndexError):
        # Never let a malformed section stop finalization or blame the model.
        outcome,phase,stage,reason='infrastructure_fault',None,None,'verdict_unavailable'
    attribution=blocked_attribution(reason) if outcome=='blocked' else OUTCOME_ATTRIBUTION[outcome]
    return {'schema':1,'outcome':outcome,'attribution':attribution,'phase':phase,'stage':stage,
            'reason':reason,'exit_code':record.get('exit_code') if isinstance(record,dict) else None}


def verdict_lines(summary):
    """Text view of a recorded verdict for `status`; nothing before finalization."""
    value=summary.get('verdict') if isinstance(summary,dict) else None
    if not isinstance(value,dict) or not isinstance(value.get('outcome'),str):return []
    return ['Verdict: {outcome} (attribution: {attribution}; phase: {phase}; stage: {stage}; reason: {reason}; exit {exit_code})'.format(
        **{key:value.get(key) if value.get(key) is not None else '-' for key in ('outcome','attribution','phase','stage','reason','exit_code')})]


def _wall_seconds(process):
    for value in (_section(process,'timing').get('stage_end_to_end_seconds'),process.get('elapsed_seconds')):
        if type(value) in (int,float):return value
    return None


def _stage_usage(label,kind,process):
    return {'stage':label,'kind':kind,'wall_seconds':_wall_seconds(process)}


def _agent_usage(label,process):
    turns=process.get('stage_turns')
    if type(turns) is not int:
        counts=[_section(_section(segment,'evidence'),'events').get('turn_start',0) if isinstance(segment.get('evidence'),dict) else None
                for segment in _rows(process,'segments')]
        turns=sum(counts) if counts and all(type(count) is int for count in counts) else None
    categories=_section(_section(process,'usage'),'categories')
    tokens={name:_section(categories,name).get('reported') for name in ('input','output','total')}
    # A count the model server did not report for every completed message stays null, never zero.
    tokens={name:value if type(value) is int else None for name,value in tokens.items()}
    tokens['reported']=tokens['total'] is not None
    limits={view:{key:_section(process,source).get(key) if type(_section(process,source).get(key)) is int else None for key in BUDGET_LIMITS}
            for view,source in (('plan','original_limits'),('effective','effective_limits'))}
    return {**_stage_usage(label,'agent',process),'turns':turns,'tokens':tokens,'limits':limits}


def usage_summary(record,observed=None):
    """Pure. One row for each stage the runner launched, in launch order.

    `observed` is stage_observations() of the run root; without it only the agent
    and check stages held by the record are listed.
    """
    agents={_label(row):_section(row,'process') for row in _rows(record,'agents')}
    checks={_label(row):_section(row,'process') for row in _rows(record,'checks')}
    rows=[];seen=set()
    for item in observed or []:
        label=item.get('stage');process=item.get('process') if isinstance(item.get('process'),dict) else {}
        if not isinstance(label,str) or label in seen:continue
        seen.add(label)
        if label in agents:rows.append(_agent_usage(label,agents[label]))
        elif label in checks:rows.append(_stage_usage(label,'check',checks[label]))
        elif item.get('kind')=='agent':rows.append(_agent_usage(label,process))
        elif item.get('kind')=='check':rows.append(_stage_usage(label,'setup' if label.startswith('setup-') else 'check',process))
        else:rows.append(_stage_usage(label,'preflight',process))
    rows+=[_agent_usage(label,process) for label,process in agents.items() if label not in seen]
    rows+=[_stage_usage(label,'check',process) for label,process in checks.items() if label not in seen]
    return {'schema':1,'stages':rows}


def stage_observations(root):
    """Parent-owned stage records of one run in launch order; an unreadable stage is skipped."""
    rows=[]
    try:paths=list(Path(root).glob('stages/*/descriptor.json'))
    except OSError:return rows
    for path in paths:
        try:
            desc=controls.read(path);state=controls.read(path.with_name('state.json'))
            if not isinstance(desc.get('label'),str) or not isinstance(state.get('started_at'),str):continue
            try:process=controls.read(Path(root)/desc['label']/'process.json')
            except (OSError,ValueError,controls.ControlError):process=None
            rows.append({'stage':desc['label'],'kind':desc.get('kind'),'started_at':state['started_at'],'process':process})
        except (OSError,ValueError,AttributeError,controls.ControlError):continue
    return sorted(rows,key=lambda row:row['started_at'])


def evidence_destination(args):
    """The canonical results directory of a run, once it is known to lie outside the project.

    Only paths are read: nothing is created. The project itself, or a directory inside it, is refused
    with a ValueError."""
    destination=Path(args.results_dir).expanduser().absolute()
    project=Path(args.project).expanduser().absolute() if getattr(args,'project',None) else None
    canonical=destination.resolve()
    if project:
        project_root=project.resolve()
        if any(p==project_root or project_root in p.parents or p==project or project in p.parents for p in (destination,canonical)):
            raise ValueError('unsafe-evidence-destination')
    return canonical


class Attempt:
    def __init__(self,args,record=None):
        self.record=record or initial();self.root=None;self.sealed=None
        # Validate lexical and canonical placement before creating any evidence.
        canonical=evidence_destination(args)
        # Resolve trusted host aliases once; every subsequent component is opened no-follow.
        parent=os.open('/',os.O_RDONLY|os.O_DIRECTORY)
        try:
            for part in canonical.parts[1:]:
                try:child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=parent)
                except FileNotFoundError:
                    os.mkdir(part,0o700,dir_fd=parent)
                    child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=parent)
                os.close(parent);parent=child
            name=self.record['run_id']
            os.mkdir(name,0o700,dir_fd=parent)
            self.root=canonical/name;self.record['run_dir']=str(self.root)
        finally:os.close(parent)
        controls.atomic(self.root/'identity.json',{k:self.record[k] for k in ('schema','run_id','attempt_id')})
        self.persist()

    def publish_latest(self, args):
        """Select this admitted attempt as the latest ordinary run."""
        latest=self.root.parent/'latest'
        try:
            if getattr(args,'_parallel_session',None):return
            if latest.is_symlink():latest.unlink()
            if not latest.exists():latest.symlink_to(self.root)
        except OSError:pass

    @classmethod
    def attach_unsealed(cls,root,record):
        """Parent recovery only, after exclusive leases and independently confirmed cleanup."""
        root=Path(root)
        if root.is_symlink() or (root/'result.json').exists():raise controls.ControlError('Cannot attach sealed/linked attempt')
        identity=controls.read(root/'identity.json')
        if any(identity.get(k)!=record.get(k) for k in ('run_id','attempt_id')):raise controls.ControlError('Recovery identity mismatch')
        result=cls.__new__(cls);result.root=root;result.record=copy.deepcopy(record);result.sealed=None
        # Recovery records what happened to the abandoned attempt under the new supervisor.
        infrastructure = result.record.get('infrastructure')
        if isinstance(infrastructure, dict):infrastructure.pop('command_failure', None)
        result.record['sealed']=False
        return result

    def persist(self):
        if self.sealed is None:controls.atomic(self.root/'summary.json',self.record)

    def cause(self,reason,exit_code=None):
        term=self.record['termination']
        if term['reason'] in ('not_started','completed') or reason in ('cleanup_error','cancelled'):
            if term['reason'] not in ('not_started','completed',reason):term['trigger']=term['reason']
            term['reason']=reason
        if exit_code is not None:term['process_exit_code']=exit_code

    def process(self,result):
        reason=result.get('termination_reason') or ('completed' if result.get('exit_code')==0 else 'process_error')
        if reason=='cleanup_error' and result.get('termination_trigger'):self.cause(result['termination_trigger'],result.get('exit_code'))
        if result.get('exit_code') or reason!='completed':self.cause(reason,result.get('exit_code'))
        if result.get('cleanup_confirmed') is False:self.cause('cleanup_error')

    def fail(self,exc, *, command_failure=None):
        self.record['infrastructure']['status']='failed'
        diagnostic = failure_fields(exc, admission_diagnostic(exc))
        # Keep diagnostic identifiers, never raw exception text/keys/URLs.
        reason = diagnostic['reason']
        guidance = diagnostic.get('remedy', '')
        if isinstance(exc, LabError):
            # The remedy of a raise site may name a value; the table's own text is fixed.
            redactor = Redactor(secret_store.diagnostic_secrets())
            reason = failure_text(reason, redactor)
            if own_remedy(exc):guidance = failure_text(guidance, redactor)
        self.record['infrastructure']['reason'] = reason
        if guidance:self.record['infrastructure']['remedy']=guidance
        else:self.record['infrastructure'].pop('remedy',None)
        if 'registry_diagnostic' in diagnostic:
            self.record['infrastructure']['registry_diagnostic']=diagnostic['registry_diagnostic']
        else:self.record['infrastructure'].pop('registry_diagnostic',None)
        self.record['infrastructure']['error_digest']=error_digest(exc)
        if command_failure is None:
            self.record['infrastructure'].pop('command_failure', None)
        else:
            self.record['infrastructure']['command_failure'] = command_failure
        # The class name of an unexpected error is not lost with its reason; it is a name and never a message.
        name=type(exc).__name__
        if (reason==reasons.INTERNAL_ERROR and not isinstance(exc,(LabError,controls.ControlError)) and admission_diagnostic(exc) is None
                and CLASS_NAME.fullmatch(name)):
            self.record['infrastructure']['error_class']=name
        else:self.record['infrastructure'].pop('error_class',None)
        if isinstance(exc, ContainerStartError):
            process = exc.process
            self.record['infrastructure'].update(phase=exc.phase, stage=exc.stage)
            self.record['last_process'] = process
            self.record['termination'].update(
                reason='not_started' if process.get('cleanup_confirmed') is True else 'cleanup_error',
                trigger=None if process.get('cleanup_confirmed') is True else 'not_started',
                process_exit_code=process.get('docker_exit_code'))
        if self.record['scoring']['status']=='not_started':
            self.record['scoring'].update(status='skipped',reason='infrastructure_failure')
        elif self.record['scoring']['status']=='running':
            self.record['scoring'].update(status='error',reason=reason if isinstance(exc, ContainerStartError)
                                          else 'scorer_execution_failed')

    def cancel(self):
        self.cause('cancelled')
        scoring=self.record['scoring']
        if scoring['status']=='running':scoring.update(status='cancelled',reason='user_cancelled')
        elif scoring['status']=='not_started':scoring.update(status='skipped',reason='user_cancelled')

    def finalize(self):
        if self.sealed is not None:return copy.deepcopy(self.sealed)
        path=self.root/'result.json'
        with controls.lock(self.root):
            if path.exists():
                saved=controls.read(path)
                if saved.get('attempt_id')!=self.record['attempt_id'] or not saved.get('sealed'):
                    raise controls.ControlError('Invalid sealed result identity')
                self.sealed=saved
                return copy.deepcopy(self.sealed)
            self.record['assistance']=controls.assistance(self.root)
            if key_rules.skips_redaction(secret_store.diagnostic_secrets()):self.record['redaction']=key_rules.SKIPPED
            self.record['status'],self.record['exit_code']=status(self.record)
            # Neither addition may stop the one-way seal; both are total over malformed sections.
            try:self.record['usage_summary']=usage_summary(self.record,stage_observations(self.root))
            except (KeyError,TypeError,ValueError,AttributeError):self.record['usage_summary']={'schema':1,'stages':[]}
            self.record['verdict']=verdict(self.record)
            # The space the run directory takes now, before result.json exists: neither it nor the summary
            # that is rewritten after the seal is counted. A tree that cannot be measured leaves null.
            try:self.record['disk_bytes']=run_store.disk_bytes(self.root)
            except (OSError,ValueError,run_store.StoreError):self.record['disk_bytes']=None
            self.record.update(sealed=True,finished_at=controls.now())
            encoded=(json.dumps(self.record,ensure_ascii=False,indent=2)+'\n').encode('utf-8','backslashreplace')
            temp=path.with_name('.result-'+uuid.uuid4().hex)
            published=False
            try:
                fd=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                with os.fdopen(fd,'wb') as f:f.write(encoded);f.flush();os.fsync(f.fileno())
                os.rename(temp,path);published=True
                parent=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
                try:os.fsync(parent)
                finally:os.close(parent)
            except Exception:
                if published:path.unlink()
                self.record['sealed']=False
                raise
            finally:temp.unlink(missing_ok=True)
            self.sealed=copy.deepcopy(self.record)
        # The sealed result is authoritative even if the compatibility view fails.
        try:controls.atomic(self.root/'summary.json',self.sealed)
        except (OSError,ValueError,controls.ControlError):
            import sys
            # In json format stderr holds one failure object at most; this text line is for a person.
            if OUTPUT['format'] != 'json':
                print(json.dumps({'schema':2,'attempt_id':self.record['attempt_id'],
                                  'reason':'progress_view_unavailable','result_persisted':True}),file=sys.stderr)
        return copy.deepcopy(self.sealed)


    def withdraw(self):
        """Take back a seal of this process that nobody was told of: what had to follow it under the lease failed.

        Both views go first, so that a disk that takes no new file keeps no result that says pass."""
        with controls.lock(self.root):
            for name in ('summary.json','result.json'):(self.root/name).unlink(missing_ok=True)
        self.sealed=None;self.record['sealed']=False


def fallback(record,phase,reason, *, status='BLOCKED', exit_code=2):
    result=copy.deepcopy(record)
    result.update(status=status,exit_code=exit_code,sealed=False,persistence='unavailable')
    result['infrastructure'].update(status='failed',phase=phase,reason=reason)
    result['infrastructure'].pop('command_failure', None)
    result['scoring'].update(status='skipped',reason='evidence_unavailable')
    # An ID and sanitized dimensions are retained even if no file could be saved.
    return {k:result[k] for k in ('schema','document_type','run_id','attempt_id','status','exit_code',
                                 'infrastructure','invocation','termination','scoring','task_result','persistence')}
