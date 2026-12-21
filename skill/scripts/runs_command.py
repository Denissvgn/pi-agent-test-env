"""`runs list`, `runs show` and `runs prune`: look at the runs below a results directory and remove old ones.

`prune` deletes evidence for good, so by default it only shows. With --yes it takes the host lease, reads
every run again, selects with run_retention.select and removes the selected runs one by one through
descriptors (see run_store). It never trusts a listing from an earlier command. A run that is unsealed, that
the `latest` link names, that belongs to an experiment, that a registry record or an unfinished apply still
needs, whose supervisor may be working, or whose record or ownership is not as expected is never selected;
whatever cannot be told counts as protected, and the report names the reason.
"""
import argparse
import contextlib
import fcntl
import math
import os
from pathlib import Path
import sys
import time

from diagnostics import LabError
import registry_maintenance as maintenance
import run_retention
import run_store


def register(subparsers):
    runs = subparsers.add_parser('runs', help='List, show and prune the runs of a results directory')
    actions = runs.add_subparsers(dest='runs_op', required=True, metavar='COMMAND')
    listing = actions.add_parser('list', help='List the runs: id, start, outcome, size and whether they are sealed')
    _common(listing)
    _lease(listing, 'Read the registry and lease that protect runs from this host lease '
                    '(default: PI_LAB_LOCK_FILE or shared per-user lease)')
    listing.set_defaults(handler=_handler('run_list', list_runs))
    show = actions.add_parser('show', help="Show one run's status view, as `status --run` does")
    show.add_argument('run', metavar='RUN', help='A run id below --results-dir, `latest`, or a run directory')
    _common(show)
    show.set_defaults(handler=_handler('run_show', show_run))
    prune = actions.add_parser('prune', help='Remove old sealed runs for good; without --yes only list them')
    _common(prune)
    prune.add_argument('--keep', type=_count, metavar='N',
                       help='Spare the N newest runs that may be removed (default: none, no count rule)')
    prune.add_argument('--older-than', type=_days, metavar='DAYS',
                       help='Remove only runs that started more than DAYS days before now (default: none, no age rule)')
    prune.add_argument('--yes', action='store_true',
                       help='Remove the selected runs (default: off, list them and remove nothing)')
    _lease(prune, 'Take this host lease while removing (default: PI_LAB_LOCK_FILE or shared per-user lease)')
    prune.add_argument('--lock-wait-seconds', type=float, default=0,
                       help='Wait this many seconds for the lease (default: %(default)s, fail if busy)')
    prune.set_defaults(handler=_handler('run_prune', prune_runs))


def _lab():
    # pi_lab runs as __main__ from the command line; never import it a second time.
    for name in ('pi_lab', '__main__'):
        module = sys.modules.get(name)
        if callable(getattr(module, 'find_run_dir', None)):
            return module
    import pi_lab
    return pi_lab


def _count(text):
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError('must be a whole number of at least 0') from None
    if value < 0:
        raise argparse.ArgumentTypeError('must be at least 0')
    return value


def _days(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError('must be a number of days of at least 0') from None
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError('must be a finite number of days of at least 0')
    return value


def _common(parser):
    parser.add_argument('--results-dir', default=_lab().default_runs_dir(),
                        help='Look up runs here (default: per-user runs directory)')
    parser.add_argument('--format', choices=['text', 'json'], default='text',
                        help='Print text or one JSON document ({text,json}, default: %(default)s)')


def _lease(parser, text):
    parser.add_argument('--lock-file', default=_lab().default_lock_file(), help=text)


def _handler(kind, command):
    """Run a command; under --format json stdout carries one document, also when the command fails."""
    def handler(args):
        lab = _lab()
        report = {'schema': 1, 'document_type': kind}
        row = (getattr(args, '_cli_defaults', None) or {}).get('keys', {}).get('results_dir')
        if row:
            report['results_dir_source'] = {'source': row['source'], 'origin': row['origin']}
        try:
            command(lab, args, report)
        except KeyboardInterrupt:
            if lab.json_output():
                failure = lab.interruption()
                lab.emit_document({**report, 'status': report.get('status', failure['status']),
                                   **{key: failure[key] for key in ('reason', 'remedy', 'exit_code')}})
            raise
        except Exception as exc:
            if lab.json_output():
                failure = lab.classify_failure(exc)
                lab.emit_document({**report, 'status': report.get('status', failure['status']),
                                   **{key: failure[key] for key in ('reason', 'remedy', 'exit_code')}})
            raise
        if lab.json_output():
            lab.emit_document({**report, 'exit_code': 0})
        return 0
    return handler


# Reading the results directory ---------------------------------------------------------------------

class Results:
    """The open results directory; the path is resolved once and then opened without following a link."""

    def __init__(self, text):
        self.fd = None
        try:
            self.path = Path(text).expanduser().resolve(strict=True)
        except FileNotFoundError:
            self.path = None
            return
        except OSError as exc:
            raise LabError(f'The results directory cannot be read: {run_store.error_name(exc)}', 'run-not-found') from None
        try:
            self.fd = os.open(self.path, run_store.OPEN_DIR)
        except OSError:
            raise LabError('--results-dir is not a directory that can be read', 'run-not-found',
                           'Pass the directory that `run` writes its runs to.') from None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        if self.fd is not None:
            os.close(self.fd)


def _context(results, args, owned, lease=None):
    return run_store.Context(results.fd, results.path, Path(lease or args.lock_file).expanduser().absolute(),
                             owned, time.time())


def size_text(count):
    if count is None:
        return '-'
    value = float(count)
    for unit in ('B', 'KiB', 'MiB', 'GiB', 'TiB'):
        if value < 1024 or unit == 'TiB':
            return f'{int(value)} B' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1024


def _reasons_text(reasons):
    return '; '.join(run_store.REASONS.get(reason, reason) for reason in reasons)


def list_runs(lab, args, report):
    # null until the directory was read to its end: a reading that was cut short counts nothing.
    report.update(results_dir=None, runs=None, other_entries=None, partial_removals=None)
    with Results(args.results_dir) as results:
        if results.path is None:
            lab.note('The results directory does not exist: no runs.')
            report.update(results_dir=str(Path(args.results_dir).expanduser()), runs=[], other_entries=0,
                          partial_removals=[])
        else:
            report['results_dir'] = str(results.path)
            try:
                runs, other, partial = run_store.listing(_context(results, args, False))
            except BaseException:
                _print_unread(lab, report)
                raise
            report.update(runs=[run.row() for run in runs], other_entries=other, partial_removals=partial)
    report['status'] = 'LISTED'
    if lab.json_output():
        return
    print(f'Runs in {report["results_dir"]}: {len(report["runs"])}')
    for row in report['runs']:
        sealed = 'sealed' if row['sealed'] else 'unsealed'
        print(f'{row["id"]}  {row["started_at"] or "-":<32}  {row["outcome"]:<11}  {size_text(row["size_bytes"]):>10}  {sealed}'
              + (f'  protected: {", ".join(row["protected"])}' if row['protected'] else ''))
    if report['other_entries']:
        print(f'{report["other_entries"]} other entries are not runs and are not listed.')
    if report['partial_removals']:
        print(f'{len(report["partial_removals"])} partly removed run(s) wait for the next `runs prune --yes`.')


def show_run(lab, args, report):
    with Results(args.results_dir) as results:
        value = args.run
        if os.sep not in value and not value.startswith(('.', '~')) and results.path is not None:
            candidate = results.path / value
            if not (candidate.is_dir() or candidate.is_symlink()):
                raise LabError(f'No run named {lab.printable(value)} in {results.path}', 'run-not-found',
                               'Pass a run id from `runs list`, `latest`, or a run directory.')
            value = str(candidate)
    status = argparse.Namespace(run=value, results_dir=args.results_dir, stage=None, format=args.format, watch=False)
    lab.require_run_directory(status)  # a directory that does not exist is run-not-found, as for `status`
    view, lines = lab.status_view(status)
    report.update(view)
    if not lab.json_output():
        print('\n'.join(lines))


def prune_runs(lab, args, report):
    if args.keep is None and args.older_than is None:
        raise LabError('runs prune needs a rule: --keep N, --older-than DAYS, or both', 'invalid-arguments',
                       'Pass --keep N to spare the newest runs, --older-than DAYS to remove old ones, or both.')
    # BLOCKED: nothing has been begun. INCOMPLETE (with what was finished) once something was; the status
    # RUNNING is never printed, whatever ends the command. What is counted by reading the runs (selected,
    # kept, partial_removals) is null until they were read.
    report.update(status='BLOCKED', dry_run=not args.yes, keep=args.keep,
                  older_than_days=args.older_than, results_dir=None, reference_time=None, selected=None, removed=[],
                  failed=[], skipped=[], kept=None, freed_bytes=0, partial_finished=[], partial_restored=[],
                  partial_removals=None)
    try:
        _prune(lab, args, report)
    except KeyboardInterrupt:
        report['status'] = 'INTERRUPTED'
        raise


@contextlib.contextmanager
def _results_lock(fd):
    """One prune at a time in a results directory, whatever lease each of them holds."""
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise LabError('Another `runs prune` is working in this results directory', 'run-busy') from None
    except OSError:
        pass  # no locks on this file system: the host lease is all there is
    try:
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass


def _prune(lab, args, report):
    with Results(args.results_dir) as results:
        if results.path is None:
            lab.note('The results directory does not exist: nothing to remove.')
            report.update(results_dir=str(Path(args.results_dir).expanduser()), selected=[], kept=[],
                          partial_removals=[], status='DRY_RUN' if not args.yes else 'PRUNED')
            return _print_prune(lab, report)
        report['results_dir'] = str(results.path)
        if not args.yes:
            try:
                runs, other, partial = run_store.listing(_context(results, args, False))
            except BaseException:
                _print_unread(lab, report)
                raise
            _report_selection(lab, args, report, runs, partial)
            report['status'] = 'DRY_RUN'
            return _print_prune(lab, report)
        with maintenance.existing_lease(args.lock_file, args.lock_wait_seconds) as (_, _, lease), \
                _results_lock(results.fd):
            context = _context(results, args, True, lease)
            removed = []
            try:
                husks = [name for name in os.listdir(results.fd) if run_store.HUSK.fullmatch(name)]
                if husks:
                    report['status'] = 'INCOMPLETE'  # from here something is being changed
                report['failed'] += run_store.finish_partial(context, husks, report['partial_finished'],
                                                             report['partial_restored'])
                # Nothing from an earlier look is trusted: the state is read again under the lease.
                runs, other, partial = run_store.listing(context)
                chosen = _report_selection(lab, args, report, runs, partial)
                if chosen:
                    report['status'] = 'INCOMPLETE'
                for run in chosen:
                    try:
                        run_store.remove_run(context, run, removed)
                    except run_store.StoreError as exc:
                        row = {'id': run.name, 'error': exc.reason, 'message': str(exc),
                               **({'left': exc.partial} if hasattr(exc, 'partial') else {})}
                        # A run that changed since it was read, or that another command works on, is left
                        # alone: that is the check working.
                        report['skipped' if exc.reason in ('changed', 'busy') else 'failed'].append(row)
                    except OSError as exc:  # run_store promises StoreError only; a run is never lost to a surprise
                        report['failed'].append({'id': run.name, 'error': run_store.error_name(exc),
                                                 'message': f'{run.name} was not removed ({run_store.error_name(exc)})'})
                report['status'] = 'INCOMPLETE' if report['failed'] else 'PRUNED'
            except KeyboardInterrupt:
                report['status'] = 'INTERRUPTED'
                raise
            finally:
                report['removed'] = [run.row() for run in removed]
                report['freed_bytes'] = sum(run.size_bytes or 0 for run in removed)
                if report['status'] == 'BLOCKED' and (removed or report['partial_finished'] or report['partial_restored']):
                    report['status'] = 'INCOMPLETE'
                _print_prune(lab, report)
            if report['failed']:
                failure = LabError(f'{len(report["failed"])} run(s) could not be removed completely: '
                                   + '; '.join(f'{row["id"]} ({row["error"]})' for row in report['failed']),
                                   'prune-incomplete')
                failure.status = report['status']
                raise failure


def _report_selection(lab, args, report, runs, partial):
    by_name = {run.name: run for run in runs}
    now = time.time()
    report['reference_time'] = now
    names = run_retention.select([run.candidate() for run in runs], keep=args.keep,
                                 older_than_days=args.older_than, now=now)
    chosen = [by_name[name] for name in names]
    report['selected'] = [run.row() for run in chosen]
    report['kept'] = [run.row() for run in runs if run.name not in names]
    report['partial_removals'] = partial
    return chosen


def _print_unread(lab, report):
    if not lab.json_output():
        print(f'Runs in {report["results_dir"]}: not read to the end, so nothing is said about them.')


def _print_prune(lab, report):
    if lab.json_output():
        return
    dry = report['dry_run']
    rows = report['selected'] if dry else report['removed']
    read = report['kept'] is not None
    if read:
        print(f'Runs in {report["results_dir"]}: {len(report["kept"]) + len(report["selected"]) or "none"}')
    else:
        _print_unread(lab, report)
    for row in rows:
        print(('Would remove ' if dry else 'Removed ') + f'{row["id"]}  {row["started_at"]}  {row["outcome"]}  '
              + size_text(row['size_bytes']))
    if not rows:
        print('No run is selected.' if dry else 'No run was removed.')
    for row in report['kept'] or []:
        if row['protected']:
            print(f'Kept {row["id"]}: {_reasons_text(row["protected"])}')
    if report['partial_removals'] and dry:
        print(f'{len(report["partial_removals"])} partly removed run(s) are finished by `--yes`.')
    for item in report['partial_restored']:
        print(f'Gave a whole run its name back: {item}')
    for item in report['partial_finished']:
        print(f'Finished a removal that was cut short: {item}')
    for row in report['skipped']:
        print(f'Left alone {row["id"]}: {row["message"]}')
    for row in report['failed']:
        print(f'Not removed {row["id"]}: {row.get("message") or row["error"]}')
    if dry:
        print(f'Reference time {time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(report["reference_time"]))} UTC. '
              'Nothing was removed. Repeat with --yes to remove these runs; --yes reads every run again first.')
    else:
        print(f'Freed about {size_text(report["freed_bytes"])} of disk space.')
