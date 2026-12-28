"""The experimental-features page and the support page say what the code and the workflows say.

EXPERIMENTAL.md is compared with the rows that QUALIFICATION.md marks experimental. SUPPORT.md is compared with
the values the code enforces (the Python floor, the Docker minimum, the reviewed Pi releases, the platform gate, the
features that need ARM64, the refusals) and with the continuous-integration workflows. Every value is read from its
source; a page that disagrees with the code fails. Nothing here starts Docker or reads the state of the machine.
README.md, PROJECTS.md and QUALIFICATION.md are compared with the reviewed releases, so that an adoption that leaves
them behind fails.
"""
import argparse
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

REPOSITORY = Path(__file__).resolve().parents[1]
ROOT = REPOSITORY / 'skill'
REFERENCES = ROOT / 'references'
for _path in (ROOT / 'scripts', ROOT / 'runtime'):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import cli_defaults  # noqa: E402
from diagnostics import LabError  # noqa: E402
import host_support  # noqa: E402
import pi_lab as lab  # noqa: E402
import reasons  # noqa: E402
import release_contracts  # noqa: E402


def squash(text):
    """Whitespace collapsed and backticks dropped, so rewrapping a paragraph keeps a check green."""
    return ' '.join(text.replace('`', '').split())


def read(path):
    return Path(path).read_text(encoding='utf-8')


def table_rows(text):
    """The cells of every table row, without the separator rows."""
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('|') and line.endswith('|') and not re.fullmatch(r'[|\s:-]+', line):
            rows.append([cell.strip() for cell in line[1:-1].split('|')])
    return rows


def qualified_release():
    return re.search(r'Qualified support covers Pi (\d+\.\d+\.\d+) only', squash(read(ROOT / 'QUALIFICATION.md'))).group(1)


def statements(text):
    """Each sentence of the prose and each table row of a markdown page, without code blocks and link targets."""
    text = re.sub(r'(?ms)^```.*?^```', '', text)
    text = re.sub(r'<[^<>\n]*>', '', text)  # a placeholder such as <newest reviewed Pi release> claims nothing
    text = re.sub(r'\]\([^)]*\)|[\[\]`*]', '', text)
    for block in re.split(r'\n\s*\n|\n(?=\s*(?:[-|#]|\d+\.) )|\n(?=\|)', text):
        yield from re.split(r'(?<=\.)\s+(?=[A-Z])', ' '.join(block.split()))


def left_behind(text, releases):
    """The statements of a page that the adoption of the last of `releases` has to change.

    Such a statement calls a release the newest reviewed one and does not name the last of `releases`, or it lists
    every reviewed release but that one without saying that they are the earlier ones. A statement about an older
    release is neither: it does not say newest, and it names fewer releases or calls them earlier."""
    version = r'\d+\.\d+\.\d+'
    found = []
    for statement in statements(text):
        named = set(re.findall(version, statement))
        lists = re.findall(rf'{version}(?:(?:,? and |, |/)(?:Pi )?{version})+', statement)
        if (re.search(r'(?i)\b(?:newest|latest) reviewed\b', statement) and named & set(releases)
                and releases[-1] not in named):
            found.append(statement)
        elif (not re.search(r'(?i)\b(?:earlier|older)\b', statement)
              and any(set(re.findall(version, listed)) == set(releases[:-1]) for listed in lists)):
            found.append(statement)
    return found


def experimental_names():
    """The features of QUALIFICATION.md rows whose status starts with Experimental, split into their parts."""
    names = []
    for row in table_rows(read(ROOT / 'QUALIFICATION.md')):
        if len(row) == 2 and row[1].startswith('Experimental'):
            cell = re.sub(r'\s*\(\d+\.\d+\.\d+\)', '', row[0]).replace('`', '')
            cell = cell.split(':', 1)[1] if ':' in cell else cell
            names += [part.strip().lower() for part in re.split(r',\s*|\s+and\s+', cell) if part.strip()]
    return names


class ExperimentalPage(unittest.TestCase):
    PAGE = REFERENCES / 'EXPERIMENTAL.md'

    def rows(self):
        rows = table_rows(read(self.PAGE))
        self.assertEqual(rows[0], ['Feature', 'Status', 'Platform limit', 'Established', 'Not established', 'Reference'])
        return rows[1:]

    def test_the_qualification_table_still_has_experimental_rows(self):
        # Guards the parser: a changed table shape must not make the comparison below vacuous.
        names = experimental_names()
        for name in ('compiled application client', 'operation sdk', 'transient_retries', 'cleanup --run'):
            self.assertTrue(any(name in each for each in names), name)

    def test_every_feature_marked_experimental_in_the_qualification_has_a_row(self):
        features = [squash(row[0]).lower() for row in self.rows()]
        for name in experimental_names():
            with self.subTest(feature=name):
                self.assertTrue(any(name in feature for feature in features), 'No row for ' + name)

    def test_every_row_has_a_status_a_limit_what_is_and_is_not_established_and_a_reference_that_exists(self):
        for row in self.rows():
            with self.subTest(feature=row[0]):
                self.assertEqual(len(row), 6)
                self.assertTrue(all(row), 'An empty cell')
                self.assertTrue(row[1].startswith('Experimental'))
                links = re.findall(r'\]\(([^)#\s]+)(?:#[^)\s]*)?\)', row[5])
                self.assertTrue(links)
                for target in links:
                    self.assertTrue((REFERENCES / target).is_file(), target)

    def test_the_page_states_the_freeze(self):
        text = squash(read(self.PAGE))
        self.assertIn('Experimental features are frozen in this release. They receive fixes for defects that affect '
                      'the stable path, and no new capability.', text)

    def test_the_arm64_limit_of_the_compiled_client_is_the_one_the_code_enforces(self):
        row = next(row for row in self.rows() if row[0].startswith('Compiled application client'))
        self.assertIn('arm64', row[2])
        self.assertIn('feature-requires-arm64', reasons.BY_CODE)
        self.assertIn('feature-requires-arm64', row[2])
        self.assertEqual(host_support.missing_features('linux/amd64', [host_support.COMPILED_PLAN]),
                         [host_support.COMPILED_PLAN])
        self.assertEqual(host_support.missing_features('linux/arm64', [host_support.COMPILED_PLAN]), [])

    def test_the_sdk_python_version_is_the_one_the_code_enforces(self):
        row = next(row for row in self.rows() if row[0] == 'Operation SDK')
        source = read(ROOT / 'scripts' / 'operation_sdk' / 'runtime.py')
        version = re.search(r'sys\.version_info\[:3\] == \((\d+), (\d+), (\d+)\)', source)
        self.assertIsNotNone(version)
        self.assertIn('.'.join(version.groups()), row[2])

    def test_the_pi_releases_of_transient_retries_are_those_that_the_code_reviewed_for_them(self):
        row = next(row for row in self.rows() if row[0].startswith('Direct-endpoint'))
        retrying = [release for release in release_contracts.RELEASES
                    if release_contracts.entry(release)['transient_retries']]
        self.assertTrue(retrying)
        for release in release_contracts.RELEASES:
            self.assertEqual(release in row[2], release in retrying, release)


class SupportPage(unittest.TestCase):
    PAGE = REFERENCES / 'SUPPORT.md'

    def text(self):
        return squash(read(self.PAGE))

    def test_the_host_python_floor_is_the_one_doctor_enforces(self):
        floor = next(minor for minor in range(30) if lab.python_floor_check((3, minor, 0), 'x')[0] == 'ok')
        self.assertEqual(lab.python_floor_check((3, floor - 1, 99), 'x')[0], 'fail')
        self.assertIn(f'Install Python 3.{floor} or later', reasons.BY_CODE['python-version'].remedy)
        self.assertRegex(self.text(), rf'Python 3\.{floor} or later\.')

    def test_the_python_version_of_ci_is_the_one_the_workflows_run(self):
        versions = set()
        for workflow in (REPOSITORY / '.github' / 'workflows').glob('*.yml'):
            text = read(workflow)
            versions |= set(re.findall(r"python-version:\s*'(\d+\.\d+)'", text))
            for listed in re.findall(r"python:\s*\[([^\]]*)\]", text):
                versions |= set(re.findall(r"'(\d+\.\d+)'", listed))
        self.assertEqual(len(versions), 1, versions)
        self.assertIn(f'CI runs Python {versions.pop()} only', self.text())

    def test_the_docker_minimum_is_the_one_the_code_enforces(self):
        minimum = host_support.MINIMUM_ENGINE_TEXT
        self.assertRegex(self.text(), rf'Docker Engine {re.escape(minimum)} or later')
        below = f'{host_support.MINIMUM_ENGINE[0] - 1}.9.9'
        self.assertTrue(host_support.engine_too_old(below))
        self.assertFalse(host_support.engine_too_old(minimum + '.0'))
        with mock.patch.object(lab, 'command', side_effect=LabError('no docker', 'docker-error')):
            with self.assertRaises(LabError) as caught:
                lab.require_engine({'ServerVersion': below})
            self.assertEqual(caught.exception.reason, 'docker-too-old')
            self.assertEqual(lab.require_engine({'ServerVersion': minimum + '.0'}), '')

    def test_the_newest_reviewed_and_the_qualified_pi_release_are_the_ones_the_code_and_the_qualification_name(self):
        newest = release_contracts.RELEASES[-1]
        text = self.text()
        self.assertEqual(re.search(r'newest reviewed Pi release is (\d+\.\d+\.\d+)', text).group(1), newest)
        # A release is reviewed before a campaign qualifies it, so the two can differ; then the page has to say so.
        qualified = qualified_release()
        self.assertIn(qualified, release_contracts.RELEASES)
        self.assertEqual(re.search(r'one release that is qualified is (\d+\.\d+\.\d+)', text).group(1), qualified)
        self.assertEqual('reviewed, not yet qualified' in text, newest != qualified)
        # Both ways: the earlier releases the page names are exactly the reviewed ones that the code keeps.
        earlier = re.search(r'Earlier reviewed releases \(([^)]*)\)', text)
        self.assertIsNotNone(earlier)
        self.assertEqual(set(re.findall(r'\d+\.\d+\.\d+', earlier.group(1))), set(release_contracts.RELEASES[:-1]))
        self.assertIn('no removal is scheduled', text)

    def test_the_platform_rows_are_those_of_the_campaign(self):
        campaign = next(row for row in table_rows(read(ROOT / 'QUALIFICATION.md')) if row[0].startswith('Stable scope'))
        architecture = re.search(r'native (\w+)', campaign[0]).group(1).lower()
        other = ({'arm64', 'amd64'} - {architecture}).pop()
        rows = {row[0]: row for row in table_rows(read(self.PAGE))}
        for tier, platform in (('Qualified with a real model', architecture), ('Verified in CI with a scripted model', other)):
            with self.subTest(tier=tier):
                self.assertEqual(set(re.findall(r'linux/(\w+)', rows[tier][1])), {platform})
        self.assertEqual(re.findall(r'Pi (\d+\.\d+\.\d+)', rows['Qualified with a real model'][2]), [qualified_release()])

    def test_only_the_newest_reviewed_release_is_said_to_be_not_yet_qualified(self):
        sentences = re.split(r'(?<=\.)\s+', self.text())
        for index, sentence in enumerate(sentences):
            if re.search(r'(?i)\bnot (?:yet )?qualified\b(?! again)', sentence):
                # A sentence that names no release speaks of the one before it.
                named = re.findall(r'\d+\.\d+\.\d+', sentence) or re.findall(r'\d+\.\d+\.\d+', sentences[index - 1])
                with self.subTest(sentence=sentence):
                    self.assertEqual(set(named), {release_contracts.RELEASES[-1]})

    def test_the_advice_on_the_default_image_is_there_and_says_what_the_commands_do(self):
        older = qualified_release()
        part = read(self.PAGE).split('\n## Pi releases\n')[1].split('\n## ')[0]
        commands = ''.join(re.findall(r'(?ms)^```bash\n(.*?)^```', part))
        self.assertRegex(commands, rf'pi_lab\.py" quickstart [^\n]*--pi-version {re.escape(older)}\b')
        self.assertRegex(commands, rf'(?m)^export PI_LAB_IMAGE=pi-agent-tests:core-{re.escape(older)}$')
        advice = re.split(r'(?<=\.)\s+', squash(re.sub(r'(?ms)^```.*?^```', '', part)))

        def said(*words):
            found = [sentence for sentence in advice if all(word in sentence for word in words)]
            self.assertTrue(found, words)
            return found

        for sentence in said('saves the image', 'delegate'):
            self.assertNotRegex(sentence, r'(?i)\b(?:not|never)\b')
        for sentence in said('Without --pi-version'):
            self.assertIn('newest', sentence)
            self.assertNotRegex(sentence, r'(?i)\b(?:saved|qualified|earlier|not|never)\b')
        # A variable is above a saved default in the code, so the page has to say that and not the reverse.
        with tempfile.TemporaryDirectory() as folder:
            saved = Path(folder) / 'defaults.json'
            saved.write_text('{"schema": 1, "image": "from-the-file:1"}')
            saved.chmod(0o600)
            variables = {'HOME': folder, 'PI_LAB_CONFIG_DIR': folder, 'PI_LAB_IMAGE': 'from-the-variable:1'}
            with mock.patch.dict(os.environ, variables, clear=True):
                outcome = cli_defaults.resolve(lab, ['image'], {'image': lab.DEFAULT_IMAGE}, {})
        self.assertEqual(outcome.values['image'], 'from-the-variable:1')
        for sentence in said('variable', 'saved default'):
            self.assertRegex(sentence, r'(?i)\b(?:above|over|before)\b')
            self.assertNotRegex(sentence, r'(?i)\b(?:below|under|not|never)\b')

    def test_the_names_and_commands_of_the_page_are_those_of_the_qualified_release(self):
        named = re.findall(r'(?:--pi-version |pi-agent-tests:core-)(\d+\.\d+\.\d+)', read(self.PAGE))
        self.assertTrue(named)
        self.assertEqual(set(named), {qualified_release()})

    def test_the_built_in_name_is_said_to_follow_the_release_that_the_code_puts_in_it(self):
        self.assertEqual(lab.DEFAULT_IMAGE, 'pi-agent-tests:core-' + release_contracts.RELEASES[-1])
        sentence = next(part for part in re.split(r'(?<=\.)\s+', self.text()) if 'built-in image name' in part)
        self.assertIn('newest', sentence)
        self.assertNotIn('qualified', sentence)

    def test_no_campaign_is_claimed_for_a_release_that_is_not_qualified(self):
        newest = release_contracts.RELEASES[-1]
        paragraph = next(part for part in read(self.PAGE).split('\n\n') if f'newest reviewed Pi release is {newest}' in part)
        if newest == qualified_release():
            # A qualified release has had its campaign: a page that still denies one was left behind. The paragraph
            # that names it has nothing to deny, so any negation in it is one that was not taken out.
            self.assertNotRegex(squash(paragraph), r"(?i)\b(?:no|not|none|never|unqualified|yet)\b|n't\b")
            return
        for part in re.split(r'(?<=[.:;])\s+', squash(paragraph)):
            if 'campaign' in part:
                self.assertRegex(part, r'(?i)\b(?:no|not|none)\b')

    def test_the_platforms_of_the_gate_are_the_two_the_page_names(self):
        lab.require_supported_platform('linux/arm64')
        lab.require_supported_platform('linux/amd64')
        with self.assertRaises(LabError) as caught:
            lab.require_supported_platform('linux/riscv64')
        self.assertEqual(caught.exception.reason, 'platform-unsupported')
        text = self.text()
        self.assertIn('linux/arm64', text)
        self.assertIn('linux/amd64', text)

    def test_the_features_that_need_arm64_are_all_listed_and_refused_elsewhere(self):
        text = self.text()
        self.assertEqual(host_support.missing_features('linux/arm64', host_support.ARM64_FEATURES), [])
        self.assertEqual(host_support.missing_features('linux/amd64', host_support.ARM64_FEATURES),
                         list(host_support.ARM64_FEATURES))
        for name, description in host_support.ARM64_FEATURES.items():
            with self.subTest(feature=name):
                self.assertIn(description, text)
        self.assertIn('feature-requires-arm64', text)

    def test_every_refusal_of_the_unsupported_tier_exists_in_the_code_and_is_named_on_the_page(self):
        text = self.text()
        self.assertIsNotNone(host_support.refuse_native_windows('win32', ['doctor']))
        self.assertIsNone(host_support.refuse_native_windows('linux', ['doctor']))
        with self.assertRaises(LabError) as caught:
            lab.require_run_user(argparse.Namespace(uid=0, gid=0))
        self.assertEqual(caught.exception.reason, 'root-user-refused')
        lab.require_run_user(argparse.Namespace(uid=1000, gid=1000))
        podman = {'host': {'buildahVersion': '1.0'}, 'version': {}}
        with self.assertRaises(LabError) as caught:
            lab.require_engine(podman)
        self.assertEqual(caught.exception.reason, 'unsupported-engine')
        for prefix in ('ssh://', 'tcp://', 'http://', 'https://'):
            self.assertIn(prefix, text)
            with self.subTest(remote=prefix), self.assertRaises(LabError) as caught:
                self.refuse_remote(prefix + 'daemon.invalid:2375')
            self.assertEqual(caught.exception.reason, 'docker-remote')
        for code in ('platform-unsupported', 'docker-remote', 'root-user-refused', 'unsupported-engine', 'docker-too-old',
                     'python-version', 'feature-requires-arm64'):
            with self.subTest(code=code):
                self.assertIn(code, reasons.BY_CODE)
                self.assertIn(code, text)

    @staticmethod
    def refuse_remote(endpoint):
        info = {'OSType': 'linux', 'ServerVersion': '27.0.0', 'Architecture': 'aarch64'}

        def command(argv, **kwargs):
            return mock.Mock(returncode=0, stdout='default' if argv[1:] == ['context', 'show'] else
                             '[{"Endpoints": {"docker": {"Host": "%s"}}}]' % endpoint)
        with mock.patch.object(lab, 'docker_info', return_value=info), mock.patch.object(lab, 'command', command), \
                mock.patch.dict(os.environ, {'DOCKER_HOST': ''}):
            lab.require_host(argparse.Namespace(uid=1000, gid=1000))

    def test_the_amd64_tier_is_the_weekly_scripted_core_check_of_the_workflow(self):
        workflow = read(REPOSITORY / '.github' / 'workflows' / 'amd64-smoke.yml')
        cron = re.search(r"cron:\s*'([^']+)'", workflow).group(1).split()
        self.assertEqual((cron[2], cron[3]), ('*', '*'))
        self.assertNotEqual(cron[4], '*')
        self.assertRegex(workflow, r'runs-on:\s*ubuntu-24\.04\s')
        self.assertIn('tools/ci/scripted_smoke.py image', workflow)
        self.assertIn('Build the core image', workflow)
        text = self.text()
        self.assertIn('Verified in CI with a scripted model', text)
        self.assertIn('runs weekly', text)
        self.assertIn('core profile', text)
        self.assertNotRegex(text, r'(?i)AMD64[^|]*\bqualified with a real model')
        # Every path that triggers the workflow is named on the page.
        triggers = re.findall(r"^\s+- '([^']+)'", workflow.split('pull_request:', 1)[1].split('\npermissions:', 1)[0], re.M)
        self.assertTrue(triggers)
        for path in triggers:
            with self.subTest(trigger=path):
                self.assertIn(path.removesuffix('/**'), text)
        main = read(REPOSITORY / '.github' / 'workflows' / 'ci.yml')
        self.assertRegex(main, r"continue-on-error:\s*\$\{\{\s*matrix\.runner == 'ubuntu-24\.04'\s*\}\}")
        self.assertIn('that job does not block a merge', text)

    def test_the_amd64_row_of_the_qualification_agrees_with_the_support_page(self):
        qualification = squash(read(ROOT / 'QUALIFICATION.md'))
        self.assertIn('Native AMD64 | Unqualified', qualification)
        self.assertIn('verified in CI with a scripted model', qualification)


class AdoptedRelease(unittest.TestCase):
    PAGES = (REPOSITORY / 'README.md', REFERENCES / 'PROJECTS.md', ROOT / 'QUALIFICATION.md')

    def test_no_page_is_left_behind_by_the_newest_reviewed_release(self):
        for page in self.PAGES:
            with self.subTest(page=page.name):
                self.assertIn(release_contracts.RELEASES[-1], read(page))
                self.assertEqual(left_behind(read(page), release_contracts.RELEASES), [])

    def test_the_rule_finds_what_an_adoption_leaves_and_passes_what_is_said_of_older_releases(self):
        releases = ('1.0.0', '2.0.0', '3.0.0', '4.0.0')
        for stale in ('The newest reviewed release, 3.0.0, is not qualified yet.',
                      'The reviewed Pi releases are **1.0.0, 2.0.0 and 3.0.0**.',
                      '| Retries | for Pi 1.0.0, 2.0.0 and 3.0.0 |'):
            with self.subTest(stale=stale):
                self.assertEqual(len(left_behind(stale, releases)), 1)
        for deliberate in ('Qualified support covers Pi 3.0.0 only: Pi 1.0.0 and 2.0.0 were deferred.',
                           'Earlier reviewed releases (1.0.0, 2.0.0 and 3.0.0) stay selectable.',
                           'The newest reviewed release is 4.0.0, and 3.0.0 is qualified.',
                           'The walkthrough builds 3.0.0, not the image of the newest release.'):
            with self.subTest(deliberate=deliberate):
                self.assertEqual(left_behind(deliberate, releases), [])

    def test_the_qualification_lists_for_retries_the_releases_that_the_code_reviewed_for_them(self):
        row = next(row for row in table_rows(read(ROOT / 'QUALIFICATION.md'))
                   if row[0].startswith('Direct-endpoint'))
        retrying = {release for release in release_contracts.RELEASES
                    if release_contracts.entry(release)['transient_retries']}
        self.assertEqual(set(re.findall(r'\d+\.\d+\.\d+', row[1])), retrying)


if __name__ == '__main__':
    unittest.main()
