#!/usr/bin/env python3
"""The test files of tools/run_tests.py in several processes.

Every process imports every file before its first test, as one process does (see
run_tests.load), and then takes one file after the other from a queue. Each has a
HOME of its own and its own process group. The results are collected into the one
unittest result of the run, which also fails, naming the file, when a file cannot
be imported, is not run, is reported twice, or when its process ends before it
reported the result.

An interrupt, SIGTERM and SIGHUP end the processes and everything they started. A
separate watcher does the same when the runner itself is killed, as a caller does
at its time limit.
"""
from collections import deque
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import time
import traceback
import unittest

sys.dont_write_bytecode = True
STOPPING = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


class Interrupted(BaseException):
    """A signal ended the run; every process of the run has been ended."""

    def __init__(self, signum):
        super().__init__(signum)
        self.signum = signum


# Ending processes. Only processes of this run are named: those the runner started and their descendants.

def process_table():
    """{pid: (parent, group)} of every process, from /proc where there is one and from `ps` elsewhere."""
    rows = {}
    if os.path.exists('/proc/self/stat'):
        for entry in os.listdir('/proc'):
            if entry.isdigit():
                try:
                    fields = Path('/proc', entry, 'stat').read_bytes().rsplit(b')', 1)[1].split()
                except OSError:
                    continue
                rows[int(entry)] = (int(fields[1]), int(fields[2]))
        return rows
    try:
        listed = subprocess.run(['/bin/ps', '-A', '-o', 'pid=,ppid=,pgid='], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return rows
    for line in listed.stdout.splitlines():
        pid, parent, group = map(int, line.split())
        rows[pid] = (parent, group)
    return rows


def send_signal(kill, target, signum):
    try:
        kill(target, signum)
    except (ProcessLookupError, PermissionError):
        pass  # ended already; macOS answers "not permitted" for a group of ended processes


def end_processes(leaders):
    """Kill the given processes, each the leader of its own group, and everything they started.

    A test may start a process in a session of its own, which no group signal reaches. Everything is therefore
    stopped first, so that no parent can end or start a child while the descendants are being listed.
    """
    leaders = {pid for pid in leaders if pid > 1}
    found, stopped = set(leaders), set()
    while found - stopped:
        for pid in found - stopped:
            send_signal(os.kill, pid, signal.SIGSTOP)
        stopped |= found
        for pid, (parent, group) in process_table().items():
            if (parent in found or group in leaders) and pid > 1 and pid != os.getpid():
                found.add(pid)
    for pid in found:
        send_signal(os.kill, pid, signal.SIGKILL)
    for pid in leaders:
        send_signal(os.killpg, pid, signal.SIGKILL)


def watch(commands):
    """End the test processes when the runner goes away without saying that it is done.

    The runner writes `+pid` for a process it started, `-pid` for one that ended and `done` at the end. The end
    of the input without `done` means that the runner was killed.
    """
    leaders = set()
    for line in commands:
        line = line.strip()
        if line == 'done':
            return 0
        (leaders.add if line.startswith('+') else leaders.discard)(int(line[1:]))
    table = process_table()
    end_processes([pid for pid in leaders if table.get(pid, (0, 0))[1] == pid])
    return 1


# The process that runs test files.

class Lines:
    """What unittest.TextTestResult needs of a stream."""

    def __init__(self, stream):
        self.stream = stream

    def write(self, text):
        self.stream.write(text)

    def writeln(self, text=''):
        self.stream.write(text + '\n')

    def flush(self):
        self.stream.flush()


def work(command_fd, result_fd):
    """Import every file, then run each file that the runner names and report its result."""
    import run_tests
    signal.signal(signal.SIGINT, signal.default_int_handler)
    os.set_inheritable(command_fd, False)
    os.set_inheritable(result_fd, False)
    commands = os.fdopen(command_fd, encoding='utf-8')

    def send(**message):
        data = (json.dumps(message) + '\n').encode()
        while data:
            data = data[os.write(result_fd, data):]

    setup = json.loads(commands.readline())
    # The same path, directory and arguments as the one process of run_tests.main.
    sys.path[0:1] = [str(run_tests.REPO)]
    sys.argv = [run_tests.__file__]
    os.chdir(run_tests.REPO)
    suites, durations = {}, {}
    for name in setup['names']:
        send(importing=name)
        try:
            suites[name] = run_tests.load(Path(setup['tests']), [name], durations)
        except BaseException:  # whatever the body of a module raises, a syntax error included
            send(broken=name, text=traceback.format_exc())
            return 1
    send(ready=True)
    for line in commands:
        name = line.rstrip('\n')
        result = unittest.TextTestResult(Lines(sys.stderr), True, 2 if setup['verbose'] else 0)
        os.chdir(run_tests.REPO)  # not wherever the file before left this process, which may be a removed directory
        suites.pop(name)(result)

        def rows(pairs):
            return [[result.getDescription(test), test.id(), text] for test, text in pairs]

        sys.stdout.flush()
        sys.stderr.flush()
        send(file=name, run=result.testsRun, seconds=durations[name], failures=rows(result.failures),
             errors=rows(result.errors), skipped=rows(result.skipped), expected=rows(result.expectedFailures),
             unexpected=rows((test, '') for test in result.unexpectedSuccesses))
    return 0


# The runner's side.

class Reported:
    """Stands in the runner's result for a test that ran in another process."""

    def __init__(self, description, identity):
        self.description, self.identity = description, identity

    def __str__(self):
        return self.description

    def id(self):
        return self.identity

    def shortDescription(self):
        return None


class Captured:
    """What one process wrote to one of its two streams, handed on file by file."""

    def __init__(self, path):
        self.writer = open(path, 'ab')
        self.reader = open(path, 'rb')

    def new_text(self):
        text = self.reader.read().decode('utf-8', 'backslashreplace')
        return text + '\n' if text and not text.endswith('\n') else text


class Worker:
    def __init__(self, directory, number, setup):
        home = directory / f'process-{number}'
        home.mkdir()
        self.out = Captured(directory / f'process-{number}.out')
        self.err = Captured(directory / f'process-{number}.err')
        command_read, self.commands = os.pipe()
        self.results, result_write = os.pipe()
        os.set_blocking(self.results, False)
        self.process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), 'work', str(command_read), str(result_write)],
            stdin=subprocess.DEVNULL, stdout=self.out.writer, stderr=self.err.writer, env=dict(os.environ, HOME=str(home)),
            pass_fds=(command_read, result_write), start_new_session=True)
        os.close(command_read)
        os.close(result_write)
        self.buffer = b''
        self.ready = False
        self.importing = self.current = None
        self.finished = []
        self.tell(json.dumps(setup))

    def tell(self, line):
        try:
            os.write(self.commands, (line + '\n').encode())
        except BrokenPipeError:
            pass  # the process ended; the runner sees that and reports what it was given

    def done(self):
        if self.commands is not None:
            os.close(self.commands)
            self.commands = None

    def messages(self):
        while True:
            try:
                data = os.read(self.results, 65536)
            except BlockingIOError:
                break
            if not data:
                break
            self.buffer += data
        *lines, self.buffer = self.buffer.split(b'\n')
        return [json.loads(line) for line in lines]

    def close(self):
        self.done()
        os.close(self.results)
        for captured in (self.out, self.err):
            captured.writer.close()
            captured.reader.close()


def describe_end(status):
    if status >= 0:
        return f'exit status {status}'
    try:
        return f'signal {-status} ({signal.Signals(-status).name})'
    except ValueError:
        return f'signal {-status}'


class ParallelSuite:
    """Called by unittest.TextTestRunner like a suite; fills its result from the processes."""

    def __init__(self, tests, names, processes, verbose, durations, first=lambda name: False):
        self.tests, self.names, self.processes, self.verbose = tests, list(names), processes, verbose
        self.durations = durations
        # Files likely to take long start first, so that none of them starts when the others are done.
        self.queue = deque(sorted(self.names, key=lambda name: (not first(name), name)))
        self.reported = set()  # files whose result came
        self.lost = set()  # files already named as failed without a result
        self.stopped = False  # the run cannot go on: what is left would not run as it should
        self.interrupted = None

    def fail(self, subject, text):
        self.result.errors.append((Reported(subject, subject), text + '\n'))

    def show(self, worker, heading):
        out, err = worker.out.new_text(), worker.err.new_text()
        if out:
            sys.stdout.write(out)
            sys.stdout.flush()
        self.result.stream.write((heading + '\n' if heading else '') + err)
        self.result.stream.flush()

    def give(self, worker):
        if self.queue:
            worker.current = self.queue.popleft()
            worker.tell(worker.current)
        else:
            worker.done()

    def take(self, worker, message):
        if 'importing' in message:
            worker.importing = message['importing']
        elif 'ready' in message:
            worker.ready = True
            self.give(worker)
        elif 'broken' in message:
            # Every process imports the same files: one report is enough and no other file can run as it should.
            if not self.stopped:
                self.stopped = True
                self.show(worker, f'{message["broken"]}: cannot be imported')
                self.fail(message['broken'], f'This file cannot be imported:\n{message["text"]}')
        else:
            self.record(worker, message)

    def record(self, worker, message):
        name = message['file']
        if name in self.reported or name != worker.current:
            # A test that forks without ending its child does this. No process can be given another file then.
            self.stopped = True
            self.fail(name, 'The result of this file was reported twice.' if name in self.reported else
                      f'A result of this file came from a process that was running {worker.current}.')
            return
        self.reported.add(name)
        worker.finished.append(name)
        worker.current = None
        self.durations[name] = message['seconds']
        result = self.result
        result.testsRun += message['run']
        for key, rows in (('failures', result.failures), ('errors', result.errors), ('skipped', result.skipped),
                          ('expected', result.expectedFailures)):
            rows.extend((Reported(description, identity), text) for description, identity, text in message[key])
        result.unexpectedSuccesses.extend(Reported(description, identity)
                                          for description, identity, _ in message['unexpected'])
        failed = message['failures'] or message['errors'] or message['unexpected']
        self.show(worker, f'{name}: {message["run"]} tests in {message["seconds"]:.1f} s'
                          f'{", FAILED" if failed else ""} ({len(self.reported)}/{len(self.names)})')
        self.give(worker)

    def ended(self, worker):
        """A process is gone: report what it did not do, and end what it left behind."""
        status = worker.process.returncode
        send_signal(os.killpg, worker.process.pid, signal.SIGKILL)
        end = describe_end(status)
        if worker.current:
            self.lost.add(worker.current)
            self.show(worker, f'{worker.current}: its process ended with {end}')
            self.fail(worker.current, f'The process that ran this file ended with {end} before it reported a result.')
        elif not worker.ready and not self.stopped:
            self.show(worker, f'{worker.importing}: a process ended with {end} while importing it')
            self.fail(str(worker.importing), f'A test process ended with {end} while importing this file.')
        elif status != 0 and worker.ready:
            self.show(worker, f'a test process ended with {end} after its last file')
            self.fail(', '.join(worker.finished) or 'a test process',
                      f'The process that ran these files ended with {end}.')
        else:
            self.show(worker, '')

    def __call__(self, result):
        self.result = result
        started = time.monotonic()
        previous = {}
        for signum in STOPPING:
            if signal.getsignal(signum) != signal.SIG_IGN:
                previous[signum] = signal.signal(signum, self.interrupt)
        watcher = None
        running = []
        try:
            directory = Path(os.environ['HOME'])
            watcher = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'watch'], stdin=subprocess.PIPE,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True,
                                       start_new_session=True)
            setup = {'tests': str(self.tests), 'names': self.names, 'verbose': self.verbose}
            with selectors.DefaultSelector() as selector:
                for number in range(min(self.processes, len(self.names))):
                    if self.interrupted:
                        break
                    worker = Worker(directory, number, setup)
                    running.append(worker)
                    selector.register(worker.results, selectors.EVENT_READ, worker)
                    watcher.stdin.write(f'+{worker.process.pid}\n')
                    watcher.stdin.flush()
                while running and not self.interrupted and not self.stopped:
                    selector.select(0.2)
                    for worker in list(running):
                        gone = worker.process.poll() is not None
                        for message in worker.messages():  # read after the poll: nothing of an ended process is lost
                            self.take(worker, message)
                        if gone:
                            selector.unregister(worker.results)
                            running.remove(worker)
                            self.ended(worker)
                            watcher.stdin.write(f'-{worker.process.pid}\n')
                            watcher.stdin.flush()
                            worker.close()
        finally:
            end_processes([worker.process.pid for worker in running if worker.process.returncode is None])
            if self.interrupted:
                current = sorted(worker.current for worker in running if worker.current)
                sys.stderr.write(f'run_tests: ended by {signal.Signals(self.interrupted).name}; running were: '
                                 f'{", ".join(current) or "no file"}\n')
            for worker in running:
                worker.process.wait()
                worker.close()
            if watcher:
                watcher.stdin.write('done\n')
                watcher.stdin.close()
                watcher.wait()
            for signum, handler in previous.items():
                signal.signal(signum, handler)
        if self.interrupted:  # also a signal that came while the processes were collected
            raise Interrupted(self.interrupted)
        missing = sorted(set(self.names) - self.reported - self.lost)
        if missing:
            self.fail('test files that were not run', 'No result came from these files:\n' + '\n'.join(missing))
        if self.durations:
            slowest = max(self.durations, key=self.durations.get)
            result.stream.writeln(f'run_tests: {len(self.reported)} of {len(self.names)} files ran in '
                                  f'{min(self.processes, len(self.names))} processes in {time.monotonic() - started:.0f} s; '
                                  f'slowest {slowest}, {self.durations[slowest]:.1f} s')

    def interrupt(self, signum, frame):
        self.interrupted = signum


if __name__ == '__main__':
    if sys.argv[1:] == ['watch']:
        sys.exit(watch(sys.stdin))
    sys.exit(work(int(sys.argv[2]), int(sys.argv[3])))
