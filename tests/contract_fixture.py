"""A probe reply that satisfies every clause of the image contract, for tests that replace the probe."""
import copy

PLACES = ('/', '/usr/local', '/opt', '/home', '/tmp')
BASELINE = ('python3', 'node', 'npm', 'pi', 'git', 'bash', 'rg')


def tool(name, mode='0755', owner=0, usable=True, kind='baseline', path=None):
    path = path or '/usr/bin/' + name
    return {'name': name, 'kind': kind, 'path': path, 'resolved': path, 'mode': mode, 'owner': owner, 'usable': usable}


def observation(uid=1000, tools=None, writes=None):
    """What the worker reports as a container of `uid`: open tools, a read-only root, a writable /tmp."""
    return {'identity': {'uid': uid, 'gid': uid, 'passwd_entry': False},
            'tools': copy.deepcopy(tools) if tools is not None else [tool(name) for name in BASELINE],
            'writes': {place: {'written': place == '/tmp', 'error': None if place == '/tmp' else 'EROFS'} for place in PLACES}
            | (writes or {})}


def capabilities(**fields):
    """Probe capabilities of the caller's uid, with the observation added."""
    return {**fields, 'uid': 1000, 'image_contract': observation()}
