#!/usr/bin/env python3
"""Count what a campaign's retained evidence shows. Reads only; never writes.

Campaigns: every manifest.json beside an integrity.json that carries a
qualification_id is a campaign root under the given root. When there is more
than one, every number is the sum over all of them; they are listed under
campaign_manifests.

Runs are read from their directories: the result, identity and stage records
(result.json, identity.json, stages/*/descriptor.json) and the segment records
(stages/*/segments/*.json). Gateway receipts (gateway-receipt.json) are found
anywhere under the root. Every file is read through a link-free walk.

A run is recognised by the identities it declares: its directory name, the
run_id that its result, identity, stage and segment records declare (each a
UUID), and the inodes of its result. A directory that shares an identity with a
run already counted is a copy. A copy with the same numbers is listed under
run_duplicates and not counted again; a copy whose numbers differ from its
original is an error. A directory under another name that declares a different
run_id is counted and listed under runs_renamed. A directory that declares no
run_id at all is counted and listed under runs_without_identity, because a copy
of it cannot be recognised. Declared identities that disagree inside one
directory are an error, and that directory is recognised by its name alone. A
receipt is recognised by its launch_id and its file; a copy with the same counts
is listed under gateway.duplicates and a copy with other counts is an error.

Errors name the path and the reason, and make the exit status 1; nothing is
counted as zero in silence. A record that cannot be read, a field of the wrong
type, a link where a record should be, a directory that cannot be listed, run
identities that disagree inside one directory, and a copy whose numbers differ
are all errors. A segment record without an evidence field is not an error: the
runner wrote no analysis for it, which happens when a crash or an abort ended
its stage first. Those records are listed under segments_without_evidence, with
their kind.

Numbers, as the runner recorded them:

  tool_calls       Completed tool calls per tool. ok: Pi reported no error for the
                   call. error: Pi reported an error for it.
  provider_retries Provider retries that Pi started, summed over analysed segments
                   (evidence.provider_retries.attempts).
  repeated_calls   longest_run: the longest run of identical consecutive tool
                   calls that the loop guard saw in one analysed segment (same tool,
                   arguments, result text and error flag). limit: the run length
                   above which the worker stops a stage. segments_analysed: segment
                   records that carry an evidence field.
  gateway          Gateway receipts read: receipts (distinct launches),
                   forwarded_requests and completed_requests (the gateway's own
                   counts for each launch, summed), and duplicates.
  segments_by_kind Every readable segment record, by the kind of its stage
                   descriptor; a descriptor without a kind counts as unknown and a
                   kind that is not a non-empty string is an error.
  segments_without_evidence  Segment records with no evidence field, by kind, with
                   their paths.

Exit status: 0 when every record that exists was read and no copy differs from
its original, 1 when any record, link, directory, receipt or copy was refused
(named under errors), 2 for a bad command line.
"""
import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SKILL = REPO / 'skill'
sys.path[:0] = [str(HERE), str(SKILL / 'scripts'), str(SKILL / 'runtime')]
import campaign_runs
import stage_control as controls
from tool_repetition import REPEATED_TOOL_CALL_LIMIT

LOOP_GUARD_LIMIT = REPEATED_TOOL_CALL_LIMIT
RECEIPT = 'gateway-receipt.json'


def read_record(path):
    try:
        value = json.loads(Path(path).read_bytes())
    except RecursionError:
        raise ValueError('unreadable record: nested too deeply') from None
    except (OSError, ValueError) as exc:
        raise ValueError('unreadable record: ' + type(exc).__name__) from None
    if type(value) is not dict:
        raise ValueError('record is not an object')
    return value


def count(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(name + ' is missing or not a count')
    return value


def text_field(value, name):
    if type(value) is not str or not value:
        raise ValueError(name + ' is not a non-empty string')
    return value


def new_totals():
    return {'tool_calls': {}, 'provider_retries': 0, 'longest_run': 0, 'segments_analysed': 0,
            'segments_by_kind': {}, 'segments_without_evidence': [], 'unsealed_runs': 0}


def run_directories(root, errors):
    """Every canonical run under root, found without following any link and without entering a run; and the manifest files seen."""
    runs, aliases, manifests = [], 0, []
    stack = [Path(root)]
    while stack:
        folder = stack.pop()
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError as exc:
            errors.append({'path': str(folder), 'reason': 'directory cannot be listed: ' + type(exc).__name__})
            continue
        for entry in entries:
            path = Path(entry.path)
            if entry.is_symlink():
                errors.append({'path': str(path), 'reason': 'link refused'})
                continue
            if entry.is_file(follow_symlinks=False) and entry.name == 'manifest.json':
                manifests.append(path)
                continue
            if not entry.is_dir(follow_symlinks=False):
                continue
            if entry.name == 'runs':
                try:
                    found = campaign_runs.canonical_runs(path)
                except RuntimeError as exc:
                    errors.append({'path': str(path), 'reason': str(exc)})
                    continue
                except OSError as exc:
                    errors.append({'path': str(path), 'reason': 'directory cannot be listed: ' + type(exc).__name__})
                    continue
                aliases += int((path / 'latest').is_symlink())
                runs.extend(found)
            else:
                stack.append(path)
    return runs, aliases, manifests


def campaign_manifests(manifests, errors):
    """Campaign roots among the manifest files: a manifest with a qualification_id beside its integrity record."""
    found = []
    for path in sorted(manifests):
        if not (path.parent / 'integrity.json').is_file():
            continue
        try:
            body = read_record(path)
        except (OSError, ValueError) as exc:
            errors.append({'path': str(path), 'reason': str(exc)})
            continue
        if isinstance(body.get('qualification_id'), str):
            found.append(str(path))
    return found


def fingerprint(scratch):
    """What a run contributes to the numbers, without where it was found; a copy must match its original."""
    without = {}
    for entry in scratch['segments_without_evidence']:without[entry['kind']] = without.get(entry['kind'], 0) + 1
    return json.dumps({'tool_calls': scratch['tool_calls'], 'provider_retries': scratch['provider_retries'],
                       'longest_run': scratch['longest_run'], 'segments_analysed': scratch['segments_analysed'],
                       'segments_by_kind': scratch['segments_by_kind'], 'without_evidence': without}, sort_keys=True)


def list_dir(folder, errors):
    try:
        return sorted(folder.iterdir())
    except OSError as exc:
        errors.append({'path': str(folder), 'reason': 'directory cannot be listed: ' + type(exc).__name__})
        return None


def segment_numbers(evidence):
    """Validated counts of one analysed segment: tool outcomes, retries and the longest identical run."""
    if type(evidence) is not dict:
        raise ValueError('evidence is present but is not an object')
    successful = evidence.get('successful_tools', {})
    if type(successful) is not dict:
        raise ValueError('successful_tools is not an object of tool counts')
    failed = evidence.get('failed_tools', [])
    if type(failed) is not list or any(type(tool) is not str or not tool for tool in failed):
        raise ValueError('failed_tools is not a list of tool names')
    calls = {}
    for tool, ok in successful.items():
        calls.setdefault(tool, {'ok': 0, 'error': 0})['ok'] += count(ok, 'successful_tools.' + tool)
    for tool in failed:
        calls.setdefault(tool, {'ok': 0, 'error': 0})['error'] += 1
    retries_block = evidence.get('provider_retries')
    if type(retries_block) is not dict:
        raise ValueError('provider_retries is missing or not an object')
    retries = count(retries_block.get('attempts'), 'provider_retries.attempts')
    repetition = evidence.get('tool_repetition')
    if type(repetition) is not dict:
        raise ValueError('tool_repetition is missing or not an object')
    longest = count(repetition.get('longest_identical_run'), 'tool_repetition.longest_identical_run')
    return calls, retries, longest


def declare(identity, value, path, errors):
    """Add a run_id that a record declares; a value that is not a run identifier is named."""
    if value is None:
        return
    if not controls.valid_id(value):
        errors.append({'path': str(path), 'reason': 'run_id is not a run identifier'})
        return
    identity['ids'].add(value)


def read_stage(stage, identity, errors, totals):
    """Read one stage's descriptor and segment records into totals."""
    if stage.is_symlink():
        errors.append({'path': str(stage), 'reason': 'link refused'})
        return
    if not stage.is_dir():
        return
    kind = 'unknown'
    descriptor = stage / 'descriptor.json'
    try:
        body = read_record(descriptor)
        declare(identity, body.get('run_id'), descriptor, errors)
        if body.get('kind') is not None:
            kind = text_field(body['kind'], 'descriptor kind')
    except (OSError, ValueError) as exc:
        errors.append({'path': str(descriptor), 'reason': str(exc)})
    segments = stage / 'segments'
    if segments.is_symlink():
        errors.append({'path': str(segments), 'reason': 'link refused'})
        return
    if not segments.is_dir():
        return
    for record in list_dir(segments, errors) or []:
        if record.is_symlink():
            errors.append({'path': str(record), 'reason': 'link refused'})
            continue
        if record.suffix != '.json':
            continue
        if not record.is_file():
            errors.append({'path': str(record), 'reason': 'not a regular file'})
            continue
        try:
            body = read_record(record)
        except (OSError, ValueError) as exc:
            errors.append({'path': str(record), 'reason': str(exc)})
            continue
        declare(identity, body.get('run_id'), record, errors)
        totals['segments_by_kind'][kind] = totals['segments_by_kind'].get(kind, 0) + 1
        if 'evidence' not in body:
            totals['segments_without_evidence'].append({'path': str(record), 'kind': kind})
            continue
        try:
            calls, retries, longest = segment_numbers(body['evidence'])
        except ValueError as exc:
            errors.append({'path': str(record), 'reason': str(exc)})
            continue
        for tool, outcome in calls.items():
            merged = totals['tool_calls'].setdefault(tool, {'ok': 0, 'error': 0})
            merged['ok'] += outcome['ok'];merged['error'] += outcome['error']
        totals['provider_retries'] += retries
        totals['longest_run'] = max(totals['longest_run'], longest)
        totals['segments_analysed'] += 1


def read_run(run, errors, totals):
    """Add one run's records to totals and return the identities it declares; refused records are named in errors."""
    identity = {'name': run.name, 'ids': set(), 'inodes': set(), 'path': str(run)}
    for record in (run / 'result.json', run / 'identity.json'):
        try:
            if record.is_symlink():
                errors.append({'path': str(record), 'reason': 'link refused'})
                continue
            if not record.exists():
                if record.name == 'result.json':
                    totals['unsealed_runs'] += 1
                continue
            body = read_record(record)
            declare(identity, body.get('run_id'), record, errors)
            if record.name == 'result.json':
                stat = record.stat()
                identity['inodes'].add((stat.st_dev, stat.st_ino))
        except (OSError, ValueError) as exc:
            errors.append({'path': str(record), 'reason': str(exc)})
    stages = run / 'stages'
    try:
        if stages.is_symlink():
            errors.append({'path': str(stages), 'reason': 'link refused'})
        elif stages.is_dir():
            for stage in list_dir(stages, errors) or []:
                read_stage(stage, identity, errors, totals)
    except OSError as exc:
        errors.append({'path': str(stages), 'reason': 'directory cannot be listed: ' + type(exc).__name__})
    if len(identity['ids']) > 1:
        errors.append({'path': str(run), 'reason': 'run identities disagree inside this directory: ' + ', '.join(sorted(identity['ids']))})
    return identity


def gateway_receipts(root, errors):
    """Every gateway receipt under root, each counted once by launch_id and by file."""
    paths = []
    stack = [Path(root)]
    while stack:
        folder = stack.pop()
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError as exc:
            errors.append({'path': str(folder), 'reason': 'directory cannot be listed: ' + type(exc).__name__})
            continue
        for entry in entries:
            path = Path(entry.path)
            if entry.is_symlink():
                if entry.name == RECEIPT:errors.append({'path': str(path), 'reason': 'link refused'})
                continue
            if entry.is_dir(follow_symlinks=False):stack.append(path)
            elif entry.name == RECEIPT:paths.append(path)
    receipts, duplicates, by_launch, by_inode = [], [], {}, {}
    for path in sorted(paths):
        try:
            body = read_record(path)
            observed = body.get('observed')
            if type(observed) is not dict:raise ValueError('receipt has no observed object')
            launch = text_field(observed.get('launch_id'), 'observed.launch_id')
            forwarded = count(observed.get('forwarded_requests'), 'observed.forwarded_requests')
            completed = count(observed.get('completed_requests'), 'observed.completed_requests')
            stat = path.stat()
        except (OSError, ValueError) as exc:
            errors.append({'path': str(path), 'reason': str(exc)})
            continue
        inode = (stat.st_dev, stat.st_ino)
        if inode in by_inode:
            duplicates.append({'path': str(path), 'of': by_inode[inode]});continue
        if launch in by_launch:
            first = by_launch[launch]
            if first['numbers'] == (forwarded, completed):
                duplicates.append({'path': str(path), 'of': first['path']});continue
            errors.append({'path': str(path), 'reason': 'receipt for the same launch has different counts than ' + first['path']})
            continue
        by_launch[launch] = {'path': str(path), 'numbers': (forwarded, completed)}
        by_inode[inode] = str(path)
        receipts.append((forwarded, completed))
    return {'receipts': len(receipts), 'forwarded_requests': sum(f for f, _ in receipts),
            'completed_requests': sum(c for _, c in receipts), 'duplicates': duplicates}


def collect(root):
    """Every number of the campaign under root, read without writing; errors are named."""
    root = Path(root)
    errors = []
    runs, aliases, manifests = run_directories(root, errors)
    runs = sorted(runs)
    totals = new_totals()
    seen, counted, duplicates, renamed, without_identity, fingerprints = {}, [], [], [], [], {}
    for run in runs:
        # A run is read into its own counters first, so a copy adds nothing.
        scratch = new_totals()
        identity = read_run(run, errors, scratch)
        # Declared identities that disagree inside one directory are named, and do not identify it as another run.
        declared = identity['ids'] if len(identity['ids']) == 1 else set()
        keys = {('name', identity['name'])} | {('run_id', value) for value in declared} | {('inode', value) for value in identity['inodes']}
        hit = next((seen[key] for key in sorted(keys, key=repr) if key in seen), None)
        if hit is not None:
            if fingerprint(scratch) == fingerprints[hit]:duplicates.append({'path': str(run), 'of': hit})
            else:errors.append({'path': str(run), 'reason': 'copy of ' + hit + ' with different counts'})
            continue
        for key in keys:seen[key] = str(run)
        fingerprints[str(run)] = fingerprint(scratch)
        if not identity['ids']:without_identity.append(str(run))
        elif identity['ids'] != {identity['name']}:renamed.append(str(run))
        counted.append(run)
        for tool, outcome in scratch['tool_calls'].items():
            merged = totals['tool_calls'].setdefault(tool, {'ok': 0, 'error': 0})
            merged['ok'] += outcome['ok'];merged['error'] += outcome['error']
        totals['provider_retries'] += scratch['provider_retries']
        totals['longest_run'] = max(totals['longest_run'], scratch['longest_run'])
        totals['segments_analysed'] += scratch['segments_analysed']
        totals['unsealed_runs'] += scratch['unsealed_runs']
        totals['segments_without_evidence'] += scratch['segments_without_evidence']
        for kind, number in scratch['segments_by_kind'].items():
            totals['segments_by_kind'][kind] = totals['segments_by_kind'].get(kind, 0) + number
    campaigns = campaign_manifests(manifests, errors)
    gateway = gateway_receipts(root, errors)
    missing = sorted(totals['segments_without_evidence'], key=lambda e: e['path'])
    by_kind = {}
    for entry in missing:by_kind[entry['kind']] = by_kind.get(entry['kind'], 0) + 1
    return {'schema': 1, 'runs_counted': len(counted), 'unsealed_runs': totals['unsealed_runs'],
            'latest_aliases_skipped': aliases, 'run_duplicates': duplicates, 'runs_renamed': sorted(renamed),
            'runs_without_identity': sorted(without_identity), 'campaign_manifests': campaigns,
            'tool_calls': dict(sorted(totals['tool_calls'].items())),
            'provider_retries': totals['provider_retries'],
            'repeated_calls': {'longest_run': totals['longest_run'], 'limit': LOOP_GUARD_LIMIT,
                               'segments_analysed': totals['segments_analysed']},
            'gateway': gateway,
            'segments_by_kind': dict(sorted(totals['segments_by_kind'].items())),
            'segments_without_evidence': {'count': len(missing), 'by_kind': dict(sorted(by_kind.items())),
                                          'paths': [e['path'] for e in missing]},
            'errors': errors}


def text(report):
    lines = [f"runs counted: {report['runs_counted']}  unsealed: {report['unsealed_runs']}  latest aliases skipped: {report['latest_aliases_skipped']}  copies of runs: {len(report['run_duplicates'])}"]
    lines.append(f"campaigns under the root: {len(report['campaign_manifests'])}" + (' (every number below is the sum over all of them)' if len(report['campaign_manifests']) > 1 else ''))
    lines += [f"  {path}" for path in report['campaign_manifests']]
    lines += [f"run without identity (copies cannot be recognised): {path}" for path in report['runs_without_identity']]
    lines.append('tool calls (ok / error):')
    lines += [f"  {tool}: {c['ok']} / {c['error']}" for tool, c in report['tool_calls'].items()] or ['  none']
    lines.append(f"provider retries: {report['provider_retries']}")
    r = report['repeated_calls']
    lines.append(f"repeated calls: longest run {r['longest_run']} (limit {r['limit']}), segments analysed {r['segments_analysed']}")
    g = report['gateway']
    lines.append(f"gateway: {g['receipts']} receipts, forwarded {g['forwarded_requests']}, completed {g['completed_requests']}, duplicates {len(g['duplicates'])}")
    lines.append('segments by kind:')
    lines += [f"  {kind}: {n}" for kind, n in report['segments_by_kind'].items()] or ['  none']
    m = report['segments_without_evidence']
    lines.append(f"segments without evidence (not analysed): {m['count']}")
    lines += [f"  {kind}: {n}" for kind, n in m['by_kind'].items()]
    for error in report['errors']:lines.append(f"ERROR {error['path']}: {error['reason']}")
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', required=True, help='Campaign root to read; never written')
    parser.add_argument('--format', choices=('text', 'json'), default='text')
    args = parser.parse_args(argv)
    if not Path(args.root).is_dir() or Path(args.root).is_symlink():
        parser.error('--root must be a directory that is not a link')
    report = collect(args.root)
    print(json.dumps(report, indent=2) if args.format == 'json' else text(report))
    return 1 if report['errors'] else 0


if __name__ == '__main__':
    sys.exit(main())
