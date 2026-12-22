"""Run image builds in a dedicated, resource-limited BuildKit container.

Never change the user's selected builder. Never fall back to unconstrained
`docker build`. The builder is parent-controlled infrastructure, not a Pi agent.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid
from resources import CleanupGuard, deferred_interrupts, memory_bytes
from host_support import LAYERED_ENGINE_TEXT
import ownership_registry

class BuildError(ValueError):
    """The bounded build was refused, failed, timed out or could not be cleaned up."""


DOCKER_DIR = Path(__file__).resolve().parents[1] / 'docker'
PINS_FILE = DOCKER_DIR / 'pins.json'
BUNDLED_DOCKERFILE = DOCKER_DIR / 'Dockerfile'
PIN_FIELDS = ('base_image', 'buildkit_image')
PINNED_REFERENCE = re.compile(r'[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9_][A-Za-z0-9._-]*)?@(sha256:[0-9a-f]{64})')


def load_pins(path=None):
    """The digest-pinned base and BuildKit references, the only place either is written."""
    path = path or PINS_FILE
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f'Cannot read the image pins {path}: {exc}') from exc
    if not isinstance(data, dict) or set(data) != {'schema', *PIN_FIELDS} or data['schema'] != 1:
        raise ValueError('The image pins must be schema 1 with exactly ' + ' and '.join(PIN_FIELDS))
    for field in PIN_FIELDS:
        if not isinstance(data[field], str) or PINNED_REFERENCE.fullmatch(data[field]) is None:
            raise ValueError(f'The image pin {field} must be name@sha256:digest')
    return {field: data[field] for field in PIN_FIELDS}


def digest_of(reference):
    """The sha256 digest a pinned reference names, or None for a reference without one."""
    match = re.search(r'@(sha256:[0-9a-f]{64})$', reference or '')
    return match.group(1) if match else None


def dockerfile_references(text):
    """Image references of the FROM instructions, exactly as written (stage names are not images)."""
    references = []
    lines = iter(text.splitlines())
    for line in lines:
        statement = line.strip()
        while statement.endswith('\\'):
            statement = statement[:-1].rstrip() + ' ' + next(lines, '').strip()
        words = statement.split()
        if not words or words[0].startswith('#') or words[0].upper() != 'FROM':
            continue
        arguments = [word for word in words[1:] if not word.startswith('--')]
        if arguments:
            references.append(arguments[0])
    return references


LAYER_BASE = 'pi-base'  # the name a layered Dockerfile starts from: the admitted image, passed as a named context
PARSER_DIRECTIVE = re.compile(r'#\s*([A-Za-z]+)\s*=\s*(\S+)')


def first_from(text):
    """The image of the first FROM as BuildKit reads the file, or None when another instruction than ARG comes first.

    Unlike `dockerfile_references`, which only lists what a receipt shows, this decides whether a build may start:
    comment lines are dropped before continued lines are joined, nothing is put between the joined parts, and the
    `escape` parser directive is honoured."""
    lines = text.lstrip('\ufeff').split('\n')
    escape = '\\'
    for line in lines:
        directive = PARSER_DIRECTIVE.fullmatch(line.strip())
        if not directive:
            break
        if directive[1].lower() == 'escape' and directive[2] in ('\\', '`'):
            escape = directive[2]
    statement = ''
    for line in lines:
        part = line.rstrip()  # the leading space of a continued line separates it from what stands before it
        if not part or part.lstrip().startswith('#'):
            continue
        if part.endswith(escape):
            statement += part[:-1]
            continue
        words = (statement + part).split()
        statement = ''
        if words[0].upper() == 'FROM':
            arguments = [word for word in words[1:] if not word.startswith('--')]
            return arguments[0] if arguments else None
        if words[0].upper() != 'ARG':
            return None
    return None


BASE_ARGUMENT_USE = re.compile(r'\$\{?BASE_IMAGE(?![A-Za-z0-9_])')


def resolve_base(args, dockerfile):
    """The base the build starts from, and where that knowledge comes from.

    The bundled Dockerfile starts from the pinned reference unless the caller names
    another. A project's own Dockerfile chooses its own FROM lines: its base image is
    never known here (`image` is None, `source` is `dockerfile`) and `references` lists
    its FROM references as written. A `--base-image` given with such a file is still
    forwarded as the BASE_IMAGE build argument, for files that consume it, but it is
    only a supplied `argument`; `argument_in_from` says whether a FROM line uses it.
    """
    explicit = getattr(args, 'base_image', None) or None
    if Path(dockerfile).resolve() == BUNDLED_DOCKERFILE.resolve():
        if explicit:
            return {'image': explicit, 'source': 'argument', 'references': None,
                    'argument': explicit, 'argument_in_from': None}
        return {'image': load_pins()['base_image'], 'source': 'pins', 'references': None,
                'argument': None, 'argument_in_from': None}
    references = dockerfile_references(Path(dockerfile).read_text(errors='replace'))
    return {'image': None, 'source': 'dockerfile', 'references': references, 'argument': explicit,
            'argument_in_from': any(BASE_ARGUMENT_USE.search(item) for item in references) if explicit else None}


def base_build_argument(base):
    """The BASE_IMAGE value forwarded to docker, or None when the build passes none."""
    return base['image'] or base['argument']


def buildkit_reference(args):
    return getattr(args, 'buildkit_image', None) or load_pins()['buildkit_image']


def builder_options(name, limits, config_path, image, platform=None):
    return ['docker', 'buildx', 'create', '--name', name, '--driver', 'docker-container',
            *(['--platform',platform] if platform else []),
            '--driver-opt', 'image=' + image,
            '--driver-opt', 'cpu-period=100000',
            '--driver-opt', 'cpu-quota=' + str(int(limits['cpus'] * 100000)),
            '--driver-opt', 'memory=' + limits['memory'],
            '--driver-opt', 'memory-swap=' + limits['memory'],
            '--driver-opt', 'restart-policy=no', '--buildkitd-config', str(config_path)]


def verify_builder(data, limits):
    host = data.get('HostConfig', {})
    if host.get('CpuPeriod') != 100000 or host.get('CpuQuota') != int(limits['cpus'] * 100000):
        raise BuildError('BuildKit CPU quota was not applied; refusing the build')
    if host.get('Memory') != memory_bytes(limits['memory']) or host.get('MemorySwap') != memory_bytes(limits['memory']):
        raise BuildError('BuildKit memory/swap quota was not applied; refusing the build')
    return {'container_id': data['Id'], 'image_id': data['Image'],
            'cpu_period': host['CpuPeriod'], 'cpu_quota': host['CpuQuota'],
            'memory_bytes': host['Memory'], 'memory_swap_bytes': host['MemorySwap']}


# A `docker image save` archive holds no more than the image's size with tar headers; the slack covers a small image.
EXPORT_SLACK = 64 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 4096
MAX_LAYOUT_DOCUMENT = 4 * 1024 * 1024
LAYOUT_BLOB = re.compile(r'blobs/sha256/[0-9a-f]{64}')
INDEX_TYPES = ('application/vnd.oci.image.index.v1+json', 'application/vnd.docker.distribution.manifest.list.v2+json')
MANIFEST_TYPES = ('application/vnd.oci.image.manifest.v1+json', 'application/vnd.docker.distribution.manifest.v2+json')


def unpack_layout(archive, destination, limit):
    """Write the OCI layout of a `docker image save` archive into `destination`, at most `limit` bytes of it.

    The archive is untrusted input. A name that leaves it and a link or special file under a name of the layout
    refuse it; only `oci-layout`, `index.json` and the blobs are written, each as a new regular file, so the
    other files an engine adds for older readers create nothing."""
    total = 0
    with tarfile.open(archive, 'r:') as tar:
        for count, member in enumerate(tar, 1):
            if count > MAX_ARCHIVE_MEMBERS:
                raise BuildError(f'The image archive holds more than {MAX_ARCHIVE_MEMBERS} files; refusing it')
            name = member.name[2:] if member.name.startswith('./') else member.name
            name = name.rstrip('/')
            if name.startswith('/') or '..' in name.split('/'):
                raise BuildError('The image archive names a path outside itself; refusing it')
            if name not in ('oci-layout', 'index.json') and not LAYOUT_BLOB.fullmatch(name):
                continue
            if not member.isreg():
                raise BuildError(f'The image archive holds a link or special file at {name}; refusing it')
            total += member.size
            if total > limit:
                raise BuildError(f'The image archive unpacks to more than {limit} bytes; refusing it')
            target = destination / name
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, 'wb') as output, tar.extractfile(member) as source:
                shutil.copyfileobj(source, output)


def layout_manifest(layout, platform):
    """The digest of the image manifest for `platform` in an unpacked OCI layout."""
    def document(path):
        if path.stat().st_size > MAX_LAYOUT_DOCUMENT:
            raise BuildError(f'The image archive has an oversized index or manifest: {path.name}')
        return json.loads(path.read_bytes())

    def matches(descriptor):
        named = descriptor.get('platform')
        annotations = descriptor.get('annotations') or {}
        # An attestation, a signature or another referrer says something about an image and is none. The containerd
        # store saves a referrer as one more entry of index.json, without a platform.
        if (annotations.get('vnd.docker.reference.type') == 'attestation-manifest'
                or 'io.containerd.manifest.subject' in annotations):
            return False
        return named is None or f"{named.get('os')}/{named.get('architecture')}" == platform

    def listed(path):
        entries = document(path).get('manifests')
        if not entries:
            raise BuildError('The image archive lists no image in its index, as Docker Engine 25.0.0 to 25.0.2 write it '
                             f'for an image saved by id; `ensure-image --from-image` needs {LAYERED_ENGINE_TEXT} or later')
        return entries

    document(layout / 'oci-layout')
    entries = listed(layout / 'index.json')
    for _ in range(3):  # index.json, then at most an image index and a platform index inside it
        found = [entry for entry in entries if matches(entry)]
        if len(found) != 1:
            raise BuildError(f'The image archive holds {len(found)} images for {platform}; expected one')
        digest, kind = found[0]['digest'], found[0]['mediaType']
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
            raise BuildError('The image archive names a blob by something else than a sha256 digest')
        blob = layout / 'blobs' / 'sha256' / digest[len('sha256:'):]
        if kind in MANIFEST_TYPES and blob.is_file():
            return digest
        if kind not in INDEX_TYPES:
            break
        entries = listed(blob)
    raise BuildError(f'The image archive holds no image manifest for {platform}')


def export_layout(command, image_id, size, folder, platform, timeout):
    """Save the image `image_id` of `size` bytes into `folder`/layout; returns the digest of its manifest."""
    bound = size + size // 4 + EXPORT_SLACK
    need = 2 * bound  # the archive and its unpacked copy exist at the same time
    free = shutil.disk_usage(folder).free
    if free < need:
        raise BuildError(f'Not enough free space to export the base image: {need} bytes ({need / 1024 ** 3:.1f} GiB) '
                         f'are needed in {folder.parent}, {free} are free')
    archive = folder / 'image.tar'
    command(['docker', 'image', 'save', '--output', str(archive), image_id], timeout=timeout)
    layout = folder / 'layout'
    try:
        if archive.stat().st_size > bound:
            raise BuildError(f'The image archive is larger than {bound} bytes; refusing it')
        unpack_layout(archive, layout, bound)
        archive.unlink()
        return layout_manifest(layout, platform)
    except BuildError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError, tarfile.TarError) as exc:
        raise BuildError('The archive of `docker image save` cannot be read as an OCI layout, which Docker Engine '
                         f'{LAYERED_ENGINE_TEXT} or later writes: {exc!r}') from exc


def layered_build(args, dockerfile, context, command, base_id, size, scratch, tag):
    """Build `dockerfile` as `tag` with the local image `base_id` as `pi-base`.

    The export lives in an owner-only directory under `scratch` for the time of the build, and is removed after it,
    also when the build fails or is interrupted."""
    folder = None
    guard = CleanupGuard()
    try:
        guard.open()
        folder = Path(tempfile.mkdtemp(prefix='layer-', dir=scratch))
        digest = export_layout(command, base_id, size, folder, args.platform,
                               args.resource_report['effective']['build']['timeout_seconds'])
        receipt = limited_build(args, dockerfile, context, command,
                                layer={'directory': folder, 'digest': digest, 'tag': tag})
        guard.protect()
    except BaseException:
        guard.protect()
        raise
    finally:
        with guard, deferred_interrupts():
            if folder is not None:
                shutil.rmtree(folder)
    return receipt


def limited_build(args, dockerfile, context, command, layer=None):
    """command is the host runner's checked subprocess helper; injected for tests.

    With `layer`, the build starts from the OCI layout in layer['directory'] under the name pi-base, is tagged
    layer['tag'] and gets none of the build arguments of a base image."""
    command(['docker', 'buildx', 'version'])
    limits = args.resource_report['effective']['build']
    base=None if layer else resolve_base(args,dockerfile)
    buildkit_image=buildkit_reference(args)
    command(['docker','pull','--platform',args.platform,buildkit_image],timeout=300)
    buildkit=json.loads(command(['docker','image','inspect',buildkit_image]).stdout)[0]
    if buildkit.get('Os')+'/'+buildkit.get('Architecture')!=args.platform:
        raise BuildError('BuildKit image architecture differs from selected native platform; refusing bootstrap')
    name = 'pi-agentic-build-' + uuid.uuid4().hex[:12]
    registry=ownership_registry.CURRENT.get();registered=None
    if registry is not None:registered=registry.builder_intent(name,buildkit['Id'])
    created = False
    receipt = {'builder_name': name, 'limits': limits,'buildkit_image_id':buildkit['Id'],'platform':args.platform,
               'buildkit':{'image':buildkit_image,'digest':digest_of(buildkit_image),
                           'id':buildkit['Id'],'repo_digests':buildkit.get('RepoDigests') or []}}
    try:
        with tempfile.TemporaryDirectory(prefix='pi-buildkit-') as folder:
            config = Path(folder) / 'buildkitd.toml'
            config.write_text('[worker.oci]\nmax-parallelism = ' + str(limits['max_parallelism']) + '\n')
            create = builder_options(name, limits, config, buildkit["Id"],args.platform)
            command(create, timeout=120)
            created = True
            command(['docker', 'buildx', 'inspect', '--bootstrap', name], timeout=300)
            # Docker-container driver creates node <builder>0. Fail closed if this
            # convention changes instead of running without verified host limits.
            runtime = json.loads(command(['docker', 'inspect', 'buildx_buildkit_' + name + '0']).stdout)[0]
            receipt['observed'] = verify_builder(runtime, limits)
            if registered is not None:
                registered['container_id']=runtime['Id'];registered['status']='running';registry.write(registered)
            if layer:
                # A relative path, resolved in layer['directory']: buildx splits this value at ':' and '@'.
                inputs = ['--build-context', f"{LAYER_BASE}=oci-layout://layout@{layer['digest']}"]
            else:
                inputs = [*(['--build-arg', 'BASE_IMAGE=' + base_build_argument(base)] if base_build_argument(base) else []),
                          '--build-arg', 'PI_VERSION=' + args.pi_version,
                          '--build-arg', 'WITH_BROWSER=' + ('1' if args.profile == 'browser' else '0'),
                          '--build-arg', 'EXTRA_APT_PACKAGES=' + ' '.join(args.apt_package)]
            argv = ['docker', 'buildx', 'build', '--builder', name, '--load',
                    '--platform', args.platform, '-t', layer['tag'] if layer else args.image,
                    *inputs, '-f', str(dockerfile), str(context)]
            receipt['argv'] = argv
            print('Building in a CPU/memory-limited BuildKit container; no project or API keys in build context.', file=sys.stderr)
            try:
                result = subprocess.run(argv, stdout=sys.stderr, stderr=sys.stderr,
                                        cwd=layer['directory'] if layer else None,
                                        timeout=limits['timeout_seconds'])
            except subprocess.TimeoutExpired as exc:
                raise BuildError('Image build exceeded its wall-time budget; bounded builder is being removed') from exc
            if result.returncode:
                raise BuildError(f'Image build failed ({result.returncode}); no unrestricted build fallback')
        return receipt
    finally:
        if created:
            result = command(['docker', 'buildx', 'rm', '--force', name], timeout=120, required=False)
            if registered is not None and not result.returncode:
                if not registry.confirm_absent(registered):raise BuildError('Builder absence unconfirmed')
                registry.release(registered,True)
            if result.returncode:
                # Do not leave the build consuming resources merely because rm failed.
                command(['docker', 'stop', 'buildx_buildkit_' + name + '0'], timeout=30, required=False)
                raise BuildError(f'Builder cleanup failed; inspect/remove {name} before another run: {result.stderr.strip()}')
