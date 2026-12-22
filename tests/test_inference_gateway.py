"""Loopback gateway qualification; scripted responses are not model acceptance."""
import contextlib
import http.client
from http.server import BaseHTTPRequestHandler
import contextlib
import json
from pathlib import Path
import socket
import ssl
import sys
import threading
import time
import types
import unittest
from unittest import mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'skill/runtime'))
import inference_gateway as gateway
from numeric_server import NumericThreadingHTTPServer, numeric


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.upstream_key='synthetic-upstream-value-0123456789';self.token='synthetic-trial-value-9876543210';self.requests=[]
        self.forwarded=threading.Event();self.finish=threading.Event();self.mode='ok';self.model_requests=0;case=self
        # A slow reply takes 0.02 s a byte, over two seconds in all. The event says that it is being sent; a
        # test can hold it there.
        self.slow_reply_under_way=threading.Event()
        self.resume_slow_reply=threading.Event();self.resume_slow_reply.set()
        class Upstream(BaseHTTPRequestHandler):
            def log_message(self,*unused):pass
            def slow(self,raw):
                try:
                    for position,byte in enumerate(raw):
                        if position==5:case.slow_reply_under_way.set();case.resume_slow_reply.wait(30)
                        self.wfile.write(bytes([byte]));self.wfile.flush();time.sleep(.02)
                except (BrokenPipeError,ConnectionResetError):pass
            def wire(self,raw):
                try:self.wfile.write(raw);self.wfile.flush()
                except (BrokenPipeError,ConnectionResetError):pass
            def do_GET(self):
                case.model_requests+=1
                if case.mode=='slow-headers':
                    return self.slow(b'HTTP/1.0 200 OK\r\nX-Slow: '+b'x'*100+b'\r\n\r\n{}')
                raw=json.dumps({'data':[{'id':'fixture-model'}]}).encode()
                if case.mode.startswith('models-'):
                    # Padding keeps a slow listing on the wire for over two seconds.
                    if 'slow' in case.mode:raw+=b' '*100
                    self.send_response(200)
                    if case.mode!='models-slow-eof':
                        self.send_header('Content-Length',str(len(raw)+(1 if case.mode=='models-truncated' else 0)))
                    self.end_headers()
                    return self.slow(raw) if 'slow' in case.mode else self.wire(raw)
                self.send_response(200);self.end_headers();self.wfile.write(json.dumps({'data':[{'id':'fixture-model','description':case.upstream_key},{'id':'other-model'}]}).encode())
            def do_POST(self):
                raw=self.rfile.read(int(self.headers['Content-Length']));body=json.loads(raw)
                case.requests.append({'auth':self.headers.get('Authorization'),'body':body});case.forwarded.set()
                if case.mode=='slow-headers':
                    return self.slow(b'HTTP/1.0 200 OK\r\nX-Slow: '+b'x'*100+b'\r\n\r\n{}')
                if case.mode.startswith('chunk-'):
                    self.wire(b'HTTP/1.0 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n')
                    if case.mode=='chunk-slow-size':return self.slow(b'E;'+b'x'*100+b'\r\ndata: [DONE]\n\n\r\n0\r\n\r\n')
                    self.wire(b'E\r\ndata: [DONE]\n\n\r\n')
                    endings={'chunk-complete':b'0\r\nX-Trailer: complete\r\n\r\n',
                             'chunk-trailer-eof':b'0\r\n','chunk-trailer-partial':b'0\r\nX-Trailer: incomplete',
                             'chunk-no-zero':b'', 'chunk-bad-crlf':b'0\n\n'}
                    if case.mode=='chunk-slow-trailer':return self.slow(b'0\r\nX-Trailer: '+b'x'*100+b'\r\n\r\n')
                    return self.wire(endings[case.mode])
                content=case.upstream_key if case.mode=='echo' else 'scripted reply'
                raw=json.dumps({'content':content}).encode()
                if case.mode.startswith('length-'):
                    raw=b'data: [DONE]\n\n' if case.mode!='length-long' else b'data: '+b'x'*65536+case.upstream_key.encode()+b'\n\ndata: [DONE]\n\n'
                self.send_response(503 if case.mode=='error' else 200)
                if case.mode.startswith('length-'):
                    self.send_header('Content-Length',str(len(raw)+(5 if case.mode=='length-truncated' else 0)))
                    self.send_header('Content-Type','text/event-stream')
                self.end_headers()
                if case.mode=='hold':case.finish.wait(30)
                try:self.wfile.write(raw)
                except BrokenPipeError:pass
        self.upstream=NumericThreadingHTTPServer(('127.0.0.1',0),Upstream)
        self.thread=threading.Thread(target=self.upstream.serve_forever,kwargs={'poll_interval':0.01},daemon=True);self.thread.start()
        self.config={'endpoint':{'base_url':f'http://127.0.0.1:{self.upstream.server_port}/v1','model':'fixture-model','max_tokens':1024},
                     'upstream_key':self.upstream_key,'tokens':{self.token:'trial-a','synthetic-trial-b-0123456789':'trial-b'},
                     'limits':{'max_inflight':1,'max_pending':2,'queue_wait_seconds':.2,'request_timeout_seconds':2}}
        self.gate=gateway.Gate(self.config['limits']);self.server=numeric(gateway.Server)(('127.0.0.1',0),gateway.handler(self.config,self.gate),4)
        self.gateway_thread=threading.Thread(target=self.server.serve_forever,kwargs={'poll_interval':0.01},daemon=True);self.gateway_thread.start()
        self.addCleanup(self.close)
    def close(self):
        self.finish.set();self.resume_slow_reply.set();self.server.shutdown();self.server.server_close();self.upstream.shutdown();self.upstream.server_close()
        self.gateway_thread.join(3);self.thread.join(3)
    def request(self,method='POST',path='/v1/chat/completions',token=None,body=None):
        connection=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=4)
        payload=json.dumps(body or {'model':'fixture-model','messages':[{'role':'user','content':'synthetic prompt'}],'max_tokens':128}).encode() if method=='POST' else None
        connection.request(method,path,payload,headers={'Authorization':'Bearer '+(token or self.token),'Content-Type':'application/json'})
        reply=connection.getresponse();value=reply.read();status=reply.status;connection.close();return status,value
    def test_exact_route_model_settings_and_authority_separation(self):
        self.assertEqual(self.request()[0],200);self.assertEqual(self.requests[0]['auth'],'Bearer '+self.upstream_key)
        self.assertNotEqual(self.requests[0]['auth'],'Bearer '+self.token)
        models=json.loads(self.request('GET','/v1/models')[1]);self.assertEqual([m['id'] for m in models['data']],['fixture-model'])
        self.assertEqual(self.request(token='wrong-trial-token')[0],401)
        self.assertEqual(self.request(body={'model':'other-model','messages':[]})[0],400)
        self.assertEqual(self.request(body={'model':'fixture-model','messages':[],'max_tokens':2048})[0],400)
        self.assertEqual(self.request(body={'model':'fixture-model','messages':[],'internal_url':'synthetic'})[0],400)
        self.assertEqual(self.request(body={'model':'fixture-model','messages':[]})[0],400)
        self.assertEqual(len(self.requests),1)
    def test_upstream_credentials_and_escaped_variants_are_redacted(self):
        self.mode='echo';status,body=self.request();self.assertEqual(status,200);self.assertNotIn(self.upstream_key.encode(),body)
        for value in (self.upstream_key,json.dumps(self.upstream_key)[1:-1]):
            scrub=gateway.Scrubber([self.upstream_key]);a=scrub.feed(value[:8].encode());b=scrub.feed(value[8:].encode());c=scrub.feed(b'',True)
            self.assertNotIn(self.upstream_key.encode(),a+b+c);self.assertIn(b'[REDACTED]',a+b+c)
    def test_reviewed_pi_sdk_storage_opt_out_is_forwarded_without_enabling_storage(self):
        # Captured offline from the exact 0.87.1 and 1.2.0 SDK artifacts:
        # both local-lab adapters emit these fields, including store:false.
        payload={'model':'fixture-model','messages':[{'role':'user','content':'synthetic fixture'}],
                 'stream':True,'stream_options':{'include_usage':True},'store':False,
                 'max_tokens':128,'reasoning_effort':'low'}
        self.assertEqual(self.request(body=payload)[0],200)
        self.assertEqual(self.requests[0]['body'],payload)
        self.assertEqual(self.requests[0]['auth'],'Bearer '+self.upstream_key)
        for invalid in (True,None,0,1,'false',{},[]):
            with self.subTest(store=invalid):
                self.assertEqual(self.request(body={**payload,'store':invalid})[0],400)
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.request(body={**payload,'max_tokens':2048})[0],400)
        self.assertEqual(self.request(body={**payload,'unreviewed_field':False})[0],400)
        self.assertEqual(len(self.requests),1)
    def test_503_is_forwarded_once_without_retry(self):
        self.mode='error';self.assertEqual(self.request()[0],503);self.assertEqual(len(self.requests),1)
    def test_complete_content_length_replies_flush_tail_and_release_slot(self):
        for mode in ('length-short','length-long'):
            with self.subTest(mode=mode):
                self.mode=mode;status,body=self.request()
                expected=b'data: [DONE]\n\n' if mode=='length-short' else b'data: '+b'x'*65536+b'[REDACTED]\n\ndata: [DONE]\n\n'
                self.assertEqual(status,200);self.assertEqual(body,expected)
                self.assertFalse(self.gate.uncertain);self.assertIsNone(self.gate.active)
        self.assertEqual(len(self.requests),2)
    def test_truncated_content_length_reply_quarantines_inference(self):
        self.mode='length-truncated';status,body=self.request()
        self.assertEqual(status,200);self.assertTrue(self.gate.uncertain)
        self.assertIsNotNone(self.gate.active)
        self.assertEqual(self.request()[0],429);self.assertEqual(len(self.requests),1)
    def test_forwarded_disconnect_holds_slot_until_upstream_stops(self):
        self.mode='hold';client=socket.create_connection(('127.0.0.1',self.server.server_port))
        body=json.dumps({'model':'fixture-model','messages':[],'stream':True,'max_tokens':128}).encode()
        header=f'POST /v1/chat/completions HTTP/1.0\r\nAuthorization: Bearer {self.token}\r\nContent-Length: {len(body)}\r\n\r\n'.encode()
        client.sendall(header+body);self.assertTrue(self.forwarded.wait(2));client.close()
        self.config['limits']['queue_wait_seconds']=.15
        self.assertEqual(self.request()[0],429);self.assertEqual(len(self.requests),1);self.assertIsNotNone(self.gate.active)
        self.finish.set();deadline=time.monotonic()+3
        while self.gate.active is not None and time.monotonic()<deadline:time.sleep(.01)
        self.assertIsNone(self.gate.active)
        observations=json.dumps(self.gate.events)
        for secret in (self.upstream_key,self.token,'synthetic prompt'):self.assertNotIn(secret,observations)
    def test_queued_disconnect_is_withdrawn_and_pending_bound_is_hard(self):
        self.mode='hold';self.config['limits'].update(queue_wait_seconds=30,request_timeout_seconds=30)
        first=threading.Thread(target=lambda:self.request(),daemon=True);first.start();self.assertTrue(self.forwarded.wait(2))
        queued=socket.create_connection(('127.0.0.1',self.server.server_port));body=json.dumps({'model':'fixture-model','messages':[],'max_tokens':128}).encode()
        queued.sendall(f'POST /v1/chat/completions HTTP/1.0\r\nAuthorization: Bearer {self.token}\r\nContent-Length: {len(body)}\r\n\r\n'.encode()+body)
        deadline=time.monotonic()+5
        while not self.gate.queue and time.monotonic()<deadline:time.sleep(.01)
        self.assertEqual(len(self.gate.queue),1);queued.close()
        # The gate removes the caller and records why under its own lock, so both are read under it.
        with self.gate.condition:
            self.assertTrue(self.gate.condition.wait_for(lambda:not self.gate.queue,timeout=5))
            self.assertEqual(len(self.requests),1)
            self.assertEqual(self.gate.events[-1]['kind'],'queue_cancelled')
            self.assertFalse(self.gate.uncertain);self.assertIsNotNone(self.gate.active)
        self.finish.set();first.join(3)

    def test_forward_timeout_quarantines_the_slot_and_never_readmits(self):
        self.mode='hold';self.config['limits']['request_timeout_seconds']=.1
        self.request();self.assertTrue(self.gate.uncertain);self.assertIsNotNone(self.gate.active)
        self.assertEqual(self.request()[0],429);self.assertEqual(len(self.requests),1)
        self.finish.set()

    def test_unicode_and_nested_ascii_json_upstream_keys_never_cross_the_proxy(self):
        key='synthetic-"é\\-upstream-key-012345';current={key}
        for depth in range(3):
            for encoded in current:
                raw=json.dumps({'value':encoded},ensure_ascii=True).encode()
                for split in range(len(raw)+1):
                    scrub=gateway.Scrubber([key]);wire=scrub.feed(raw[:split])+scrub.feed(raw[split:])+scrub.feed(b'',True)
                    self.assertIn(b'[REDACTED]',wire)
            current={json.dumps(text,ensure_ascii=ascii_only)[1:-1] for text in current for ascii_only in (True,False)}

    def test_model_listing_redacts_ascii_escaped_unicode_credentials(self):
        self.upstream_key='synthetic-"é\\-upstream-key-012345';self.config['upstream_key']=self.upstream_key
        status,body=self.request('GET','/v1/models');self.assertEqual(status,200)
        self.assertEqual(json.loads(body)['data'][0]['description'],'[REDACTED]')

    def assert_quarantined(self):
        deadline=time.monotonic()+1
        while not self.gate.uncertain and time.monotonic()<deadline:time.sleep(.005)
        self.assertTrue(self.gate.uncertain);self.assertIsNotNone(self.gate.active)
        self.assertEqual(self.gate.metrics['completed_requests'],0)
        self.assertEqual(self.request()[0],429)

    @contextlib.contextmanager
    def answered_within_a_second(self):
        """The caller has its answer soon after the deadline, long before a slow reply would end."""
        started=time.monotonic();yield
        self.assertLess(time.monotonic()-started,1)

    @contextlib.contextmanager
    def gateway_timers(self):
        """Record the timers the gateway starts; they stay real timers."""
        timers=[]
        class Recorded(threading.Timer):
            def __init__(timer,interval,function):
                super().__init__(interval,function);timers.append(timer)
        recording=types.SimpleNamespace(**vars(threading));recording.Timer=Recorded
        with mock.patch.object(gateway,'threading',recording):yield timers

    def refused_within(self,seconds,method='POST'):
        """Ask under a short deadline for a slow reply and expect a refusal; no timer may outlast the deadline."""
        self.config['limits']['request_timeout_seconds']=seconds
        with self.gateway_timers() as timers,self.answered_within_a_second():
            self.assertEqual(self.request(method,'/v1/models' if method=='GET' else '/v1/chat/completions')[0],502)
        for timer in timers:self.assertLessEqual(timer.interval,seconds)
        self.assert_quarantined()

    def expire_during_the_slow_reply(self):
        """Ask for a chat reply and let the deadline pass while the slow part of it is being sent.

        The deadline is far away until the test moves the gateway's clock past it and runs the gateway's own
        watchdog, which has to be still waiting at that moment."""
        spent=[0.0]
        clock=types.SimpleNamespace(monotonic=lambda:time.monotonic()+spent[0],sleep=time.sleep)
        self.config['limits']['request_timeout_seconds']=30;self.resume_slow_reply.clear()
        body=json.dumps({'model':'fixture-model','messages':[],'max_tokens':128}).encode()
        connection=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=10)
        self.addCleanup(connection.close)
        with mock.patch.object(gateway,'time',clock),self.gateway_timers() as timers:
            connection.request('POST','/v1/chat/completions',body,headers={'Authorization':'Bearer '+self.token})
            reply=connection.getresponse()
            self.assertEqual(reply.status,200)
            self.assertTrue(self.slow_reply_under_way.wait(10));self.assertEqual(len(timers),1)
            watchdog=timers[0]
            self.assertFalse(watchdog.finished.is_set(),'the deadline watchdog stopped while the reply was being sent')
            self.assertTrue(watchdog.is_alive())
            self.assertGreater(watchdog.interval,25);self.assertLessEqual(watchdog.interval,30)
            with self.answered_within_a_second():
                spent[0]=30;self.resume_slow_reply.set();watchdog.function();reply.read()
            self.assertEqual(len(timers),1,'reply bytes must not replace the deadline watchdog')
        self.assert_quarantined()

    def test_model_list_cumulative_body_deadline(self):
        # Each scenario owns a fresh gateway: quarantine must never be reset to retry.
        self.mode='models-slow-length';self.refused_within(.1,'GET')

    def test_model_list_close_delimited_slow_body_has_absolute_deadline(self):
        self.mode='models-slow-eof';self.refused_within(.1,'GET')

    def test_model_list_truncated_declared_length_cannot_release_slot(self):
        self.mode='models-truncated';self.assertEqual(self.request('GET','/v1/models')[0],502);self.assert_quarantined()

    def test_slow_model_list_headers_are_bounded_before_body(self):
        self.mode='slow-headers';self.refused_within(.1,'GET')

    def test_slow_chat_headers_are_bounded_before_body(self):
        self.mode='slow-headers';self.refused_within(.1)

    def test_slow_chunk_metadata_cannot_extend_chat_deadline(self):
        self.mode='chunk-slow-size';self.expire_during_the_slow_reply()

    def test_slow_final_trailers_cannot_seal_completion_after_deadline(self):
        self.mode='chunk-slow-trailer';self.expire_during_the_slow_reply()

    def test_complete_chunked_trailers_flush_and_release(self):
        self.mode='chunk-complete';status,body=self.request()
        self.assertEqual((status,body),(200,b'data: [DONE]\n\n'))
        self.assertFalse(self.gate.uncertain);self.assertIsNone(self.gate.active)
        self.assertEqual(self.gate.metrics['completed_requests'],1)

    def test_chunked_trailer_eof_cannot_release_slot(self):
        self.mode='chunk-trailer-eof';self.request();self.assert_quarantined()

    def test_partial_chunked_trailer_cannot_release_slot(self):
        self.mode='chunk-trailer-partial';self.request();self.assert_quarantined()

    def test_missing_zero_chunk_cannot_release_slot(self):
        self.mode='chunk-no-zero';self.request();self.assert_quarantined()

    def test_chunk_line_requires_actual_crlf(self):
        self.mode='chunk-bad-crlf';self.request();self.assert_quarantined()

    def test_stage_authorities_are_active_only_for_the_current_grant(self):
        import tempfile
        import os
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'active.json';path.write_text(json.dumps({'revision':1,'tokens':[self.token]}));os.chmod(path,0o600)
            self.config['active_tokens_file']=str(path)
            other='synthetic-trial-b-0123456789'
            self.assertEqual(self.request()[0],200);self.assertEqual(self.request(token=other)[0],401)
            path.write_text(json.dumps({'revision':2,'tokens':[other]}))
            self.assertEqual(self.request(token=self.token)[0],401);self.assertEqual(self.request(token=other)[0],200)
            self.assertEqual(len(self.requests),2)
            os.chmod(path,0o644);self.assertEqual(self.request(token=other)[0],401)

    def test_late_resolution_is_bounded_and_never_launches_upstream_http(self):
        # The wait for name resolution runs on a controlled clock: it begins once resolution is under way and
        # lasts exactly the timeout the gateway asks for, so a slow host cannot expire the deadline before it.
        original=socket.getaddrinfo;entered=threading.Event();release=threading.Event();resolved=threading.Event()
        spent=[0.0];waits=[]
        def delayed(host,port,*args,**kwargs):
            if port==self.upstream.server_port:
                entered.set();release.wait(10)
                try:return original(host,port,*args,**kwargs)
                finally:resolved.set()
            return original(host,port,*args,**kwargs)
        class Resolution(threading.Event):
            def wait(done,timeout=None):
                waits.append(timeout);entered.wait(10)
                if timeout is None:
                    release.set();return super().wait(10) # Waiting without a limit gets the late answer.
                spent[0]+=timeout;return done.is_set()
        events=types.SimpleNamespace(**vars(threading));events.Event=Resolution
        clock=types.SimpleNamespace(monotonic=lambda:time.monotonic()+spent[0],sleep=time.sleep)
        self.config['limits']['request_timeout_seconds']=30
        try:
            with mock.patch.object(socket,'getaddrinfo',side_effect=delayed), \
                 mock.patch.object(gateway,'threading',events),mock.patch.object(gateway,'time',clock):
                with self.answered_within_a_second():self.assertEqual(self.request('GET','/v1/models')[0],502)
                self.assertTrue(entered.is_set());self.assertFalse(resolved.is_set());self.assert_quarantined()
                self.assertNotIn(None,waits);self.assertGreater(sum(waits),0);self.assertLessEqual(sum(waits),30)
                release.set();self.assertTrue(resolved.wait(5));time.sleep(.02)
                self.assertEqual(self.model_requests,0)
        finally:release.set()

    def test_real_tls_handshake_gets_only_remaining_setup_budget(self):
        # The plain loopback authority never completes TLS. Resolution and TCP
        # connect spend budget on a controlled clock, so the timeout the real
        # SSL handshake starts with shows what was left, without a real delay.
        spent=[0.0];granted=[];port=self.upstream.server_port;handshake=ssl.SSLSocket.do_handshake
        def resolve(host,target,*args,**kwargs):
            if target==port:spent[0]+=4
            return socket.getaddrinfo(host,target,*args,**kwargs)
        class Connecting(socket.socket):
            def connect(self,target):
                super().connect(target)
                if target[1]==port:spent[0]+=3
        def observed(wrapped,*args,**kwargs):
            granted.append(wrapped.gettimeout());wrapped.settimeout(.05)
            return handshake(wrapped,*args,**kwargs)
        network=types.SimpleNamespace(**vars(socket));network.getaddrinfo=resolve;network.socket=Connecting
        clock=types.SimpleNamespace(monotonic=lambda:time.monotonic()+spent[0],sleep=time.sleep)
        self.config['endpoint']['base_url']=self.config['endpoint']['base_url'].replace('http:','https:')
        self.config['limits']['request_timeout_seconds']=10
        with mock.patch.object(gateway,'socket',network),mock.patch.object(gateway,'time',clock), \
             mock.patch.object(ssl.SSLSocket,'do_handshake',observed):
            with self.answered_within_a_second():self.assertEqual(self.request('GET','/v1/models')[0],502)
            self.assert_quarantined()
        self.assertEqual(spent[0],7);self.assertEqual(len(granted),1)
        self.assertGreater(granted[0],0);self.assertLessEqual(granted[0],3)
        self.assertEqual(self.model_requests,0)


class ControlledConnectBudgetTests(unittest.TestCase):
    def test_address_failures_consume_one_cumulative_connect_budget(self):
        answers=[(socket.AF_INET,socket.SOCK_STREAM,6,'',('127.0.0.1',1))]*3
        for delay,expected in ((0,2),(.06,1)):
            with self.subTest(scheduling_delay=delay):
                candidates=[];now=[0.0]
                class Candidate:
                    def __init__(self,*args):self.closed=False;candidates.append(self)
                    def settimeout(self,value):self.timeout=value
                    def connect(self,target):
                        now[0]+=min(.07,self.timeout)+delay
                        raise TimeoutError('synthetic connect timeout')
                    def close(self):self.closed=True
                with mock.patch.object(socket,'getaddrinfo',return_value=answers), \
                     mock.patch.object(socket,'socket',Candidate), \
                     mock.patch.object(gateway.time,'monotonic',side_effect=lambda:now[0]):
                    with self.assertRaises(TimeoutError):gateway.deadline_connection(('synthetic.invalid',1),.12)
                self.assertEqual(len(candidates),expected)
                self.assertTrue(all(c.closed for c in candidates))
                self.assertAlmostEqual(candidates[0].timeout,.12)
                if expected==2:self.assertAlmostEqual(candidates[1].timeout,.05)
