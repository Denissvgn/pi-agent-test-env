"""The first run as a new user types it: the commands of the pages and the printed ones, run by a shell against the
real command line, the docker stand-in with its image store and a stub model server on 127.0.0.1.

Also: every page and section that a message names exists. HOME, the XDG_ and PI_LAB_ directories, the results and
TMPDIR are temporary; the key is made up. Nothing here starts a container or contacts another machine.

The tests of this module run four at a time (load_tests): each has a machine of its own and mostly waits for children."""
import ast
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / 'skill'
for _path in (SKILL / 'scripts', SKILL / 'runtime', Path(__file__).resolve().parent):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import fake_docker  # noqa: E402
import fake_docker_images  # noqa: E402
from numeric_server import NumericThreadingHTTPServer  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402
import release_contracts  # noqa: E402

NEWEST = release_contracts.RELEASES[-1]
OLDER = release_contracts.RELEASES[-2]  # a reviewed release that the built-in name is not for
NAME = 'pi-agent-tests:core-'
KEY = 'made-up-key-' + 'k' * 24
PROJECT_FILES = SKILL / 'examples' / 'python-project'
PLAN = SKILL / 'assets' / 'python-feature.plan.json'


def stub(reports_context=True):
    """A model server on 127.0.0.1 with configurable listings and completion replies."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *arguments):
            pass

        def send(self, document, status=200):
            body = json.dumps(document).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.server.keys.append(self.headers.get('Authorization'))
            if not self.path.endswith('/models'):
                return self.send({}, 404)
            self.send({'data': self.server.models})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))))
            if self.server.complete is not None:
                self.server.complete(self, body)
            else:
                self.send({'choices': [{'message': {'content': 'OK'}}]})

    server = NumericThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.keys = []
    context = {'max_model_len': 32768} if reports_context else {}
    server.models = [{'id': name, **context} for name in ('other-model', 'my-model')]
    server.complete = None
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
    thread.start()
    return server, thread


class Machine(unittest.TestCase):
    """A new user's machine: an empty home, a docker that holds only what was built, and a model server."""
    reports_context = True

    def setUp(self):
        self.top = Path(tempfile.mkdtemp(prefix='first-run-')).resolve()
        self.addCleanup(shutil.rmtree, self.top, True)
        home = self.top / 'home'
        home.mkdir()
        bin_dir, self.state, environment = fake_docker.install(self.top, images=1)
        python = bin_dir / 'python3'  # with the docker stand-in the only programs on PATH
        python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
        python.chmod(0o755)
        self.environment = dict(
            environment, HOME=str(home), TMPDIR=str(self.top), PYTHONDONTWRITEBYTECODE='1', PI_API_KEY=KEY,
            XDG_CONFIG_HOME=str(home / '.config'), XDG_STATE_HOME=str(home / '.state'),
            XDG_CACHE_HOME=str(home / '.cache'), XDG_DATA_HOME=str(home / '.data'),
            PI_LAB_CONFIG_DIR=str(home / 'config'), PI_LAB_STATE_DIR=str(home / 'st'),
            PI_LAB_SECRETS_DIR=str(home / 'secrets'))
        self.server, thread = stub(self.reports_context)
        self.addCleanup(thread.join, 10)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]
        self.base = f'http://host.docker.internal:{self.port}/v1'
        self.project = self.top / 'the project'
        shutil.copytree(PROJECT_FILES, self.project)
        shutil.copy(PLAN, self.project / 'pi-plan.json')
        self.seen = 0

    def shell(self, text, *, cwd=None, code=0, **variables):
        done = subprocess.run(['/bin/sh', '-ec', text], env={**self.environment, **variables}, cwd=cwd or self.top,
                              capture_output=True, text=True, timeout=120)
        if code is not None:
            self.assertEqual(done.returncode, code, f'{text}\n{done.stdout}\n{done.stderr}')
        return done

    def pi(self, *argv, skill=SKILL, **options):
        return self.shell(shlex.join(['python3', str(skill / 'scripts' / 'pi_lab.py'), *argv]), **options)

    def quickstart(self, *argv, **options):
        return self.pi('quickstart', '--base-url', self.base, '--model', 'my-model', *argv, **options)

    def run_and_delegate(self, session, **variables):
        """A run and a delegate as they follow a first run: without --image."""
        self.pi('run', '--session', session, '--project', str(self.project), '--plan', str(PLAN), **variables)
        ran = self.ran_on()
        self.pi('delegate', '--session', session, '--project', str(self.project), '--task', 'Add a function.',
                '--check', 'true', **variables)
        return ran | self.ran_on()

    def ran_on(self):
        """The Pi releases of the images that containers ran on since the last call."""
        rows = fake_docker.read_lines(self.state / 'used.jsonl')
        new, self.seen = rows[self.seen:], len(rows)
        return {row['release'] for row in new}

    def names(self):
        """Each image name of the store with the release it holds."""
        store = fake_docker_images.read(self.state)
        return {name: store['images'][identity]['release'] for name, identity in store['names'].items()}

    def labelled(self, name):
        store = fake_docker_images.read(self.state)
        return store['images'][store['names'][name]]['labels'].get('org.pi-agentic-development.pi-version')

    def have(self, name, release, labels=None):
        return fake_docker_images.add(self.state, name, release, labels)

    def saved_default(self, image=None):
        path = Path(self.environment['PI_LAB_CONFIG_DIR']) / 'defaults.json'
        if image is not None:
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps({'schema': 1, 'image': image}))
        return json.loads(path.read_text())['image']

    def confirmed(self, session):
        done = self.pi('env', 'status', '--session', session, '--no-check', code=None)
        return done.returncode, json.loads(done.stdout)['state']


def session_of(done):
    return re.search(r'^export PI_LAB_SESSION=(\S+)$', done.stdout, re.MULTILINE)[1]


class ReleaseTests(Machine):
    def test_quickstart_with_a_release_gives_its_name_label_and_receipt_and_later_commands_use_it(self):
        done = self.quickstart('--yes', '--pi-version', OLDER)
        self.assertEqual(self.names(), {NAME + OLDER: OLDER})
        self.assertEqual(self.labelled(NAME + OLDER), OLDER)
        self.assertEqual(self.saved_default(), NAME + OLDER)
        self.assertEqual(self.ran_on(), {OLDER})
        self.assertIn(f'4/7 image: built {NAME}{OLDER} (Pi {OLDER}, ', done.stdout)
        receipt = json.loads(self.pi('ensure-image', '--pi-version', OLDER).stdout)
        self.assertEqual((receipt['action'], receipt['alias'], receipt['release_contract']['release']),
                         ('reused', NAME + OLDER, OLDER))
        self.ran_on()
        self.assertEqual(self.run_and_delegate(session_of(done)), {OLDER})

    def test_an_unreviewed_release_is_refused_before_docker_or_the_server(self):
        done = self.quickstart('--yes', '--pi-version', '9.9.9', code=2)
        self.assertIn('[unsupported-pi-release]', done.stderr)
        self.assertEqual((self.server.keys, fake_docker.read_lines(self.state / 'used.jsonl'), self.names()), ([], [], {}))


class QualificationTests(Machine):
    """The note on a release that is not the qualified one, on copies of the skill whose page says so."""

    def skill_that_names(self, release):
        """A copy whose QUALIFICATION.md names this release as qualified, or has no such sentence (None)."""
        skill = self.top / f'skill-{release}'
        shutil.copytree(SKILL, skill)
        page = skill / 'QUALIFICATION.md'
        text = re.sub(r'Qualified support covers\s+Pi', 'Support covers Pi', page.read_text(encoding='utf-8'))
        if release:
            text += f'\nQualified support covers Pi\n{release} only.\n'  # the page wraps its lines
        page.write_text(text, encoding='utf-8')
        return skill

    def line(self, release, qualified):
        return f'Pi {release} is reviewed, not qualified with this version; the qualified release is Pi {qualified} '

    def ensure_image_says_it_once(self, skill, release, qualified):
        for extra, count in (([], 1), (['--format', 'json'], 0)):
            receipt = self.pi('ensure-image', '--pi-version', release, *extra, skill=skill)
            self.assertEqual(receipt.stderr.count('not qualified'), count, receipt.stderr)
            self.assertIn(self.line(release, qualified), json.loads(receipt.stdout)['qualification_note'])

    def quickstart_says_it_once_and_run_not_at_all(self, skill, release, qualified):
        line = self.line(release, qualified)
        done = self.quickstart('--yes', '--pi-version', release, skill=skill)
        self.assertEqual((done.stdout + done.stderr).count('not qualified'), 1, done.stderr)
        self.assertIn(line, done.stderr)
        again = self.quickstart('--yes', '--pi-version', release, '--format', 'json', skill=skill)
        self.assertEqual(again.stderr, '')
        self.assertEqual(again.stdout.count('not qualified'), 1)
        self.assertIn(line, json.loads(again.stdout)['steps'][3]['detail']['qualification_note'])
        later = self.pi('run', '--session', session_of(done), '--project', str(self.project), '--plan', str(PLAN),
                        skill=skill)
        self.assertNotIn('not qualified', later.stdout + later.stderr)

    def not_said(self, skill, release):
        done = self.pi('ensure-image', '--pi-version', release, skill=skill)
        self.assertNotIn('not qualified', done.stdout + done.stderr)
        self.assertNotIn('Traceback', done.stderr)
        self.assertNotIn('qualification_note', json.loads(done.stdout))

    def test_a_newest_release_that_is_not_qualified_is_named_once(self):
        skill = self.skill_that_names(OLDER)
        self.quickstart_says_it_once_and_run_not_at_all(skill, NEWEST, OLDER)
        self.ensure_image_says_it_once(skill, NEWEST, OLDER)
        self.not_said(skill, OLDER)

    def test_once_the_newest_release_is_qualified_the_older_one_is_named(self):
        skill = self.skill_that_names(NEWEST)
        self.ensure_image_says_it_once(skill, OLDER, NEWEST)
        self.not_said(skill, NEWEST)

    def test_without_the_sentence_the_page_or_a_reviewed_release_nothing_is_said_and_nothing_fails(self):
        no_page = self.skill_that_names(OLDER)
        (no_page / 'QUALIFICATION.md').unlink()
        unreadable = self.skill_that_names(NEWEST)
        (unreadable / 'QUALIFICATION.md').write_bytes(b'\xff Qualified support covers Pi 0 only')
        for case, skill in (('no sentence', self.skill_that_names(None)), ('no page', no_page),
                            ('not text', unreadable), ('not a reviewed release', self.skill_that_names('9.9.9'))):
            with self.subTest(case=case):
                for release in (OLDER, NEWEST):
                    self.not_said(skill, release)

    def test_the_page_of_this_version_names_a_release_that_the_runner_reads(self):
        page = ' '.join((SKILL / 'QUALIFICATION.md').read_text(encoding='utf-8').replace('`', '').split())
        self.assertEqual(lab.qualified_release(), re.search(r'Qualified support covers Pi (\d+\.\d+\.\d+) only', page)[1])


class SettingTests(Machine):
    """A saved default image or PI_LAB_IMAGE that names another release than the one that was asked for."""

    def test_ensure_image_leaves_a_name_for_another_release_as_it_is(self):
        core, browser = NAME + NEWEST, 'pi-agent-tests:browser-' + NEWEST
        for layer, other in (('PI_LAB_IMAGE', core), ('saved default', core), ('PI_LAB_IMAGE', browser)):
            with self.subTest(layer=layer, name=other):
                self.have(other, NEWEST)
                variables = {'PI_LAB_IMAGE': other} if layer == 'PI_LAB_IMAGE' else {}
                if not variables:
                    self.saved_default(other)
                done = self.pi('ensure-image', '--pi-version', OLDER, **variables)
                receipt = json.loads(done.stdout)
                self.assertEqual(receipt['reference'], NAME + OLDER)
                self.assertEqual((self.names()[other], self.names()[NAME + OLDER]), (NEWEST, OLDER))
                self.assertNotIn('name_note', receipt)
                origin = layer if variables else str(Path(self.environment['PI_LAB_CONFIG_DIR']) / 'defaults.json')
                self.assertIn(f'{origin} sets image to {other}, a name for Pi {NEWEST}. Pi {OLDER} goes under '
                              f'{NAME}{OLDER}; {other} and that setting stay, so pass --image {NAME}{OLDER} to later '
                              'commands.', done.stderr)

    def test_an_image_under_such_a_name_that_holds_the_release_is_reused_not_built(self):
        self.have(NAME + NEWEST, OLDER)  # as an earlier version could leave it
        done = self.pi('ensure-image', '--pi-version', OLDER, '--policy', 'reuse', PI_LAB_IMAGE=NAME + NEWEST)
        receipt = json.loads(done.stdout)
        self.assertEqual((receipt['action'], receipt['alias']), ('reused', NAME + OLDER))
        self.assertEqual(fake_docker.read_lines(self.state / 'builds.jsonl'), [])

    def test_quickstart_says_which_saved_default_it_replaced(self):
        line = f'The saved default image was {NAME}{OLDER} and is now {NAME}{NEWEST}.'
        self.have(NAME + OLDER, OLDER)
        self.saved_default(NAME + OLDER)
        done = self.quickstart('--yes')
        self.assertEqual(done.stdout.splitlines().count(line), 1, done.stdout)
        self.assertEqual(self.saved_default(), NAME + NEWEST)
        self.saved_default(NAME + OLDER)
        document = json.loads(self.quickstart('--yes', '--format', 'json').stdout)
        self.assertEqual(document['steps'][3]['detail']['notes'], [line])

    def test_quickstart_says_when_a_variable_keeps_another_image_for_later_commands(self):
        other = NAME + OLDER
        self.have(other, OLDER)
        done = self.quickstart('--yes', PI_LAB_IMAGE=other)
        line = (f'PI_LAB_IMAGE makes run and delegate take {other}, not {NAME}{NEWEST}: pass --image {NAME}{NEWEST} '
                'to them, or remove that setting.')
        self.assertEqual(done.stdout.splitlines().count(line), 1, done.stdout)
        self.assertEqual(self.ran_on(), {NEWEST})
        session = session_of(done)
        self.assertEqual(self.run_and_delegate(session, PI_LAB_IMAGE=other), {OLDER})  # what the line says
        advised = next(row.split('Next: ')[-1].strip() for row in done.stdout.splitlines() if ' run --project DIR' in row)
        self.shell(advised.replace('DIR', shlex.quote(str(self.project))).replace('pi-plan.json', shlex.quote(str(PLAN))),
                   PI_LAB_IMAGE=other, PI_LAB_SESSION=session)
        self.assertEqual(self.ran_on(), {NEWEST})


    def test_a_setting_that_run_would_refuse_is_named_and_the_run_is_not_lost(self):
        later = f'--image {NAME}{NEWEST}'
        line = f'run and delegate refuse a setting as it is: PI_LAB_IMAGE: image is not a Docker image reference'
        done = self.quickstart('--yes', PI_LAB_IMAGE='a b')
        self.assertIn(line, done.stdout)
        self.assertIn(f'or pass {later} to them.', done.stdout)
        self.assertIn('\nRun directory: /', done.stdout)
        self.run_and_refused(session_of(done))
        document = json.loads(self.quickstart('--yes', '--format', 'json', PI_LAB_IMAGE='a b').stdout)
        self.assertEqual((document['status'], document['exit_code']), ('PASS', 0))
        self.assertIn(line, document['steps'][3]['detail']['notes'][0])
        self.assertTrue(document['export'].startswith('export PI_LAB_SESSION='))
        self.assertTrue(Path(document['run_dir']).is_dir())

    def run_and_refused(self, session):
        """What the note says about `run`: it refuses as it is, and works with the option."""
        run = ('run', '--session', session, '--project', str(self.project), '--plan', str(PLAN))
        self.assertIn('[invalid-defaults]', self.pi(*run, code=2, PI_LAB_IMAGE='a b').stderr)
        self.pi(*run, '--image', NAME + NEWEST, PI_LAB_IMAGE='a b')

    def in_front_of_docker(self, when, then):
        """A shell script between the runner and the docker stand-in."""
        docker = self.top / 'fake-bin' / 'docker'
        real = docker.with_name('docker-stand-in')
        docker.rename(real)
        docker.write_text(f'#!/bin/sh\n{when} {then}\nexec {shlex.quote(str(real))} "$@"\n')
        docker.chmod(0o755)

    def test_a_defaults_file_that_cannot_be_written_after_the_run_does_not_lose_the_run(self):
        spoiled = Path(self.environment['PI_LAB_CONFIG_DIR']) / 'defaults.json'
        first, second = self.top / 'first', self.top / 'second'
        # The third agent of a quickstart is the run's last one: the smoke test has one, the demo plan two.
        third = (f'[ -e {second} ] && /bin/mkdir -p {shlex.quote(str(spoiled))}; [ -e {first} ] && : > {second}; '
                 f': > {first};; esac')
        self.in_front_of_docker('case " $* " in *" /opt/pi-lab/worker.py agent "*)', third)
        done = self.quickstart('--yes', code=2)
        self.assertIn('7/7 run: PASS', done.stdout)
        self.assertRegex(done.stdout, r'(?m)^export PI_LAB_SESSION=\S+\nRun directory: /.+$')
        spoiled.rmdir()
        first.unlink()
        second.unlink()
        document = json.loads(self.quickstart('--yes', '--format', 'json', code=2).stdout)
        self.assertNotIn('failed', [step['status'] for step in document['steps']])
        self.assertTrue(document['export'].startswith('export PI_LAB_SESSION='))
        self.assertTrue(Path(document['run_dir']).is_dir())


class BuildOutputTests(Machine):
    """A build that fails under quickstart: what Docker said is where the remedy says it is."""

    def setUp(self):
        super().setUp()
        lines = ' '.join(f'echo "line {number}" >&2;' for number in range(1, 31))
        said = (f'{lines} printf "\\033[31mERROR: no space left http://name:word@10.0.0.9:3128/x {KEY}\\n" >&2; '
                'printf "%0400d\\n" 0 >&2; exit 1; fi')
        self.in_front_of_docker('if [ "$1 $2" = "buildx build" ]; then', said)

    in_front_of_docker = SettingTests.in_front_of_docker

    def test_in_json_the_image_step_has_the_last_lines_without_keys_addresses_or_control_characters(self):
        done = self.quickstart('--yes', '--format', 'json', code=2)
        self.assertEqual(json.loads(done.stderr)['reason'], 'image-build-failed')
        report = json.loads(done.stdout)
        self.assertIn('`build_output` of the image step', report['remedy'])
        output = report['steps'][3]['detail']['build_output']
        self.assertEqual(len(output), 20)
        self.assertEqual(output[-4:-1], ['line 29', 'line 30', '\\x1b[31mERROR: no space left <REDACTED> <REDACTED>'])
        self.assertEqual(output[-1], '0' * 300)
        self.assertNotIn(KEY, done.stdout + done.stderr)
        self.assertNotIn('10.0.0.9', done.stdout + done.stderr)

    def test_one_line_longer_than_what_is_read_has_its_end_there_and_never_a_part_of_a_key(self):
        text = self.top / 'said'
        docker = self.top / 'fake-bin' / 'docker'
        docker.write_text(f'#!/bin/sh\nif [ "$1 $2" = "buildx build" ]; then /bin/cat {shlex.quote(str(text))} >&2; exit 1; fi\n'
                          f'exec {shlex.quote(str(docker.with_name("docker-stand-in")))} "$@"\n')
        half = len(KEY) // 2  # what is read of the file begins in the middle of a key in both cases
        address = 'http://10.0.0.9/'
        for case, said, shown in (
                ('keys', KEY * 1900 + 'x' * (65536 - half - len(KEY) * 1800 - 9) + ' the end', ' the end'),
                ('one address', KEY + address + 'p' * (65536 - half - len(address)), '<REDACTED>')):
            with self.subTest(case=case):
                text.write_text(said)
                self.assertTrue(said[-65536:].startswith(KEY[-half:]))
                done = self.quickstart('--yes', '--format', 'json', code=2)
                output = json.loads(done.stdout)['steps'][3]['detail']['build_output']
                self.assertEqual(len(output), 1)
                self.assertTrue(output[0].endswith(shown), output)
                self.assertLessEqual(len(output[0]), 300)
                self.assertNotIn(KEY[-8:], done.stdout + done.stderr)

    def test_in_text_the_output_is_above_the_message_as_before(self):
        done = self.quickstart('--yes', code=2)
        self.assertLess(done.stderr.index('line 30'), done.stderr.index('BLOCKED [image-build-failed]'))
        self.assertNotIn('build_output', done.stdout)


class NameTests(Machine):
    """No name moves to an image of another release without a word, in text and in JSON."""
    OLD_LABEL = {'org.pi-agentic-development.pi-version': NEWEST}

    def told(self, seed, sentence, *arguments, **variables):
        """Run the command on the seeded store, once as text and once with --format json."""
        for extra in ([], ['--format', 'json']):
            with self.subTest(format=extra or 'text'):
                seed()
                done = self.pi('ensure-image', *arguments, *extra, **variables)
                self.assertEqual(json.loads(done.stdout).get('name_note'), sentence, done.stderr)
                self.assertEqual(done.stderr.count(sentence), 0 if extra else 1, done.stderr)

    def moved(self, name, now, before):
        then = f'it held Pi {before} before' if before else 'the Pi release that it held before cannot be read'
        return f'{name} now names an image of Pi {now}; {then}.'

    def probes(self):
        return sum(row['operation'] == 'probe' for row in fake_docker.read_lines(self.state / 'used.jsonl'))

    def test_a_build_that_takes_the_built_in_name(self):
        name = NAME + NEWEST
        self.told(lambda: self.have(name, OLDER), self.moved(name, NEWEST, OLDER), '--pi-version', NEWEST)

    def test_a_build_that_takes_a_typed_name(self):
        name = NAME + NEWEST
        self.told(lambda: self.have(name, NEWEST), self.moved(name, OLDER, NEWEST),
                  '--pi-version', OLDER, '--image', name)

    def test_a_build_that_takes_the_name_of_a_setting(self):
        self.told(lambda: self.have('my-image:1', NEWEST), self.moved('my-image:1', OLDER, NEWEST),
                  '--pi-version', OLDER, PI_LAB_IMAGE='my-image:1')

    def test_the_build_policy_reads_the_label_and_starts_no_probe_for_it(self):
        self.saved_default('my-image:1')
        self.told(lambda: self.have('my-image:1', NEWEST, self.OLD_LABEL), self.moved('my-image:1', OLDER, NEWEST),
                  '--pi-version', OLDER, '--policy', 'build')
        self.assertEqual(self.probes(), 2)  # one for each new image

    def test_the_build_policy_probes_an_image_without_the_label(self):
        self.saved_default('my-image:1')
        self.told(lambda: self.have('my-image:1', NEWEST), self.moved('my-image:1', OLDER, NEWEST),
                  '--pi-version', OLDER, '--policy', 'build')
        self.assertEqual(self.probes(), 4)

    def test_an_image_that_cannot_be_probed_is_said_to_lose_the_name_without_a_release(self):
        broken = 'case " $* " in *" sha256:{} "*) exit 1;; esac'
        identity = self.have('my-image:1', NEWEST)
        SettingTests.in_front_of_docker(self, 'if [ "$1" = run ]; then', broken.format(identity.split(':')[1]) + '; fi')

        def seed():
            store = fake_docker_images.read(self.state)
            store['names']['my-image:1'] = identity
            (self.state / 'images.json').write_text(json.dumps(store))

        self.told(seed, self.moved('my-image:1', OLDER, None), '--pi-version', OLDER, '--image', 'my-image:1')

    def test_a_label_that_is_no_version_is_not_repeated(self):
        label = {'org.pi-agentic-development.pi-version': '\x1b[31m9'}
        self.told(lambda: self.have('my-image:1', NEWEST, label), self.moved('my-image:1', OLDER, None),
                  '--pi-version', OLDER, '--policy', 'build', '--image', 'my-image:1')

    def test_a_reused_image_that_is_tagged_over_the_built_in_name(self):
        def seed():
            self.have(NAME + NEWEST, OLDER)
            self.have(NAME + OLDER, NEWEST)

        # The setting names an image that holds the asked release, under a name for another.
        self.told(seed, self.moved(NAME + OLDER, OLDER, NEWEST), '--pi-version', OLDER, PI_LAB_IMAGE=NAME + NEWEST)
        self.assertEqual(fake_docker.read_lines(self.state / 'builds.jsonl'), [])

    def test_a_reused_image_that_is_tagged_over_a_typed_name(self):
        def seed():
            self.have('mine:1', NEWEST)
            self.have('other:1', OLDER)

        self.told(seed, self.moved('mine:1', OLDER, NEWEST), '--pi-version', OLDER, '--image', 'mine:1',
                  '--reuse', 'other:1')
        self.assertEqual(fake_docker.read_lines(self.state / 'builds.jsonl'), [])

    def test_a_new_name_and_the_same_release_again_are_not_remarked_on(self):
        for arguments in (['--pi-version', OLDER], ['--pi-version', OLDER, '--policy', 'build']):
            done = self.pi('ensure-image', *arguments)
            self.assertNotIn('now names', done.stdout + done.stderr)
            self.assertNotIn('name_note', json.loads(done.stdout))

    def test_a_new_image_that_fails_its_check_is_said_to_have_the_name(self):
        sentence = f'my-image:1 already names another image; it held Pi {NEWEST} before.'
        refused = json.dumps({'writes': {'/opt': True}})
        for extra in ([], ['--format', 'json']):
            with self.subTest(format=extra or 'text'):
                self.have('my-image:1', NEWEST)
                done = self.pi('ensure-image', '--pi-version', OLDER, '--policy', 'build', '--image', 'my-image:1',
                               *extra, code=2, FAKE_DOCKER_CONTRACT=refused)
                self.assertIn('image-contract-violated', done.stderr)
                self.assertIn(sentence, json.loads(done.stderr.splitlines()[-1])['message'] if extra else done.stderr)
        self.have(NAME + OLDER, NEWEST)
        done = self.quickstart('--yes', '--pi-version', OLDER, '--format', 'json', code=2, FAKE_DOCKER_CONTRACT=refused)
        self.assertIn(sentence.replace('my-image:1', NAME + OLDER), json.loads(done.stderr)['message'])

    def test_a_failure_after_the_name_moved_says_it(self):
        sentence = self.moved('my-image:1', OLDER, NEWEST)
        (self.top / 'file').touch()
        for extra in ([], ['--format', 'json']):
            with self.subTest(format=extra or 'text'):
                self.have('my-image:1', NEWEST, self.OLD_LABEL)
                done = self.pi('ensure-image', '--pi-version', OLDER, '--policy', 'build', '--image', 'my-image:1',
                               '--receipt', str(self.top / 'file' / 'receipt.json'), *extra, code=2)
                self.assertEqual(done.stderr.count(sentence), 1, done.stderr)
                if extra:
                    self.assertIn(sentence, json.loads(done.stderr.splitlines()[-1])['message'])

    def test_when_docker_did_not_say_what_had_the_name_nothing_is_claimed_about_it(self):
        seen = self.top / 'seen'
        SettingTests.in_front_of_docker(
            self, f'if [ "$1 $2 $3" = "image inspect my-image:1" ] && [ ! -e {seen} ]; then', f': > {seen}; exit 1; fi')

        def seed():
            seen.unlink(missing_ok=True)
            (self.state / 'images.json').unlink(missing_ok=True)

        self.told(seed, f'my-image:1 now names an image of Pi {OLDER}; Docker did not say whether another image had '
                        'that name before.', '--pi-version', OLDER, '--policy', 'build', '--image', 'my-image:1')

    # Interrupts: a real signal to the real command, once the docker stand-in has reached the named state.

    BUILD = ('ensure-image', '--pi-version', OLDER, '--policy', 'build', '--image', 'my-image:1')

    def docker_that_waits(self, when, *, builds=True):
        """Docker hangs where `when` holds, a shell condition; $T/built is there after the build, $T/STATE says it hangs."""
        kept = '' if builds else 'exit 0; '
        SettingTests.in_front_of_docker(self, f'T={self.top}; ' + when + '\nif [ "$1 $2" = "buildx build" ]; then',
                                        f': > $T/built; {kept}fi')

    CHECK = 'if [ "$1" = run ] && [ -e $T/built ]; then : > $T/checking; exec /bin/sleep 60; fi'
    LOOK = 'if [ "$1 $2 $3" = "image inspect my-image:1" ] && [ -e $T/%s ]; then : > $T/looking; exec /bin/sleep 60; fi'

    def interrupted(self, *argv, at, by=signal.SIGINT):
        """Send the signal at each of these states; returns what the command said about it, and its standard output."""
        for state in ('built', 'checking', 'looking'):
            (self.top / state).unlink(missing_ok=True)
        with subprocess.Popen([sys.executable, str(SKILL / 'scripts' / 'pi_lab.py'), *argv], env=self.environment,
                              cwd=self.top, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                for state in at:
                    deadline = time.monotonic() + 60
                    while not (self.top / state).exists():
                        self.assertIsNone(process.poll(), f'ended before {state}')
                        self.assertLess(time.monotonic(), deadline, f'{state} not reached')
                        time.sleep(0.02)
                    process.send_signal(by)
                out, err = process.communicate(timeout=40)  # less than Docker hangs
            finally:
                if process.poll() is None:
                    process.kill()
        self.assertEqual(process.returncode, 130, err)
        if 'json' not in argv:
            self.assertEqual(err.splitlines()[-1], 'INTERRUPTED')
            return err, out
        objects = [line for line in err.splitlines() if line.startswith('{')]
        self.assertEqual(len(objects), 1, err)
        record = json.loads(objects[0])
        self.assertEqual((record['status'], record['reason'], record['exit_code']), ('INTERRUPTED', 'interrupted', 130))
        return record['message'], out

    def test_an_interrupt_in_the_check_of_the_new_image_says_that_the_name_moved(self):
        self.docker_that_waits(self.CHECK)
        sentence = f'my-image:1 already names another image; it held Pi {NEWEST} before.'
        for by in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=by):
                self.have('my-image:1', NEWEST, self.OLD_LABEL)
                said, _ = self.interrupted(*self.BUILD, at=['checking'], by=by)
                self.assertEqual(said.splitlines().count(sentence), 1, said)
                self.have('my-image:1', NEWEST, self.OLD_LABEL)
                said, out = self.interrupted(*self.BUILD, '--format', 'json', at=['checking'], by=by)
                self.assertEqual(said, 'Interrupted. ' + sentence)
                self.assertEqual(json.loads(out)['status'], 'INTERRUPTED')
                self.assertEqual(self.names(), {'my-image:1': OLDER})

    def test_an_interrupted_quickstart_says_that_the_name_moved_in_the_image_step_and_after_it(self):
        name = NAME + NEWEST
        later = 'case " $* " in *" /opt/pi-lab/worker.py probe "*) ;; *) if [ "$1" = run ] && [ -e $T/later ]; then ' \
                ': > $T/checking; exec /bin/sleep 60; fi;; esac'
        self.docker_that_waits(later + '\n' + self.CHECK.replace('; then', ' && [ ! -e $T/later ]; then', 1))
        argv = ('quickstart', '--base-url', self.base, '--model', 'my-model', '--yes')
        for sentence in (f'{name} already names another image; it held Pi {OLDER} before.', self.moved(name, NEWEST, OLDER)):
            with self.subTest(sentence=sentence):
                self.have(name, OLDER, {'org.pi-agentic-development.pi-version': OLDER})
                self.assertEqual(self.interrupted(*argv, at=['checking'])[0].splitlines().count(sentence), 1)
                self.have(name, OLDER, {'org.pi-agentic-development.pi-version': OLDER})
                self.assertEqual(self.interrupted(*argv, '--format', 'json', at=['checking']), ('Interrupted. ' + sentence, ''))
            (self.top / 'later').touch()  # now the image step passes and preflight hangs

    def test_an_interrupt_while_the_command_looks_at_the_name_says_what_is_known(self):
        self.docker_that_waits(self.LOOK % 'checking' + '\n' + self.CHECK)
        sentence = f'Docker did not say whether my-image:1 names another image than before; it held Pi {NEWEST} before.'
        self.have('my-image:1', NEWEST, self.OLD_LABEL)  # Docker does not answer
        self.assertEqual(self.interrupted(*self.BUILD, '--format', 'json', at=['checking'])[0], 'Interrupted. ' + sentence)
        self.have('my-image:1', NEWEST, self.OLD_LABEL)  # a second interrupt meanwhile
        said, _ = self.interrupted(*self.BUILD, at=['checking', 'looking'])
        self.assertEqual(said.splitlines().count(sentence), 1, said)

    def test_an_interrupt_after_the_new_image_passed_its_check_says_that_the_name_moved(self):
        self.docker_that_waits((self.LOOK % 'checked').replace('; then', ' && [ ! -e $T/looking ]; then', 1) + '\n'
                               'if [ "$1" = run ]; then "$0-stand-in" "$@"; code=$?; : > $T/checked; exit $code; fi')
        self.have('my-image:1', NEWEST, self.OLD_LABEL)
        self.assertEqual(self.interrupted(*self.BUILD, '--format', 'json', at=['looking'])[0],
                         f'Interrupted. my-image:1 already names another image; it held Pi {NEWEST} before.')

    def test_the_look_after_an_interrupt_is_short_and_a_second_interrupt_ends_it_without_another(self):
        looks, notes = [], []

        def holder(name, timeout=30):
            looks.append(timeout)
            if len(looks) > 1:
                raise KeyboardInterrupt
            return 'sha256:old', NEWEST

        with mock.patch.object(lab, 'name_holder', holder), mock.patch.object(lab, 'note', notes.append), \
                mock.patch.dict(lab.OUTPUT), self.assertRaises(KeyboardInterrupt), \
                lab.giving_name(None, 'my-image:1', OLDER):
            raise KeyboardInterrupt
        self.assertEqual(len(looks), 2)
        self.assertLessEqual(looks[1], 5)
        self.assertEqual(len(notes), 1)

    def test_a_name_that_stays_with_its_image_is_not_remarked_on(self):
        self.docker_that_waits(self.CHECK.replace('; then', ' && [ -e $T/hang ]; then', 1), builds=False)
        self.have('my-image:1', OLDER)
        refused = json.dumps({'writes': {'/opt': True}})
        for extra in ([], ['--format', 'json']):  # the build gives the same image, and its check fails or is interrupted
            with self.subTest(format=extra or 'text'):
                (self.top / 'hang').unlink(missing_ok=True)
                done = self.pi(*self.BUILD, *extra, code=2, FAKE_DOCKER_CONTRACT=refused)
                self.assertNotIn('my-image:1', done.stderr)
                (self.top / 'hang').touch()
                said, _ = self.interrupted(*self.BUILD, *extra, at=['checking'])
                self.assertNotIn('my-image:1', said)

    def test_quickstart_says_it_in_the_image_step(self):
        name = NAME + NEWEST
        self.have(name, OLDER)
        done = self.quickstart('--yes')
        self.assertEqual(done.stderr.count(self.moved(name, NEWEST, OLDER)), 1, done.stderr)
        self.have(name, OLDER)
        again = self.quickstart('--yes', '--format', 'json')
        self.assertEqual(again.stderr, '')
        self.assertEqual(json.loads(again.stdout)['steps'][3]['detail']['notes'], [self.moved(name, NEWEST, OLDER)])


class PrintedCommandTests(Machine):
    """The confirm command of a new server, run exactly as printed by another shell in another directory."""

    def paste(self, *extra, format_json):
        skill = self.top / 'a skill folder'
        shutil.copytree(SKILL, skill)
        session = self.pi('env', 'new-session', skill=skill).stdout.strip()
        stopped = self.quickstart('--project', '.', '--plan', 'pi-plan.json', *extra,
                                  *(['--format', 'json'] if format_json else []),
                                  skill=skill, cwd=self.project, code=11, PI_LAB_SESSION=session)
        if format_json:
            printed = json.loads(stopped.stdout)['confirm_command']
            self.assertEqual(printed, json.loads(stopped.stderr)['confirm_command'])
        else:
            printed = next(row for row in stopped.stderr.splitlines() if row.startswith('Confirm command: '))
            printed = printed.removeprefix('Confirm command: ')
        self.assertEqual((self.server.keys, self.names()), ([], {}))  # nothing was contacted or built before the yes
        elsewhere = self.top / 'elsewhere'
        elsewhere.mkdir()
        done = self.shell(printed, cwd=elsewhere)
        self.assertEqual(self.confirmed(session), (0, 'ready'))
        return done

    def test_in_text_it_confirms_the_session_of_the_caller_and_keeps_the_release(self):
        done = self.paste('--pi-version', OLDER, format_json=False)
        self.assertEqual(self.names(), {NAME + OLDER: OLDER})
        self.assertIn('7/7 run: PASS', done.stdout)

    def test_in_json_it_confirms_the_session_of_the_caller(self):
        document = json.loads(self.paste(format_json=True).stdout)
        self.assertEqual(document['status'], 'PASS')

    def test_a_home_directory_that_the_shell_left_as_a_tilde_is_written_out(self):
        done = self.quickstart('--project', '~/work', '--plan', '~/work/pi-plan.json', code=11)
        printed = shlex.split(next(row for row in done.stderr.splitlines() if row.startswith('Confirm command: ')))
        work = self.environment['HOME'] + '/work'
        self.assertEqual((printed[printed.index('--project') + 1], printed[printed.index('--plan') + 1]),
                         (work, work + '/pi-plan.json'))

    def test_without_a_model_the_advice_says_that_the_command_names_none(self):
        for extra in ([], ['--format', 'json']):
            with self.subTest(format=extra or 'text'):
                done = self.pi('quickstart', '--base-url', self.base, *extra, code=11)
                if extra:
                    record = json.loads(done.stderr)
                    advice, command = record['remedy'], record['confirm_command']
                else:
                    advice, command = [next(row for row in done.stderr.splitlines() if row.startswith(start))
                                       for start in ('Remedy: ', 'Confirm command: ')]
                self.assertNotIn('--model', command)
                self.assertIn('names the server only, not a model', advice)
                self.assertIn('env discover --base-url URL', advice)
                self.assertNotIn('names both', advice)
        named = self.quickstart(code=11)
        self.assertIn('the confirm command names both', named.stderr)


def page_blocks(page, heading):
    """The bash blocks below one heading of a page, up to the next heading of that level or a higher one."""
    level = heading.split(' ', 1)[0]
    text = page.split('\n' + heading + '\n', 1)[1]
    text = re.split(rf'^#{{1,{len(level)}}} ', text, maxsplit=1, flags=re.MULTILINE)[0]
    return re.findall(r'^```bash\n(.*?)^```$', text, re.MULTILINE | re.DOTALL)


class SkillPageCommands(Machine):
    """The setup of SKILL.md and its delegate block, typed from top to bottom with the placeholders filled in."""
    PAGE = (SKILL / 'SKILL.md').read_text()

    def setUp(self):
        super().setUp()
        self.new, self.status, self.quick, self.fallback = page_blocks(self.PAGE, '## Setup once (environment gate)')
        self.save, self.approved = self.fallback.strip().splitlines()  # env save, then quickstart without options
        self.assertTrue(self.save.endswith(' &&'), 'quickstart must not run when env save fails')
        self.save = self.save.removesuffix(' &&')
        self.values = {'SKILL_DIR': str(SKILL), 'BASE_URL': self.base, 'MODEL_ID': 'my-model',
                       'PROJECT': shlex.quote(str(self.project)), '"TASK"': '"Add a function."',
                       '"TEST_COMMAND"': '"true"'}

    def typed(self, block, **options):
        for name, value in self.values.items():
            block = re.sub(rf'(?<![A-Z_]){re.escape(name)}(?![A-Z_])', lambda match: value, block)
        return self.shell(block, **options)

    def start(self):
        self.values['SESSION_ID'] = self.typed(self.new).stdout.strip()
        gate = self.typed(self.status, code=10)
        self.assertEqual(json.loads(gate.stdout)['state'], 'no-environment')

    def delegate(self):
        done = self.typed(page_blocks(self.PAGE, '## Delegate one task')[0])
        self.assertIn('Outcome: PASS (exit code 0)', done.stdout)

    def test_the_blocks_set_the_server_up_and_delegate_a_task(self):
        self.start()
        self.typed(self.quick)
        self.assertEqual(self.confirmed(self.values['SESSION_ID']), (0, 'ready'))
        self.delegate()
        # The table's row for `ready` without an image: the same line without the three options.
        again = self.quick
        for option in ('--base-url BASE_URL', '--model MODEL_ID', '--yes'):
            self.assertIn(' ' + option, again)
            again = again.replace(' ' + option, '')
        self.assertEqual(again.strip(), self.approved)
        self.assertNotIn('saved default image was', self.typed(again).stdout)  # nothing is replaced again

    def saved_cap(self):
        return json.loads((Path(self.environment['PI_LAB_CONFIG_DIR']) / 'endpoint.json').read_text())['max_tokens']

    def test_a_declared_context_saves_the_larger_cap_and_needs_no_yes(self):
        self.start()
        self.assertNotIn('--yes', self.fallback)
        self.typed(self.fallback)  # no terminal here: the approval that env save recorded has to be enough
        self.assertEqual(self.saved_cap(), 10240)
        self.assertEqual(self.confirmed(self.values['SESSION_ID']), (0, 'ready'))
        self.delegate()

    def as_an_agent(self, block):
        """The block in one shell without -e, as an agent's shell call or a paste runs it."""
        for name, value in self.values.items():
            block = re.sub(rf'(?<![A-Z_]){re.escape(name)}(?![A-Z_])', lambda match: value, block)
        return subprocess.run(['/bin/sh', '-c', block], env=self.environment, cwd=self.top, capture_output=True,
                              text=True, timeout=120)

    def test_a_failed_save_stops_the_lines_and_leaves_the_earlier_server_alone(self):
        self.start()
        self.typed(self.save)  # declare the window even when the server does not report it
        self.assertEqual(self.confirmed(self.values['SESSION_ID']), (0, 'ready'))
        saved = (Path(self.environment['PI_LAB_CONFIG_DIR']) / 'endpoint.json').read_bytes()
        self.values['MODEL_ID'] = 'not-listed'
        done = self.as_an_agent(self.fallback)
        self.assertEqual(done.returncode, 12, done.stdout + done.stderr)
        self.assertIn('model-not-found', done.stdout)
        self.assertEqual(self.ran_on(), set())  # no container ran
        self.assertNotIn('1/7 ', done.stdout)
        self.assertEqual((Path(self.environment['PI_LAB_CONFIG_DIR']) / 'endpoint.json').read_bytes(), saved)


class SkillPageWithoutContext(SkillPageCommands):
    reports_context = False

    def test_the_blocks_set_the_server_up_and_delegate_a_task(self):
        self.start()
        stopped = self.typed(self.quick, code=2)
        self.assertIn('[context-unknown]', stopped.stderr)
        self.assertIn('--context-window', stopped.stderr)
        self.typed(self.fallback)
        self.assertEqual(self.confirmed(self.values['SESSION_ID']), (0, 'ready'))
        self.assertEqual(self.saved_cap(), 10240)
        self.delegate()


class ReadmeQuickstart(Machine):
    def run_recipe(self, model=None):
        readme = (ROOT / 'README.md').read_text()
        block = page_blocks(readme, '## Quickstart')[0]
        line = next(line for line in block.splitlines() if 'pi_lab.py quickstart' in line)
        args = shlex.split(line.replace('http://host.docker.internal:8000/v1', self.base)) + ['--yes']
        if model:
            args += ['--model', model]
        self.assertLessEqual(sum(option.startswith('--') for option in args[3:]), 4)
        done = self.shell(shlex.join(args), cwd=ROOT)
        self.assertIn('7/7 run: PASS', done.stdout)
        self.assertIn('context 32768, reply cap 10240 tokens', done.stdout)
        endpoint = json.loads((Path(self.environment['PI_LAB_CONFIG_DIR']) / 'endpoint.json').read_text())
        self.assertEqual((endpoint['model'], endpoint['max_tokens']), ('my-model', 10240))

    def test_one_listed_model(self):
        self.server.models = [row for row in self.server.models if row['id'] == 'my-model']
        self.run_recipe()

    def test_multiple_listed_models(self):
        self.server.models[0]['max_model_len'] = 8192
        self.run_recipe('my-model')


class FreshRecipeCommands(unittest.TestCase):
    """Run the pasted documentation with local command stubs and no shell errexit."""

    def recipes(self):
        skill_page = (SKILL / 'SKILL.md').read_text()
        readme = (ROOT / 'README.md').read_text()
        yield page_blocks(readme, '## Quickstart')[0], 'pi-agent-test-env/sentinel', ['clone', 'quickstart']
        yield page_blocks(skill_page, '## Run a plan')[0], 'new plan.json', [
            'init-plan', 'validate-plan', 'dry-run', 'run']
        experiment = ['validate-experiment', 'experiment-prepare', 'experiment-run', 'experiment-report']
        yield page_blocks(skill_page, '## Experiments')[0], 'new experiment/sentinel', experiment
        for name, heading, directory in [
            ('PARALLEL-AGENTS', '## Freeze a new definition', 'new-experiment'),
            ('APPLICATION-CLIENT', '## Prepared application experiments', 'new-application-experiment'),
        ]:
            page = (SKILL / 'references' / f'{name}.md').read_text()
            block, = (block for block in page_blocks(page, heading) if 'experiment-prepare' in block)
            yield block, f'fixtures/{directory}/sentinel', experiment
        page = (SKILL / 'references' / 'INFERENCE-ENVIRONMENTS.md').read_text()
        standalone, serial = page_blocks(page, '## Examples, execution and public evidence')
        yield standalone, None, ['validate-plan']
        yield serial, 'fixtures/new-experiment/sentinel', [
            'configure', *experiment[1:], 'experiment-export']

    def paste(self, block, sentinel, failure=None):
        with tempfile.TemporaryDirectory() as directory:
            top = Path(directory)
            log = top / 'calls.jsonl'
            stub = top / 'stub.py'
            stub.write_text('''\
import json
import os
from pathlib import Path
import sys

program, *arguments = sys.argv[1:]
if program == 'git':
    command = arguments[0]
elif arguments[0].endswith('/configure.py'):
    command = 'configure'
else:
    command = 'dry-run' if '--dry-run' in arguments else arguments[1]
with open(os.environ['CALL_LOG'], 'a') as log:
    print(json.dumps([command, arguments, Path.cwd().name]), file=log)
if command == os.environ['FAIL_COMMAND']:
    sys.exit(23)
if command == 'clone':
    Path('pi-agent-test-env').mkdir()
''')
            for name in ('git', 'python3'):
                executable = top / name
                executable.write_text(f'#!/bin/sh\nexec {shlex.join([sys.executable, str(stub), name])} "$@"\n')
                executable.chmod(0o755)
            if failure:
                marker = top / sentinel
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text('older data\n')
            replacements = {'SKILL_DIR': 'skill folder', 'PROJECT': 'sample project', 'PLAN': 'new plan.json',
                            'TASK': 'Add a function', 'TEST_COMMAND': 'python -m unittest',
                            'SESSION_ID': 'pl-example', 'EXPERIMENT': 'new experiment', 'DEFINITION': 'my definition.json'}
            block = re.sub(r'(?<![\w$])(?:' + '|'.join(replacements) + r')(?!\w)',
                           lambda match: replacements[match[0]], block).replace('/path/to/', 'fixtures/')
            environment = {'PATH': str(top), 'CALL_LOG': str(log), 'FAIL_COMMAND': failure or '',
                           'SKILL_DIR': 'skill folder', 'IMAGE_RECEIPT': 'image receipt.json', 'SESSION': 'pl-example'}
            done = subprocess.run(['/bin/sh', '-c', block], cwd=top, env=environment,
                                  capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 23 if failure else 0, done.stdout + done.stderr)
            if failure:
                self.assertEqual(marker.read_text(), 'older data\n')
            return [json.loads(line) for line in log.read_text().splitlines()]

    def test_pasted_recipes_stop_at_a_failed_step_with_old_files_present(self):
        for block, sentinel, commands in self.recipes():
            for index, failure in enumerate(commands[:-1]):
                with self.subTest(sentinel=sentinel, failure=failure):
                    calls = self.paste(block, sentinel, failure)
                    self.assertEqual([call[0] for call in calls], commands[:index + 1])

    def test_pasted_recipes_preserve_command_order_and_quoted_arguments(self):
        for block, sentinel, commands in self.recipes():
            with self.subTest(sentinel=sentinel, sequence=commands):
                calls = self.paste(block, sentinel)
                self.assertEqual([call[0] for call in calls], commands)
                for command, args, folder in calls:
                    if command == 'quickstart':
                        self.assertEqual(folder, 'pi-agent-test-env')
                    elif command != 'clone':
                        self.assertTrue(args[0].startswith('skill folder/'), args)
                    for option, value in {
                        '--project': 'sample project', '--task': 'Add a function', '--check': 'python -m unittest',
                        '--output': 'new plan.json', '--image-receipt': 'image receipt.json', '--session': 'pl-example',
                    }.items():
                        if option in args:
                            self.assertEqual(args[args.index(option) + 1], value)
                    if sentinel == 'new plan.json' and '--plan' in args:
                        self.assertEqual(args[args.index('--plan') + 1], sentinel)
                    if sentinel == 'new experiment/sentinel':
                        for option, value in [('--definition', 'my definition.json'),
                                              ('--experiment-dir', 'new experiment'), ('--experiment', 'new experiment')]:
                            if option in args:
                                self.assertEqual(args[args.index(option) + 1], value)


MODEL_SERVERS_PAGE = (SKILL / 'references' / 'MODEL-SERVERS.md').read_text()
RECIPE_SETUP, RECIPE_SERVED = page_blocks(MODEL_SERVERS_PAGE, '## Recipes')[:2]


def recipe_script(port, *, keyless):
    once = RECIPE_SETUP.replace('/path/to/the/skill', str(SKILL))
    # A person types the key at the hidden prompt; here it comes on standard input.
    stored = '' if keyless else f"secrets set PI_API_KEY --stdin <<'END'\n{KEY}\nEND\n"
    once = re.sub(r'^python3 .* secrets set PI_API_KEY\n', lambda match: stored and
                  match[0].replace('secrets set PI_API_KEY\n', stored), once, flags=re.MULTILINE)
    served = RECIPE_SERVED.replace('PORT', str(port)).replace('MODEL_ID', 'my-model')
    if keyless:
        served = served.replace('--max-tokens 10240', '--max-tokens 10240 --no-auth')
    # Keep the test's status query in the AND list so it cannot hide a failed preflight.
    return once + served.rstrip() + ' &&\npython3 "$SKILL_DIR/scripts/pi_lab.py" env status --no-check\n'


class RecipePreflightFailure(unittest.TestCase):
    def test_preflight_failure_stops_the_recipe_and_status_in_both_authentication_modes(self):
        for keyless in (False, True):
            with self.subTest(keyless=keyless), tempfile.TemporaryDirectory() as directory:
                top = Path(directory)
                python = top / 'python3'
                python.write_text(r'''#!/bin/sh
case "$2" in
    env) command="env $3";;
    *) command=$2;;
esac
printf '%s\n' "$command" >> calls
case "$command" in
    'env new-session') printf '%s\n' pl-00000000000000aa;;
    preflight) exit 23;;
    'env status') printf '\n{"state":"ready"}\n';;
esac
''')
                python.chmod(0o755)
                done = subprocess.run(['/bin/sh', '-ec', recipe_script(8000, keyless=keyless)], cwd=top,
                                      env={'PATH': str(top), 'HOME': str(top)}, capture_output=True, text=True,
                                      timeout=120)
                calls = (top / 'calls').read_text().splitlines()
                expected = ['ensure-image', 'env new-session']
                if not keyless:
                    expected.append('secrets')
                expected.extend(['env discover', 'env save', 'preflight'])
                self.assertEqual((done.returncode, calls), (23, expected), done.stdout + done.stderr)


class RecipeCommands(Machine):
    """MODEL-SERVERS.md: the commands of the runner around a recipe. The stub stands where the recipe's server would;
    the server programs themselves (llama-server, vllm, ollama, lms) are not run."""

    def typed_from_top(self, keyless):
        self.assertIn(f'ensure-image --pi-version {NEWEST}\n', RECIPE_SETUP)
        self.assertIn('secrets set PI_API_KEY\n', RECIPE_SETUP)
        del self.environment['PI_API_KEY']
        done = self.shell(recipe_script(self.port, keyless=keyless))
        self.assertEqual(json.loads(done.stdout[done.stdout.rindex('\n{') + 1:])['state'], 'ready')
        self.assertEqual(self.names(), {NAME + NEWEST: NEWEST})
        self.assertEqual(self.ran_on(), {NEWEST})
        return done

    def test_the_blocks_work_from_top_to_bottom_with_a_stored_key(self):
        self.typed_from_top(keyless=False)
        self.assertIn('Bearer ' + KEY, self.server.keys)

    def test_the_blocks_work_from_top_to_bottom_for_a_server_without_a_key(self):
        self.typed_from_top(keyless=True)
        self.assertNotIn('Bearer ' + KEY, self.server.keys)

    def test_the_address_in_the_output_has_no_slash_at_its_end(self):
        """What the page says about the secret PI_BASE_URL of the CI example."""
        self.assertIn('Store `PI_BASE_URL` without a slash at the end.', MODEL_SERVERS_PAGE)
        given = f'http://127.0.0.1:{self.port}/v1/'
        self.pi('ensure-image', '--pi-version', NEWEST)
        done = self.pi('preflight', '--endpoint', str(SKILL / 'assets' / 'endpoint.example.json'),
                       PI_BASE_URL=given, PI_MODEL='my-model', code=None)
        text = done.stdout + done.stderr
        for path in Path(self.environment['PI_LAB_STATE_DIR']).rglob('endpoint.json'):
            text += path.read_text()
        self.assertIn(given.rstrip('/'), text)
        self.assertNotIn(given, text)


class AfterTheFirstRunTests(Machine):
    """What is left of a first run: the saved defaults without the clone, a killed run, and a loopback address."""

    def dry_run(self, skill, session):
        done = self.pi('run', '--dry-run', '--session', session, '--project', str(self.project), '--plan', str(PLAN), skill=skill)
        document = json.loads(done.stdout)
        return document['run']['defaults']['keys']['resources'], document['limits']['resources_requested']

    def test_the_saved_defaults_work_from_another_copy_when_the_first_one_is_gone(self):
        first, second = self.top / 'first clone', self.top / 'second clone'
        for copy in (first, second):
            shutil.copytree(SKILL, copy, ignore=shutil.ignore_patterns('__pycache__'))
        done = self.quickstart('--yes', skill=first)
        session = session_of(done)
        before_row, before = self.dry_run(first, session)
        shutil.rmtree(first)
        saved = json.loads((Path(self.environment['PI_LAB_CONFIG_DIR']) / 'defaults.json').read_text())
        self.assertEqual(saved['resources'], 'bundled:low-impact')
        self.assertNotIn('first clone', json.dumps(saved))
        doctor = self.pi('doctor', '--format', 'json', skill=second)
        self.assertNotIn('invalid-defaults', doctor.stdout)
        row, after = self.dry_run(second, session)
        self.assertEqual((after, row['sha256']), (before, before_row['sha256']))
        self.assertEqual(row['value'], str(second / 'assets' / 'resources' / 'low-impact.json'))

    def test_quickstart_refuses_the_loopback_addresses_that_env_save_refuses_and_no_others(self):
        refused = ('http://127.0.0.1:9/v1', 'http://127.8.9.10:9/v1', 'http://localhost:9', 'http://LocalHost./v1',
                   'https://localhost/v1', 'http://[::1]:9/v1', 'http://[::ffff:127.0.0.1]:9/v1', 'http://[::]:9/v1',
                   'http://0.0.0.0:9/v1', 'http://2130706433:9/v1')
        allowed = ('http://host.docker.internal:9/v1', 'http://model.localhost:9/v1', 'http://192.0.2.7:9/v1',
                   'http://[2001:db8::7]:9/v1', 'http://model.example.test:9/v1')
        for url in refused + allowed:
            with self.subTest(url=url):
                save = self.pi('env', 'save', '--base-url', url, '--model', 'my-model', '--no-verify', '--context-window', '8192',
                               '--max-tokens', '64', code=None)
                saved = json.loads(save.stdout)
                done = self.pi('quickstart', '--base-url', url, '--format', 'json', code=None)
                report = json.loads(done.stdout)
                if url in refused:
                    self.assertEqual((saved['reason'], report['reason']), ('base-url-loopback',) * 2, done.stderr)
                    self.assertEqual((report['remedy'], done.returncode), (saved['next'], save.returncode))
                    failure = json.loads(done.stderr)
                    self.assertEqual((failure['message'], failure['remedy']), (saved['detail'], saved['next']))
                    self.assertNotIn('confirm_command', report)
                else:
                    self.assertEqual((save.returncode, saved.get('saved')), (0, True), save.stdout)
                    self.pi('env', 'clear')
                    # Another saved environment may not be there: this one asks for the person, as before.
                    self.assertEqual((done.returncode, report['reason']), (11, 'environment-needs-confirmation'), done.stderr)
        self.assertEqual((self.server.keys, fake_docker.read_lines(self.state / 'used.jsonl')), ([], []))

    def start_a_run_and_kill_its_supervisor(self, session, results):
        """A real run whose agent container stays; the supervisor is killed by its process id."""
        marker, docker = self.top / 'agent.pid', self.top / 'fake-bin' / 'docker'
        real = docker.with_name('docker-stand-in')
        docker.rename(real)
        docker.write_text('#!/bin/sh\ncase " $* " in *" /opt/pi-lab/worker.py agent "*) '
                          f'echo $$ > {shlex.quote(str(marker))}.new; /bin/mv {shlex.quote(str(marker))}.new '
                          f'{shlex.quote(str(marker))}; exec /bin/sleep 300;; esac\nexec {shlex.quote(str(real))} "$@"\n')
        docker.chmod(0o755)
        process = subprocess.Popen(
            [sys.executable, str(SKILL / 'scripts' / 'pi_lab.py'), 'run', '--session', session, '--project', str(self.project),
             '--plan', str(PLAN), '--results-dir', str(results)],
            env=self.environment, cwd=self.top, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(process.wait, 30)
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 90
        while not marker.exists():
            self.assertIsNone(process.poll(), 'the run ended before its agent started')
            self.assertLess(time.monotonic(), deadline, 'the agent did not start')
            time.sleep(0.02)
        sleeper = int(marker.read_text())
        live = json.loads(self.pi('status', '--results-dir', str(results), '--format', 'json').stdout)
        process.kill()
        process.wait(30)
        os.kill(sleeper, signal.SIGKILL)  # the stand-in of the agent container, which the supervisor no longer ends
        docker.unlink()
        real.rename(docker)
        return live

    def test_status_of_a_run_whose_supervisor_was_killed_says_so_and_its_command_cleans_up(self):
        self.have(NAME + NEWEST, NEWEST)
        session = 'pl-00000000000000aa'
        self.pi('env', 'save', '--base-url', self.base, '--model', 'my-model', '--session', session)
        results = self.top / 'my results'
        live = self.start_a_run_and_kill_its_supervisor(session, results)
        self.assertEqual((live['status'], live['supervisor_gone'], live['cleanup_command']), ('RUNNING', False, None))
        text = self.pi('status', '--results-dir', str(results)).stdout
        view = json.loads(self.pi('status', '--results-dir', str(results), '--format', 'json').stdout)
        self.assertEqual((view['status'], view['sealed'], view['supervisor_gone']), ('RUNNING', False, True))
        self.assertIn('\nSupervisor: gone. This run will not continue.\n', text)
        self.assertIn(f'\nClean up: {view["cleanup_command"]}\n', text)
        self.assertIn('RUN CLEANUP', self.shell(view['cleanup_command']).stdout)
        after = json.loads(self.pi('status', '--results-dir', str(results), '--format', 'json').stdout)
        self.assertEqual((after['sealed'], after['supervisor_gone'], after['cleanup_command']), (True, False, None))


class MessageReferences(unittest.TestCase):
    """A message never sends its reader to a page or a section that is not there."""
    PAGE = re.compile(r'(?<![\w.-])((?:references/)?[A-Z][A-Z0-9-]*\.md)\b')

    def check(self, text):
        for name in self.PAGE.findall(text):
            places = [SKILL / name] if name.startswith('references/') else [SKILL / name, SKILL / 'references' / name]
            found = [place for place in places if place.is_file()]
            self.assertTrue(found, f'{name} is named and does not exist: {text}')
            short = re.escape(name.rsplit('/', 1)[-1])
            # A section is named by its heading: "Title" in double quotes, after the page.
            self.assertNotRegex(text, rf'{short}\W{{0,3}}(?:section|§)\s*\d', 'sections have no numbers')
            for title in re.findall(rf'{short}[`,]?\s*\(?"([^"]+)"', text):
                headings = [line.lstrip('#').strip().casefold() for line in found[0].read_text().splitlines()
                            if line.startswith('#')]
                self.assertIn(title.casefold(), headings, f'{name} has no heading {title!r}')

    def test_every_reason_names_pages_and_sections_that_exist(self):
        for code, row in reasons.BY_CODE.items():
            with self.subTest(code=code):
                self.check(row.meaning)
                self.check(row.remedy)

    def test_every_text_of_the_code_names_pages_and_sections_that_exist(self):
        for path in sorted([*(SKILL / 'scripts').rglob('*.py'), *(SKILL / 'runtime').rglob('*.py')]):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    with self.subTest(file=path.name, line=node.lineno):
                        self.check(node.value)


class LoadingTests(unittest.TestCase):
    def test_a_class_with_a_set_up_of_its_own_is_refused_not_run_without_it(self):
        for name in ('setUpClass', 'tearDownClass'):
            with self.subTest(name=name):
                case = type('Shared', (unittest.TestCase,), {name: classmethod(lambda cls: None), 'runTest': lambda self: None})
                with self.assertRaisesRegex(TypeError, name):
                    load_tests(None, unittest.TestSuite([unittest.TestSuite([case()])]), None)


def load_tests(loader, tests, pattern):
    def cases(suite):
        for test in suite:
            yield from cases(test) if isinstance(test, unittest.TestSuite) else [test]

    for case in {type(test) for test in cases(tests)}:  # run() below calls the tests only
        for name in ('setUpClass', 'tearDownClass'):
            if getattr(case, name).__func__ is not getattr(unittest.TestCase, name).__func__:
                raise TypeError(f'{case.__name__}.{name} would not be called here: use setUp, or change load_tests')

    class Together(unittest.TestSuite):
        def run(self, result, debug=False):
            with ThreadPoolExecutor(4) as pool:
                list(pool.map(lambda test: test.run(result), cases(self)))
            return result

    return Together(tests)


if __name__ == '__main__':
    unittest.main()
