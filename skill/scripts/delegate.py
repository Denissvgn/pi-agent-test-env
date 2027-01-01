"""`delegate`: hand one bounded task to the model and get back a checked change, a report and a patch.

One command line does what `init-plan`, `run`, `report` and `diff` do one after the other, by calling their functions:
the plan of `init-plan` is built in memory and handed to `run`, which keeps it as plan.json in its own run directory,
and when the run is sealed the Markdown of `report` is written to report.md and the diff of `diff --patch` to
changes.patch in that same directory. `--apply` calls `apply` for a run that passed, so every refusal of `apply` holds.

Before a run directory exists the command checks, in this order, that the project and the task give a plan with an
independent check, that the saved environment is ready (it exits with the code of `env status` when it is not) and
that the image of the defaults is present. It builds no image and confirms no environment.

The command's own output is one object with the fields schema, outcome, exit_code, run, report, patch, changed_paths
and checks. The document of a failure has the same fields and the reason is on stderr; a field that is not known is
null (changed_paths and checks: an empty list).
"""
import argparse
import contextlib
import io
import json
from pathlib import Path
import sys

import cli_defaults
from diagnostics import LabError
import egress
import init_plan
import lab_env
import outcomes
import reply_diagnostics
import run_changes
import run_report
import secret_store

REPORT_FILE = 'report.md'
PATCH_FILE = 'changes.patch'
# A new session alone is not enough: it has confirmed no server, so the next call would end at the confirmation.
NO_SESSION_ADVICE = ('Run `quickstart` without options: it asks you to confirm the saved server and prints the '
                     '`export PI_LAB_SESSION=...` line when it passes (with none saved, add --base-url). Or run '
                     '`env new-session`, look at the server with `env status --session ID --no-check`, run '
                     '`env confirm --session ID`, and pass --session ID.')
# What a command line leaves to the defaults of files and the environment: the options that `run` takes from them.
DEFAULTED = ('_cli_defaults', '_host_gateway_decided', '_defaults_policy')


def register(subparsers):
    lab = _lab()
    parser = subparsers.add_parser(
        'delegate', help='Hand one task to the model: run it, check it, write a report and a patch')
    parser.add_argument('--project', required=True, metavar='DIR', help='Project directory to work on (required)')
    task = parser.add_mutually_exclusive_group(required=True)
    task.add_argument('--task', metavar='TEXT', help='Task text for the implementer (this or --task-file)')
    task.add_argument('--task-file', metavar='FILE',
                      help='Read the task text from this file; inside the project it is protected (this or --task)')
    parser.add_argument('--check', action='append', default=[], metavar='COMMAND',
                        help='Independent check command, split like a shell would quote it but never run through a '
                             'shell; repeatable (default: by project kind; required for a generic project)')
    parser.add_argument('--protect', action='append', default=[], metavar='PATH',
                        help='Project-relative path the agents must not change; repeatable '
                             '(tests/, test/, spec/ and the task file are always protected)')
    parser.add_argument('--no-reviewer', action='store_true',
                        help='Run only the implementer (default: also a read-only reviewer)')
    parser.add_argument('--apply', action='store_true',
                        help='Apply the change to the project when the run passed, as `apply --yes` does, with every '
                             'refusal of `apply` (default: off, the project is not written)')
    parser.add_argument('--format', choices=['text', 'json'], default='text',
                        help='Print text, or one JSON document on stdout and a failure as one JSON object on stderr '
                             '({text,json}, default: %(default)s)')
    parser.add_argument('--image', default=lab.DEFAULT_IMAGE,
                        help='Use this Docker image, which must exist: delegate builds none (default: %(default)s)')
    parser.add_argument('--platform', choices=['linux/arm64', 'linux/amd64'],
                        help='Select the container platform (default: native Docker platform)')
    parser.add_argument('--profile', choices=['core', 'browser'], default='core',
                        help='Select the required image capabilities (default: %(default)s)')
    parser.add_argument('--resources', help='Load resource limits from JSON (default: built-in resource policy)')
    parser.add_argument('--host-gateway', action='store_true',
                        help='Map host.docker.internal to host-gateway on Linux (default: no extra host mapping)')
    parser.add_argument('--network', default='bridge',
                        help='Select container networking (default: %(default)s). Use none, endpoint-only (experimental) '
                             'via the model relay, or an existing Docker network.')
    parser.add_argument('--exclude', action='append', default=[],
                        help='Exclude an additional name glob from the project snapshot. Repeatable '
                             '(default: built-in exclusions only).')
    parser.add_argument('--results-dir', default=lab.default_runs_dir(),
                        help='Write run evidence here (default: per-user runs directory)')
    parser.add_argument('--session', help='Use this session for environment confirmation (default: PI_LAB_SESSION)')
    parser.set_defaults(handler=handler)


def _lab():
    # pi_lab runs as __main__ from the command line; never import it a second time.
    for name in ('pi_lab', '__main__'):
        module = sys.modules.get(name)
        if callable(getattr(module, 'find_run_dir', None)):
            return module
    import pi_lab
    return pi_lab


def blank(**fields) -> dict:
    return {'schema': 1, 'outcome': None, 'exit_code': None, 'run': None, 'report': None, 'patch': None,
            'changed_paths': [], 'checks': [], **fields}


def failure_document(failure: dict) -> dict:
    """The document of a command that failed before it had one: the same fields, with what is known."""
    return blank(outcome=failure['status'], exit_code=failure['exit_code'])


def handler(args) -> int:
    """Run the command; under --format json stdout carries one document, also when the command fails."""
    lab = _lab()
    document = blank()
    try:
        code = delegate(lab, args, document)
    except KeyboardInterrupt:
        if lab.json_output():
            lab.emit_document({**document, 'outcome': document['outcome'] or 'INTERRUPTED', 'exit_code': 130})
        raise
    except Exception as exc:
        if lab.json_output():
            failure = lab.classify_failure(exc)
            lab.emit_document({**document, 'outcome': document['outcome'] or failure['status'],
                               'exit_code': failure['exit_code']})
        raise
    document['exit_code'] = code
    if lab.json_output():
        lab.emit_document(document)
    else:
        summary(lab, document)
    return code


def summary(lab, document: dict) -> None:
    print(f'Outcome: {document["outcome"]} (exit code {document["exit_code"]})')
    for label, key in (('Run', 'run'), ('Report', 'report'), ('Patch', 'patch')):
        if document[key] is not None:
            print(f'{label}: {lab.printable(document[key])}')
    print(f'Changed paths: {len(document["changed_paths"])}')


def delegate(lab, args, document: dict) -> int:
    project = Path(args.project).expanduser()
    if not project.is_dir():
        raise LabError(f'--project is not a directory: {args.project}', 'project-invalid')
    project = project.resolve()
    plan, _ = init_plan.build_plan(lab, project, args)  # offline: a project without a check ends here
    initial = outcomes.initial()
    # The run makes its directory itself, below the results directory and named by its id, and keeps the plan there.
    results = Path(args.results_dir).expanduser().absolute().resolve()
    plan_path = lab.checked_path(results / initial['run_id'] / 'plan.json', follow_final=False)
    run_args = run_arguments(lab, args, project, plan_path, plan)
    egress.validate_request(lab, run_args)
    lab.validate_run_args(run_args)
    code = not_ready(lab, args)
    if code is not None:
        document.update(outcome='BLOCKED')
        return code
    lab.inspect_image(run_args.image)
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):  # the run's own document is not this command's output
        code = lab.run_suite(run_args, initial_record=initial)
    root = Path(getattr(run_args, '_attempt_root', None) or plan_path.parent)
    result = read_result(root)
    if result is None:
        document.update(outcome=reported_status(captured.getvalue()), run=str(root) if root.is_dir() else None)
        return code
    document.update(outcome=result.get('status'), run=str(root), checks=check_rows(result))
    replies = reply_diagnostics.findings(result)
    if replies:
        document['reply_diagnostics'] = replies
        if not lab.json_output():
            for line in reply_diagnostics.text_lines(result, replies):
                lab.note(line)
    selected = argparse.Namespace(run=str(root), results_dir=str(results))
    _, report = run_report.render(lab, argparse.Namespace(**vars(selected), agent_text=False))
    init_plan.write_new(root / REPORT_FILE, report.markdown())
    document['report'] = str(root / REPORT_FILE)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            run_changes.show(lab, argparse.Namespace(**vars(selected), project=str(project),
                                                     patch=str(root / PATCH_FILE), stat=False), {}, own_patch=True)
    except LabError as exc:
        if exc.reason == 'project-changed' and not (args.apply and result.get('status') == 'PASS'):
            lab.emit_failure(exc, outcome=document['outcome'], exit_code=code)  # the run's outcome and exit code stand; there is no patch
        elif exc.reason != 'run-not-applicable':  # a run that never copied the project has no change to show
            raise
    else:
        document.update(patch=str(root / PATCH_FILE),
                        changed_paths=sorted(entry.path for entry in run_changes.read_entries(lab, root)))
    if not args.apply:
        return code
    if result.get('status') != 'PASS':
        lab.note(f'Not applied: the run ended as {lab.printable(str(result.get("status")))}, not PASS.')
        return code
    run_changes.apply_run(lab, argparse.Namespace(**vars(selected), project=str(project), check=False,
                                                  allow_failed=False, yes=True), {})
    return code


def run_arguments(lab, args, project: Path, plan_path: Path, plan: dict):
    """The arguments of the `run` that carries out this command, with the defaults that this command resolved."""
    run_args = lab.parser().parse_args(['run', '--project', str(project), '--plan', str(plan_path)])
    for key in cli_defaults.OPTIONS:
        setattr(run_args, key, getattr(args, key))
    for name in DEFAULTED:
        if hasattr(args, name):
            setattr(run_args, name, getattr(args, name))
    # The plan was read from nowhere: it is handed over as `run`'s own offline check hands over what it read.
    run_args._loaded_plan = (plan_path, plan)
    run_args._wrapped_run = True
    return run_args


def not_ready(lab, args):
    """None when the saved environment is ready, else the exit code of `env status`, after the failure was printed."""
    try:
        report = lab_env.evaluate(args.session, check=True)
        if report['state'] == 'ready':
            return None
        failure = lab_env.EnvError(report.get('detail') or report['next'], report['state'], report.get('reason', ''))
        code = lab_env.EXIT_CODES.get(report['state'], 2)
    except lab_env.EnvError as exc:
        if exc.reason == 'missing-session':
            exc.advice = NO_SESSION_ADVICE
        failure, code = exc, lab_env.EXIT_CODES.get(exc.state, 2)
    except secret_store.SecretError as exc:
        failure, code = exc, lab_env.EXIT_BROKEN
    lab.emit_failure(failure)
    return code


def read_result(root: Path):
    """The sealed result of the run, or None when there is none."""
    try:
        result = run_changes.read_record(root, 'result.json')
    except LabError:
        return None
    return result if isinstance(result, dict) and result.get('sealed') is True else None


def reported_status(text: str):
    """The status in the document that the run printed when it left no sealed result."""
    try:
        status = json.loads(text).get('status')
    except (ValueError, AttributeError):
        return 'BLOCKED'
    return status if isinstance(status, str) else 'BLOCKED'


def check_rows(result: dict) -> list:
    rows = []
    for check in run_report.rows_of(result.get('checks')):
        scorer = run_report.get(check, 'scorer', default={})
        scorer = scorer if isinstance(scorer, dict) else {}
        verdict = scorer.get('task_status') if scorer.get('status') == 'completed' and scorer.get('task_status') \
            else scorer.get('status')
        rows.append({'name': check.get('name'), 'result': verdict, 'exit_code': run_report.get(check, 'process', 'exit_code')})
    return rows
