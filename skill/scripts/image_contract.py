"""The clauses of references/IMAGE-CONTRACT.md that a probe of an image can judge.

`evaluate` is pure: it reads what `probe_image` returned (and, for `doctor`, the observation of a second
container started as another uid) and lists every clause as passed or failed. Raising is left to the callers,
which know their own reason code.

    evaluate(image, other=None) -> {'schema', 'uids', 'unobserved', 'default_user', 'clauses', 'violations'}
    violation_message(document)  -> the text that names each failed clause, its path and its remedy
    default_user_is_root(value)  -> whether an image's own USER is root (empty means root)
"""
from __future__ import annotations

import untrusted

SCHEMA = 1
GUIDE = 'references/IMAGE-CONTRACT.md'
# Places that must refuse a new file, and the one that must take it.
READ_ONLY_PLACES = ('/', '/usr/local', '/opt', '/home')
WRITABLE_PLACE = '/tmp'
BASELINE = ('node', 'npm', 'pi', 'git', 'bash', 'rg')
OTHERS_READ_EXECUTE = 0o005

# Clauses that `image_info` enforces before any container starts: reaching the probe proves them.
CHECKED_BEFORE_THE_PROBE = {
    'platform': ('The image is built for the selected platform.', 'Select an image built for the platform of --platform.'),
    'no-volume': ('The image declares no VOLUME.', 'Build the image without a VOLUME instruction.'),
    'no-credential-variables': ('No variable of the image looks like a credential.',
                                'Build the image without a key in its environment.'),
    'no-reserved-variables': ('No variable of the image starts with PI_APP_.',
                              'Build the image without variables that start with PI_APP_.'),
}
REMEDIES = {
    'python3': 'Install python3 so that it is on PATH: the runner starts every container with it.',
    'baseline-tools': 'Install the tools of the baseline (node, npm, pi, git, bash, rg, and Chromium in the browser '
                      'profile), or build with ensure-image --policy build from the bundled Dockerfile.',
    'tools-any-uid': 'Make each tool, and every directory that leads to it, readable and executable by every user.',
    'read-only-root': 'The runner starts containers with a read-only root file system: use an engine that honours '
                      '--read-only and an image that declares no VOLUME or mount there.',
    'writable-tmp': 'Use an image without a VOLUME or a file on /tmp, and an engine that honours --tmpfs.',
}
UNOBSERVED = 'the probe reported no observation of the image'


def default_user_is_root(value):
    """Docker's `Config.User`: empty, `root` or `0`, each with or without a group, is root."""
    return (value or '').split(':', 1)[0].strip() in ('', 'root', '0')


def _tools(observation):
    return [tool for tool in (observation or {}).get('tools') or [] if isinstance(tool, dict)]


def _writes(observation):
    writes = (observation or {}).get('writes')
    return writes if isinstance(writes, dict) else None


def _path(tool):
    return tool.get('resolved') or tool.get('path') or tool.get('name')


def _mode_allows_everyone(tool):
    try:
        return int(tool.get('mode'), 8) & OTHERS_READ_EXECUTE == OTHERS_READ_EXECUTE
    except (TypeError, ValueError):
        return False


def _clause(name, failures, passed, remedy=None):
    failures = list(dict.fromkeys(failures))
    return {'id': name, 'status': 'failed' if failures else 'passed',
            'detail': '; '.join(failures) if failures else passed, 'remedy': remedy or REMEDIES.get(name, '')}


def _tool_failures(seen, caller_paths):
    """(failures, paths): each tool that a uid cannot read and run, with the path and the mode the probe saw."""
    failures, paths = [], []
    for uid, observation in seen:
        for tool in _tools(observation):
            if not tool.get('path'):
                known = caller_paths.get((tool.get('kind'), tool.get('name')))
                if known:
                    failures.append(f'{known} cannot be found by uid {uid}')
                    paths.append(known)
            elif not _mode_allows_everyone(tool):
                failures.append(f'{_path(tool)} has mode {tool.get("mode") or "unknown"}, which not every user can read '
                                f'and run (uid {uid})')
                paths.append(_path(tool))
            elif not tool.get('usable'):
                failures.append(f'{_path(tool)} (mode {tool.get("mode")}) cannot be read and run by uid {uid}')
                paths.append(_path(tool))
    return failures, list(dict.fromkeys(paths))


def evaluate(image, other=None):
    """Judge one probed image. `image` is the result of probe_image; `other` is the reply of a probe as another uid."""
    replies = [image.get('capabilities') or {}] + ([other] if other is not None else [])
    seen = [(reply.get('uid'), reply.get('image_contract') if isinstance(reply.get('image_contract'), dict) else None)
            for reply in replies]
    unobserved = any(observation is None for _, observation in seen)
    caller = seen[0][1]
    clauses = [_clause(name, [], text, remedy) for name, (text, remedy) in CHECKED_BEFORE_THE_PROBE.items()]
    miss = [UNOBSERVED] if unobserved else []

    on_path = {(tool.get('kind'), tool.get('name')): tool for tool in _tools(caller) if tool.get('path')}
    names = {name for kind, name in on_path if kind == 'baseline'}
    clauses.append(_clause('python3', miss or ([] if 'python3' in names else ['python3 is not on PATH']), 'python3 is on PATH'))
    wanted = BASELINE + (('chromium',) if any(tool.get('name') == 'chromium' for tool in _tools(caller)) else ())
    clauses.append(_clause('baseline-tools', miss or [f'{name} is not on PATH' for name in wanted if name not in names],
                           'node, npm, pi, git, bash and rg are on PATH'))

    caller_paths = {key: _path(tool) for key, tool in on_path.items()}
    failures, paths = _tool_failures(seen, caller_paths)
    remedy = REMEDIES['tools-any-uid'] + ''.join(f' chmod a+rx {untrusted.shell_quote(path)}.' for path in paths[:3])
    clauses.append(_clause('tools-any-uid', miss + failures, 'every tool is readable and executable by every user', remedy))

    failures = [f'a file could be created in {place} (uid {uid})'
                for uid, observation in seen if _writes(observation) is not None for place in READ_ONLY_PLACES
                if (_writes(observation).get(place) or {}).get('written') is True]
    clauses.append(_clause('read-only-root', miss + failures, f'no file can be created in {", ".join(READ_ONLY_PLACES)}'))

    failures = [f'no file could be created in {WRITABLE_PLACE} (uid {uid})'
                for uid, observation in seen if _writes(observation) is not None
                and (_writes(observation).get(WRITABLE_PLACE) or {}).get('written') is not True]
    clauses.append(_clause('writable-tmp', miss + failures, f'a file can be created in {WRITABLE_PLACE}'))

    user = image.get('default_user')
    return {'schema': SCHEMA, 'uids': [uid for uid, _ in seen], 'unobserved': unobserved,
            'default_user': {'value': user, 'root': default_user_is_root(user)} if user is not None else None,
            'clauses': clauses, 'violations': [clause['id'] for clause in clauses if clause['status'] == 'failed']}


def violation_message(document):
    """One sentence per failed clause: its name, what was seen (the path and the mode) and the remedy."""
    if document['unobserved']:
        return ('The image probe reported no observation for the image contract, so no clause could be judged. Run the '
                f'command again with the current skill; the probe helper is part of it. See {GUIDE}.')
    return ' '.join(f'Image contract clause {clause["id"]} failed: {clause["detail"]}. {clause["remedy"]}'
                    for clause in document['clauses'] if clause['status'] == 'failed') + f' See {GUIDE}.'
