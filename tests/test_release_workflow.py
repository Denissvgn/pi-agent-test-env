"""The release workflow's structure, read from the file without a YAML library, and its guard tool.

The workflow runs only when dispatched, builds, verifies and attests one commit, and stages a
draft release only when it is not a dry run. No step publishes a release or creates a tag.
The guard tool refuses a commit that is not prepared for release and names each unmet condition.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'tools'
WORKFLOW = ROOT / '.github/workflows/release.yml'
CI = ROOT / '.github/workflows/ci.yml'
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import bump_version  # noqa: E402
import release_guard  # noqa: E402

JOBS = {'guard', 'ci', 'build', 'attest', 'draft', 'compare'}
NEEDS = {'guard': set(), 'ci': {'guard'}, 'build': {'ci'}, 'attest': {'build'},
         'draft': {'guard', 'attest'}, 'compare': {'guard'}}


def uncommented(path):
    return '\n'.join(line for line in path.read_text(encoding='utf-8').splitlines()
                     if not line.lstrip().startswith('#')) + '\n'


def block(text, key, indent=0):
    """The lines below `key:` at the given indentation, up to the next key at that indentation or less."""
    match = re.search(rf'(?m)^{" " * indent}{re.escape(key)}:.*\n((?:(?:{" " * (indent + 1)}.*)?\n)*)', text)
    return match.group(1) if match else None


def keys(text, indent):
    return re.findall(rf'(?m)^{" " * indent}([\w-]+):', text or '')


def jobs(text):
    body = block(text, 'jobs')
    return {name: block(body, name, 2) for name in keys(body, 2)}


def needs(job):
    match = re.search(r'(?m)^    needs: *(.*)$', job)
    return set(re.findall(r'[\w-]+', match.group(1))) if match else set()


def permissions(text, indent):
    return dict(re.findall(rf'(?m)^{" " * (indent + 2)}([\w-]+): *(\S+)$', block(text, 'permissions', indent) or ''))


def run_scripts(text):
    """The shell text of every `run:` step, single-line or block."""
    scripts, lines = [], text.splitlines()
    for number, line in enumerate(lines):
        match = re.match(r'^( *)(?:- )?run: *(.*)$', line)
        if not match:
            continue
        if match.group(2) not in ('|', '>'):
            scripts.append(match.group(2))
            continue
        indent, body = len(match.group(1)), []
        for following in lines[number + 1:]:
            if following.strip() and len(following) - len(following.lstrip()) <= indent:
                break
            body.append(following)
        scripts.append('\n'.join(body))
    return scripts


def closure(name):
    found, todo = set(), [name]
    while todo:
        for parent in NEEDS[todo.pop()]:
            if parent not in found:
                found.add(parent)
                todo.append(parent)
    return found


@unittest.skipUnless(WORKFLOW.exists(), 'workflows are not in source archives')
class ReleaseWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.text = uncommented(WORKFLOW)
        self.jobs = jobs(self.text)

    def test_it_runs_on_dispatch_only_with_ref_dry_run_and_compare_tag(self):
        on = block(self.text, 'on')
        self.assertEqual(keys(on, 2), ['workflow_dispatch'])
        inputs = block(on, 'inputs', 4)
        self.assertEqual(keys(inputs, 6), ['ref', 'dry_run', 'compare_tag'])
        ref, dry_run, compare = (block(inputs, name, 6) for name in ('ref', 'dry_run', 'compare_tag'))
        self.assertRegex(ref, r'(?m)^ +required: true$')
        self.assertRegex(dry_run, r'(?m)^ +type: boolean$')
        self.assertRegex(dry_run, r'(?m)^ +default: true$')
        self.assertRegex(compare, r'(?m)^ +required: false$')

    def test_the_jobs_depend_on_each_other_as_decided(self):
        self.assertEqual(set(self.jobs), JOBS)
        self.assertEqual({name: needs(job) for name, job in self.jobs.items()}, NEEDS)
        self.assertEqual(closure('draft'), {'guard', 'ci', 'build', 'attest'})
        self.assertFalse(any('draft' in needs(job) or 'compare' in needs(job) for job in self.jobs.values()))
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertNotRegex(job, r'(?m)^    (if: .*(always|failure|cancelled)\(\)|continue-on-error)')
        guard, ci, build, attest, compare = (self.jobs[name] for name in ('guard', 'ci', 'build', 'attest', 'compare'))
        self.assertIn('python3 tools/release_guard.py --ref "$REF" --main origin/main --tags', guard)
        self.assertIn('git ls-remote --tags origin', guard)
        self.assertRegex(ci, r'(?m)^    uses: \./\.github/workflows/ci\.yml\n    with:\n      ref: \$\{\{ inputs\.ref \}\}$')
        self.assertRegex(build, r'(?m)^    runs-on: ubuntu-24\.04$')
        self.assertRegex(build, r'python3 tools/build_release\.py --output-dir \S+ \|')
        self.assertNotIn('--candidate', build)
        self.assertIn('python3 tools/verify_release.py', build)
        self.assertIn('sha256sum --strict -c SHA256SUMS', build)
        self.assertRegex(attest, r'uses: actions/attest-build-provenance@')
        self.assertRegex(attest, r'subject-path: \|\n +.*/assets/\*\.zip\n +.*/assets/SHA256SUMS\n')
        self.assertRegex(compare, r"(?m)^    if: \$\{\{ inputs\.compare_tag != '' \}\}$")
        self.assertIn('ref: refs/tags/${{ inputs.compare_tag }}', compare)
        self.assertIn('python3 tools/build_release.py --output-dir', compare)
        self.assertIn('gh release download "$COMPARE_TAG" --pattern SHA256SUMS', compare)
        self.assertNotRegex('\n'.join(run_scripts(compare)), r'\bexit\b')

    def test_the_draft_job_cannot_run_in_a_dry_run(self):
        draft = self.jobs['draft']
        self.assertEqual(re.findall(r'(?m)^    if: (.*)$', draft), ['${{ inputs.dry_run == false }}'])
        self.assertIn('DRY_RUN: ${{ inputs.dry_run }}', draft)
        self.assertEqual(run_scripts(draft)[0], 'test "$DRY_RUN" = false')
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertEqual('gh release create' in job, name == 'draft')

    def test_every_action_is_pinned_by_a_full_commit_sha_with_its_version(self):
        ci = CI.read_text(encoding='utf-8')
        uses = re.findall(r'(?m)^( +)(?:- )?uses: (\S+)(.*)$', WORKFLOW.read_text(encoding='utf-8'))
        self.assertEqual([(indent, action) for indent, action, _comment in uses if action.startswith('.')],
                         [('    ', './.github/workflows/ci.yml')])
        steps = [(action, comment) for _indent, action, comment in uses if not action.startswith('.')]
        self.assertGreaterEqual(len(steps), 10)
        for action, comment in steps:
            with self.subTest(action=action):
                self.assertRegex(action, r'^[\w-]+/[\w-]+@[0-9a-f]{40}$')
                self.assertRegex(comment, r'^ # v\d+\.\d+\.\d+$')
                if action.split('@')[0] + '@' in ci:
                    self.assertIn(action + comment, ci)

    def test_inputs_reach_the_shell_only_through_the_environment(self):
        for script in run_scripts(self.text):
            self.assertNotIn('${{', script)

    def test_a_release_run_waits_for_another_and_cannot_cancel_a_ci_run(self):
        concurrency = block(self.text, 'concurrency')
        self.assertRegex(concurrency, r'(?m)^  cancel-in-progress: false$')
        group = re.search(r'(?m)^  group: (.*)$', concurrency).group(1)
        self.assertFalse(group.startswith('ci-'))
        # Called from here, CI's group carries this workflow's name, so it is never the group of a
        # pull request's own CI run, and the release group lets only one release run at a time.
        ci_group = re.search(r'(?m)^  group: (.*)$', block(uncommented(CI), 'concurrency')).group(1)
        self.assertIn('${{ github.workflow }}', ci_group)
        self.assertEqual(re.search(r'(?m)^name: (.*)$', self.text).group(1), 'Release')

    def test_ci_checks_out_the_commit_it_is_called_with(self):
        ci = uncommented(CI)
        call = block(block(ci, 'on'), 'workflow_call', 2)
        self.assertEqual(keys(block(call, 'inputs', 4), 6), ['ref'])
        checkouts = re.findall(r'uses: actions/checkout@.*\n +with:\n((?: {10}.*\n)+)', ci)
        self.assertEqual(len(checkouts), 3)
        for options in checkouts:
            self.assertIn('ref: ${{ inputs.ref }}', options)

    def test_no_step_publishes_or_creates_a_tag(self):
        scripts = '\n'.join(run_scripts(self.text))
        for forbidden in (r'\bgit +tag\b', r'\bgit +push\b', r'\bgh +release +(edit|upload|delete)\b', r'\bgh +api\b',
                          r'--draft[= ]false', r'--latest\b', r'make_latest', r'\bcurl\b'):
            with self.subTest(forbidden=forbidden):
                self.assertNotRegex(scripts, forbidden)
        creates = re.findall(r'gh release create .*', scripts)
        self.assertEqual(len(creates), 1)
        self.assertRegex(creates[0], r' --draft --target "\$REF" ')
        self.assertNotRegex(self.text, r'(?i)\bsecrets\.')

    def test_only_the_draft_job_may_write_contents(self):
        self.assertEqual(permissions(self.text, 0), {'contents': 'read'})
        expected = {'draft': {'contents': 'write'}, 'attest': {'id-token': 'write', 'attestations': 'write'}}
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                self.assertEqual(permissions(job, 4), expected.get(name, {}))
        self.assertEqual(len(re.findall(r':\s*write\b', self.text)), 3)
        self.assertNotRegex(self.text, r'write-all|read-all')


def prepared_copy(directory: Path) -> tuple[Path, str]:
    """A copy of the files the guard reads, with the version bumped and the changelog assembled."""
    root = directory / 'project'
    for relative in {'skill/CHANGELOG.md', 'changes/README.md', *(place for place, _pattern in bump_version.PLACES)}:
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, root / relative)
    major, minor, _patch = (int(part) for part in bump_version.source_version(root).split('.'))
    version = f'{major}.{minor + 1}.0'
    (root / 'changes/a-change.md').write_text('kind: added\nA change.\n', encoding='utf-8')
    for argv in (['bump_version.py', version], ['assemble_changelog.py', '--version', version]):
        result = subprocess.run([sys.executable, str(TOOLS / argv[0]), *argv[1:], '--root', str(root)],
                                capture_output=True, text=True, timeout=60, env=environment(directory))
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)
    return root, version


def environment(home: Path) -> dict:
    keep = {name: value for name, value in os.environ.items() if not name.startswith(('XDG_', 'GIT_', 'PI_LAB_'))}
    return {**keep, 'HOME': str(home), 'PYTHONDONTWRITEBYTECODE': '1', 'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_CONFIG_GLOBAL': os.devnull}


class GuardConditionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root, self.version = prepared_copy(Path(directory.name))

    def unmet(self, tags=('v1.0.0',)):
        return {condition: reason for condition, reason in release_guard.tree_conditions(self.root, set(tags)) if reason}

    def test_a_prepared_tree_with_a_free_tag_meets_every_condition(self):
        self.assertEqual(self.unmet(), {})

    def test_an_existing_tag_is_named(self):
        self.assertEqual(self.unmet({f'v{self.version}'}),
                         {f'the tag v{self.version} does not exist': f'v{self.version} is in the tag list'})

    def test_a_remaining_fragment_is_named(self):
        (self.root / 'changes/late.md').write_text('kind: fixed\nLate.\n', encoding='utf-8')
        self.assertEqual(self.unmet(), {'no changelog fragment remains': '1 left: late.md'})

    def test_a_version_without_its_changelog_entry_and_places_is_named(self):
        path = self.root / 'skill/skill.json'
        path.write_text(path.read_text(encoding='utf-8').replace(f'"version": "{self.version}"', '"version": "9.9.9"'),
                        encoding='utf-8')
        unmet = self.unmet()
        self.assertEqual(set(unmet), {'every place states 9.9.9 (bump_version.py --check)',
                                      'the changelog top entry names 9.9.9'})
        self.assertIn(f'states {self.version}, expected 9.9.9', unmet['every place states 9.9.9 (bump_version.py --check)'])
        self.assertEqual(unmet['the changelog top entry names 9.9.9'], f'the top entry is {self.version}')

    def test_tag_lists_from_ls_remote_and_bare_names_are_read(self):
        lines = ['0' * 40 + '\trefs/tags/v1.2.3', '1' * 40 + '\trefs/tags/v1.2.3^{}', 'v2.0.0', '']
        self.assertEqual(release_guard.tag_names(lines), {'v1.2.3', 'v2.0.0'})


@unittest.skipUnless(shutil.which('git'), 'needs git')
class GuardCommandTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.root, self.version = prepared_copy(self.home)
        self.git('init', '-q', '-b', 'main')
        self.ref = self.commit('Prepare the release')
        (self.root / 'later.txt').write_text('later\n', encoding='utf-8')
        self.commit('Later work on main', 'later.txt')
        self.tags = self.home / 'tags.txt'
        self.tags.write_text('0' * 40 + '\trefs/tags/v1.0.0\n', encoding='utf-8')

    def git(self, *args):
        return subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                               '-c', 'commit.gpgSign=false', *args], cwd=self.root, env=environment(self.home),
                              check=True, capture_output=True, text=True, timeout=60).stdout.strip()

    def commit(self, message, *paths):
        self.git('add', '-A', *paths)
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def guard(self, *args, ref=None, stdin=None):
        return subprocess.run([sys.executable, str(TOOLS / 'release_guard.py'), '--root', str(self.root),
                               '--ref', ref or self.ref, '--main', 'main', *args], input=stdin,
                              capture_output=True, text=True, timeout=60, env=environment(self.home))

    def test_a_prepared_ancestor_of_main_passes(self):
        result = self.guard('--tags', str(self.tags))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(re.findall(r'(?m)^ok ', result.stdout)), 5, result.stdout)

    def test_every_unmet_condition_is_named_and_the_release_refused(self):
        (self.root / 'changes/late.md').write_text('kind: fixed\nLate.\n', encoding='utf-8')
        result = self.guard('--tags', '-', ref=self.ref[:12], stdin=f'v{self.version}\n')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        unmet = re.findall(r'(?m)^unmet +(.*?):', result.stdout)
        self.assertEqual(unmet, ['the ref is an ancestor of main', 'no changelog fragment remains',
                                 f'the tag v{self.version} does not exist'])
        self.assertIn('is not a full 40-character commit SHA', result.stdout)
        self.assertIn('release refused: 3 condition(s) unmet', result.stdout)

    def test_a_commit_that_main_does_not_contain_is_refused(self):
        self.git('checkout', '-q', '-b', 'side', self.ref)
        (self.root / 'side.txt').write_text('side\n', encoding='utf-8')
        side = self.commit('Side work', 'side.txt')
        result = self.guard('--tags', str(self.tags), ref=side)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn(f'unmet  the ref is an ancestor of main: {side} is not an ancestor of main', result.stdout)
        unknown = self.guard('--tags', str(self.tags), ref='f' * 40)
        self.assertEqual(unknown.returncode, 2)
        self.assertIn(f'commit {"f" * 40} is not in the repository', unknown.stdout)



class SuiteTimeLimitTests(unittest.TestCase):
    """The full suite's time budget in CI and the release build, and the job limits that must leave room for it."""

    SUITE_BUDGET = 3000

    def test_the_release_build_runs_the_suite_within_a_75_minute_job(self):
        build = jobs(uncommented(WORKFLOW))['build']
        self.assertIsNotNone(build)
        self.assertIn(f'--test-timeout-seconds {self.SUITE_BUDGET} ', build)
        self.assertEqual(re.findall(r'(?m)^    timeout-minutes: (\d+)$', build), ['75'])
        self.assertGreater(75 * 60, self.SUITE_BUDGET)

    def test_the_ci_linux_job_runs_the_container_suite_within_a_60_minute_job(self):
        linux = jobs(uncommented(CI))['linux']
        self.assertIsNotNone(linux)
        self.assertIn(f'tools/docker_ci.py --image pi-agent-ci --report "$RUNNER_TEMP/ci-report.json" --timeout-seconds {self.SUITE_BUDGET}', linux)
        self.assertEqual(re.findall(r'(?m)^    timeout-minutes: (\d+)$', linux), ['60'])
        self.assertGreater(60 * 60, self.SUITE_BUDGET)

    def test_the_ci_macos_job_runs_the_suite_with_the_same_budget(self):
        macos = jobs(uncommented(CI))['macos']
        self.assertIsNotNone(macos)
        self.assertIn(f'--test-timeout-seconds {self.SUITE_BUDGET} ', macos)

    def test_every_run_of_the_suite_here_uses_one_process_per_processor_of_its_runner(self):
        ci = jobs(uncommented(CI))
        self.assertIn(' --cpus "$(nproc)" --processes "$(nproc)"\n', ci['linux'])
        self.assertIn(' --test-processes "$(sysctl -n hw.ncpu)" |', ci['macos'])
        self.assertIn(' --test-processes "$(nproc)" |', jobs(uncommented(WORKFLOW))['build'])

if __name__ == '__main__':
    unittest.main()
