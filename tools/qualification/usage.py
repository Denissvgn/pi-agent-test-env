#!/usr/bin/env python3
"""Count what a campaign's retained evidence shows. Reads only; never writes.

Each run is read from its sealed-attempt directory: the segment records under
stages/*/segments/*.json and the stage descriptors under stages/*/descriptor.json.
A run is counted once, whatever links or copies also reach its files. A record
that cannot be read is named under errors and makes the exit code 1; it is never
counted as zero.

Numbers, as the runner recorded them in each segment record (evidence):

  tool_calls       Completed tool calls per tool. ok: Pi reported no error for the
                   call. error: Pi reported an error for it.
  provider_retries Provider retries that Pi started, summed over segments
                   (evidence.provider_retries.attempts).
  repeated_calls   longest_run: the longest run of identical consecutive tool
                   calls seen by the loop guard in any one segment (same tool,
                   arguments, result text and error flag). limit: the run length
                   above which the worker stops a stage. segments_analysed: the
                   segment records read.
  gateway          Not recorded in campaign evidence: the inference gateway keeps
                   its forwarded and completed request counters in memory only, so
                   they are reported as null rather than as zero.
  segments_by_kind Segment records per stage kind (stage descriptor "kind").

Exit status: 0 when every record was read, 1 when any record or link was refused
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

LOOP_GUARD_LIMIT = 5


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


def run_directories(root, errors):
    """Every canonical run under root, found without following any link and without entering a run."""
    runs, aliases = [], 0
    stack = [Path(root)]
    while stack:
        folder = stack.pop()
        for entry in sorted(os.scandir(folder), key=lambda e: e.name):
            path = Path(entry.path)
            if entry.is_symlink():
                if entry.name != 'latest' or folder.name != 'runs':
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
                evidence = read_record(record).get('evidence')
                if type(evidence) is not dict:raise ValueError('segment record has no evidence')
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
            totals['segments_by_kind'][kind] = totals['segments_by_kind'].get(kind, 0) + 1
    return identity


def collect(root):
    """Every number of the campaign under root, read without writing; errors are named."""
    root = Path(root)
    errors = []
    runs, aliases = run_directories(root, errors)
    totals = {'tool_calls': {}, 'provider_retries': 0, 'longest_run': 0, 'segments_analysed': 0,
              'segments_by_kind': {}, 'unsealed_runs': 0}
    seen_names, seen_ids, seen_inodes = {}, {}, {}
    counted = []
    for run in runs:
        # A run is read into its own counters first, so a run reached a second time adds nothing.
        scratch = {'tool_calls': {}, 'provider_retries': 0, 'longest_run': 0, 'segments_analysed': 0,
                   'segments_by_kind': {}, 'unsealed_runs': 0}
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
        for kind, number in scratch['segments_by_kind'].items():
            totals['segments_by_kind'][kind] = totals['segments_by_kind'].get(kind, 0) + number
    return {'schema': 1, 'runs_counted': len(counted), 'unsealed_runs': totals['unsealed_runs'],
            'latest_aliases_skipped': aliases,
            'tool_calls': dict(sorted(totals['tool_calls'].items())),
            'provider_retries': totals['provider_retries'],
            'repeated_calls': {'longest_run': totals['longest_run'], 'limit': LOOP_GUARD_LIMIT,
                               'segments_analysed': totals['segments_analysed']},
            'gateway': {'recorded': False, 'forwarded_requests': None, 'receipts': None,
                        'reason': 'the inference gateway keeps its counters in memory; campaign evidence does not record them'},
            'segments_by_kind': dict(sorted(totals['segments_by_kind'].items())),
            'errors': errors}


def text(report):
    lines = [f"runs counted: {report['runs_counted']}  unsealed: {report['unsealed_runs']}  latest aliases skipped: {report['latest_aliases_skipped']}"]
    lines.append('tool calls (ok / error):')
    lines += [f"  {tool}: {c['ok']} / {c['error']}" for tool, c in report['tool_calls'].items()] or ['  none']
    lines.append(f"provider retries: {report['provider_retries']}")
    r = report['repeated_calls']
    lines.append(f"repeated calls: longest run {r['longest_run']} (limit {r['limit']}), segments analysed {r['segments_analysed']}")
    lines.append('gateway: not recorded in campaign evidence (null)')
    lines.append('segments by kind:')
    lines += [f"  {kind}: {n}" for kind, n in report['segments_by_kind'].items()] or ['  none']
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
