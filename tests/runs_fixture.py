"""A temporary results directory with genuine sealed runs, for the tests of `runs` and of the run store.

Every run is made by the suite itself with synthetic stages (no Docker, model or network), then its start is
moved to the age the test asks for. HOME, XDG and PI_LAB_* point into the temporary directory, so nothing
of this machine is read or touched. Nothing here ever names a path outside it.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[1] / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import outcomes
import pi_lab as lab
import stage_control as controls
from test_results import fixture, mocked_suite

DAY = 86400


def isolate(case):
    """HOME, XDG and every PI_LAB_* variable inside a temporary directory; returns that directory."""
    temporary = tempfile.TemporaryDirectory()
    case.addCleanup(temporary.cleanup)
    top = Path(temporary.name).resolve()
    (top / 'home').mkdir()
    patcher = mock.patch.dict(os.environ, {'HOME': str(top / 'home'), 'XDG_STATE_HOME': str(top / 'home/state'),
                                           'XDG_CONFIG_HOME': str(top / 'home/config')})
    patcher.start()
    case.addCleanup(patcher.stop)
    for name in [name for name in os.environ if name.startswith('PI_LAB_')]:
        remover = mock.patch.dict(os.environ)
        remover.start()
        case.addCleanup(remover.stop)
        del os.environ[name]
    return top


class Store:
    def __init__(self, top, results='results'):
        self.top = top
        self.results = top / results
        self.lease = top / 'lease'
        self.count = 0

    def make(self, age_days=1, unsealed=False, files=None, blocked=False):
        """A run of the suite that started `age_days` ago; returns its directory.

        Every stage has the descriptor and the process.json that a real stage leaves. A `blocked` run ended
        before its first stage, so it has no stages/."""
        self.count += 1
        work = self.top / f'work{self.count}'
        work.mkdir()
        args = fixture(work)
        args.results_dir, args.lock_file = str(self.results), str(self.lease)
        before = set(self.results.iterdir()) if self.results.exists() else set()

        def stage(args, image, run, workspace, label, operation, **kw):
            stage_id = str(uuid.uuid4())
            control, state = run / 'controls' / stage_id, run / 'children' / stage_id
            control.mkdir(parents=True)
            state.mkdir(parents=True)
            controls.create(run, workspace, label, operation[0], kw.get('task') or {}, control, state, stage_id,
                            'fixture-container', args.lock_file)
            (run / label).mkdir()
            result = {'exit_code': 0, 'cleanup_confirmed': True}
            lab.save(run / label / 'process.json', result)
            return result
        with contextlib.ExitStack() as stack:
            mocked_suite(stack)
            stack.enter_context(mock.patch.object(lab, 'run_stage', side_effect=stage))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            if blocked:
                stack.enter_context(mock.patch.object(lab, 'require_host',
                                                      side_effect=lab.LabError('synthetic', 'docker-unavailable')))
            if unsealed:
                stack.enter_context(mock.patch.object(outcomes.Attempt, 'finalize',
                                                      side_effect=controls.ControlError('synthetic')))
            lab.run_suite(args)
        (new,) = [path for path in self.results.iterdir() if path not in before and path.name != 'latest']
        for name, text in (files or {}).items():
            path = new / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())
        if not unsealed:
            self.start(new, age_days)
        return new

    def start(self, run, age_days, now=None):
        """Move the start of a sealed run to `age_days` before `now` (default: the real time)."""
        started = (now if now is not None else time.time()) - age_days * DAY
        stamp = lambda moment: time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime(moment))
        for name in ('result.json', 'summary.json'):
            path = run / name
            if path.exists():
                value = json.loads(path.read_text())
                value['started_at'] = stamp(started)
                if value.get('finished_at'):
                    value['finished_at'] = stamp(started + 60)
                path.write_text(json.dumps(value))
        if (run / 'result.json').exists():
            os.utime(run / 'result.json', (started + 60, started + 60))
        return started

    def latest(self, target):
        link = self.results / 'latest'
        if link.is_symlink():
            link.unlink()
        link.symlink_to(target)

    def names(self):
        return sorted(path.name for path in self.results.iterdir())

    def cli(self, *argv, results=True):
        """The real command line in this process: (exit code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        extra = ['--results-dir', str(self.results)] if results else []
        # lab.cli leaves the output format of the command behind: no later test may see it
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(lab.OUTPUT):
            try:
                code = lab.cli([*argv, *extra])
            except SystemExit as exc:  # a command line that argparse rejects
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def prune(self, *options, fmt='json'):
        code, out, err = self.cli('runs', 'prune', *options, '--lock-file', str(self.lease), '--format', fmt)
        document = json.loads(out) if fmt == 'json' else None
        return code, document, out, err


def tree(root):
    """Names and modes of every entry below root, no link followed."""
    rows = {}
    for base, dirs, names in os.walk(root):
        for name in dirs + names:
            path = Path(base) / name
            info = os.lstat(path)  # Path.lstat calls os.stat before Python 3.14, which a test may have replaced
            rows[str(path.relative_to(root))] = (info.st_mode, info.st_ino, info.st_size)
    return rows
