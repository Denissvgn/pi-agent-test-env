"""Bounded one-slot OpenAI-compatible gateway for cooperating trial tokens.

No headers, request/response bodies, prompts or tokens enter observations.
"""
from collections import deque
import http.client
from http.server import BaseHTTPRequestHandler,HTTPServer
import json
import math
import select
import socket
import sys
from socketserver import ThreadingMixIn
import threading
import time
from urllib.parse import urlsplit

import key_rules
import untrusted

MAX_BODY=2*1024*1024
MAX_REPLY=64*1024*1024
# A host atomic replacement can briefly hide the activation file inside the
# container on shared filesystems such as Docker Desktop bind mounts (measured
# at 1-13 ms). Wait up to about 100 ms to observe the new file.
ACTIVATION_MISSING_RETRIES=20
ACTIVATION_MISSING_DELAY=0.005
ALLOWED={'model','messages','stream','stream_options','max_tokens','max_completion_tokens','temperature','top_p','min_p','top_k',
         'repetition_penalty','seed','tools','tool_choice','parallel_tool_calls','frequency_penalty','presence_penalty','stop',
         'reasoning_effort','enable_thinking','chat_template_kwargs','store'}


# The private http.client members that StrictResponse overrides or reads, and deadline_connection
# sets on each connection. The gateway runs on whatever Python the image ships, so it checks them first.
GATEWAY_HTTP_CLIENT_MEMBERS=('_MAXLINE','_MAXHEADERS','HTTPResponse._read_next_chunk_size',
    'HTTPResponse._read_and_discard_trailer','HTTPResponse._get_chunk_left','HTTPConnection._create_connection')


def _present(check):
    try:return bool(check())
    except AttributeError:return False


def missing_http_client_members(client=http.client):
    checks={'_MAXLINE':lambda:client._MAXLINE,'_MAXHEADERS':lambda:client._MAXHEADERS,
            'HTTPResponse._read_next_chunk_size':lambda:client.HTTPResponse._read_next_chunk_size,
            'HTTPResponse._read_and_discard_trailer':lambda:client.HTTPResponse._read_and_discard_trailer,
            'HTTPResponse._get_chunk_left':lambda:client.HTTPResponse._get_chunk_left,
            # Set per connection by the gateway; it is absent from the class on some Pythons.
            'HTTPConnection._create_connection':lambda:client.HTTPConnection('localhost')._create_connection}
    return [name for name in GATEWAY_HTTP_CLIENT_MEMBERS if not _present(checks[name])]


UNSUPPORTED_PYTHON='gateway-python-unsupported'


def require_http_client(client=http.client):
    missing=missing_http_client_members(client)
    if missing:
        raise SystemExit(f"{UNSUPPORTED_PYTHON}: Python {sys.version.split()[0]} lacks {', '.join(missing)}")


class StrictResponse(http.client.HTTPResponse):
    """Require complete chunk framing before an upstream slot can be released."""
    def _read_next_chunk_size(self):
        line=self.fp.readline(http.client._MAXLINE+1)
        if len(line)>http.client._MAXLINE:raise http.client.LineTooLong('chunk size')
        if not line.endswith(b'\r\n'):raise http.client.IncompleteRead(b'')
        size=line[:-2].split(b';',1)[0]
        if not size or any(c not in b'0123456789abcdefABCDEF' for c in size):
            raise http.client.IncompleteRead(b'')
        return int(size,16)
    def _read_and_discard_trailer(self):
        for unused in range(http.client._MAXHEADERS+1):
            line=self.fp.readline(http.client._MAXLINE+1)
            if len(line)>http.client._MAXLINE:raise http.client.LineTooLong('trailer line')
            if not line.endswith(b'\r\n'):raise http.client.IncompleteRead(b'')
            if line==b'\r\n':return
        raise http.client.HTTPException('Bounded trailer count exceeded')
    def _get_chunk_left(self):
        left=self.chunk_left
        if not left:
            if left is not None and self._safe_read(2)!=b'\r\n':
                raise http.client.IncompleteRead(b'')
            left=self._read_next_chunk_size()
            if left==0:
                self._read_and_discard_trailer();self._close_conn();left=None
            self.chunk_left=left
        return left


def deadline_connection(address,deadline,source_address=None):
    """Bound resolution/address attempts; late DNS results never launch a socket."""
    done=threading.Event();answers=[];errors=[]
    def resolve():
        try:answers.extend(socket.getaddrinfo(*address,0,socket.SOCK_STREAM))
        except OSError as exc:errors.append(exc)
        finally:done.set()
    resolver=threading.Thread(target=resolve,daemon=True);resolver.start()
    remaining=deadline-time.monotonic()
    if remaining<=0 or not done.wait(remaining) or time.monotonic()>=deadline:
        raise TimeoutError('Forward deadline')
    if errors:raise errors[0]
    failure=None
    for family,kind,protocol,unused,target in answers:
        remaining=deadline-time.monotonic()
        if remaining<=0:raise TimeoutError('Forward deadline')
        candidate=socket.socket(family,kind,protocol)
        try:
            candidate.settimeout(remaining)
            if source_address:candidate.bind(source_address)
            candidate.connect(target)
            remaining=deadline-time.monotonic()
            if remaining<=0:raise TimeoutError('Forward deadline')
            # HTTPS wraps this socket next: its handshake gets only the remaining
            # cumulative budget, rather than a fresh timeout after TCP admission.
            candidate.settimeout(remaining)
            return candidate
        except OSError as exc:failure=exc;candidate.close()
    raise failure or OSError('No upstream addresses')


def response_chunks(response,upstream_socket,deadline,maximum):
    """Bound both routes and prove EOF within the cumulative request deadline."""
    total=0
    while True:
        remaining=deadline-time.monotonic()
        if remaining<=0:raise TimeoutError('Forward deadline')
        if response.isclosed():
            if response.length not in (None,0):raise http.client.IncompleteRead(b'')
            return
        if upstream_socket:upstream_socket.settimeout(remaining)
        data=response.read1(65536)
        if time.monotonic()>=deadline:raise TimeoutError('Forward deadline')
        if not data:
            if response.length not in (None,0):raise http.client.IncompleteRead(b'')
            return
        total+=len(data)
        if total>maximum:raise ValueError('Bounded response exceeded')
        yield data


class Gate:
    def __init__(self,limits,clock=time.monotonic,observer=None):
        self.limits=limits;self.clock=clock;self.condition=threading.Condition();self.queue=deque();self.active=None;self.events=[];self.uncertain=False;self.observer=observer
        self.metrics={'forwarded_requests':0,'completed_requests':0,'observed_max_inflight':0,'observed_max_pending':0,
                      'queue_wait_seconds_sum':0.0,'queue_wait_seconds_max':0.0}
    def note(self,kind,queued=0):
        with self.condition:
            if kind=='forwarded':self.metrics['forwarded_requests']+=1
            if kind=='completed':self.metrics['completed_requests']+=1
            self.metrics['observed_max_inflight']=max(self.metrics['observed_max_inflight'],int(self.active is not None))
            self.metrics['observed_max_pending']=max(self.metrics['observed_max_pending'],len(self.queue))
            self.events.append({'kind':kind,'queued':queued,'inflight':int(self.active is not None)})
            if len(self.events)>1024:del self.events[:512]
            if self.observer:self.observer({'inflight':int(self.active is not None),'pending':len(self.queue),'uncertain':self.uncertain,**self.metrics})
    def acquire(self,client,queue_wait_seconds=None):
        window=self.limits['queue_wait_seconds'] if queue_wait_seconds is None else queue_wait_seconds
        ticket=object();deadline=self.clock()+window;start=self.clock()
        with self.condition:
            if self.uncertain or len(self.queue)>=self.limits['max_pending']:return None
            self.queue.append(ticket);self.note('queued',len(self.queue))
            while True:
                if self.uncertain:
                    self.queue.remove(ticket);self.note('queue_cancelled',len(self.queue));self.condition.notify_all();return None
                # Queued EOF removes a caller; forwarded EOF never releases its slot.
                try:
                    if select.select([client],[],[],0)[0] and not client.recv(1,socket.MSG_PEEK):
                        self.queue.remove(ticket);self.note('queue_cancelled',len(self.queue));self.condition.notify_all();return None
                except OSError:
                    self.queue.remove(ticket);self.note('queue_cancelled',len(self.queue));self.condition.notify_all();return None
                now=self.clock();remaining=deadline-now
                if remaining<=0:
                    self.queue.remove(ticket);self.condition.notify_all();self.note('queue_deadline',len(self.queue));return None
                if self.active is None and self.queue[0] is ticket:
                    self.queue.popleft();self.active=ticket;wait=now-start
                    self.metrics['queue_wait_seconds_sum']+=wait;self.metrics['queue_wait_seconds_max']=max(self.metrics['queue_wait_seconds_max'],wait)
                    self.note('forwarded',len(self.queue));return ticket,wait
                self.condition.wait(min(.05,remaining))
    def release(self,ticket,known=True):
        with self.condition:
            if self.active is not ticket:raise ValueError('Inference slot ownership mismatch')
            if known:self.active=None
            else:self.uncertain=True
            self.note('completed' if known else 'quarantined',len(self.queue));self.condition.notify_all()


def validate_request(body,endpoint):
    if not isinstance(body,dict) or set(body)-ALLOWED or body.get('model')!=endpoint['model'] or not isinstance(body.get('messages'),list):
        raise ValueError('Unsupported inference request')
    if not any(name in body for name in ('max_tokens','max_completion_tokens')):
        raise ValueError('Explicit bounded reply cap required')
    for name in ('max_tokens','max_completion_tokens'):
        if name in body and (type(body[name]) is not int or not 1<=body[name]<=endpoint['max_tokens']):raise ValueError('Reply cap exceeds frozen contract')
    if 'stream' in body and type(body['stream']) is not bool:raise ValueError('Invalid stream selection')
    # Both reviewed Pi SDKs explicitly disable provider storage by default.
    # Admit that wire field without permitting storage or coercible substitutes.
    if 'store' in body and body['store'] is not False:raise ValueError('Provider storage must stay disabled')
    if 'stream_options' in body and body['stream_options']!={'include_usage':True}:raise ValueError('Unsupported stream options')
    from pi_contract import SAMPLING_RANGES
    for name,(low,high) in {**SAMPLING_RANGES,'frequency_penalty':(-2,2),'presence_penalty':(-2,2)}.items():
        if name in body and (type(body[name]) not in (int,float) or not low<=body[name]<=high or not math.isfinite(body[name]) or name in ('seed','top_k') and type(body[name]) is not int):
            raise ValueError('Invalid inference setting')
    if 'enable_thinking' in body and type(body['enable_thinking']) is not bool:raise ValueError('Invalid reasoning switch')
    if 'chat_template_kwargs' in body:
        value=body['chat_template_kwargs']
        if not isinstance(value,dict) or set(value)!={'enable_thinking'} or type(value['enable_thinking']) is not bool:raise ValueError('Unsupported reasoning settings')
    if 'reasoning_effort' in body and body['reasoning_effort'] not in ('off','minimal','low','medium','high'):raise ValueError('Unsupported reasoning level')
    for name,value in endpoint.get('sampling',{}).items():
        if body.get(name)!=value:raise ValueError('Frozen sampling setting changed or missing')
    return body


class Scrubber:
    def __init__(self,values,token_prefix=None):
        import re
        if token_prefix is not None and not re.fullmatch('[a-f0-9]{32}',token_prefix):raise ValueError('Invalid opaque token namespace')
        self.tokens=re.compile(token_prefix.encode()+b'[a-f0-9]{32}') if token_prefix else None
        self.patterns=set()
        for value in values:
            if not key_rules.redactable(value):continue
            self.patterns.add(value.encode());current={value}
            for unused in range(3):
                current={json.dumps(text,ensure_ascii=ascii_only)[1:-1] for text in current for ascii_only in (True,False)}
                self.patterns.update(text.encode() for text in current)
        self.patterns.discard(b'');self.carry=max([*(len(p) for p in self.patterns),64 if self.tokens else 1])-1;self.pending=b''
    def feed(self,data,final=False):
        self.pending+=data
        cut=len(self.pending) if final else max(0,len(self.pending)-self.carry)
        # Do not split a known token that begins just before the cut.
        for pattern in self.patterns:
            position=self.pending.find(pattern)
            while position>=0:
                if position<cut<position+len(pattern):cut=position
                position=self.pending.find(pattern,position+1)
        if self.tokens:
            for match in self.tokens.finditer(self.pending):
                if match.start()<cut<match.end():cut=match.start()
        output,self.pending=self.pending[:cut],self.pending[cut:]
        if self.tokens:output=self.tokens.sub(b'[REDACTED]',output)
        for pattern in sorted(self.patterns,key=len,reverse=True):output=output.replace(pattern,b'[REDACTED]')
        return output


def activation_state(path):
    """Bounded no-follow reads, reopening only a verified atomic replacement.

    A briefly missing path is waited out (bounded) rather than reported as
    invalid state; the caller still never authorizes anything it has not read.
    """
    import os,stat
    opened=0;missing=0
    while opened<3:
        try:fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        except FileNotFoundError:
            if missing>=ACTIVATION_MISSING_RETRIES:raise
            missing+=1;time.sleep(ACTIVATION_MISSING_DELAY);continue
        opened+=1
        with os.fdopen(fd,'rb') as source:
            st=os.fstat(source.fileno())
            if st.st_nlink==0:
                try:current=os.stat(path,follow_symlinks=False)
                except FileNotFoundError:continue
                if (st.st_dev,st.st_ino)!=(current.st_dev,current.st_ino):continue
            if not stat.S_ISREG(st.st_mode) or st.st_uid!=os.getuid() or st.st_nlink!=1 or st.st_mode&0o077 or st.st_size>1024*1024:
                raise ValueError('Invalid private activation state')
            raw=source.read(1024*1024+1)
            if len(raw)>1024*1024:raise ValueError('Activation state exceeds bound')
            state=json.loads(raw)
            if not isinstance(state,dict) or set(state)!={'revision','tokens'} or type(state['revision']) is not int or not 0<=state['revision']<=2**31-1 or not isinstance(state['tokens'],list) or len(state['tokens'])>2 or any(not isinstance(token,str) for token in state['tokens']) or len(set(state['tokens']))!=len(state['tokens']):
                raise ValueError('Invalid activation contract')
            return state
    raise ValueError('Activation state changed during bounded observation')


def active_tokens(path):return activation_state(path)['tokens']


class Activation:
    """Acknowledge securely observed revisions; never authorize stale state."""
    def __init__(self,config,gate):
        self.config=config;self.gate=gate;self.lock=threading.Lock()
        self.revision=-1;self.tokens=();self.valid=False
    def refresh(self):
        with self.lock:
            before=(self.valid,self.revision,self.tokens)
            try:
                state=activation_state(self.config['active_tokens_file'])
                revision=state['revision'];tokens=tuple(state['tokens'])
                if revision==self.revision and tokens!=self.tokens:raise ValueError('Activation revision changed')
                # A shared filesystem can present an older secure file after an
                # accepted replacement. It cannot restore an earlier capability.
                if revision>=self.revision:
                    self.revision=revision;self.tokens=tokens;self.valid=True
            except (OSError,ValueError,TypeError):self.valid=False
            if before!=(self.valid,self.revision,self.tokens):
                with self.gate.condition:
                    self.gate.metrics['activation_revision']=self.revision if self.valid else None
                    self.gate.note('activation_observed')
            return self.tokens if self.valid else ()
    def accepted(self):
        with self.lock:return self.tokens if self.valid else ()
    def watch(self,stop):
        while not stop.is_set():
            self.refresh();stop.wait(.05)


def handler(config,gate,activation=None):
    monitored=activation is not None
    activation=activation or Activation(config,gate)
    def held_keys():return [config.get('upstream_key',''),*config.get('redaction_keys',[]),*[r['upstream_key'] for r in config.get('routes',{}).values()],*([] if config.get('token_prefix') else config['tokens'])]
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.0'
        def log_message(self,*unused):pass
        def reply(self,status,value):
            body=json.dumps(value).encode();self.send_response(status);self.send_header('Content-Type','application/json')
            self.send_header('Content-Length',str(len(body)));self.end_headers()
            try:self.wfile.write(body)
            except (BrokenPipeError,ConnectionResetError):pass
        def authorized(self):
            token=self.headers.get('Authorization','').removeprefix('Bearer ')
            if not token or token not in config['tokens']:return None
            if config.get('active_tokens_file'):
                if token not in (activation.accepted() if monitored else activation.refresh()):return None
            return token
        def selected(self,token):
            if 'routes' not in config:return config
            binding=config['tokens'][token]
            return config['routes'][binding['route']]
        def do_GET(self):
            if self.path=='/health':
                with gate.condition:return self.reply(200,{'status':'ready','max_inflight':1,'inflight':int(gate.active is not None),'pending':len(gate.queue),'uncertain':gate.uncertain})
            if self.path!='/v1/models':return self.reply(404,{'error':'route unavailable'})
            if not self.authorized():return self.reply(401,{'error':'unauthorized'})
            return self.forward('GET',None)
        def do_POST(self):
            if self.path!='/v1/chat/completions':return self.reply(404,{'error':'route unavailable'})
            token=self.authorized()
            if token is None:return self.reply(401,{'error':'unauthorized'})
            try:
                if self.headers.get('Transfer-Encoding'):raise ValueError('Unsupported transfer encoding')
                size=int(self.headers.get('Content-Length','0'))
                if not 0<size<=MAX_BODY:raise ValueError('Bounded body required')
                self.connection.settimeout(10);raw=self.rfile.read(size)
                if len(raw)!=size:raise ValueError('Incomplete body')
                validate_request(json.loads(raw),self.selected(token)['endpoint'])
            except (ValueError,OSError):return self.reply(400,{'error':'request outside frozen inference contract'})
            return self.forward('POST',raw)
        def forward(self,method,body):
            token=self.authorized()
            if token is None:return self.reply(401,{'error':'unauthorized'})
            selected=self.selected(token);limits=selected.get('limits',config['limits'])
            grant=gate.acquire(self.connection,limits['queue_wait_seconds'])
            if grant is None:return self.reply(429,{'error':'inference admission unavailable'})
            ticket,wait=grant;connection=None;upstream_socket=None;watchdog=None;sent=False;known=False;forwarded=False
            deadline=time.monotonic()+limits['request_timeout_seconds']
            try:
                if self.authorized()!=token:return self.reply(401,{'error':'unauthorized'})
                endpoint=selected['endpoint'];route=urlsplit(endpoint['base_url'])
                if route.scheme not in ('http','https') or route.username or route.password:raise ValueError('Invalid upstream')
                cls=http.client.HTTPSConnection if route.scheme=='https' else http.client.HTTPConnection
                connection=cls(route.hostname,route.port,timeout=limits['request_timeout_seconds'])
                connection.response_class=StrictResponse
                connection._create_connection=lambda address,timeout,source_address: deadline_connection(address,deadline,source_address)
                headers={'Content-Type':'application/json','Accept-Encoding':'identity'}
                if selected['upstream_key']:headers['Authorization']='Bearer '+selected['upstream_key']
                suffix='/models' if method=='GET' else '/chat/completions'
                forwarded=True
                remaining=deadline-time.monotonic()
                if remaining<=0:raise TimeoutError('Forward deadline')
                # HTTPResponse internally loops over header/chunk/trailer lines.
                # An idle socket timeout cannot bound a continuously slow reply.
                # Shutdown interrupts those reads; completion still requires EOF
                # before the absolute deadline, never merely a local socket close.
                def expire():
                    current=upstream_socket if upstream_socket is not None else connection.sock
                    try:
                        if current is not None:current.shutdown(socket.SHUT_RDWR)
                    except OSError:pass
                watchdog=threading.Timer(remaining,expire);watchdog.daemon=True;watchdog.start()
                connection.connect();upstream_socket=connection.sock
                remaining=deadline-time.monotonic()
                if remaining<=0:raise TimeoutError('Forward deadline')
                upstream_socket.settimeout(remaining)
                connection.request(method,route.path.rstrip('/')+suffix,body=body,headers=headers)
                response=connection.getresponse()
                if time.monotonic()>=deadline:raise TimeoutError('Forward deadline')
                if method=='GET':
                    raw=b''.join(response_chunks(response,upstream_socket,deadline,MAX_BODY))
                    known=True # Complete HTTP EOF proves this discovery request stopped.
                    models=untrusted.loads(raw)
                    if not isinstance(models,dict) or not isinstance(models.get('data'),list) or any(not isinstance(m,dict) for m in models['data']):raise ValueError('Malformed model listing')
                    selected=[m for m in models['data'] if m.get('id')==endpoint['model']]
                    if response.status!=200 or len(selected)!=1:raise ValueError('Exact upstream model unavailable')
                    known=True
                    safe=Scrubber(held_keys(),config.get('token_prefix')).feed(json.dumps({'object':'list','data':selected}).encode(),True)
                    return self.reply(200,json.loads(safe))
                media=response.getheader('Content-Type','application/json').split(';',1)[0].strip().lower()
                # Forward only canonical media types, never provider header values.
                media=media if media in ('application/json','text/event-stream') else 'application/octet-stream'
                self.send_response(response.status);self.send_header('Content-Type',media)
                self.end_headers();sent=True;connected=True
                scrubber=Scrubber(held_keys(),config.get('token_prefix'))
                for data in response_chunks(response,upstream_socket,deadline,MAX_REPLY):
                    safe=scrubber.feed(data)
                    if connected:
                        try:self.wfile.write(safe);self.wfile.flush()
                        except (BrokenPipeError,ConnectionResetError):connected=False;gate.note('client_disconnected')
                known=True
                if connected:
                    try:self.wfile.write(scrubber.feed(b'',True));self.wfile.flush()
                    except (BrokenPipeError,ConnectionResetError):pass
            except (OSError,ValueError,TimeoutError,http.client.HTTPException):
                gate.note('upstream_failure')
                if not sent:self.reply(502,{'error':'upstream request failed'})
            finally:
                if watchdog is not None:watchdog.cancel();watchdog.join()
                if connection is not None:connection.close()
                gate.release(ticket,known=known or not forwarded)
    return Handler


class Server(ThreadingMixIn,HTTPServer):
    daemon_threads=True
    def __init__(self,address,handler,maximum):
        self.slots=threading.BoundedSemaphore(maximum);super().__init__(address,handler)
    def process_request(self,request,address):
        if not self.slots.acquire(False):
            try:request.sendall(b'HTTP/1.0 429 Too Many Requests\r\nContent-Length: 0\r\n\r\n')
            finally:self.shutdown_request(request)
            return
        try:super().process_request(request,address)
        except BaseException:self.slots.release();raise
    def process_request_thread(self,request,address):
        try:super().process_request_thread(request,address)
        finally:self.slots.release()


def main(path):
    from pathlib import Path
    require_http_client()
    config=json.loads(Path(path).read_text());limits=config['limits']
    if limits['max_inflight']!=1:raise ValueError('Only one cooperating inference slot is admitted')
    import os,uuid
    def observe(value):
        target=Path('/opt/pi-control/outbox/gateway-state.json');temporary=target.with_name('.gateway-'+uuid.uuid4().hex)
        fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'w') as output:json.dump({'launch_id':config['launch_id'],**value},output);output.flush();os.fsync(output.fileno())
        os.replace(temporary,target)
    gate=Gate(limits,observer=observe);observe({'inflight':0,'pending':0,'uncertain':False})
    activation=Activation(config,gate);stop=threading.Event()
    if config.get('active_tokens_file'):
        activation.refresh();threading.Thread(target=activation.watch,args=(stop,),daemon=True).start()
    server=Server(('0.0.0.0',8080),handler(config,gate,activation),limits['max_pending']+2)
    try:server.serve_forever(poll_interval=.1)
    finally:stop.set();server.server_close()
