"""The first run as a new user types it: the commands of the pages and the printed ones, run by a shell against the
real command line, the docker stand-in with its image store and a stub model server on 127.0.0.1.

Also: every page and section that a message names exists. HOME, the XDG_ and PI_LAB_ directories, the results and
TMPDIR are temporary; the key is made up. Nothing here starts a container or contacts another machine."""
import ast
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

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
    """A model server on 127.0.0.1 with two models; it remembers the Authorization headers it was sent."""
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
            context = {'max_model_len': 32768} if reports_context else {}
            self.send({'data': [{'id': name, **context} for name in ('other-model', 'my-model')]})

        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length', 0)))
            self.send({'choices': [{'message': {'content': 'OK'}}]})

    server = NumericThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.keys = []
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

    def have(self, name, release):
        fake_docker_images.add(self.state, name, release)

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

    def said_once(self, skill, release, qualified):
        line = f'Pi {release} is reviewed, not qualified with this version; the qualified release is Pi {qualified} '
        done = self.quickstart('--yes', '--pi-version', release, skill=skill)
        self.assertEqual((done.stdout + done.stderr).count('not qualified'), 1, done.stderr)
        self.assertIn(line, done.stderr)
        again = self.quickstart('--yes', '--pi-version', release, '--format', 'json', skill=skill)
        self.assertEqual(again.stderr, '')
        self.assertEqual(again.stdout.count('not qualified'), 1)
        self.assertIn(line, json.loads(again.stdout)['steps'][3]['detail']['qualification_note'])
        receipt = self.pi('ensure-image', '--pi-version', release, skill=skill)
        self.assertEqual(receipt.stderr.count('not qualified'), 1, receipt.stderr)
        self.assertIn(line, json.loads(receipt.stdout)['qualification_note'])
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
        self.said_once(skill, NEWEST, OLDER)
        self.not_said(skill, OLDER)

    def test_once_the_newest_release_is_qualified_the_older_one_is_named(self):
        skill = self.skill_that_names(NEWEST)
        self.said_once(skill, OLDER, NEWEST)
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
        other = NAME + NEWEST
        self.have(other, NEWEST)
        for layer in ('PI_LAB_IMAGE', 'saved default'):
            with self.subTest(layer=layer):
                variables = {'PI_LAB_IMAGE': other} if layer == 'PI_LAB_IMAGE' else {}
                if not variables:
                    self.saved_default(other)
                done = self.pi('ensure-image', '--pi-version', OLDER, **variables)
                receipt = json.loads(done.stdout)
                self.assertEqual(receipt['reference'], NAME + OLDER)
                self.assertEqual(self.names(), {other: NEWEST, NAME + OLDER: OLDER})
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

    def test_a_name_that_says_no_release_is_still_built_under_and_the_change_is_said(self):
        self.have('my-image:1', NEWEST)
        done = self.pi('ensure-image', '--pi-version', OLDER, PI_LAB_IMAGE='my-image:1')
        self.assertEqual(self.names(), {'my-image:1': OLDER})
        self.assertIn(f'my-image:1 holds Pi {NEWEST} now; this build gives the name to an image of Pi {OLDER}.',
                      done.stderr)

    def test_quickstart_says_which_saved_default_it_replaced(self):
        line = f'The saved default image was {NAME}{OLDER} and is now {NAME}{NEWEST}.'
        self.have(NAME + OLDER, OLDER)
        self.saved_default(NAME + OLDER)
        done = self.quickstart('--yes')
        self.assertEqual(done.stdout.splitlines().count(line), 1, done.stdout)
        self.assertEqual(self.saved_default(), NAME + NEWEST)
        self.assertNotIn('saved default image was', self.quickstart('--yes').stdout)  # nothing is replaced again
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
        self.new, self.status, self.quick, self.save = page_blocks(self.PAGE, '## Setup once (environment gate)')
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
        self.typed(again)


class SkillPageWithoutContext(SkillPageCommands):
    reports_context = False  # quickstart stops with context-unknown, and the page's env save block follows

    def test_the_blocks_set_the_server_up_and_delegate_a_task(self):
        self.start()
        stopped = self.typed(self.quick, code=2)
        self.assertIn('[context-unknown]', stopped.stderr)
        self.typed(self.save)
        self.typed(self.quick)
        self.assertEqual(self.confirmed(self.values['SESSION_ID']), (0, 'ready'))
        self.delegate()


class RecipeCommands(Machine):
    """MODEL-SERVERS.md: the commands of the runner around a recipe. The stub stands where the recipe's server would;
    the server programs themselves (llama-server, vllm, ollama, lms) are not run."""
    PAGE = (SKILL / 'references' / 'MODEL-SERVERS.md').read_text()

    def typed_from_top(self, keyless):
        once, served = page_blocks(self.PAGE, '## Recipes')[:2]
        self.assertIn(f'ensure-image --pi-version {NEWEST}\n', once)
        once = once.replace('/path/to/the/skill', str(SKILL))
        self.assertIn('secrets set PI_API_KEY\n', once)
        # A person types the key at the hidden prompt; here it comes on standard input.
        stored = '' if keyless else f"secrets set PI_API_KEY --stdin <<'END'\n{KEY}\nEND\n"
        once = re.sub(r'^python3 .* secrets set PI_API_KEY\n', lambda match: stored and
                      match[0].replace('secrets set PI_API_KEY\n', stored), once, flags=re.MULTILINE)
        served = served.replace('PORT', str(self.port)).replace('MODEL_ID', 'my-model')
        if keyless:
            served = served.replace('--max-tokens 4096', '--max-tokens 4096 --no-auth')
        del self.environment['PI_API_KEY']
        done = self.shell(once + served + 'python3 "$SKILL_DIR/scripts/pi_lab.py" env status --no-check\n')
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
        self.assertIn('Store `PI_BASE_URL` without a slash at the end.', self.PAGE)
        given = f'http://127.0.0.1:{self.port}/v1/'
        self.pi('ensure-image', '--pi-version', NEWEST)
        done = self.pi('preflight', '--endpoint', str(SKILL / 'assets' / 'endpoint.example.json'),
                       PI_BASE_URL=given, PI_MODEL='my-model', code=None)
        text = done.stdout + done.stderr
        for path in Path(self.environment['PI_LAB_STATE_DIR']).rglob('endpoint.json'):
            text += path.read_text()
        self.assertIn(given.rstrip('/'), text)
        self.assertNotIn(given, text)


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


if __name__ == '__main__':
    unittest.main()
