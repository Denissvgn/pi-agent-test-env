#!/usr/bin/env python3
"""Count what a campaign's retained evidence shows. Reads only; never writes.

Runs are read from their sealed-attempt directories: segment records under
stages/*/segments/*.json and stage descriptors under stages/*/descriptor.json.
Gateway receipts (gateway-receipt.json) are found anywhere under the root. Every
file is read through a link-free walk, a run is counted once whatever links or
copies reach it, and a receipt is counted once by its launch_id and by its file.
A record that cannot be read, or whose evidence is present but malformed, is
named under errors and makes the exit status 1; it is never counted as zero.

A segment record without an evidence field is not an error: the runner wrote no
analysis for it, which happens when a crash or an abort ended its stage first.
Those records are listed under segments_without_evidence, with their kind.

Numbers, as the runner recorded them:

  tool_calls       Completed tool calls per tool. ok: Pi reported no error for the
                   call. error: Pi reported an error for it.
  provider_retries Provider retries that Pi started, summed over analysed segments
                   (evidence.provider_retries.attempts).
  repeated_calls   longest_run: the longest run of identical consecutive tool
                   calls seen by the loop guard in any one analysed segment (same
                   tool, arguments, result text and error flag). limit: the run
                   length above which the worker stops a stage. segments_analysed:
                   segment records that carry an evidence field.
  gateway          Gateway receipts read: receipts (distinct launches),
                   forwarded_requests and completed_requests (the gateway's own
                   counts for each launch, summed), and duplicates (copies of a
                   receipt already counted, by path).
  segments_by_kind Every segment record, by the kind of its stage descriptor.
  segments_without_evidence  Segment records with no evidence field, by kind, with
                   their paths.

Exit status: 0 when every record that exists was read, 1 when any record, link or
receipt was refused (named under errors), 2 for a bad command line.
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

LOOP_GUARD_LIMIT = 5
RECEIPT = 'gateway-receipt.json'


def read_record(path):
    try:
        value = json.loads(Path(path).read_bytes())
    except (OSError, ValueError) as exc:
        raise ValueError('unreadable record: ' + type(exc).__name__) from None
    if type(value) is not dict:
        raise ValueError('record is not an object')
    return value


def count(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(name + ' is missing or not a count')
    return value


def new_totals():
    return {'tool_calls': {}, 'provider_retries': 0, 'longest_run': 0, 'segments_analysed': 0,
            'segments_by_kind': {}, 'segments_without_evidence': [], 'unsealed_runs': 0}


def run_directories(root, errors):
    """Every canonical run under root, found without following any link and without entering a run."""
    runs, aliases = [], 0
    stack = [Path(root)]
    while stack:
        folder = stack.pop()
        for entry in sorted(os.scandir(folder), key=lambda e: e.name):
            path = Path(entry.path)
            if entry.is_symlink():
                errors.append({'path': str(path), 'reason': 'link refused'})
                continue
            if not entry.is_dir(follow_symlinks=False):
                continue
            if entry.name == 'runs':
                try:
                    found = campaign_runs.canonical_runs(path)
                except RuntimeError as exc:
                    errors.append({'path': str(path), 'reason': str(exc)})
                    continue
                aliases += int((path / 'latest').is_symlink())
                runs.extend(found)
            else:
                stack.append(path)
    return runs, aliases


def read_run(run, errors, totals):
    """Add one run's records to totals; every refused record is named in errors."""
    identity = {'name': run.name}
    result = run / 'result.json'
    if result.is_symlink():
        errors.append({'path': str(result), 'reason': 'link refused'})
    elif result.exists():
        try:
            identity['run_id'] = read_record(result).get('run_id')
            identity['inode'] = (result.stat().st_dev, result.stat().st_ino)
        except (OSError, ValueError) as exc:
            errors.append({'path': str(result), 'reason': str(exc)})
    else:
        totals['unsealed_runs'] += 1
    stages = run / 'stages'
    if stages.is_symlink():
        errors.append({'path': str(stages), 'reason': 'link refused'})
        return identity
    if not stages.is_dir():
        return identity
    for stage in sorted(stages.iterdir()):
        if stage.is_symlink() or not stage.is_dir():
            if stage.is_symlink():errors.append({'path': str(stage), 'reason': 'link refused'})
            continue
        kind = 'unknown'
        descriptor = stage / 'descriptor.json'
        try:
            kind = read_record(descriptor).get('kind') or 'unknown'
        except ValueError as exc:
            errors.append({'path': str(descriptor), 'reason': str(exc)})
        segments = stage / 'segments'
        if segments.is_symlink():
            errors.append({'path': str(segments), 'reason': 'link refused'})
            continue
        if not segments.is_dir():
            continue
        for record in sorted(segments.iterdir()):
            if record.is_symlink():
                errors.append({'path': str(record), 'reason': 'link refused'})
                continue
            if record.suffix != '.json' or not record.is_file():
                continue
            try:
                body = read_record(record)
            except ValueError as exc:
                errors.append({'path': str(record), 'reason': str(exc)})
                continue
            totals['segments_by_kind'][kind] = totals['segments_by_kind'].get(kind, 0) + 1
            if 'evidence' not in body:
                totals['segments_without_evidence'].append({'path': str(record), 'kind': kind})
                continue
            try:
                evidence = body['evidence']
                if type(evidence) is not dict:raise ValueError('evidence is present but is not an object')
                calls = {}
                for tool, ok in evidence.get('successful_tools', {}).items():
                    calls.setdefault(tool, {'ok': 0, 'error': 0})['ok'] += count(ok, 'successful_tools')
                for tool in evidence.get('failed_tools', []):
                    if type(tool) is not str:raise ValueError('failed_tools entry is not a tool name')
                    calls.setdefault(tool, {'ok': 0, 'error': 0})['error'] += 1
                retries = count((evidence.get('provider_retries') or {}).get('attempts'), 'provider_retries.attempts')
                longest = count((evidence.get('tool_repetition') or {}).get('longest_identical_run'), 'tool_repetition.longest_identical_run')
            except ValueError as exc:
                errors.append({'path': str(record), 'reason': str(exc)})
                continue
            for tool, outcome in calls.items():
                merged = totals['tool_calls'].setdefault(tool, {'ok': 0, 'error': 0})
                merged['ok'] += outcome['ok'];merged['error'] += outcome['error']
            totals['provider_retries'] += retries
            totals['longest_run'] = max(totals['longest_run'], longest)
            totals['segments_analysed'] += 1
    return identity


def gateway_receipts(root, errors):
    """Every gateway receipt under root, each counted once by launch_id and by file."""
    paths = []
    stack = [Path(root)]
    while stack:
        folder = stack.pop()
        for entry in sorted(os.scandir(folder), key=lambda e: e.name):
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
            launch = observed.get('launch_id')
            if type(launch) is not str or not launch:raise ValueError('receipt observed.launch_id is missing')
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
    runs, aliases = run_directories(root, errors)
    totals = new_totals()
    seen_names, seen_ids, seen_inodes = {}, {}, {}
    counted = []
    for run in runs:
        # A run is read into its own counters first, so a run reached a second time adds nothing.
        scratch = new_totals()
        identity = read_run(run, errors, scratch)
        duplicate = None
        if identity['name'] in seen_names:duplicate = seen_names[identity['name']]
        elif identity.get('run_id') and identity['run_id'] in seen_ids:duplicate = seen_ids[identity['run_id']]
        elif identity.get('inode') and identity['inode'] in seen_inodes:duplicate = seen_inodes[identity['inode']]
        if duplicate:
            errors.append({'path': str(run), 'reason': 'same run reached again, counted once at ' + str(duplicate)})
            continue
        seen_names[identity['name']] = str(run)
        if identity.get('run_id'):seen_ids[identity['run_id']] = str(run)
        if identity.get('inode'):seen_inodes[identity['inode']] = str(run)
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
    gateway = gateway_receipts(root, errors)
    missing = sorted(totals['segments_without_evidence'], key=lambda e: e['path'])
    by_kind = {}
    for entry in missing:by_kind[entry['kind']] = by_kind.get(entry['kind'], 0) + 1
    return {'schema': 1, 'runs_counted': len(counted), 'unsealed_runs': totals['unsealed_runs'],
            'latest_aliases_skipped': aliases,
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
    lines = [f"runs counted: {report['runs_counted']}  unsealed: {report['unsealed_runs']}  latest aliases skipped: {report['latest_aliases_skipped']}"]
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
