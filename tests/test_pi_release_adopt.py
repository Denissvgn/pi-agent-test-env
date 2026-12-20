"""Adoption of an invented next Pi release in temporary copies of the repository.

The draft comes from the real intake against the synthetic upstream of the intake
tests; nothing here contacts GitHub, npm or Docker, and no copy outlives its test.
"""
from contextlib import redirect_stderr, redirect_stdout
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPOSITORY / 'tools'), str(REPOSITORY / 'tests'), str(REPOSITORY / 'skill/runtime')]
import native_tool_contracts  # noqa: E402
import pi_release_adopt as adopt  # noqa: E402
import pi_release_intake as intake  # noqa: E402
import release_contracts  # noqa: E402
import test_pi_release_intake as upstream  # noqa: E402

BASE, TARGET = release_contracts.RELEASES[-1], upstream.TARGET
GREP = intake.TOOLS_DIR + '/grep.ts'
SESSION = 'packages/coding-agent/src/core/agent-session.ts'
COPIED = ('skill', 'tools/pi_release_adopt.py', 'tools/pi_release_intake.py', 'tools/release_files.py',
          'tests/test_release_registry.py', 'tests/test_native_tool_contracts.py', adopt.IDENTITIES)
TOOL = 'tools/pi_release_adopt.py'


def make_packet(directory, changed=()):
    """Run the real intake of an invented release whose named tool sources differ from the base."""
    entry = release_contracts.entry(BASE)
    pins = {**entry['native_tool_sources'], **entry['application_runtime_sources']}
    typebox, schema = entry['typebox'], entry['pi_schema']
    before = {path: f'// {path}\n'.encode() for path in pins}
    before.update({intake.CLI_ARGS: upstream.parser_source(*entry['extra_cli_flags']),
                   intake.LOCKFILE: json.dumps({'packages': {'node_modules/typebox': typebox}}).encode(),
                   intake.SCHEMA_BUILDER_PACKAGE: upstream.manifest({'typebox': typebox['version']})})
    before.update({path: upstream.manifest({intake.PI_SCHEMA: schema['version']}) for path in intake.VALIDATOR_PACKAGES})
    after = {**before, intake.SCHEMA_BUILDER_PACKAGE: upstream.manifest({'typebox': typebox['version']}, version=TARGET),
             **{path: upstream.manifest({intake.PI_SCHEMA: TARGET}) for path in intake.VALIDATOR_PACKAGES},
             **{path: b'// changed\n' for path in (SESSION, *changed)}}

    def sha256(snapshot, path):
        # The real sources are not in the repository: base bytes stand for what the entry pins.
        data = snapshot.get(path)
        return pins[path] if path in pins and data == before[path] else intake._sha256(data)

    world = upstream.World()
    try:
        with mock.patch.multiple(upstream, BASE=BASE, BASE_COMMIT=entry['upstream_commit'],
                                 SCHEMA_INTEGRITY={schema['version']: schema['integrity'],
                                                   TARGET: upstream.SCHEMA_INTEGRITY[TARGET]}), \
                mock.patch.object(intake.Snapshot, 'sha256', sha256), redirect_stdout(io.StringIO()):
            world.populate(base_tag_commit=entry['upstream_commit'], base_files=before, target_files=after)
            code = intake.main(['--release', TARGET, '--output-dir', str(directory)], upstream=world.upstream())
    finally:
        world.close()
    if code != 0:
        raise AssertionError(f'the synthetic intake ended with {code}')


def edit(path, change):
    value = json.loads(path.read_text(encoding='utf-8'))
    change(value)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def confirm(directory):
    """What a reviewer does: decide the carried-over fields and take them off the list."""
    edit(directory / 'draft-contract.json', lambda draft: draft.update(unreviewed_fields=[], open_items=[]))


def tree(root):
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob('*')) if path.is_file()}


class AdoptionFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.packets = Path(temporary.name).resolve()
        make_packet(cls.packets / 'same')
        make_packet(cls.packets / 'changed', [GREP])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temporary = Path(temporary.name).resolve()
        self.root = self.temporary / 'repository'
        for name in COPIED:
            source, target = REPOSITORY / name, self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, target, ignore=shutil.ignore_patterns('__pycache__'))
            else:
                shutil.copyfile(source, target)

    def packet(self, name='same', confirmed=True):
        directory = self.temporary / f'packet-{name}'
        shutil.copytree(self.packets / name, directory)
        if confirmed:
            confirm(directory)
        return directory

    def dump(self, **tools):
        declared = native_tool_contracts.contract(BASE)['tools']
        found = [copy.deepcopy(tools.get(name, declared[name])) for name in native_tool_contracts.BUILTINS]
        path = self.temporary / 'tools.json'
        path.write_text(json.dumps({'schema': 1, 'document_type': 'pi_tools_dump', 'image_id': 'sha256:' + 'a' * 64,
                                    'pi_release': TARGET, 'tools': found}), encoding='utf-8')
        return path

    def python(self, *arguments):
        environment = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'PATH': '/nonexistent'}
        return subprocess.run([sys.executable, *map(str, arguments)], cwd=self.root, env=environment,
                              capture_output=True, text=True, timeout=120)

    def command(self, *arguments, code=0):
        result = self.python(TOOL, *arguments)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def quiet_apply(self, *arguments):
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            adopt.apply(self.root, *arguments)
        return output.getvalue()


class CheckTests(AdoptionFixture):
    def newest_profile(self):
        return self.root / adopt.PROFILES / release_contracts.entry(BASE)['fixture_profile']

    def test_check_passes_on_this_tree(self):
        result = subprocess.run([sys.executable, str(REPOSITORY / TOOL), 'check'], capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stderr), (0, ''))

    def test_one_message_names_the_command_that_repairs_a_derived_file(self):
        before = tree(self.root)
        budget = self.root / adopt.BUDGET
        cases = {
            'profile removed': (self.newest_profile().name, lambda: self.newest_profile().unlink()),
            'profile edited': (self.newest_profile().name, lambda: self.newest_profile().write_text('{}\n')),
            'list edited': ('tool-budget.mjs', lambda: budget.write_text(budget.read_text().replace(f", '{BASE}']", ']'))),
            'list extended': ('tool-budget.mjs', lambda: budget.write_text(
                budget.read_text().replace(f", '{BASE}']", f", '{BASE}', '9.9.9']"))),
        }
        for name, (file, damage) in cases.items():
            with self.subTest(case=name):
                damage()
                self.assertNotEqual(tree(self.root), before)
                result = self.command('check', code=1)
                self.assertEqual((result.stdout, len(result.stderr.splitlines())), ('', 1))
                self.assertIn(file, result.stderr)
                self.assertTrue(result.stderr.endswith('Run: python3 tools/pi_release_adopt.py apply\n'), result.stderr)
                self.command('apply')
                self.assertEqual(tree(self.root), before)

    def test_a_changed_entry_or_frozen_line_is_not_repaired_but_to_be_undone(self):
        registry, frozen = self.root / adopt.REGISTRY, self.root / adopt.IDENTITIES
        line = json.loads(frozen.read_text())[BASE]
        for path, old, new in ((registry, "'session_version': 3", "'session_version': 4"),
                               (frozen, line['native_tools'], '0' * 64),
                               (frozen, line['tool_schemas']['grep'], '0' * 64),
                               (frozen, f'  "{BASE}": {{', f'  "{BASE}": {{}},\n  "{BASE}": {{')):
            with self.subTest(path=path.name, new=new):
                original = path.read_text()
                self.assertIn(old, original)
                path.write_text(original.replace(old, new))
                damaged = tree(self.root)
                for arguments in (['check'], ['apply']):
                    result = self.command(*arguments, code=1)
                    self.assertEqual((result.stdout, len(result.stderr.splitlines())), ('', 1))
                self.assertIn('undo the edit', self.command('check', code=1).stderr)
                self.assertEqual(tree(self.root), damaged)
                path.write_text(original)

    def test_an_entry_added_by_hand_is_sent_to_apply_with_its_intake(self):
        registry = self.root / adopt.REGISTRY
        draft = json.loads((self.packets / 'same/draft-contract.json').read_text())
        end = '\n}\n\n\ndef _version'
        text = registry.read_text()
        self.assertEqual(text.count(end), 1)
        registry.write_text(text.replace(end, '\n' + draft['registry_entry_source'] + end))
        result = self.command('check', code=1)
        self.assertEqual(len(result.stderr.splitlines()), 1)
        self.assertIn('python3 tools/pi_release_adopt.py apply --intake DIR', result.stderr)
        self.command('apply', code=1)
        # The same intake completes the half-done adoption.
        self.command('apply', '--intake', self.packet())
        self.command('check')

    @unittest.skipUnless((REPOSITORY / '.github/workflows/ci.yml').exists(), 'workflow is not in source archives')
    def test_the_static_job_compares_with_the_commit_before(self):
        static = (REPOSITORY / '.github/workflows/ci.yml').read_text().split('\n  linux:\n')[0]
        self.assertIn('run: python3 tools/pi_release_adopt.py check --against HEAD^1\n', static)
        self.assertIn('fetch-depth: 2\n', static)


class ApplyTests(AdoptionFixture):
    def suite(self):
        for module in ('test_release_registry.py', 'test_native_tool_contracts.py'):
            result = self.python('-m', 'unittest', 'discover', '-s', 'tests', '-p', module)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertRegex(result.stderr, r'Ran [1-9][0-9]* tests')

    def test_a_release_with_unchanged_tool_sources_is_adopted_without_a_hand_edit(self):
        before, packet = tree(self.root), self.packet()
        self.assertIn('No tools dump is needed', (packet / 'review-packet.md').read_text())
        result = self.command('apply', '--intake', packet)
        after = tree(self.root)
        profile = f'{adopt.PROFILES}/profile.pi-{TARGET}.json'
        changed = {name for name in after if after[name] != before.get(name)}
        self.assertEqual(changed, {adopt.REGISTRY, adopt.DECLARATIONS, adopt.BUDGET, adopt.IDENTITIES, profile})
        self.assertEqual(before.keys() - after.keys(), set())
        for name in changed:
            self.assertIn(f'+++ b/{name}\n', result.stdout)
        self.suite()
        self.command('check')

        old, new = (json.loads(files[adopt.IDENTITIES]) for files in (before, after))
        self.assertEqual(list(new), [*old, TARGET])
        self.assertEqual({release: new[release] for release in old}, old)
        self.assertEqual(new[TARGET]['tool_schemas'], old[BASE]['tool_schemas'])
        self.assertIn(f"    '{TARGET}': ('{BASE}', {{}}),\n", after[adopt.DECLARATIONS].decode())
        # A new entry follows the order of the fields and paths in the reviewed entries.
        entries = adopt.table_values(after[adopt.REGISTRY].decode(), '_REVIEWED')
        self.assertEqual(list(entries[TARGET]), list(release_contracts.ENTRY_FIELDS))
        self.assertEqual(list(entries[TARGET]['native_tool_sources']), list(entries[BASE]['native_tool_sources']))

        again = self.command('apply', '--intake', packet)
        self.assertEqual((again.stdout, again.stderr), ('', 'Nothing to change.\n'))
        self.assertEqual(tree(self.root), after)

    def test_changed_tool_sources_need_a_dump_and_state_only_what_differs(self):
        before, packet = tree(self.root), self.packet('changed')
        self.assertIn('pi_tools_dump.py --image IMAGE', (packet / 'review-packet.md').read_text())
        refused = self.command('apply', '--intake', packet, code=1)
        self.assertIn(GREP, refused.stderr)
        self.assertIn('--tools-dump FILE', refused.stderr)
        self.assertEqual((refused.stdout, tree(self.root)), ('', before))
        grep = native_tool_contracts.contract(BASE)['tools']['grep']
        grep['description'] = 'A "quoted" \'text\'\nwith a second line, \\ and \u2028. ' + 'Long words here. ' * 20
        grep['parameters']['properties']['maximum'] = {'type': 'number', 'minimum': 1.5, 'enum': [2, True, None]}
        dump = self.dump(grep=grep)
        result = self.command('apply', '--intake', packet, '--tools-dump', dump)
        self.assertIn('# The dump declares grep differently', result.stdout)
        source = (self.root / adopt.DECLARATIONS).read_text(encoding='utf-8')
        self.assertEqual(adopt.table_values(source, '_ADOPTED_TOOLS')[TARGET], (BASE, {'grep': grep}))
        self.suite()
        self.command('check')
        after = tree(self.root)
        for arguments in ([], ['--tools-dump', dump]):
            self.command('apply', '--intake', packet, *arguments)
            self.assertEqual(tree(self.root), after)
        other = self.command('apply', '--intake', packet, '--tools-dump', self.dump(), code=1)
        self.assertIn('already declared otherwise', other.stderr)
        self.assertEqual(tree(self.root), after)

    def test_an_unconfirmed_or_unsupported_draft_is_refused_and_nothing_is_written(self):
        unconfirmed = self.packet(confirmed=False)
        names = json.loads((unconfirmed / 'draft-contract.json').read_text())['unreviewed_fields']
        self.assertEqual(names, upstream.UNREVIEWED)
        before = tree(self.root)
        result = self.command('apply', '--intake', unconfirmed, code=1)
        for name in names:
            self.assertIn(name, result.stderr)
        self.assertEqual((result.stdout, tree(self.root)), ('', before))

        def entry(**fields):
            return 'draft-contract.json', lambda value: value['registry_entry'].update(fields)

        def both(release):
            def change(value):
                value['release'] = release
                value['registry_entry']['fixture_profile'] = f'profile.pi-{release}.json'
            return [('draft-contract.json', change), ('intake.json', lambda value: value['target'].update(release=release))]

        def draft(**fields):
            return 'draft-contract.json', lambda value: value.update(fields)

        def pin(path, digest):
            return 'draft-contract.json', lambda value: value['registry_entry']['native_tool_sources'].update({path: digest})

        def dropped(path, **named):
            def change(value):
                value['registry_entry']['application_runtime_sources'].pop(path)
                value['dropped_pins'].update(named)
            return 'draft-contract.json', change

        bad_text = "1.0'}; import os; {'\n"
        cases = {
            'one field left': ([draft(unreviewed_fields=['sampling'])], 'unreviewed: sampling'),
            'no review list': ([('draft-contract.json', lambda value: value.pop('unreviewed_fields'))], 'not as the intake'),
            'open finding': ([draft(open_items=['The CLI parser\x1b[2J changed'])], r'CLI parser\x1b[2J changed'),
            'blocking finding': ([('intake.json', lambda value: value['findings'].append(
                {'severity': 'blocking', 'text': 'Tarball differs'}))], 'Tarball differs'),
            'path in version': (both(f'{TARGET}/../x'), 'not an exact X.Y.Z release'),
            'quote in version': (both(f"{TARGET}', 'x"), 'not an exact X.Y.Z release'),
            'newline in version': (both(f'{TARGET}\n'), 'not an exact X.Y.Z release'),
            'other digits in version': (both('7.2.\u0660'), 'not an exact X.Y.Z release'),
            'number as version': ([draft(release=7)], 'not an exact X.Y.Z release'),
            'older release': (both('1.0.0'), 'ascending version order'),
            'two releases': ([draft(release='9999.0.0')], 'different releases'),
            'unknown base': ([draft(derived_from='1.0.0'), ('intake.json', lambda value: value['base'].update(
                release='1.0.0'))], 'unsupported'),
            'another base commit': ([('intake.json', lambda value: value['base'].update(
                recorded_commit='0' * 40))], 'another Pi'),
            'commit': ([entry(upstream_commit='0' * 40)], 'upstream_commit'),
            'profile path': ([entry(fixture_profile='../../x.json')], 'fixture_profile'),
            'package text': ([entry(typebox={'version': bad_text, 'integrity': 'sha512-x'}), ('intake.json', lambda value:
                              value['typebox']['target'].update(lock={'version': bad_text, 'integrity': 'sha512-x'}))],
                             'plain version'),
            'validator pin': ([entry(pi_schema=None)], 'pi_schema'),
            'tool pin': ([pin(GREP, '0' * 64)], GREP),
            'dropped pin': ([dropped(SESSION)], f'drops files that Pi {BASE} pins: {SESSION}'),
            'dropped pin of the other field': ([dropped(SESSION, native_tool_sources=[SESSION])], 'were not dropped'),
            'named pin that is kept': ([draft(dropped_pins={'native_tool_sources': [], 'application_runtime_sources': [SESSION]})],
                                       'were not dropped'),
            'malformed dropped pins': ([draft(dropped_pins=[SESSION])], 'dropped_pins must list paths'),
            'escaping pin': ([pin("../x'", '0' * 64)], 'native_tool_sources'),
            'missing source': ([('intake.json', lambda value: next(
                item for item in value['pinned_files'] if item['path'] == GREP).update(target_sha256=None))], GREP),
            'level text': ([entry(reasoning_levels=['off', "x'\n"])], 'reasoning_levels'),
            'flag text': ([entry(extra_cli_flags=["--x'"])], 'extra_cli_flags'),
            'nested flag': ([entry(extra_cli_flags=[['--x']])], 'unhashable'),
            'truth as number': ([entry(sampling=1)], 'sampling'),
            'extra field': ([entry(inherits='1.5.2')], 'exactly'),
        }
        for name, (changes, expected) in cases.items():
            with self.subTest(case=name):
                directory = self.temporary / 'case'
                shutil.rmtree(directory, ignore_errors=True)
                shutil.copytree(self.packets / 'same', directory)
                confirm(directory)
                for file, change in changes:
                    edit(directory / file, change)
                with self.assertRaises(adopt.AdoptionError) as caught:
                    adopt.plan(self.root, directory)
                self.assertIn(expected, str(caught.exception))
                self.assertTrue(str(caught.exception).isprintable())
        self.assertEqual(tree(self.root), before)

    def test_a_pin_is_dropped_only_when_the_draft_names_it_and_the_output_says_so(self):
        packet = self.packet()

        def change(value):
            value['registry_entry']['application_runtime_sources'].pop(SESSION)
            value['dropped_pins']['application_runtime_sources'].append(SESSION)

        edit(packet / 'draft-contract.json', change)
        output = self.quiet_apply(packet)
        self.assertTrue(output.startswith(f'# application_runtime_sources no longer pins {SESSION}, dropped on purpose.\n--- a/'), output[:200])
        table = adopt.table_values((self.root / adopt.REGISTRY).read_text(), '_REVIEWED')
        self.assertNotIn(SESSION, table[TARGET]['application_runtime_sources'])
        self.assertIn(SESSION, table[TARGET]['native_tool_sources'])
        self.assertEqual(self.quiet_apply(packet), '')

    def test_a_draft_from_before_dropped_pins_is_read_as_dropping_none(self):
        packet = self.packet()
        edit(packet / 'draft-contract.json', lambda value: value.pop('dropped_pins'))
        self.assertIn(adopt.REGISTRY, adopt.plan(self.root, packet)[0])

    def test_a_dump_of_any_depth_is_refused_with_a_message(self):
        before, packet, dump = tree(self.root), self.packet('changed'), self.dump()
        text = dump.read_text()
        for depth in (70, 900, 5000, 200000):
            with self.subTest(depth=depth):
                dump.write_text(text.replace('"parameters": {', '"parameters": {"deep": ' + '[' * depth + ']' * depth + ', ', 1))
                result = self.command('apply', '--intake', packet, '--tools-dump', dump, code=1)
                self.assertEqual((result.stdout, len(result.stderr.splitlines())), ('', 1))
                self.assertIn('nested deeper than 64 levels', result.stderr)
        self.assertEqual(tree(self.root), before)

    def test_a_dump_must_come_from_the_release_and_hold_the_known_tools(self):
        before, packet = tree(self.root), self.packet('changed')
        cases = {'release': (lambda value: value.update(pi_release=BASE), f'taken from Pi {BASE}'),
                 'kind': (lambda value: value.update(document_type='other'), 'not a dump'),
                 'missing tool': (lambda value: value['tools'].pop(), 'exactly the tools'),
                 'new tool': (lambda value: value['tools'].append(
                     {'name': 'search', 'description': '', 'parameters': {}}), 'change of the runner'),
                 'no description': (lambda value: value['tools'][0].pop('description'), 'must state its name'),
                 'unsupported schema': (lambda value: value['tools'][0]['parameters'].update(default={}),
                                        'cannot check calls with the declaration of read'),
                 'too deep': (lambda value: value['tools'][0].update(parameters=json.loads('{"a":' * 40 + '1' + '}' * 40)),
                              'do not load')}
        for name, (change, expected) in cases.items():
            with self.subTest(case=name):
                dump = self.dump()
                edit(dump, change)
                with self.assertRaisesRegex(adopt.AdoptionError, expected):
                    adopt.plan(self.root, packet, dump)
        self.assertEqual(tree(self.root), before)

    def test_a_reviewed_release_is_never_given_other_values(self):
        packet = self.packet()
        self.quiet_apply(packet)
        after = tree(self.root)
        edit(packet / 'draft-contract.json', lambda value: value['registry_entry'].update(sampling=False))
        with self.assertRaisesRegex(adopt.AdoptionError, 'never changes'):
            adopt.plan(self.root, packet)
        self.assertEqual(tree(self.root), after)

    def test_a_failure_at_any_write_leaves_the_tree_as_it_was(self):
        before, packet = tree(self.root), self.packet()
        original = adopt.FileTransaction.write
        for error in (OSError('disk full'), KeyboardInterrupt()):
            for failing in range(1, 6):
                with self.subTest(write=failing, error=type(error).__name__):
                    count = []

                    def write(transaction, path, data):
                        count.append(path)
                        if len(count) == failing:
                            raise error
                        original(transaction, path, data)

                    with mock.patch.object(adopt.FileTransaction, 'write', write), self.assertRaises(type(error)):
                        self.quiet_apply(packet)
                    self.assertEqual(len(count), failing)
                    self.assertEqual(tree(self.root), before)
        self.assertIn(adopt.REGISTRY, self.quiet_apply(packet))
        self.assertIsNone(adopt.check(self.root))


@unittest.skipUnless(shutil.which('git'), 'Git is required to compare with a commit')
class AppendOnlyTests(AdoptionFixture):
    def git(self, *arguments):
        environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        environment.update(HOME=str(self.temporary), GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
        result = subprocess.run(['git', '-C', str(self.root), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                                 *arguments], capture_output=True, text=True, env=environment)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def registry_tests(self):
        return subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_release_registry.py'],
                              cwd=self.root, capture_output=True, text=True, timeout=120,
                              env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})

    def test_a_line_of_main_may_be_followed_but_not_changed_or_removed(self):
        self.git('init', '-q', '-b', 'main')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'main')
        self.git('checkout', '-q', '-b', 'work')
        self.quiet_apply(self.packet())
        self.assertIsNone(adopt.check(self.root, 'main'))
        appended = self.registry_tests()
        self.assertEqual(appended.returncode, 0, appended.stderr)
        self.assertNotIn('skipped', appended.stderr)

        # The new line becomes a line of main. A later branch changes the entry together with its line,
        # so that they agree with each other, and only the comparison with main can tell.
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'adopted')
        self.git('checkout', '-q', '-B', 'main')
        self.git('checkout', '-q', '-b', 'later')
        registry, frozen = self.root / adopt.REGISTRY, self.root / adopt.IDENTITIES
        head, tail = registry.read_text().rsplit("'sampling': True", 1)
        registry.write_text(head + "'sampling': False" + tail)
        lines = json.loads(frozen.read_text())
        lines[TARGET] = adopt.measure(self.root, {})['releases'][TARGET]['line']
        frozen.write_bytes(adopt.render_json(lines))
        self.assertIsNone(adopt.check(self.root))
        self.assertIn(f'the frozen line of Pi {TARGET} was changed', adopt.check(self.root, 'main'))
        changed = self.registry_tests()
        self.assertEqual(changed.returncode, 1)
        self.assertIn(f'the frozen line of Pi {TARGET} was changed', changed.stderr)
        self.assertEqual(changed.stderr.count('\nFAIL: '), 1, changed.stderr)
        self.git('commit', '-q', '-a', '-m', 'changed')
        self.assertIn('was changed', adopt.check(self.root, 'HEAD^1'))
        self.assertIn('undo the edit', adopt.check(self.root, 'HEAD^1'))
        with self.assertRaisesRegex(adopt.AdoptionError, 'no commit'):
            adopt.check(self.root, 'absent')

    def test_a_commit_before_the_file_existed_is_named_as_not_compared(self):
        self.git('init', '-q', '-b', 'main')
        self.git('commit', '-q', '--allow-empty', '-m', 'before')
        with redirect_stderr(io.StringIO()) as note:
            self.assertIsNone(adopt.check(self.root, 'main'))
        self.assertIn('no frozen identity was compared', note.getvalue())


class AppendOnlyRuleTests(unittest.TestCase):
    def test_only_appending_is_accepted(self):
        before = {'1.0.0': {'a': 1}, '1.1.0': {'a': 2}}
        self.assertEqual(adopt.append_only_problems(before, {**before, '1.2.0': {}}), [])
        for after, expected in (({'1.0.0': {'a': 1}}, 'Pi 1.1.0 was removed'), ({**before, '1.0.0': {'a': 3}}, 'Pi 1.0.0 was changed'),
                                (dict(reversed(before.items())), 'reordered'), ({'0.9.0': {}, **before}, 'reordered')):
            with self.subTest(expected=expected):
                self.assertEqual([expected in text for text in adopt.append_only_problems(before, after)], [True])


@unittest.skipUnless(shutil.which('node'), 'Node is required to load the budget extension')
class BudgetReleaseListTests(AdoptionFixture):
    PROGRAM = '''
import {createBudgetGuard} from './skill/runtime/tool-budget.mjs';
const digest = 'a'.repeat(64), id = '00000000-0000-4000-8000-000000000000';
const pi = {on() {}, registerTool() {}};
const accepted = JSON.parse(process.argv[2]).filter(release => {
  const context = {schema: 1, pi_release: release, allowed_tools: ['budget_status'], prepare_arguments: {budget_status: 'none'},
    scope: {run_id: id, attempt_id: id, stage_id: id, segment_id: id, session_id: id, trial_id: null, plan_sha256: digest},
    extension_order_sha256: digest, tool_schema_sha256: digest, base_url: 'http://pi-application:8081/budget', capability: digest};
  try { createBudgetGuard(pi, context); return true; } catch { return false; }
});
console.log(JSON.stringify(accepted));
'''

    def accepted(self, releases):
        program = self.root / 'program.mjs'
        program.write_text(self.PROGRAM)
        result = subprocess.run(['node', str(program), json.dumps(releases)], cwd=self.root, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_the_extension_accepts_exactly_the_reviewed_releases_before_and_after_an_adoption(self):
        reviewed = list(release_contracts.RELEASES)
        asked = [*reviewed, TARGET, '1.5.1', '', None, 'constructor', ', ']
        self.assertEqual(self.accepted(asked), reviewed)
        self.quiet_apply(self.packet())
        self.assertEqual(self.accepted(asked), [*reviewed, TARGET])


if __name__ == '__main__':
    unittest.main()
