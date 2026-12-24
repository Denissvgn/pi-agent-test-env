#!/usr/bin/env python3
"""Print the built-in tool declarations of the Pi release in a local image. Needs Docker.

Starts Pi once in a container without a network, with the command line and settings the
runner uses. A small extension writes what getAllTools() returns and ends Pi before any
model request. The JSON on stdout is the input of
`tools/pi_release_adopt.py apply --tools-dump`.

The image needs no reviewed release; build it from skill/docker/Dockerfile. This
describes one image. It does not review, admit or qualify the release.

The tests use a fake docker and a stand-in for Pi. The first dump of a real image, Pi
1.11.0, agreed with the upstream sources; compare each new one with them too.
"""
import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import uuid

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / 'skill' / 'runtime'))
import native_tool_contracts  # noqa: E402
import pi_contract  # noqa: E402
import release_contracts  # noqa: E402

MAX_DUMP = 1 << 20
EXTENSION = '''import fs from 'node:fs';
export default function (pi) {
  pi.on('before_agent_start', () => {
    const tools = pi.getAllTools().map(tool => ({name: tool.name, description: tool.description,
      parameters: JSON.parse(JSON.stringify(tool.parameters))}));
    fs.writeFileSync('/work/tools.json', JSON.stringify(tools), {flag: 'wx'});
    process.exit(0);
  });
}
'''


class DumpError(Exception):
    """The image did not give its tool declarations."""


def docker(*argv, name=None, text='', timeout=60):
    finished = False
    try:
        result = subprocess.run(['docker', *argv], input=text, capture_output=True, text=True, encoding='utf-8',
                                errors='replace', timeout=timeout)
        finished = True
    except FileNotFoundError:
        raise DumpError('docker was not found on PATH') from None
    except subprocess.TimeoutExpired:
        raise DumpError(f'docker {argv[0]} did not finish within {timeout} seconds') from None
    finally:
        # A timed-out or interrupted client must not leave the container running.
        if name and not finished:
            subprocess.run(['docker', 'rm', '-f', name], capture_output=True, timeout=60)
    if result.returncode:
        reason = (result.stderr.strip() or 'no reason given')[-2000:]
        raise DumpError(f'docker {argv[0]} failed with exit code {result.returncode}: {reason}')
    return result.stdout


def start(image, *options, arguments, text='', timeout):
    name = 'pi-tools-dump-' + uuid.uuid4().hex[:12]
    return docker('run', '--rm', '--init', '-i', '--name', name, '--network', 'none', '--read-only',
                  '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--security-opt=seccomp=builtin',
                  '--user', f'{os.getuid()}:{os.getgid()}', '--memory', '2g', '--pids-limit', '512',
                  '--tmpfs', '/tmp:rw,nosuid,nodev,size=256m,mode=1777', *options, '--entrypoint', 'pi', image,
                  *arguments, name=name, text=text, timeout=timeout)


def arguments_for(release):
    """Pi's arguments and its two configuration files, as the runner writes them for a reviewed release."""
    model = {'model': 'tools-dump', 'base_url': 'http://127.0.0.1:9/v1', 'context_window': 32768, 'max_tokens': 1024}
    models, settings, thinking, _ = pi_contract.model_configuration(model, release)
    return (['--provider', 'local-lab', '--model', model['model'], '--mode', 'json', '--print', '--offline',
             '-e', '/work/dump.mjs', '--no-extensions', '--no-skills', '--no-prompt-templates', '--no-context-files',
             '--no-themes', '--no-approve', '--session-dir', '/work/sessions',
             '--tools', ','.join(native_tool_contracts.BUILTINS),
             *release_contracts.contract(release)['extra_cli_flags'], *thinking, '--session-id', str(uuid.uuid4())],
            {'models.json': models, 'settings.json': settings})


def dump(image, timeout=120):
    identity = docker('image', 'inspect', '--format', '{{.Id}}', '--', image).strip()
    if not re.fullmatch('sha256:[0-9a-f]{64}', identity):
        raise DumpError(f'{image} is not one local image')
    release = start(identity, arguments=['--version'], timeout=timeout).strip()
    if not re.fullmatch(r'[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}', release):
        raise DumpError(f'pi --version did not print an exact release: {release[:200]!r}')
    arguments, configuration = arguments_for(release_contracts.RELEASES[-1])
    with tempfile.TemporaryDirectory(prefix='pi-tools-dump-') as temporary:
        work = Path(temporary).resolve()
        for name in ('agent', 'home', 'sessions'):
            (work / name).mkdir()
        (work / 'dump.mjs').write_text(EXTENSION, encoding='utf-8')
        for name, value in configuration.items():
            (work / 'agent' / name).write_text(json.dumps(value), encoding='utf-8')
        start(identity, '--mount', f'type=bind,src={work},dst=/work', '--workdir', '/work',
              '--env', 'HOME=/work/home', '--env', 'PI_CODING_AGENT_DIR=/work/agent', '--env', 'PI_OFFLINE=1',
              '--env', 'PI_LAB_API_KEY=unused', arguments=arguments, text='List your tools.', timeout=timeout)
        found = work / 'tools.json'
        if found.is_symlink() or not found.is_file() or found.stat().st_size > MAX_DUMP:
            raise DumpError('Pi ended without writing its tool declarations')
        try:
            tools = json.loads(found.read_text(encoding='utf-8'))
        except (ValueError, RecursionError):
            raise DumpError('Pi wrote unreadable tool declarations') from None
    return {'schema': 1, 'document_type': 'pi_tools_dump', 'image_id': identity, 'pi_release': release, 'tools': tools}


def main(argv=None):
    parser = argparse.ArgumentParser(description='Print the built-in tool declarations of the Pi release in a local '
                                                 'image as JSON. Needs Docker; uses no network and no model.')
    parser.add_argument('--image', required=True, help='local image that carries the Pi release')
    arguments = parser.parse_args(argv)
    try:
        text = json.dumps(dump(arguments.image), indent=2, ensure_ascii=False)
    except RecursionError:
        print('pi_tools_dump: Pi wrote tool declarations that are nested too deeply', file=sys.stderr)
        return 1
    except (DumpError, OSError, subprocess.SubprocessError) as exc:
        print(f'pi_tools_dump: {exc}', file=sys.stderr)
        return 1
    print(text)
    return 0


if __name__ == '__main__':
    # As an exception, SIGTERM lets the container be removed.
    signal.signal(signal.SIGTERM, lambda *unused: sys.exit(143))
    sys.exit(main())
