#!/usr/bin/env python3
"""Check the direct retry policy with reviewed Pi and a loopback-only provider."""
import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

from scripted_reply_caps import MODEL, SKILL, WORKER
from test_first_run import KEY, NEWEST, stub
from evidence import analyze
from outcomes import _provider_errors
from pi_contract import TRANSIENT_RETRY_RELEASES
from segments import aggregate
from usage_contract import combine

sys.path.insert(0,str(SKILL.parent/'tools'/'qualification'))
import indexed


WORKER_WITH_DELAY = WORKER.replace('sys.exit(worker.agent(endpoint, task))', '''
class DelayedOutput:
    buffer = property(lambda self: self)

    def __init__(self, stream):
        self.stream = stream.buffer
        self.tail = b''
        self.schedules = 0

    def write(self, data):
        self.stream.write(data)
        lines = (self.tail + data).split(b'\\n')
        self.tail = lines.pop()
        self.schedules += sum(b'"auto_retry_start"' in line for line in lines)

    def flush(self):
        if self.schedules == 2 and not (root/'delayed-output').exists():
            import time
            (root/'delayed-output').touch()
            time.sleep(2.4)
        self.stream.flush()

sys.stdout = DelayedOutput(sys.stdout)
sys.exit(worker.agent(endpoint, task))
''')


def qualification_receipt(run, endpoint, trace, settings, evidence):
    """Put the observed worker trace into a synthetic qualification primary."""
    stage_id=str(uuid.uuid4());segment_id=str(uuid.uuid4());label='agent-1-smoke'
    logs=run/label/'segments'/segment_id;logs.mkdir(parents=True)
    shutil.copyfile(trace,logs/'stdout.jsonl')
    shutil.copyfile(settings,logs/'emitted-agent-settings.json')
    process={'exit_code':0,'cleanup_confirmed':True}
    segment={'ordinal':1,'stage_id':stage_id,'segment_id':segment_id,'session_id':evidence['session_id'],
             'process':process,'evidence':evidence}
    invocation=aggregate([segment],endpoint['model'],[],set())
    usage=combine([evidence['usage']])
    total=usage['categories']['total']
    agent={'logs':label,'provider_retries':invocation['provider_retries'],'process':{
        **process,'segments':[segment],'evidence':invocation,'usage':usage,
        'stage_turns':evidence['events']['turn_start'],'stage_reported_tokens':total['reported'],
        'reported_tokens_counted':total['known_sum']}}
    observed={k:v for k,v in endpoint.items() if not k.endswith('base_url')}
    observed['routes']={k:{'url':endpoint[k]} for k in ('base_url','host_base_url')}
    record={'run_id':run.name,'status':'PASS','exit_code':0,'sealed':True,'endpoint':observed,
            'invocation':{'status':invocation['invocation_status']},'measurement':{'usage':usage},
            'agents':[agent],'checks':[{'process':process}]}
    receipts=run/'stages'/stage_id/'segments';receipts.mkdir(parents=True)
    indexed.controls.atomic(receipts/(segment_id+'.json'),segment)
    indexed.controls.atomic(run/'result.json',record)
    return record


def qualification_check(root, release, endpoint, trace, settings, evidence):
    batch={'id':'direct-explicit','release':release,'lane':'legacy-explicit','real_model':True,'cells':1}
    campaign_endpoint={k:v for k,v in endpoint.items() if k!='transient_retries'}
    manifest={'batches':[batch],'profiles':{'b':{'configuration':{'endpoint':campaign_endpoint}}},
              'direct_provider_retries':indexed.direct_retry_policy([batch])}
    run=root/'batches'/batch['id']/'standalone-runs'/(batch['id']+'-baseline-0')/'runs'/str(uuid.uuid4())
    record=qualification_receipt(run,endpoint,trace,settings,evidence)
    retained=indexed.direct_retry_accounting(root,batch,manifest)
    retries=indexed.finish_direct_retries(root,manifest,{'batches':[{'id':batch['id'],'direct_provider_retries':retained}]})
    total=record['measurement']['usage']['categories']['total']
    assert retries==evidence['provider_retry_replays'] and total['known_sum']==13
    assert total['reported']==(None if retries else 13)
    return {'retries':retries,'reported_total_tokens':total['reported'],'counted_tokens':total['known_sum']}


def respond(handler, action):
    if action=='permanent':
        return handler.send({'error':{'message':'Synthetic authentication refused'}},401)
    if action=='timeout':
        return handler.send({'error':{'message':'Synthetic connection timeout'}},408)
    handler.send_response(200)
    handler.send_header('Content-Type','text/event-stream')
    handler.end_headers()
    delta={'role':'assistant'}
    if action=='tool':
        delta['tool_calls']=[{'index':0,'id':'fixture-read','type':'function',
                              'function':{'name':'read','arguments':'{"path":"input.txt"}'}}]
    if action=='success':
        delta['content']='OK'
    finish='tool_calls' if action=='tool' else 'stop'
    chunks=[(delta,None)] if action=='drop' else [(delta,None),({},finish)]
    for data,stop in chunks:
        event={'id':'fixture-stream','object':'chat.completion.chunk','created':0,'model':MODEL,
               'choices':[{'index':0,'delta':data,'finish_reason':stop}]}
        if stop:
            event['usage']={'prompt_tokens':12,'completion_tokens':1,'total_tokens':13}
        handler.wfile.write(('data: '+json.dumps(event)+'\n\n').encode())
    if action!='drop':
        handler.wfile.write(b'data: [DONE]\n\n')
    handler.close_connection=True


def run_case(root,server,env,release,name,actions,expected,*,interrupt=False,delay_output=False):
    root.mkdir()
    for folder in ('inbox','outbox'):
        (root/folder).mkdir()
    (root/'input.txt').write_text('Synthetic input.\n')
    requests=[]

    def complete(handler,body):
        if handler.path!='/v1/chat/completions' or body.get('model')!=MODEL or body.get('stream') is not True:
            return handler.send({'error':'Unexpected scripted route or request'},400)
        action=actions[len(requests)] if len(requests)<len(actions) else 'unexpected'
        requests.append(action)
        if action=='unexpected':
            return handler.send({'error':'Request count exceeded fixture'},400)
        respond(handler,action)

    server.complete=complete
    endpoint={'base_url':f'http://127.0.0.1:{server.server_port}/v1','model':MODEL,
              'context_window':32768,'max_tokens':1024,'reasoning':False,'transient_retries':1}
    endpoint['host_base_url']=endpoint['base_url']
    task={'pi_release':release,'session_id':str(uuid.uuid4()),'prompt':'Reply with OK.',
          'access':'ro','tools':['read'],'max_turns':12,'max_total_tokens':128000,'timeout_seconds':30}
    trace=root/'stdout.jsonl';stderr=root/'stderr.log'
    command=[sys.executable,'-c',WORKER_WITH_DELAY if delay_output else WORKER,str(SKILL/'runtime')]
    with trace.open('wb') as stdout,stderr.open('wb') as errors:
        with subprocess.Popen(command,cwd=root,env={**env,'PI_CODING_AGENT_DIR':str(root/'agent')},
                              stdin=subprocess.PIPE,stdout=stdout,stderr=errors) as process:
            try:
                process.stdin.write(json.dumps([endpoint,task]).encode())
                process.stdin.close()
                if interrupt:
                    deadline=time.monotonic()+15
                    while b'"auto_retry_start"' not in trace.read_bytes():
                        if process.poll() is not None or time.monotonic()>=deadline:
                            raise AssertionError('No retry schedule to interrupt')
                        time.sleep(.01)
                    process.send_signal(signal.SIGINT)
                code=process.wait(timeout=35)
            finally:
                if process.poll() is None:
                    process.send_signal(signal.SIGINT)
                    process.wait(timeout=5)

    evidence=analyze(trace,MODEL,[],code,release=release,provider_retries=1)
    stops=[event['message'].get('stopReason') for event in map(json.loads,trace.read_text().splitlines())
           if event.get('type')=='message_end' and event['message']['role']=='assistant']
    actual=(len(requests),evidence['provider_retries']['attempts'],evidence['provider_retry_replays'],
            code,stops,evidence['invocation_status'],_provider_errors({'evidence':evidence}))
    print(json.dumps({'case':name,'release':release,'requests':requests,'scheduled_retries':actual[1],
                      'replays':actual[2],'worker_exit':code,'assistant_stops':stops,
                      'invocation':actual[5],'unabsorbed_errors':actual[6],'errors':evidence['errors']}),flush=True)
    if actual!=expected:
        raise AssertionError(f'{name}: expected {expected!r}, observed {actual!r}\n{stderr.read_text()}')
    settings=root/'agent'/'settings.json'
    assert json.loads(settings.read_text())['retry']=={'enabled':True,'maxRetries':1,'baseDelayMs':2000,'provider':{'maxRetries':0}}
    if delay_output:
        assert (root/'delayed-output').is_file()
        assert 'transient provider retry budget exhausted' in stderr.read_text()
    if evidence['agent_invocation_verified']:
        print(json.dumps({'case':name,'qualification':qualification_check(root,release,endpoint,trace,settings,evidence)}),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pi',type=Path,required=True)
    parser.add_argument('--release',choices=TRANSIENT_RETRY_RELEASES,default=NEWEST)
    args=parser.parse_args()
    node=shutil.which('node')
    if not node or not args.pi.is_file():
        parser.error('A local reviewed Pi executable and Node.js are required')
    cases=[
        ('clean',['success'],(1,0,0,0,['stop'],'verified',0)),
        ('first-loss',['drop','success'],(2,1,1,0,['error','stop'],'verified',0)),
        ('timeout-response',['timeout','success'],(2,1,1,0,['error','stop'],'verified',0)),
        ('double-loss',['drop','drop'],(2,1,1,0,['error','error'],'invalid',1)),
        ('permanent-refusal',['permanent'],(1,0,0,0,['error'],'invalid',1)),
        ('interrupted-backoff',['drop'],(1,1,0,130,['error'],'invalid',1)),
        ('later-loss',['drop','tool','drop'],(3,2,1,124,['error','toolUse','error'],'invalid',1)),
        ('later-loss-delayed-output',['drop','tool','drop'],(3,2,1,124,['error','toolUse','error'],'invalid',1)),
    ]
    with tempfile.TemporaryDirectory() as td:
        root=Path(td).resolve();bin_dir=root/'bin';bin_dir.mkdir()
        (bin_dir/'pi').symlink_to(args.pi.resolve())
        (bin_dir/'node').symlink_to(node)
        env={'HOME':str(root),'TMPDIR':str(root),'PATH':str(bin_dir)+os.pathsep+os.defpath,
             'PI_LAB_API_KEY':KEY,'PI_OFFLINE':'1','PYTHONDONTWRITEBYTECODE':'1'}
        server,thread=stub()
        try:
            for name,actions,expected in cases:
                run_case(root/name,server,env,args.release,name,actions,expected,
                         interrupt=name=='interrupted-backoff',delay_output=name=='later-loss-delayed-output')
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)


if __name__=='__main__':
    main()
