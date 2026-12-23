"""An image store for the docker stand-in of tests/fake_docker.py, on when FAKE_DOCKER_IMAGES is set.

Without it every image name exists. Here a name exists once it was built or tagged, it carries the Pi release it was
built with, the probe of it reports that release, and its labels are the LABEL lines of the Dockerfile of the build.
images.json is {"names": {name: id}, "images": {id: {"release": ..., "labels": {...}}}}; builds.jsonl has one line for
each `buildx build`. Nothing here starts a container.
"""
import hashlib
import json
from pathlib import Path
import re
import sys

BUILDKIT_ID = 'sha256:' + 'c' * 64


def read(state):
    path = Path(state) / 'images.json'
    return json.loads(path.read_text()) if path.exists() else {'names': {}, 'images': {}}


def add(state, name, release, labels=None):
    """Put an image into the store, as if somebody had built it under this name."""
    store = read(state)
    identity = 'sha256:' + hashlib.sha256(f'{len(store["images"])}:{name}:{release}'.encode()).hexdigest()
    store['names'][name] = identity
    store['images'][identity] = {'release': release, 'labels': labels or {}}
    (Path(state) / 'images.json').write_text(json.dumps(store))
    return identity


def labels_of(dockerfile, arguments):
    """The LABEL lines of a Dockerfile, with the build arguments put in."""
    found = {}
    for line in Path(dockerfile).read_text().splitlines():
        match = re.fullmatch(r'LABEL\s+([^=\s]+)="(.*)"', line.strip())
        if match:
            found[match[1]] = re.sub(r'\$\{(\w+)\}', lambda name: arguments.get(name[1], ''), match[2])
    return found


def handle(args, state, standin):
    """Answer one call and exit, or return for the answer of the stand-in itself."""
    store = read(state)

    def done(text='', code=0):
        print(text, end='', file=sys.stderr if code else sys.stdout)
        sys.exit(code)

    def resolve(name):
        return name if name in store['images'] else store['names'].get(name)

    def save():
        (state / 'images.json').write_text(json.dumps(store))

    if args[:2] == ['image', 'inspect']:
        name = args[-1]
        identity = BUILDKIT_ID if 'moby/buildkit' in name else resolve(name)
        if identity is None:
            done(f'Error response from daemon: No such image: {name}\n', 1)
        image = store['images'].get(identity, {'labels': {}})
        if '--format' in args:
            done(standin['image_arch'] + '\n')
        done(json.dumps([{'Id': identity, 'Os': 'linux', 'Architecture': standin['image_arch'], 'RepoDigests': [],
                          'RepoTags': sorted(tag for tag, value in store['names'].items() if value == identity),
                          'Size': 4096, 'Config': {'Env': [], 'User': 'node', 'Labels': image['labels']},
                          'Created': '2026-01-01T00:00:00Z'}]))
    if args[:2] == ['image', 'tag']:
        store['names'][args[3]] = resolve(args[2])
        save()
        done()
    if args[:2] == ['buildx', 'create']:
        (state / 'builder.json').write_text(json.dumps(dict(
            args[index + 1].split('=', 1) for index, word in enumerate(args) if word == '--driver-opt')))
        done()
    if args[:2] == ['buildx', 'build']:
        arguments = dict(args[index + 1].split('=', 1) for index, word in enumerate(args) if word == '--build-arg')
        name = args[args.index('-t') + 1]
        add(state, name, arguments['PI_VERSION'], labels_of(args[args.index('-f') + 1], arguments))
        with open(state / 'builds.jsonl', 'a') as stream:
            stream.write(json.dumps({'name': name, 'release': arguments['PI_VERSION']}) + '\n')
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
        identity = args[args.index('/opt/pi-lab/worker.py') - 1]
        identity = next((item for item in args if item in store['images']), identity)
        if identity in store['images']:
            standin['release'] = store['images'][identity]['release']
        with open(state / 'used.jsonl', 'a') as stream:
            stream.write(json.dumps({'image': identity, 'release': standin['release'],
                                     'operation': args[args.index('/opt/pi-lab/worker.py') + 1]}) + '\n')
