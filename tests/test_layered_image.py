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
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'runtime'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import builder
import fake_docker
import host_support
import pi_lab
import reasons
from fake_docker_layers import ADMITTED, BASE_ID, BUILT_ID, layout

BASE_RELEASE = '1.5.2'
NEW = 'my-project-agent:dev'
EXAMPLE = ROOT / 'examples/layered-image/Dockerfile'
# The spellings that Docker reads as one name on docker.io.
SPELLINGS = ('', 'library/', 'docker.io/', 'docker.io/library/', 'index.docker.io/', 'index.docker.io/library/')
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
        self.assertNotIn('name_note', receipt)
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

    def test_a_name_that_moves_from_an_image_of_another_release_is_said_in_text_and_in_json(self):
        old = 'sha256:' + 'e' * 64
        sentence = f'{NEW} now names an image of Pi {BASE_RELEASE}; it held Pi 1.2.0 before.'
        for form in ('json', 'text'):
            with self.subTest(format=form):
                case = Case(self)
                case.seed({NEW: old})
                (case.state / 'labels.json').write_text(json.dumps({old: {pi_lab.PI_VERSION_LABEL: '1.2.0'}}))
                argv = case.argv() if form == 'json' else [word for word in case.argv() if word not in ('--format', 'json')]
                done = fake_docker.run_command_line(argv, home=case.home, environment=case.environment)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(json.loads(done.stdout)['name_note'], sentence)
                self.assertEqual(json.loads(case.receipt.read_text())['name_note'], sentence)
                self.assertEqual(done.stderr.count(sentence), 0 if form == 'json' else 1, done.stderr)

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
        for text in ('FROM node:24\n', 'FROM pi-base-tools\n', 'FROM pi-base\\\n-tools\n', 'ARG BASE=pi-base\nFROM ${BASE}\n',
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
        for image in (None, 'Upper:1', 'name@sha256:' + 'e' * 64):
            with self.subTest(image=image):
                self.refused(Case(self), 'invalid-build-input', image=image)

    def test_a_saved_default_does_not_name_the_new_image(self):
        saved = 'pi-agent-tests:core-' + BASE_RELEASE  # the name a user of an earlier release keeps as the default
        for layer in ('environment', 'config file'):
            with self.subTest(layer=layer):
                case = Case(self)
                if layer == 'environment':
                    case.environment['PI_LAB_IMAGE'] = saved
                else:
                    config = case.root / 'defaults.json'
                    config.write_text(json.dumps({'schema': 1, 'image': saved}))
                    case.environment['PI_LAB_CONFIG'] = str(config)
                self.refused(case, 'invalid-build-input', image=None)
                self.assertIn('on the command line', case.error)
                self.assertEqual(case.run(), 0, case.error)  # a name that is given is taken, whatever is saved
                self.assertEqual(case.images(), {ADMITTED: BASE_ID, NEW: BUILT_ID})

    def test_no_spelling_of_the_built_in_name_or_of_the_base_name_is_taken(self):
        for name in (pi_lab.DEFAULT_IMAGE, ADMITTED):
            for prefix in SPELLINGS:
                with self.subTest(image=prefix + name):
                    self.refused(Case(self), 'invalid-build-input', image=prefix + name)
        self.refused(Case(self), 'invalid-build-input', image=ADMITTED, source='docker.io/library/' + ADMITTED)
        self.refused(Case(self), 'invalid-build-input', image='index.docker.io/admitted-image',
                     source='admitted-image:latest')

    def test_a_tag_of_a_base_named_by_id_or_digest_is_refused_before_the_export(self):
        for source in (BASE_ID, 'admitted-image@' + BASE_ID):
            for image in [prefix + ADMITTED for prefix in SPELLINGS] + ['also-the-base:2', 'docker.io/library/also-the-base:2']:
                with self.subTest(source=source[:20], image=image):
                    case = Case(self)
                    case.seed({'also-the-base:2': BASE_ID})
                    self.assertEqual(case.run(image=image, source=source), 2, case.error)
                    self.assertEqual(case.document['reason'], 'invalid-build-input')
                    self.assertEqual(case.calls('image', 'save') + case.calls('buildx', 'build') + case.calls('image', 'tag'), [])

    def test_a_base_named_by_id_gives_an_image_of_another_name(self):
        case = Case(self)
        self.assertEqual(case.run(source=BASE_ID), 0, case.error)
        self.assertEqual(case.images(), {ADMITTED: BASE_ID, NEW: BUILT_ID})

    def test_names_that_docker_keeps_apart_stay_apart(self):
        own = pi_lab.tagged_name('admitted-image:1')
        self.assertEqual({pi_lab.tagged_name(prefix + 'admitted-image:1') for prefix in SPELLINGS}, {own})
        for other in ('localhost/admitted-image:1', 'example.org/admitted-image:1', 'host:5000/admitted-image:1',
                      'Docker.io/library/admitted-image:1', 'docker.io/other/admitted-image:1', 'admitted-image:2'):
            with self.subTest(name=other):
                self.assertNotEqual(pi_lab.tagged_name(other), own)

    def test_a_host_without_buildx_is_refused_before_the_export(self):
        case = Case(self, buildx='missing')
        self.assertEqual(case.run(), 2, case.error)
        self.assertIn('buildx', case.error)
        self.assertEqual(case.calls('image', 'save'), [])
        self.assertEqual(case.calls('run'), [])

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
        self.assertEqual(case.calls('buildx', 'create') + case.calls('buildx', 'build'), [])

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
        self.assertNotIn('temporary', case.error)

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
        self.assertRegex(case.error, 'Kept the temporary name pi-agentic-layer-[0-9a-f]{12}:candidate')

    def test_a_temporary_name_that_cannot_be_removed_is_reported_with_json_output(self):
        for options, said in (({'rm': 'fail'}, 'conflict: unable to remove'), ({'lost': '1'}, 'Cannot connect to the Docker')):
            with self.subTest(options=options):
                case = Case(self, new_release='1.2.0', **options)
                self.assertEqual(case.run(), 2, case.error)
                self.assertEqual(case.document['reason'], 'image-incompatible')
                self.assertRegex(case.error, 'Could not remove the temporary image name '
                                             'pi-agentic-layer-[0-9a-f]{12}:candidate: .*' + said)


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
        self.assertNotIn('temporary', case.error)  # the build loaded nothing, so no name is left to report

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
                ('FROM pi-base\\\n-tools\n', 'pi-base-tools'), ('FROM pi-base\\\n AS tools\n', 'pi-base'),
                ('FR\\\nOM pi-base \\  \n\n# why\n AS tools\n', 'pi-base'),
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
        with self.assertRaisesRegex(builder.BuildError, 'Docker Engine 25.0.3 or later'):
            builder.export_layout(save, BASE_ID, 1000, self.root, 'linux/arm64', 60)

    def test_an_index_that_lists_no_image_is_named_and_not_a_type_error(self):
        # What the classic image store of Docker 25.0.0 to 25.0.2 writes for an image saved by id.
        for listed in (None, []):
            with self.subTest(manifests=listed):
                def save(argv, **options):
                    archive(Path(argv[argv.index('--output') + 1]), ('oci-layout', b'{}'),
                            ('index.json', json.dumps({'schemaVersion': 2, 'manifests': listed}).encode()))
                folder = Path(tempfile.mkdtemp(dir=self.root))
                with self.assertRaisesRegex(builder.BuildError, 'lists no image .*25.0.0 to 25.0.2.*25.0.3 or later') as raised:
                    builder.export_layout(save, BASE_ID, 1000, folder, 'linux/arm64', 60)
                self.assertNotIn('TypeError', str(raised.exception))

    def signature(self, letter):
        """The entry that the containerd store adds to index.json for a signature of the image."""
        return self.descriptor(letter, annotations={'io.containerd.manifest.subject': 'sha256:' + '9' * 64},
                               artifactType='application/vnd.dev.sigstore.bundle.v0.3+json')

    def test_a_signature_beside_the_image_is_not_a_second_image(self):
        # The index.json of a saved, signed multi-platform image: its image index, then the signature.
        arm = {'platform': {'os': 'linux', 'architecture': 'arm64'}}
        source = {'annotations': {'containerd.io/distribution.source.docker.io': 'moby/buildkit'}}
        attestation = {'annotations': {'vnd.docker.reference.type': 'attestation-manifest'},
                       'platform': {'os': 'unknown', 'architecture': 'unknown'}}
        self.layout_of([self.descriptor('1', 'image.index', **source), self.signature('5')],
                       **{'1': {'manifests': [self.descriptor('2', **arm), self.descriptor('4', **attestation)]},
                          '2': {}, '4': {}, '5': {}})
        self.assertEqual(builder.layout_manifest(self.layout, 'linux/arm64'), 'sha256:' + '2' * 64)
        self.layout_of([self.signature('5'), self.descriptor('2', **source)])  # a signed image of one platform
        self.assertEqual(builder.layout_manifest(self.layout, 'linux/arm64'), 'sha256:' + '2' * 64)

    def test_two_images_beside_a_signature_are_not_chosen_between(self):
        self.layout_of([self.descriptor('2'), self.descriptor('3'), self.signature('5')], **{'2': {}, '3': {}, '5': {}})
        with self.assertRaisesRegex(builder.BuildError, 'holds 2 images'):
            builder.layout_manifest(self.layout, 'linux/arm64')

    def test_an_archive_larger_than_the_bound_is_refused_before_it_is_unpacked(self):
        content = layout()[0]
        def save(argv, **options):
            Path(argv[argv.index('--output') + 1]).write_bytes(content)
        # The files in it are within the bound: only the size of the archive itself is above it.
        with mock.patch.object(builder, 'EXPORT_SLACK', 0), \
                self.assertRaisesRegex(builder.BuildError, 'larger than 1250 bytes'):
            builder.export_layout(save, BASE_ID, 1000, self.root, 'linux/arm64', 60)
        self.assertFalse(self.layout.exists())

    def test_a_second_file_of_the_same_name_is_not_written_over_the_first(self):
        with self.assertRaises(FileExistsError):
            self.unpack((self.BLOB, b'first'), (self.BLOB, b'other'))
        self.assertEqual((self.layout / self.BLOB).read_bytes(), b'first')

    def test_the_save_has_the_time_limit_of_a_build(self):
        class Stop(Exception):
            pass
        limits = {}
        def command(argv, timeout=30, **options):
            limits[tuple(argv[1:3])] = timeout
            raise Stop
        args = types.SimpleNamespace(platform='linux/arm64',
                                     resource_report={'effective': {'build': {'timeout_seconds': 1234}}})
        with self.assertRaises(Stop):
            builder.layered_build(args, self.root / 'Dockerfile', self.root, command, BASE_ID, 1000, self.root, 'name:1')
        self.assertEqual(limits, {('image', 'save'): 1234})
        self.assertEqual(sorted(self.root.glob('layer-*')), [])


class EngineVersionTests(unittest.TestCase):
    """`--from-image` needs Engine 25.0.3; the rest of the runner keeps its floor."""

    def test_an_engine_before_25_0_3_is_refused_before_the_probe_and_the_export(self):
        for version in ('25.0.0', '25.0.2', '25.0.2+dfsg1', '25.0.0-rc.1'):
            with self.subTest(version=version):
                case = Case(self, version=version)
                self.assertEqual(case.run(), 2, case.error)
                self.assertEqual(case.document['reason'], 'docker-too-old')
                said = json.loads(case.error.strip().splitlines()[-1])
                self.assertIn('older than 25.0.3', said['message'])
                self.assertIn('25.0.3 or later', said['remedy'])
                self.assertIn('the other commands of this runner work on 25.0', said['remedy'])
                self.assertEqual(case.calls('image', 'save') + case.calls('run') + case.calls('buildx'), [])

    def test_25_0_3_and_later_releases_are_accepted(self):
        for version in ('25.0.3', '27.3.1-rd'):
            with self.subTest(version=version):
                case = Case(self, version=version)
                self.assertEqual(case.run(), 0, case.error)
        for version in ('25.0.3', '25.0.3-ce', '25.0.8+dfsg1', 'v25.0.5', '25.1.0', '26.0.0', '28.0.0+dfsg'):
            with self.subTest(version=version):
                self.assertFalse(host_support.engine_too_old_for_layers(version))
        # No patch number, or no release at all: proof of nothing, as for the floor of the runner.
        for version in ('25.0', '0.0.0-dev', '0.0.0-20260101', 'dev', '', None):
            with self.subTest(version=version):
                self.assertFalse(host_support.engine_too_old_for_layers(version))

    def test_the_other_commands_keep_the_floor_of_the_runner(self):
        case = Case(self, version='25.0.0')
        done = fake_docker.run_command_line(['ensure-image', '--image', ADMITTED, '--policy', 'reuse', '--platform',
                                             'linux/arm64'], home=case.home, environment=case.environment)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_page_the_help_and_the_reason_name_the_version(self):
        text = host_support.LAYERED_ENGINE_TEXT
        self.assertEqual(text, '25.0.3')
        page = (ROOT / 'references/PROJECTS.md').read_text().split('## A project image on an admitted image', 1)[1]
        self.assertIn(text, page.split('\n## ', 1)[0])
        row = reasons.lookup('docker-too-old')
        self.assertIn(text, row.meaning)
        self.assertIn(text, row.remedy)
        case = Case(self)
        done = fake_docker.run_command_line(['ensure-image', '--help'], home=case.home, environment=case.environment)
        self.assertIn('Needs Docker Engine ' + text, ' '.join(done.stdout.split()))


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
