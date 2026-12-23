"""The layered-build half of the docker stand-in of tests/fake_docker.py, on when FAKE_DOCKER_LAYERS is set.

It keeps the local images in images.json (name -> id, with '' as the name of an untagged one), writes a small OCI layout for `image save`, records what
`buildx build` was handed and logs every call in calls.jsonl. Nothing here starts a container.

    FAKE_DOCKER_SIZE           the size that `image inspect` reports
    FAKE_DOCKER_BUILD          `fail` or `hang` for `buildx build`
    FAKE_DOCKER_BUILT_ID       the id of the image a build loads
    FAKE_DOCKER_NEW_RELEASE    the Pi release that the probe of the built image reports
    FAKE_DOCKER_NEW_NODE       its Node.js version
    FAKE_DOCKER_NEW_CONTRACT   its image-contract changes, as FAKE_DOCKER_CONTRACT
    FAKE_DOCKER_NEW_PROBE      `fail` or `hang` for its probe
    FAKE_DOCKER_BUILDX         `missing`: the docker command has no buildx
    FAKE_DOCKER_RM             `fail` for `image rm`
    FAKE_DOCKER_LOST           the daemon stops answering `image inspect` of the built name after its probe
"""
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import stat
import sys
import tarfile
import time

ADMITTED = 'admitted-image:1'
BASE_ID = 'sha256:' + 'a' * 64
BUILT_ID = 'sha256:' + 'b' * 64
BUILDKIT_ID = 'sha256:' + 'c' * 64


def layout():
    """(the bytes of a `docker image save` archive, the digest of its image manifest)."""
    blobs = {}

    def blob(content):
        digest = hashlib.sha256(content).hexdigest()
        blobs[digest] = content
        return {'digest': 'sha256:' + digest, 'size': len(content)}

    config = blob(b'{"architecture":"arm64","os":"linux"}')
    layer = blob(b'layer')
    manifest = blob(json.dumps({'schemaVersion': 2, 'config': config, 'layers': [layer]}).encode())
    manifest['mediaType'] = 'application/vnd.oci.image.manifest.v1+json'
    files = {'oci-layout': b'{"imageLayoutVersion":"1.0.0"}',
             'index.json': json.dumps({'schemaVersion': 2, 'manifests': [manifest]}).encode(),
             'manifest.json': b'[]', **{'blobs/sha256/' + name: content for name, content in blobs.items()}}
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w') as tar:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            tar.addfile(member, io.BytesIO(content))
    return archive.getvalue(), manifest['digest']


def hang(state, value):
    """Say where the command is, then wait to be interrupted; the alarm ends a child that nothing stopped."""
    signal.alarm(90)
    (state / 'ready.tmp').write_text(value)
    os.replace(state / 'ready.tmp', state / 'ready')
    time.sleep(80)


def handle(args, state, standin):
    """Answer one call and exit, or return for the answer of the stand-in itself."""
    with open(state / 'calls.jsonl', 'a') as stream:
        stream.write(json.dumps(args) + '\n')
    store = state / 'images.json'
    images = json.loads(store.read_text()) if store.exists() else {ADMITTED: BASE_ID}

    def done(text='', code=0):
        store.write_text(json.dumps(images))
        print(text, end='', file=sys.stderr if code else sys.stdout)
        sys.exit(code)

    def resolve(name):
        name = name.rsplit('@', 1)[-1]  # name@digest; the stand-in's digests are its ids
        return name if name in images.values() else images.get(name)

    if args[:2] == ['image', 'inspect']:
        name = args[2]
        if (state / 'lost').exists() and name.endswith(':candidate'):
            done('Cannot connect to the Docker daemon at unix:///var/run/docker.sock.\n', 1)
        if 'moby/buildkit' in name:
            found = BUILDKIT_ID
        else:
            found = resolve(name)
        if found is None:
            done(f'Error response from daemon: No such image: {name}\n', 1)
        tags = sorted(tag for tag, value in images.items() if value == found and tag)  # '' stands for no name
        given = state / 'labels.json'  # {image id: labels}, for a test that wants them
        labels = json.loads(given.read_text()) if given.exists() else {}
        done(json.dumps([{'Id': found, 'Os': 'linux', 'Architecture': standin['image_arch'], 'RepoTags': tags,
                          'RepoDigests': [f"{tag.rsplit(':', 1)[0]}@{found}" for tag in tags],
                          'Size': int(os.environ.get('FAKE_DOCKER_SIZE', '4096')),
                          'Config': {'Env': [], 'User': 'node', 'Labels': labels.get(found)}, 'Created': '2026-01-01T00:00:00Z'}]))
    if args[:2] == ['image', 'ls']:
        done(''.join(value + '\n' for value in sorted(set(images.values()))))
    if args[:2] == ['image', 'save']:
        Path(args[args.index('--output') + 1]).write_bytes(layout()[0])
        done()
    if args[:2] == ['image', 'tag']:
        images[args[3]] = resolve(args[2])
        done()
    if args[:2] == ['image', 'rm']:
        if os.environ.get('FAKE_DOCKER_RM') == 'fail':
            done('Error response from daemon: conflict: unable to remove\n', 1)
        del images[args[2]]
        done()
    if args[:2] == ['buildx', 'version'] and os.environ.get('FAKE_DOCKER_BUILDX') == 'missing':
        done("docker: 'buildx' is not a docker command.\n", 1)
    if args[:2] == ['buildx', 'create']:
        (state / 'builder.json').write_text(json.dumps(dict(
            args[index + 1].split('=', 1) for index, word in enumerate(args) if word == '--driver-opt')))
        done()
    if args[:2] == ['buildx', 'build']:
        folder = Path.cwd()
        (state / 'build.json').write_text(json.dumps({
            'argv': args, 'cwd': str(folder), 'mode': stat.S_IMODE(folder.stat().st_mode),
            'files': sorted(str(path.relative_to(folder)) for path in folder.rglob('*') if path.is_file()),
            'index': json.loads((folder / 'layout/index.json').read_text())}))
        if os.environ.get('FAKE_DOCKER_BUILD') == 'fail':
            done('fake build failure\n', 1)
        if os.environ.get('FAKE_DOCKER_BUILD') == 'hang':
            hang(state, str(folder))
        images[args[args.index('-t') + 1]] = os.environ.get('FAKE_DOCKER_BUILT_ID', BUILT_ID)
        done()
    if args[:1] == ['buildx'] or args[:1] == ['pull']:
        done()
    if args[:1] == ['inspect'] and args[1].startswith('buildx_buildkit_'):
        options = json.loads((state / 'builder.json').read_text())
        text = options['memory']
        memory = int(text[:-1]) * {'m': 1024 ** 2, 'g': 1024 ** 3}[text[-1]]
        done(json.dumps([{'Id': 'd' * 64, 'Image': BUILDKIT_ID, 'HostConfig': {
            'CpuPeriod': int(options['cpu-period']), 'CpuQuota': int(options['cpu-quota']),
            'Memory': memory, 'MemorySwap': memory}}]))
    if args[:1] == ['run']:
        mount = next(item for item in args if item.startswith('type=bind,') and ',dst=/opt/pi-control,' in item)
        control = Path(mount.split('src=', 1)[1].split(',', 1)[0])
        built = os.environ.get('FAKE_DOCKER_BUILT_ID', BUILT_ID) in args
        with open(state / 'probes.jsonl', 'a') as stream:
            stream.write(json.dumps({'built': built, 'required_commands': json.loads(
                (control / 'environment.json').read_text())['required_commands']}) + '\n')
        if not built:
            return
        if os.environ.get('FAKE_DOCKER_LOST'):
            (state / 'lost').touch()
        if os.environ.get('FAKE_DOCKER_NEW_PROBE') == 'fail':
            done('Missing executable: pi\n', 1)
        if os.environ.get('FAKE_DOCKER_NEW_PROBE') == 'hang':
            hang(state, 'probe')
        standin['release'] = os.environ.get('FAKE_DOCKER_NEW_RELEASE', standin['release'])
        for name in ('NODE', 'CONTRACT'):
            if 'FAKE_DOCKER_NEW_' + name in os.environ:
                os.environ['FAKE_DOCKER_' + name] = os.environ['FAKE_DOCKER_NEW_' + name]
