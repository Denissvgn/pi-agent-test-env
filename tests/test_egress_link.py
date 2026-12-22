"""The endpoint-only network past the routing table: its driver, the proof through the interface itself, no fallback."""
import argparse
import errno
from pathlib import Path
import socket
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_egress import (  # noqa: E402
    IMAGE, NO_NEIGHBOUR, RELAY, FakeDocker, egress, egress_relay, endpoint, lab, option, owned, ownership_registry,
    session_args, statuses)

# What the probe reported on a real engine (Docker Desktop, engine 29) for the gateway of the default
# bridge, when the internal network was a bridge network without an address for the engine host.
BRIDGE_LAYOUT = {'stream': {'outcome': 'timeout'}, 'interface': {'outcome': 'timeout'}, 'packet': {'outcome': 'timeout'}}
SILENT = {'outcome': 'timeout'}


class ProofTests(unittest.TestCase):
    def proof(self, docker):
        with tempfile.TemporaryDirectory() as top, owned(top, docker) as registry:
            session = egress.Session(lab, session_args(), IMAGE, Path(top))
            try:
                return session.open()
            finally:
                self.assertTrue(session.close()['confirmed'])
                self.assertTrue(docker.empty())
                self.assertEqual(set(statuses(registry).values()), {'released'})

    def test_the_inside_probe_asks_the_network_itself_for_every_blocked_address(self):
        docker = FakeDocker(internal_gateway='172.30.0.1')
        self.assertTrue(self.proof(docker)['passed'])
        inside = docker.launched('inside')[0]
        asked = {value.split('=', 1)[0]: value.split('=', 1)[1] for value in option(inside, '--link')}
        self.assertEqual(set(asked), {'canary', 'bridge_gateway', 'internal_gateway'})
        for name, address in asked.items():
            self.assertIn(f'{name}={address}', option(inside, '--tcp'))
        self.assertEqual(option(docker.launched('control')[0], '--link'), [])

    def test_the_former_bridge_layout_fails_the_proof_as_a_real_engine_reported_it(self):
        docker = FakeDocker(link={'bridge_gateway': BRIDGE_LAYOUT})
        proof = self.proof(docker)
        self.assertEqual((proof['passed'], proof['failed']), (False, ['inside_no_neighbour_bridge_gateway']))
        # The checks that a missing route is enough for did pass there.
        self.assertTrue(proof['checks']['inside_blocked_bridge_gateway'])
        self.assertFalse(proof['inside']['default_route'])

    def test_only_an_address_without_an_owner_passes_for_every_address(self):
        others = [SILENT, {'outcome': 'refused'}, {'outcome': 'connected'}, {'outcome': 'error', 'errno': 'ENETUNREACH'},
                  {'outcome': 'answered', 'errno': 'EHOSTUNREACH'}, {'outcome': 'interface-unknown'}, {}, None]
        for name in ('canary', 'bridge_gateway', 'internal_gateway'):
            for method in NO_NEIGHBOUR:
                for other in others:
                    with self.subTest(address=name, method=method, outcome=other):
                        docker = FakeDocker(internal_gateway='172.30.0.1', link={name: {method: other}})
                        self.assertEqual(self.proof(docker)['failed'], ['inside_no_neighbour_' + name])

    def test_a_refused_binding_proves_nothing_about_the_network(self):
        refused = {'outcome': 'not-permitted'}
        self.assertTrue(egress.no_neighbour(NO_NEIGHBOUR))
        self.assertTrue(egress.no_neighbour({**NO_NEIGHBOUR, 'stream': refused}))
        for method in ('interface', 'packet'):
            self.assertFalse(egress.no_neighbour({**NO_NEIGHBOUR, method: refused}))
            self.assertFalse(egress.no_neighbour({**NO_NEIGHBOUR, 'stream': refused, method: SILENT}))
        self.assertFalse(egress.no_neighbour({**NO_NEIGHBOUR, 'stream': {'outcome': 'unreachable', 'errno': 'ENETUNREACH'}}))
        for missing in (None, {}, 'text', {'stream': NO_NEIGHBOUR['stream']}):
            self.assertFalse(egress.no_neighbour(missing))


class NetworkTests(unittest.TestCase):
    def test_an_engine_without_the_driver_blocks_and_nothing_else_is_tried(self):
        docker = FakeDocker()
        docker.fail.add(('network', 'create'))
        args = session_args()
        record = {}
        with tempfile.TemporaryDirectory() as top, owned(top, docker), \
                mock.patch.object(lab, 'trusted_runtime', return_value=Path(top)), self.assertRaises(lab.LabError) as caught:
            egress.begin(lab, args, {'id': IMAGE}, Path(top), endpoint(), record)
        self.assertEqual(caught.exception.reason, 'egress-not-contained')
        self.assertIn('did not create an internal macvlan network', str(caught.exception))
        self.assertIn('macvlan', caught.exception.remedy)
        self.assertEqual(len([call for call in docker.calls if call[1:3] == ['network', 'create']]), 1)
        self.assertEqual([call for call in docker.calls if call[1] in ('run', 'create')], [])
        self.assertEqual(record['proof']['incomplete'], 'network_create')
        self.assertIsNone(args._egress)

    def opened(self, **made):
        """The proof when the engine makes the network with other properties than the call asked for."""
        class Substitute(FakeDocker):
            def network(self, verb, rest):
                answer = super().network(verb, rest)
                if verb == 'create':
                    self.networks[rest[-1]].update(made)
                return answer
        docker = Substitute()
        with tempfile.TemporaryDirectory() as top, owned(top, docker):
            session = egress.Session(lab, session_args(), IMAGE, Path(top))
            proof = session.open()
            self.assertTrue(session.close()['confirmed'])
            self.assertTrue(docker.empty())
        started = [call for call in docker.calls if call[1] in ('run', 'create')]
        self.assertEqual(bool(started), proof['incomplete'] is None)
        return proof

    def test_a_network_that_is_not_what_the_call_asked_for_is_not_used(self):
        for made, step in (({'driver': 'bridge'}, 'network_driver'), ({'internal': False}, 'network_not_internal'),
                           ({'driver_options': {'parent': 'eth0'}}, 'network_parent'),
                           ({'driver_options': {'parent': 'eth0.7', 'macvlan_mode': 'bridge'}}, 'network_parent'),
                           ({'driver_options': 'parent'}, 'network_inspect')):
            with self.subTest(made=made):
                proof = self.opened(**made)
                self.assertEqual((proof['passed'], proof['incomplete']), (False, step))

    def test_other_options_of_the_engine_do_not_block(self):
        for options in (None, {}, {'parent': ''}, {'com.docker.network.driver.mtu': '1400'}):
            with self.subTest(options=options):
                self.assertTrue(self.opened(driver_options=options)['passed'])

    def test_the_message_for_a_parent_interface_says_where_it_comes_from(self):
        text = str(egress._failure(lab, {'incomplete': 'network_parent'}))
        self.assertIn('default-network-opts', text)
        self.assertIn('no key was passed to a container', text)

    def test_the_registry_leaves_a_network_with_other_labels_alone(self):
        own, project = ownership_registry.LABEL, ownership_registry.REGISTRY_LABEL
        for change in ({own: 'another-launch'}, {project: 'another-registry'}, {own: None}, {project: None}, {own: None, project: None}):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as top:
                docker = FakeDocker()
                with owned(top, docker) as registry:
                    record = registry.network_intent('pi-fixture')
                    labels = {own: record['launch_id'], project: registry.registry_id, **change}
                    docker.networks['pi-fixture'] = {
                        'labels': {name: value for name, value in labels.items() if value}, 'driver': 'macvlan', 'internal': True,
                        'subnet': '172.30.0.0/16', 'gateway': None, 'members': set()}
                    with self.assertRaises(ownership_registry.RegistryError):
                        registry.remove_network(record)
                    self.assertIn('pi-fixture', docker.networks)
                    self.assertEqual([call for call in docker.calls if call[1:3] == ['network', 'rm']], [])

    def test_the_registry_removes_the_networks_that_the_runner_creates_and_no_other_kind(self):
        for driver, removed in (('bridge', True), ('macvlan', True), ('host', False), ('overlay', False), (None, False)):
            with self.subTest(driver=driver), tempfile.TemporaryDirectory() as top:
                docker = FakeDocker()
                with owned(top, docker) as registry:
                    record = registry.network_intent('pi-fixture')
                    docker.networks['pi-fixture'] = {
                        'labels': {ownership_registry.LABEL: record['launch_id'], ownership_registry.REGISTRY_LABEL: registry.registry_id},
                        'driver': driver, 'internal': True, 'subnet': '172.30.0.0/16', 'gateway': None, 'members': set()}
                    if removed:
                        registry.remove_network(record)
                    else:
                        with self.assertRaises(ownership_registry.RegistryError):
                            registry.remove_network(record)
                    self.assertEqual('pi-fixture' not in docker.networks, removed)

    def test_the_host_network_under_its_identifier_is_refused(self):
        docker = FakeDocker()
        docker.networks['b3b14410aa69'] = {'labels': {}, 'driver': 'host', 'internal': False, 'subnet': '', 'gateway': None,
                                           'members': set()}
        with mock.patch.object(lab, 'command', side_effect=docker):
            for allowed in (False, True):
                with self.subTest(allow_host_network=allowed), self.assertRaises(lab.LabError) as caught:
                    egress.admit(lab, session_args(network='b3b14410aa69', allow_host_network=allowed))
                self.assertEqual(caught.exception.reason, 'network-mode-refused')
                self.assertIn('--allow-host-network', caught.exception.remedy)
        self.assertEqual([call for call in docker.calls if call[1] != 'network'], [])


class FakeSocket:
    """A socket whose kernel reports `queued`, or nothing, after a send, and `answer` to a connection."""

    own = '172.30.0.3'

    def __init__(self, queued=None, refuse=None, answer=None):
        self.queued, self.refuse, self.answer, self.peer, self.sent, self.set = queued, refuse, answer, None, [], []

    def __call__(self, *unused):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *unused):
        return False

    def setsockopt(self, level, name, value):
        if name == self.refuse:
            raise PermissionError(errno.EPERM, 'refused')
        self.set.append((level, name, value))

    def settimeout(self, value):
        pass

    def sendmsg(self, data, control, flags, address):
        self.sent.append((control, address))

    def connect(self, address):
        self.peer = address[0]
        if self.answer is not None:
            raise self.answer

    def getsockname(self):
        return (self.peer if self.peer == self.own else '172.30.0.9', 1)

    def recvmsg(self, *unused):
        number, code, reporter = self.queued
        data = struct.pack('=IBBBBII', number, 2, 3, code, 0, 0, 0) + struct.pack('=HH4s8x', 2, 0, socket.inet_aton(reporter))
        return b'', [(socket.IPPROTO_IP, egress_relay.IP_RECVERR, data)], 0, None


class HelperTests(unittest.TestCase):
    """The helper with a stand-in for the kernel; the real kernel answers in the proof of the CI run."""

    def datagram(self, fake, method='interface'):
        poll = argparse.Namespace(register=lambda *unused: None, poll=lambda limit: [1] if fake.queued else [])
        with mock.patch.object(egress_relay.socket, 'socket', fake), \
                mock.patch.object(egress_relay.socket, 'if_nametoindex', return_value=7), \
                mock.patch.object(egress_relay.select, 'poll', return_value=poll, create=True):
            return egress_relay.link_datagram('eth0', '172.17.0.1', 18080, method)

    def test_a_datagram_passes_only_when_this_kernel_gave_it_up(self):
        host = errno.EHOSTUNREACH
        cases = [((host, 1, FakeSocket.own), 'no-neighbour'),
                 # Another host said so, or the reason is a filter: the packet arrived somewhere.
                 ((host, 1, '172.17.0.1'), 'answered'), ((host, 10, FakeSocket.own), 'answered'),
                 ((errno.ECONNREFUSED, 3, FakeSocket.own), 'answered'), (None, 'timeout')]
        for queued, outcome in cases:
            for method in ('interface', 'packet'):
                with self.subTest(queued=queued, method=method):
                    self.assertEqual(self.datagram(FakeSocket(queued), method)['outcome'], outcome)
        self.assertEqual(self.datagram(FakeSocket(refuse=egress_relay.IP_UNICAST_IF))['outcome'], 'not-permitted')

    def test_the_stream_reports_what_the_kernel_answered(self):
        cases = [(None, {'outcome': 'connected'}), (ConnectionRefusedError(errno.ECONNREFUSED, 'x'), {'outcome': 'refused'}),
                 (socket.timeout('x'), {'outcome': 'timeout'}),
                 (OSError(errno.EHOSTUNREACH, 'x'), {'outcome': 'unreachable', 'errno': 'EHOSTUNREACH'}),
                 (OSError(errno.ENETUNREACH, 'x'), {'outcome': 'error', 'errno': 'ENETUNREACH'})]
        for answer, expected in cases:
            with self.subTest(answer=answer):
                fake = FakeSocket(answer=answer)
                with mock.patch.object(egress_relay.socket, 'socket', fake):
                    self.assertEqual(egress_relay.link_stream('eth0', '172.17.0.1', 18080), expected)
                # Bound to the device first, then connected to the given address.
                self.assertEqual(fake.set, [(socket.SOL_SOCKET, egress_relay.SO_BINDTODEVICE, b'eth0')])
                self.assertEqual(fake.peer, '172.17.0.1')
        fake = FakeSocket(refuse=egress_relay.SO_BINDTODEVICE)
        with mock.patch.object(egress_relay.socket, 'socket', fake):
            self.assertEqual(egress_relay.link_stream('eth0', '172.17.0.1', 18080), {'outcome': 'not-permitted'})
        self.assertIsNone(fake.peer)

    def test_the_two_datagrams_name_the_interface_each_in_its_own_way(self):
        with_control, without = FakeSocket(), FakeSocket()
        self.datagram(with_control, 'packet')
        self.datagram(without, 'interface')
        self.assertEqual(with_control.sent[0][0][0][:2], (socket.IPPROTO_IP, egress_relay.IP_PKTINFO))
        self.assertEqual(struct.unpack('=i', with_control.sent[0][0][0][2][:4]), (7,))
        self.assertEqual(without.sent[0][0], [])

    def test_a_stage_has_one_interface_with_a_route_or_the_attempts_have_no_result(self):
        head = 'Iface\tDestination\n'
        for rows, expected in (('eth0\t000017AC\n', 'eth0'), ('eth0\t1\neth0\t2\n', 'eth0'), ('', None), ('eth0\t1\neth1\t2\n', None)):
            with mock.patch('builtins.open', mock.mock_open(read_data=head + rows)):
                self.assertEqual(egress_relay.stage_interface(), expected)
        with mock.patch.object(egress_relay, 'stage_interface', return_value=None):
            result = egress_relay.link_attempts([('canary', '172.17.0.3', 18080)])
        self.assertEqual(set(result['canary']), set(NO_NEIGHBOUR))
        self.assertFalse(egress.no_neighbour(result['canary']))

    def test_an_attempt_that_breaks_does_not_pass(self):
        with mock.patch.object(egress_relay, 'stage_interface', return_value='eth0'), \
                mock.patch.object(egress_relay, 'link_stream', return_value=NO_NEIGHBOUR['stream']), \
                mock.patch.object(egress_relay, 'link_datagram', side_effect=RuntimeError('x')):
            result = egress_relay.link_attempts([('canary', '172.17.0.3', 18080)])['canary']
        self.assertEqual(result['interface'], {'outcome': 'error', 'detail': 'RuntimeError'})
        self.assertFalse(egress.no_neighbour(result))


if __name__ == '__main__':
    unittest.main()
