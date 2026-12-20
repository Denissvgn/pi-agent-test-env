#!/usr/bin/env python3
"""Adopt a reviewed Pi release, and check what is derived from the reviewed releases.

`apply --intake DIR` takes the confirmed draft of tools/pi_release_intake.py and adds
the registry entry, the tool declarations, the fixture profile, the release list of
tool-budget.mjs and the frozen identity. It builds every result first, computes the
identities with the real modules in a staged copy, prints the diff and only then
writes; a failure leaves the tree as it was, and a second run changes nothing.
`apply` without an intake only rewrites the fixture profiles and the release list.

`check` builds the same results in memory and fails with one message when the
repository differs from them. Both are offline; neither needs Git, except for
`check --against REF`, which also compares the frozen identities with that commit.

The draft is data from the network side of the intake. Its names, versions and pins
are checked before they become a path or source text, and the source text is read back
as a literal before anything loads it. A field the draft marks unreviewed is refused.
"""
import argparse
import ast
import difflib
import json
import os
from pathlib import Path
import pprint
import re
import shutil
import signal
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_files import FileTransaction, read_exact  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
RUNTIME = 'skill/runtime'
REGISTRY = RUNTIME + '/release_contracts.py'
DECLARATIONS = RUNTIME + '/native_tool_contracts.py'
BUDGET = RUNTIME + '/tool-budget.mjs'
PROFILES = 'skill/assets/profiles/fixture-lookup'
IDENTITIES = 'tests/fixtures/reviewed-identities.json'
COMMAND = 'python3 tools/pi_release_adopt.py apply'
MAX_JSON = 32 << 20
MAX_DEPTH = 64
BUDGET_LIST = re.compile(r'(?m)^(// BEGIN REVIEWED PI RELEASES[^\n]*\n)(.*?)^(// END REVIEWED PI RELEASES)$', re.S)
BUDGET_USE = '!PI_RELEASES.includes(value.pi_release)'
PACKAGE_VERSION = re.compile(r'[0-9A-Za-z][0-9A-Za-z.+-]{0,63}')
PACKAGE_INTEGRITY = re.compile(r'sha512-[A-Za-z0-9+/]{1,128}={0,2}')

# Runs in its own interpreter, so it always measures the files it is pointed at.
MEASURE = '''
import hashlib, json, sys
sys.path[:0] = sys.argv[1:]
import application_runtime_contracts, native_tool_contracts, release_contracts, tool_budgets
sha256 = lambda raw: hashlib.sha256(raw).hexdigest()
facts = {}
for release in release_contracts.RELEASES:
    entry, tools = release_contracts.entry(release), native_tool_contracts.contract(release)['tools']
    for name, tool in tools.items():
        try:
            tool_budgets._tools([tool] + [tools['budget_status']] * (name != 'budget_status'))
        except ValueError:
            raise ValueError(f'the tool budget cannot check calls with the declaration of {name} in Pi {release}')
    facts[release] = {'fixture_profile': entry['fixture_profile'], 'tools': tools, 'line': {
        'release': release_contracts.identity(release)['sha256'],
        'native_tools': native_tool_contracts.identity(release)['sha256'],
        'application_runtime': application_runtime_contracts.identity(release)['sha256'],
        'entry': sha256(json.dumps(entry, sort_keys=True, separators=(',', ':')).encode()),
        'tool_schemas': {name: sha256(native_tool_contracts.canonical(tool['parameters']))
                         for name, tool in tools.items()}}}
print(json.dumps({'builtins': native_tool_contracts.BUILTINS, 'releases': facts}))
'''


class AdoptionError(Exception):
    """The release cannot be adopted as given; nothing was written."""


def printable(text):
    return ''.join(char if char.isprintable() else ascii(char)[1:-1] for char in str(text))


def same(one, other):
    """Equal as JSON values; Python alone would call True, 1 and 1.0 equal."""
    return json.dumps(one, sort_keys=True) == json.dumps(other, sort_keys=True)


def nested_deeper(value, depth):
    if type(value) not in (dict, list):
        return False
    return depth == 0 or any(nested_deeper(item, depth - 1) for item in (value.values() if type(value) is dict else value))


def parse_json(raw, name):
    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError('a name occurs twice in one object')
        return value

    def refuse(constant):
        raise ValueError(f'{constant} is not JSON')

    try:
        if len(raw) > MAX_JSON:
            raise ValueError('it is too large')
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique, parse_constant=refuse)
        if nested_deeper(value, MAX_DEPTH):
            raise RecursionError
    except RecursionError:
        raise AdoptionError(f'{name} is nested deeper than {MAX_DEPTH} levels') from None
    except ValueError as exc:
        raise AdoptionError(f'{name} is not usable JSON: {exc}') from None
    if not isinstance(value, dict):
        raise AdoptionError(f'{name} does not hold a JSON object')
    return value


def load_json(path):
    try:
        return parse_json(read_exact(path)[0], path.name)
    except OSError as exc:
        raise AdoptionError(f'Could not read {path}: {exc.strerror or exc}') from None


# Reading and extending the two Python tables

def _table(text, name):
    for node in ast.parse(text).body:
        if isinstance(node, ast.Assign) and [getattr(target, 'id', None) for target in node.targets] == [name]:
            if isinstance(node.value, ast.Dict):
                return node.value
    raise AdoptionError(f'The table {name} was not found')


def table_values(text, name):
    return ast.literal_eval(_table(text, name))


def table_names(text, name):
    return [ast.literal_eval(key) for key in _table(text, name).keys]


def append_item(text, name, key, value, source):
    """The module text with one more item at the end of a literal table; source must read back as value."""
    lines, node = text.split('\n'), _table(text, name)
    if lines[node.end_lineno - 1] != '}':
        raise AdoptionError(f'The table {name} does not end with a line of its own')
    before = ast.literal_eval(node)
    lines[node.end_lineno - 1:node.end_lineno - 1] = source.split('\n')
    result = '\n'.join(lines)
    if repr(table_values(result, name)) != repr({**before, key: value}):
        raise AdoptionError(f'The new item of {name} does not read back as the reviewed value')
    return result


def declaration_source(release, base, changed):
    if not changed:
        return f'    {release!r}: ({base!r}, {{}}),'
    lines = [f'    {release!r}: ({base!r}, {{']
    for name, tool in changed.items():
        label = f'        {name!r}: '
        body = pprint.pformat(tool, width=110 - len(label), sort_dicts=False).replace('\n', '\n' + ' ' * len(label))
        lines.append(label + body + ',')
    return '\n'.join(lines + ['    }),'])


# What the registry determines

def measure(root, overlay):
    """The identities and declarations of every reviewed release, computed by the real modules."""
    with tempfile.TemporaryDirectory(prefix='pi-adopt-') as temporary:
        for path in (root / RUNTIME).glob('*.py'):
            shutil.copyfile(path, Path(temporary) / path.name)
        for name in (REGISTRY, DECLARATIONS):
            if name in overlay:
                (Path(temporary) / Path(name).name).write_bytes(overlay[name])
        result = subprocess.run([sys.executable, '-I', '-B', '-c', MEASURE, temporary, str(root / 'skill/scripts')],
                                capture_output=True, text=True, encoding='utf-8', timeout=60)
    if result.returncode:
        reason = (result.stderr.strip().splitlines() or ['no reason given'])[-1]
        raise AdoptionError(f'The reviewed releases do not load: {printable(reason)}')
    return json.loads(result.stdout)


def frozen_lines(raw):
    lines = parse_json(raw, Path(IDENTITIES).name)
    if raw != render_json(lines):
        raise AdoptionError(f'{IDENTITIES} is not laid out as the adoption tool writes it')
    return lines


def render_json(value):
    return (json.dumps(value, indent=2, ensure_ascii=False) + '\n').encode('utf-8')


def append_only_problems(before, after):
    """How the later frozen lines break the rule that a line is only ever appended."""
    problems = [f'the frozen line of Pi {release} was ' + ('changed' if release in after else 'removed')
                for release, line in before.items() if not same(after.get(release), line)]
    if not problems and list(after)[:len(before)] != list(before):
        problems = ['the frozen lines were reordered']
    return problems


def derived_files(root, facts):
    """Every file the registry determines except the frozen lines, as {path: bytes}."""
    releases = facts['releases']
    first = next(iter(releases))
    source = f'{PROFILES}/{releases[first]["fixture_profile"]}'
    try:
        profile = parse_json(read_exact(root / source)[0], source)
        component, = profile['components']
        if component['pi_release'] != first:
            raise AdoptionError(f'{source} does not name Pi {first}')
        files = {}
        for release, fact in releases.items():
            component['pi_release'] = release
            files[f'{PROFILES}/{fact["fixture_profile"]}'] = render_json(profile)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise AdoptionError(f'{source}, the pattern of the other fixture profiles, is not usable: {exc}') from None
    text = read_exact(root / BUDGET)[0].decode('utf-8')
    if len(BUDGET_LIST.findall(text)) != 1 or text.count(BUDGET_USE) != 1:
        raise AdoptionError(f'{BUDGET} has lost the marked release list or the check that uses it')
    # Registry versions are digits and dots, so they need no escaping here.
    listed = ', '.join(f"'{release}'" for release in releases)
    files[BUDGET] = BUDGET_LIST.sub(lambda match: f'{match[1]}const PI_RELEASES = [{listed}];\n{match[3]}',
                                    text).encode('utf-8')
    return files


def current(root, name):
    path = root / name
    return read_exact(path)[0] if os.path.lexists(path) else None


def stale_files(root, files):
    return {name: raw for name, raw in files.items() if current(root, name) != raw}


# The confirmed draft

def confirmed_entry(directory, contracts, intake):
    """(release, base, entry, notes) of a draft that a reviewer confirmed and the intake supports."""
    report, draft = (load_json(directory / name) for name in ('intake.json', 'draft-contract.json'))
    try:
        return _confirmed_entry(report, draft, contracts, intake)
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError) as exc:
        raise AdoptionError('intake.json and draft-contract.json are not as the intake writes them: '
                            + printable(f'{type(exc).__name__} {exc}')) from None


def _confirmed_entry(report, draft, contracts, intake):
    if (draft['document_type'], draft['schema']) != ('pi_release_intake_draft', 2) \
            or (report['document_type'], report['schema']) != ('pi_release_intake', 1):
        raise AdoptionError('The directory does not hold the intake.json and draft-contract.json of one intake')
    release, base = draft['release'], draft['derived_from']
    for value in (release, base):
        if type(value) is not str or len(value) > 32 or not intake.VERSION.fullmatch(value):
            raise AdoptionError(f'{ascii(value)[:80]} is not an exact X.Y.Z release')
    if (report['target']['release'], report['base']['release']) != (release, base):
        raise AdoptionError('intake.json and draft-contract.json describe different releases')
    reviewed = contracts.entry(base)
    if report['base']['recorded_commit'] != reviewed['upstream_commit']:
        raise AdoptionError(f'The intake compared with another Pi {base} than the reviewed one; run it again')

    blocking = [printable(item['text']) for item in report['findings'] if item['severity'] == 'blocking']
    if blocking:
        raise AdoptionError('The intake has blocking findings, so it supports no adoption; resolve them and run it '
                            'again: ' + ' '.join(blocking))
    unreviewed, items = draft['unreviewed_fields'], draft['open_items']
    if any(type(value) is not list or any(type(item) is not str for item in value) for value in (unreviewed, items)):
        raise TypeError('unreviewed_fields and open_items must be lists of text')
    if unreviewed:
        raise AdoptionError('The draft still marks fields as unreviewed: ' + ', '.join(map(printable, unreviewed))
                            + '. Confirm or correct each one in registry_entry of draft-contract.json and take its '
                              'name out of unreviewed_fields')
    if items:
        raise AdoptionError('The draft still has open findings. Resolve each one and take it out of open_items in '
                            'draft-contract.json: ' + ' '.join(map(printable, items)))

    given = draft['registry_entry']
    if type(given) is not dict or set(given) != set(contracts.ENTRY_FIELDS):
        raise AdoptionError('registry_entry must state exactly ' + ', '.join(contracts.ENTRY_FIELDS))
    entry = {field: tuple(given[field]) if kind is tuple and type(given[field]) is list else given[field]
             for field, kind in contracts.ENTRY_FIELDS.items()}
    # The intake established these facts; a reviewer decides the other fields.
    facts = {'upstream_commit': report['target']['commit'], 'revision': 1,
             'fixture_profile': f'profile.pi-{release}.json', 'pi_schema': report['pi_schema']['target_pin']}
    if report['typebox']['status'] in ('unchanged', 'changed'):
        facts['typebox'] = report['typebox']['target']['lock']
    differing = [f'{field} (found {printable(json.dumps(value))})' for field, value in facts.items()
                 if not same(entry[field], value)]
    if differing:
        raise AdoptionError('registry_entry differs from what the intake found: ' + ', '.join(differing))
    # A draft from before this field existed names nothing as dropped.
    dropped_pins = draft.get('dropped_pins', {field: [] for field in intake.PIN_FIELDS})
    if type(dropped_pins) is not dict or set(dropped_pins) != set(intake.PIN_FIELDS) \
            or any(type(paths) is not list for paths in dropped_pins.values()):
        raise TypeError('dropped_pins must list paths for ' + ' and '.join(intake.PIN_FIELDS))
    notes, found = [], {item['path']: item['target_sha256'] for item in report['pinned_files']}
    for field in intake.PIN_FIELDS:
        pins = entry[field]
        gone = [path for path in pins if path in found and found[path] is None]
        if gone:
            raise AdoptionError(f'{field} pins files that Pi {release} does not have; take them out, name them in '
                                'dropped_pins and pin what replaced them: ' + ', '.join(map(printable, gone)))
        wrong = [path for path in pins if path in found and pins[path] != found[path]]
        if wrong:
            raise AdoptionError(f'{field} differs from what the intake found: ' + ', '.join(map(printable, wrong)))
        added, dropped = sorted(pins.keys() - found.keys()), sorted(reviewed[field].keys() - pins.keys())
        unnamed = [path for path in dropped if path not in dropped_pins[field]]
        if unnamed:
            raise AdoptionError(f'{field} drops files that Pi {base} pins: ' + ', '.join(unnamed) + '. Put them back, or '
                                f'name each one in dropped_pins.{field} of draft-contract.json when that is on purpose')
        kept = [path for path in dropped_pins[field] if path not in dropped]
        if kept:
            raise AdoptionError(f'dropped_pins.{field} names files that were not dropped: '
                                + ', '.join(map(printable, kept)))
        notes += [f'{field} pins {printable(path)}, which the intake did not fetch.' for path in added]
        notes += [f'{field} no longer pins {path}, dropped on purpose.' for path in dropped]
        # JSON sorted the paths; keep the order of the reviewed entries.
        order = [path for path in reviewed[field] if path in pins] + added
        entry[field] = {path: pins[path] for path in order}
    for field in contracts.PACKAGE_PIN_FIELDS:
        pin = entry[field]
        if pin is not None:
            if not PACKAGE_VERSION.fullmatch(pin['version']) or not PACKAGE_INTEGRITY.fullmatch(pin['integrity']):
                raise AdoptionError(f'{field} must state a plain version and a sha512 integrity')
            entry[field] = {'version': pin['version'], 'integrity': pin['integrity']}
    if any(not re.fullmatch('[a-z][a-z0-9-]{0,31}', level) for level in entry['reasoning_levels']):
        raise AdoptionError('reasoning_levels must be plain level names')
    if report['npm']['tarball_check'] != 'match':
        notes.append('The intake did not check the npm tarball (--skip-tarball).')
    return release, base, entry, notes


def dumped_tools(path, release, builtins):
    """The built-in declarations of a tools dump that was taken from this release."""
    dump = load_json(path)
    tools = dump.get('tools')
    if (dump.get('document_type'), dump.get('schema')) != ('pi_tools_dump', 1) or type(tools) is not list:
        raise AdoptionError(f'{path.name} is not a dump of tools/pi_tools_dump.py')
    if dump.get('pi_release') != release:
        raise AdoptionError(f'{path.name} was taken from Pi {printable(dump.get("pi_release"))}, not Pi {release}')
    if any(type(tool) is not dict or set(tool) != {'name', 'description', 'parameters'}
           or type(tool['name']) is not str or type(tool['description']) is not str
           or type(tool['parameters']) is not dict for tool in tools):
        raise AdoptionError(f'{path.name}: each tool must state its name, description and parameters')
    if sorted(tool['name'] for tool in tools) != sorted(builtins):
        raise AdoptionError(f'{path.name} must hold exactly the tools ' + ', '.join(builtins)
                            + '. A built-in tool that was added or retired needs a change of the runner first')
    return {tool['name']: {key: tool[key] for key in ('name', 'description', 'parameters')} for tool in tools}


# Commands

def plan(root, directory=None, dump=None):
    """({path: new bytes}, notes) of an adoption, or of a refresh without an intake; writes nothing."""
    overlay, notes, release = {}, [], None
    if directory is not None:
        import pi_release_intake as intake
        contracts = intake.release_contracts
        release, base, entry, notes = confirmed_entry(directory, contracts, intake)
        registry, declarations = (read_exact(root / name)[0].decode('utf-8') for name in (REGISTRY, DECLARATIONS))
        table = table_values(registry, '_REVIEWED')
        if release not in table:
            try:
                contracts.check_registry({**table, release: entry})
            except (ValueError, TypeError) as exc:
                raise AdoptionError(printable(exc)) from None
            overlay[REGISTRY] = append_item(registry, '_REVIEWED', release, entry,
                                            intake.entry_source(release, entry)).encode('utf-8')
        elif not same(table[release], entry):
            raise AdoptionError(f'Pi {release} is already reviewed with other values, and a reviewed entry never changes')
        if release not in table_names(declarations, '_RELEASE_TOOLS') + table_names(declarations, '_ADOPTED_TOOLS'):
            sources = intake.tool_source_changes(table[base], entry)
            if sources and dump is None:
                raise AdoptionError(f'The sources of the tool declarations changed since Pi {base} ('
                                    + ', '.join(sources) + '). Take a dump from an image of this release with '
                                    'python3 tools/pi_tools_dump.py --image IMAGE > FILE (needs Docker) and add '
                                    '--tools-dump FILE')

            def declare(changed):
                overlay[DECLARATIONS] = append_item(declarations, '_ADOPTED_TOOLS', release, (base, changed),
                                                    declaration_source(release, base, changed)).encode('utf-8')

            declare({})
            if dump is not None:
                facts = measure(root, overlay)
                tools = dumped_tools(dump, release, facts['builtins'])
                kept = facts['releases'][base]['tools']
                declare({name: tools[name] for name in facts['builtins'] if not same(tools[name], kept[name])})
    facts = measure(root, overlay)
    if directory is not None and dump is not None:
        declared = facts['releases'][release]['tools']
        tools = dumped_tools(dump, release, facts['builtins'])
        differing = [name for name in tools if not same(tools[name], declared[name])]
        if differing:
            raise AdoptionError(f'Pi {release} is already declared otherwise than the dump shows: ' + ', '.join(differing))
        reference = facts['releases'][base]['tools']
        changed = [name for name in tools if not same(tools[name], reference[name])]
        notes.append(f'The dump declares {", ".join(changed) or "no tool"} differently from Pi {base}.')

    lines = frozen_lines(read_exact(root / IDENTITIES)[0])
    measured = {name: fact['line'] for name, fact in facts['releases'].items()}
    changed = [name for name, line in lines.items() if not same(measured.get(name), line)]
    if changed:
        raise AdoptionError('The frozen identity does not match the reviewed contract of Pi ' + ', '.join(changed)
                            + '; python3 tools/pi_release_adopt.py check says what to undo')
    missing = [name for name in measured if name not in lines]
    if missing and missing != [release]:
        raise AdoptionError(f'Pi {", ".join(missing)} has no frozen identity; run {COMMAND} --intake DIR with its intake')
    overlay[IDENTITIES] = render_json({**lines, **{name: measured[name] for name in missing}})
    overlay.update(derived_files(root, facts))
    return stale_files(root, overlay), notes


def show(root, changes, notes):
    """The diff, after what a reader could not see in it."""
    for note in notes if changes else ():
        print('# ' + note)
    for name, raw in changes.items():
        old = current(root, name)
        sys.stdout.writelines(difflib.unified_diff(
            (old or b'').decode('utf-8').splitlines(keepends=True), raw.decode('utf-8').splitlines(keepends=True),
            '/dev/null' if old is None else 'a/' + name, 'b/' + name))
    sys.stdout.flush()


def apply(root, directory=None, dump=None):
    changes, notes = plan(root, directory, dump)
    show(root, changes, notes)
    with FileTransaction() as transaction:
        for name, raw in changes.items():
            transaction.write(root / name, raw)
    if not changes:
        print('Nothing to change.', file=sys.stderr)
    elif directory is not None:
        print(f'Changed {len(changes)} files. Next: write the PI-<release>.md reference and run '
              'python3 skill/scripts/export_skill.py --manifest-only.', file=sys.stderr)
    else:
        print(f'Changed {len(changes)} files. Next: python3 skill/scripts/export_skill.py --manifest-only.',
              file=sys.stderr)


def lines_at(root, ref):
    """The frozen lines at a commit of this checkout, or {} where that commit has no such file."""
    environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}

    def git(*argv):
        return subprocess.run(['git', '-C', str(root), *argv], capture_output=True, env=environment, timeout=60)

    try:
        top, commit = git('rev-parse', '--show-toplevel'), git('rev-parse', '--verify', '--end-of-options', ref + '^{commit}')
    except OSError as exc:
        raise AdoptionError(f'Git is not usable: {exc}') from None
    if top.returncode or Path(os.fsdecode(top.stdout).rstrip('\n')).resolve() != root.resolve():
        raise AdoptionError(f'{root} is not the top of a Git checkout')
    if commit.returncode:
        raise AdoptionError(f'This checkout has no commit {ref}')
    name = commit.stdout.decode().strip()
    listed = git('ls-tree', '--name-only', name, '--', IDENTITIES)
    if listed.returncode:
        raise AdoptionError(f'Git could not read {ref}')
    if not listed.stdout.strip():
        print(f'Note: {ref} has no {IDENTITIES}, so no frozen identity was compared with it.', file=sys.stderr)
        return {}
    shown = git('show', f'{name}:{IDENTITIES}')
    if shown.returncode:
        raise AdoptionError(f'Git could not read {IDENTITIES} at {ref}')
    return parse_json(shown.stdout, f'{IDENTITIES} at {ref}')


def check(root, against=None):
    """One message that says what differs and which command repairs it, or None."""
    restore = 'A reviewed release never changes: undo the edit that git diff -- skill tests/fixtures shows'
    try:
        facts = measure(root, {})
    except AdoptionError as exc:
        return f'{exc}. Undo the hand edit, or for a new release run: {COMMAND} --intake DIR'
    before = {} if against is None else lines_at(root, against)
    try:
        lines, files = frozen_lines(read_exact(root / IDENTITIES)[0]), derived_files(root, facts)
    except (AdoptionError, OSError) as exc:
        return f'{exc}. {restore}'
    measured = {name: fact['line'] for name, fact in facts['releases'].items()}
    problems = append_only_problems(before, lines)
    problems += [f'the frozen identity of Pi {name} does not match its reviewed contract'
                 for name, line in lines.items() if not same(measured.get(name), line)]
    if problems:
        return '; '.join(problems) + f'. {restore}'
    missing = [name for name in measured if name not in lines]
    stale = list(stale_files(root, files))
    if missing:
        return (f'Pi {", ".join(missing)} has no frozen identity' + ''.join(f'; {name} is out of date' for name in stale)
                + f'. Run: {COMMAND} --intake DIR')
    if list(measured) != list(lines):
        return f'{IDENTITIES} lists the releases in another order than the registry. {restore}'
    if stale:
        return ', '.join(stale) + (' is' if len(stale) == 1 else ' are') + f' missing or out of date. Run: {COMMAND}'
    return None


def parser():
    result = argparse.ArgumentParser(description='Adopt a reviewed Pi release, or check what is derived from the '
                                                 'reviewed releases. Offline; qualifies nothing.')
    commands = result.add_subparsers(dest='command', required=True)
    item = commands.add_parser('apply', help='add a confirmed release and everything derived from it')
    item.add_argument('--intake', type=Path, metavar='DIR',
                      help='directory of tools/pi_release_intake.py with the confirmed draft-contract.json; without it, '
                           'only the fixture profiles and the list in tool-budget.mjs are written again')
    item.add_argument('--tools-dump', type=Path, metavar='FILE',
                      help='output of tools/pi_tools_dump.py; required when the sources of the tool declarations changed')
    item = commands.add_parser('check', help='fail when a derived file differs from the reviewed releases')
    item.add_argument('--against', metavar='REF', help='also fail when a frozen identity of that Git commit was '
                                                       'changed or removed')
    return result


def main(argv=None, root=REPO):
    arguments = parser().parse_args(argv)
    if arguments.command == 'apply' and arguments.tools_dump is not None and arguments.intake is None:
        parser().error('--tools-dump needs --intake')
    try:
        if arguments.command == 'apply':
            apply(root, arguments.intake, arguments.tools_dump)
            return 0
        message = check(root, arguments.against)
    except (AdoptionError, OSError, ValueError, subprocess.SubprocessError) as exc:
        message = str(exc)
    if message:
        print(f'pi_release_adopt: {message}', file=sys.stderr)
        return 1
    print('The fixture profiles, the tool-budget.mjs list and the frozen identities match the reviewed releases.')
    return 0


if __name__ == '__main__':
    # As an exception, SIGTERM lets a started write be undone.
    signal.signal(signal.SIGTERM, lambda *unused: sys.exit(143))
    sys.exit(main())
