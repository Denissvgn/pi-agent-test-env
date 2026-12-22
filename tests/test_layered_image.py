"""`ensure-image --from-image`: a project's Dockerfile built on top of an admitted image.

The command line runs in a child process with the docker stand-in of tests/fake_docker.py, a private home and no
real Docker. The archive guards and the reading of the first FROM are tested on the functions themselves.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import builder
import fake_docker
import pi_lab
from fake_docker_layers import ADMITTED, BASE_ID, BUILT_ID, layout

BASE_RELEASE = '1.5.2'
NEW = 'my-project-agent:dev'
EXAMPLE = ROOT / 'examples/layered-image/Dockerfile'
HANDLERS = 'import sys\nsys.path.insert(0, %r)\nimport resources\nresources.install_interrupt_handlers()\n' % str(ROOT / 'scripts')


class Case:
    """One temporary home, project directory and docker stand-in."""

    def __init__(self, test, dockerfile='FROM pi-base\nUSER root\nRUN true\n', **options):
        temporary = tempfile.TemporaryDirectory()
        test.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.project = self.root / 'env'
        self.project.mkdir()
        self.dockerfile = self.project / 'Dockerfile'
        self.dockerfile.write_text(dockerfile)
        self.receipt = self.root / 'receipt.json'
        _, self.state, self.environment = fake_docker.install(self.root, layers=1, release=BASE_RELEASE, **options)
        self.environment['PI_LAB_LOCK_FILE'] = str(self.root / 'lease')

    def argv(self, *extra, image=NEW, dockerfile=True, source=ADMITTED):
        return ['ensure-image', '--from-image', source, *(['--dockerfile', self.dockerfile] if dockerfile else []),
                *(['--image', image] if image else []), '--platform', 'linux/arm64', '--receipt', self.receipt,
                '--format', 'json', *extra]

    def run(self, *extra, **options):
        done = fake_docker.run_command_line(self.argv(*extra, **options), home=self.home, environment=self.environment)
        self.document = json.loads(done.stdout) if done.stdout.strip() else None
        self.error = done.stderr
        return done.returncode

    def calls(self, *prefix):
        return [call for call in fake_docker.read_lines(self.state / 'calls.jsonl') if call[:len(prefix)] == list(prefix)]

    def images(self):
        path = self.state / 'images.json'
        return json.loads(path.read_text()) if path.exists() else {ADMITTED: BASE_ID}

    def seed(self, images):
        (self.state / 'images.json').write_text(json.dumps({ADMITTED: BASE_ID, **images}))

    def build(self):
        return json.loads((self.state / 'build.json').read_text())

    def exports(self):
        return sorted((self.home / '.cache/pi-agent-test-env').glob('layer-*'))


class SuccessTests(unittest.TestCase):
    def test_the_build_starts_from_the_exported_base_and_names_the_checked_image(self):
        case = Case(self)
        self.assertEqual(case.run(), 0, case.error)
        receipt = case.document
        self.assertEqual(receipt, json.loads(case.receipt.read_text()))
        self.assertEqual((receipt['action'], receipt['id'], receipt['reference'], receipt['build_network']),
                         ('layered', BUILT_ID, NEW, 'allowed'))
        self.assertEqual(receipt['from_image'],
                         {'reference': ADMITTED, 'id': BASE_ID, 'repo_digests': ['admitted-image@' + BASE_ID]})
        self.assertEqual(receipt['dockerfile_sha256'], hashlib.sha256(case.dockerfile.read_bytes()).hexdigest())
        self.assertEqual(receipt['release_contract']['release'], BASE_RELEASE)
        self.assertEqual(receipt['repo_digests'], ['my-project-agent@' + BUILT_ID])
        self.assertIn('admitted base', receipt['qualification_note'])
        self.assertEqual(case.images(), {ADMITTED: BASE_ID, NEW: BUILT_ID})

        # What was exported is the admitted image by id, and the build got its manifest as pi-base and no
        # argument of a base image.
        saved = case.calls('image', 'save')
        self.assertEqual([call[-1] for call in saved], [BASE_ID])
        build = case.build()
        digest = layout()[1]
        argv = build['argv']
        self.assertEqual(argv[argv.index('--build-context') + 1], 'pi-base=oci-layout://layout@' + digest)
        self.assertNotIn('--build-arg', argv)
        self.assertEqual(build['index']['manifests'][0]['digest'], digest)
        self.assertIn('layout/blobs/sha256/' + digest.split(':')[1], build['files'])
        self.assertNotIn('image.tar', build['files'])

    def test_the_build_keeps_the_limits_and_the_pinned_buildkit_of_every_build(self):
        case = Case(self)
        self.assertEqual(case.run(), 0, case.error)
        create = case.calls('buildx', 'create')[0]
        options = json.loads((case.state / 'builder.json').read_text())
        limits = case.document['build']['limits']
        self.assertEqual(options['memory'], limits['memory'])
        self.assertEqual(options['memory-swap'], limits['memory'])
        self.assertEqual(options['cpu-quota'], str(int(limits['cpus'] * 100000)))
        self.assertEqual(case.document['buildkit']['image'], builder.load_pins()['buildkit_image'])
        self.assertIn('--buildkitd-config', create)
        self.assertEqual(len(case.calls('buildx', 'rm')), 1)

    def test_the_project_environment_is_checked_in_the_new_image_only(self):
        case = Case(self)
        environment = case.root / 'environment.json'
        environment.write_text(json.dumps({'schema': 1, 'required_commands': ['shellcheck']}))
        self.assertEqual(case.run('--environment', environment), 0, case.error)
        probes = fake_docker.read_lines(case.state / 'probes.jsonl')
        self.assertEqual([(row['built'], row['required_commands']) for row in probes], [(False, []), (True, ['shellcheck'])])


class RefusalTests(unittest.TestCase):
    def refused(self, case, reason, *extra, **options):
        self.assertEqual(case.run(*extra, **options), 2, case.error)
        self.assertEqual((case.document['status'], case.document['reason']), ('BLOCKED', reason))
        self.assertEqual(case.calls(), [], 'refused before Docker is asked anything')
        self.assertFalse(case.receipt.exists())

    def test_a_first_from_that_is_not_pi_base_is_refused_before_docker(self):
        for text in ('FROM node:24\n', 'FROM pi-base-tools\n', 'ARG BASE=pi-base\nFROM ${BASE}\n',
                     'RUN true\nFROM pi-base\n', '# a note \\\nFROM node:24\nFROM pi-base\n', 'USER root\n'):
            with self.subTest(text=text):
                self.refused(Case(self, text), 'invalid-layer-dockerfile')

    def test_the_options_that_choose_a_base_are_refused_before_docker(self):
        for extra in (('--pi-version', BASE_RELEASE), ('--base-image', 'node@sha256:' + 'e' * 64), ('--apt-package', 'jq')):
            with self.subTest(option=extra[0]):
                case = Case(self)
                self.refused(case, 'invalid-layer-dockerfile', *extra)
                self.assertIn(extra[0], case.error)

    def test_reuse_and_a_missing_dockerfile_are_refused(self):
        self.refused(Case(self), 'invalid-arguments', '--policy', 'reuse')
        self.refused(Case(self), 'invalid-arguments', '--reuse', 'other:1')
        self.refused(Case(self), 'invalid-arguments', dockerfile=False)

    def test_the_new_image_needs_a_name_of_its_own(self):
        for image in (None, pi_lab.DEFAULT_IMAGE, ADMITTED, 'docker.io/library/' + ADMITTED, 'Upper:1',
                      'name@sha256:' + 'e' * 64):
            with self.subTest(image=image):
                self.refused(Case(self), 'invalid-build-input', image=image)

    def test_an_invalid_environment_file_is_refused_before_docker_and_not_blamed_on_the_image(self):
        case = Case(self)
        environment = case.root / 'environment.json'
        environment.write_text('not json')
        self.refused(case, 'invalid-environment-file', '--environment', environment)

    def test_an_admitted_base_that_violates_the_contract_is_refused_before_the_export(self):
        case = Case(self, contract=json.dumps({'writes': {'/opt': True}}))
        self.assertEqual(case.run(), 2, case.error)
        self.assertEqual(case.document['reason'], 'image-contract-violated')
        self.assertEqual(case.calls('image', 'save'), [])
        self.assertEqual(case.calls('buildx'), [])

    def test_too_little_free_space_names_the_need_before_the_export(self):
        case = Case(self, size=10 ** 15)
        self.assertEqual(case.run(), 2, case.error)
        self.assertEqual(case.document['reason'], 'image-build-failed')
        bound = 10 ** 15 + 10 ** 15 // 4 + builder.EXPORT_SLACK
        self.assertIn(f'{2 * bound} bytes', case.error)
        self.assertEqual(case.calls('image', 'save'), [])
        self.assertEqual(case.exports(), [])


class NewImageTests(unittest.TestCase):
    OLD_ID = 'sha256:' + 'e' * 64

    def refused(self, detail, **options):
        case = Case(self, **options)
        case.seed({NEW: self.OLD_ID})
        self.assertEqual(case.run(), 2, case.error)
        self.assertEqual((case.document['reason'], case.document['status']), ('image-incompatible', 'BLOCKED'))
        self.assertIn(detail, case.error)
        # The built image is gone with its temporary name; the image that had the name keeps it.
        self.assertEqual(case.images(), {ADMITTED: BASE_ID, NEW: self.OLD_ID})
        self.assertEqual(case.calls('image', 'tag'), [])
        removed = case.calls('image', 'rm')
        self.assertEqual(len(removed), 1)
        self.assertRegex(removed[0][2], '^pi-agentic-layer-[0-9a-f]{12}:candidate$')
        self.assertFalse(case.receipt.exists())

    def test_another_pi_release_is_removed_as_incompatible(self):
        self.refused('its Pi release is 1.2.0, the base has 1.5.2', new_release='1.2.0')

    def test_another_node_version_is_removed_as_incompatible(self):
        self.refused('its Node.js version is v26.0.0, the base has v24.0.0', new_node='v26.0.0')

    def test_a_contract_violation_of_the_new_image_is_removed_as_incompatible(self):
        self.refused('read-only-root', new_contract=json.dumps({'writes': {'/opt': True}}))

    def test_a_new_image_that_fails_the_probe_is_removed_as_incompatible(self):
        self.refused('Missing executable: pi', new_probe='fail')

    def test_an_image_that_existed_before_keeps_its_last_name(self):
        # A build can yield an image that was already there without a name; removing our name would delete it.
        case = Case(self, built_id=self.OLD_ID, new_release='1.2.0')
        case.seed({'': self.OLD_ID})  # `image ls` lists it
        self.assertEqual(case.run(), 2, case.error)
        self.assertEqual(case.calls('image', 'rm'), [])


class ExportDirectoryTests(unittest.TestCase):
    """The export exists, for its owner only, while the build runs, and is gone afterwards."""

    def existed(self, case):
        build = case.build()
        self.assertEqual((Path(build['cwd']).parent, build['mode']), (case.home / '.cache/pi-agent-test-env', 0o700))
        self.assertFalse(Path(build['cwd']).exists())
        self.assertEqual(case.exports(), [])

    def test_it_is_removed_after_a_successful_build(self):
        case = Case(self)
        self.assertEqual(case.run(), 0, case.error)
        self.existed(case)

    def test_it_is_removed_after_a_failed_build(self):
        case = Case(self, build='fail')
        self.assertEqual(case.run(), 2, case.error)
        self.assertEqual(case.document['reason'], 'image-build-failed')
        self.existed(case)
        self.assertEqual(case.images(), {ADMITTED: BASE_ID})
        self.assertEqual(len(case.calls('buildx', 'rm')), 1)

    def interrupt(self, case):
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(('PI_APP_', 'PI_LAB_', 'XDG_')) and key not in ('PI_API_KEY', 'DOCKER_HOST', 'PATH')}
        env.update(PYTHONPATH=str(ROOT / 'scripts'), PYTHONDONTWRITEBYTECODE='1', HOME=str(case.home), **case.environment)
        program = HANDLERS + fake_docker.WRAPPER.format(scripts=str(ROOT / 'scripts'))
        out, err = case.root / 'out', case.root / 'err'
        with out.open('w') as o, err.open('w') as e:
            child = subprocess.Popen([sys.executable, '-c', program, *[str(word) for word in case.argv()]], env=env,
                                     stdin=subprocess.DEVNULL, stdout=o, stderr=e)
            try:
                deadline = time.monotonic() + 60
                while not (case.state / 'ready').exists() and child.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertTrue((case.state / 'ready').exists(), err.read_text())
                present = case.exports()
                child.send_signal(signal.SIGINT)
                code = child.wait(timeout=60)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
        self.assertEqual(code, 130, err.read_text())
        self.assertEqual(json.loads(out.read_text())['reason'], 'interrupted')
        return present

    def test_it_is_removed_after_an_interrupted_build(self):
        case = Case(self, build='hang')
        present = self.interrupt(case)
        self.assertEqual([str(path) for path in present], [(case.state / 'ready').read_text()])
        self.existed(case)
        self.assertEqual(case.images(), {ADMITTED: BASE_ID})
        self.assertEqual(len(case.calls('buildx', 'rm')), 1)

    def test_an_interrupt_during_the_checks_removes_the_temporary_name(self):
        case = Case(self, new_probe='hang')
        self.assertEqual(self.interrupt(case), [])  # the export is already gone when the checks start
        self.assertEqual(case.images(), {ADMITTED: BASE_ID})
        self.assertEqual(len(case.calls('image', 'rm')), 1)


class FirstFromTests(unittest.TestCase):
    def test_the_first_from_is_read_as_buildkit_reads_it(self):
        for text, expected in (
                ('FROM pi-base\n', 'pi-base'),
                ('# syntax=docker/dockerfile:1\n# why\n\nARG A=1\nfrom pi-base AS tools\nFROM node:24\n', 'pi-base'),
                ('\ufeffFROM --platform=linux/arm64 pi-base\r\n', 'pi-base'),
                ('ARG A=1 \\\n# inside\n  B=2\nFROM \\\n pi-base\n', 'pi-base'),
                ('# escape=`\nARG A=c:\\\nFROM node:24\nFROM pi-base\n', 'node:24'),
                ('# a note \\\nFROM node:24\n', 'node:24'),
                ('ARG A=1 \u2028FROM pi-base\nFROM node:24\n', 'node:24'),
                ('RUN true\nFROM pi-base\n', None), ('', None)):
            with self.subTest(text=text):
                self.assertEqual(builder.first_from(text), expected)


def archive(path, *members):
    """A tar at `path` of (name, bytes or a link target as str) members."""
    with tarfile.open(path, 'w') as tar:
        for name, content in members:
            member = tarfile.TarInfo(name)
            if isinstance(content, str):
                member.type, member.linkname = tarfile.SYMTYPE, content
                tar.addfile(member)
            else:
                member.size = len(content)
                tar.addfile(member, io.BytesIO(content))


class ArchiveTests(unittest.TestCase):
    BLOB = 'blobs/sha256/' + 'f' * 64

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.layout = self.root / 'layout'

    def unpack(self, *members, limit=1000):
        archive(self.root / 'image.tar', *members)
        builder.unpack_layout(self.root / 'image.tar', self.layout, limit)

    def written(self):
        return sorted(str(path.relative_to(self.root)) for path in self.root.rglob('*') if not path.is_dir())

    def test_only_the_layout_is_written(self):
        self.unpack(('./oci-layout', b'{}'), (self.BLOB, b'x'), ('manifest.json', b'[]'), ('repositories', b'{}'),
                    ('0123/layer.tar', '../../outside'), ('0123/json', b'{}'))
        self.assertEqual(self.written(), ['image.tar', 'layout/' + self.BLOB, 'layout/oci-layout'])
        self.assertEqual((self.layout / 'oci-layout').stat().st_mode & 0o077, 0)

    def test_a_path_or_link_out_of_the_archive_is_refused(self):
        for members in ((('../escaped', b'x'),), (('blobs/../../escaped', b'x'),), (('/etc/escaped', b'x'),),
                        ((self.BLOB, '/etc/passwd'),), (('index.json', '../index.json'),)):
            with self.subTest(members=members), self.assertRaises(builder.BuildError):
                self.unpack(*members)
            self.assertEqual(self.written(), ['image.tar'])
        self.assertFalse((self.root.parent / 'escaped').exists())

    def test_the_size_and_the_number_of_files_are_bounded(self):
        with self.assertRaisesRegex(builder.BuildError, 'more than 10 bytes'):
            self.unpack((self.BLOB, b'x' * 11), limit=10)
        with self.assertRaisesRegex(builder.BuildError, 'more than 4096 files'):
            self.unpack(*[(f'other/{number}', b'') for number in range(4097)])

    def layout_of(self, index, **blobs):
        (self.layout / 'blobs/sha256').mkdir(parents=True, exist_ok=True)
        (self.layout / 'oci-layout').write_text('{}')
        (self.layout / 'index.json').write_text(json.dumps({'manifests': index}))
        for name, value in blobs.items():
            (self.layout / 'blobs/sha256' / (name * 64)).write_text(json.dumps(value))

    def descriptor(self, letter, kind='image.manifest', **extra):
        return {'mediaType': f'application/vnd.oci.{kind}.v1+json', 'digest': 'sha256:' + letter * 64, **extra}

    def test_the_manifest_of_the_platform_is_taken_from_a_nested_index(self):
        arm = {'platform': {'os': 'linux', 'architecture': 'arm64'}}
        other = {'platform': {'os': 'linux', 'architecture': 'amd64'}}
        attestation = {'annotations': {'vnd.docker.reference.type': 'attestation-manifest'}}
        self.layout_of([self.descriptor('1', 'image.index')],
                       **{'1': {'manifests': [self.descriptor('3', **other), self.descriptor('2', **arm),
                                              self.descriptor('4', **attestation)]}, '2': {}, '3': {}, '4': {}})
        self.assertEqual(builder.layout_manifest(self.layout, 'linux/arm64'), 'sha256:' + '2' * 64)
        with self.assertRaisesRegex(builder.BuildError, '0 images for linux/riscv64'):
            self.layout_of([self.descriptor('2', **arm)])
            builder.layout_manifest(self.layout, 'linux/riscv64')

    def test_an_archive_that_is_no_oci_layout_says_which_engine_writes_one(self):
        def save(argv, **options):
            archive(Path(argv[argv.index('--output') + 1]), ('manifest.json', b'[]'))
        with self.assertRaisesRegex(builder.BuildError, 'Docker Engine 25 or later'):
            builder.export_layout(save, BASE_ID, 1000, self.root, 'linux/arm64', 60)


class ExampleTests(unittest.TestCase):
    def test_the_example_is_short_and_is_the_one_on_the_page(self):
        lines = EXAMPLE.read_text().splitlines()
        self.assertLessEqual(len(lines), 6)
        self.assertEqual(builder.first_from(EXAMPLE.read_text()), 'pi-base')
        page = (ROOT / 'references/PROJECTS.md').read_text()
        block = page.split('## A project image on an admitted image', 1)[1].split('```dockerfile\n', 1)[1].split('```', 1)[0]
        self.assertEqual(block.splitlines(), [line for line in lines if not line.startswith('#')])


if __name__ == '__main__':
    unittest.main()
