"""`quickstart`: from a clone to a first passing run in one command.

Seven steps, each printed as `n/7 name: result`:

    1 host         the Docker version and platform gates of every Docker command (require_host)
    2 environment  the saved environment: `env discover`, `env save` and `env confirm`
    3 key          the key that the endpoint names, exported or stored
    4 image        `ensure-image --policy auto` for the newest reviewed Pi release, or the one that --pi-version
                   names, profile core, the native platform and the low-impact resource policy, under the name
                   pi-agent-tests:core-RELEASE
    5 preflight    `preflight`
    6 smoke        `smoke`
    7 run          `run` of the bundled Python demo, or of --project and --plan

Each step is the command line a person would type, run in this process through pi_lab.execute; nothing here
carries out a step a second way. The first step that does not succeed ends the command with that step's exit
code, reason and remedy.

What is already done is judged from the real state, never from a marker file. The saved environment is reused
when it is the one asked for (--base-url, --host-base-url and --model left out or equal to it); it counts as done
when it is also confirmed for this session (PI_LAB_SESSION), and one that is only saved is confirmed again. The
image counts as done when ensure-image admits it for that release on the native platform; an image of another
release or platform is built. Preflight, smoke and the run always run.

Confirming the endpoint belongs to a person: on a terminal quickstart asks once, --yes confirms without asking,
and without a terminal and without --yes it exits 11 before Docker or the model server is asked, printing the
command that confirms. A loopback --base-url is refused before that, as `env save` refuses it. On success it merges
image, resources and host_gateway into the user defaults file (resources by name, not as a path into this copy), says
when that replaces another image, and says when a variable or a config file still sets another one.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import stat
import sys
import tempfile

import cli_defaults
import container_route
from diagnostics import ENVIRONMENT_STATE_CODES, LabError, default_remedy, remedy
import lab_env
import release_contracts
import reply_diagnostics
import secret_store
from untrusted import json_text, printable, printable_command, printable_line, shell_quote

STEPS = ('host', 'environment', 'key', 'image', 'preflight', 'smoke', 'run')
SKILL = Path(__file__).resolve().parents[1]
LOW_IMPACT = cli_defaults.BUNDLED_RESOURCES[cli_defaults.BUNDLED_LOW_IMPACT]
DEMO_PROJECT = SKILL / 'examples' / 'python-project'
DEMO_PLAN = SKILL / 'assets' / 'python-feature.plan.json'
KEY_NAME = 'PI_API_KEY'
EXIT_NEEDS_SECRET = 3
MISSING_TOOL = 'Required successful tool missing'  # how segments.aggregate begins the error of an unused tool
TOOL_CALLS_GUIDE = 'The model makes no tool calls'
SHOWN_MODELS = 20


def register(subparsers):
    parser = subparsers.add_parser(
        'quickstart', help='Go from a clone to a first passing run in one command',
        description='Uses the session in PI_LAB_SESSION, or a new one that it prints. Results go to the results_dir that '
                    '`defaults show` prints. After a passing run it saves image, resources and host_gateway to the user '
                    'defaults file, which later commands read. For a new environment the saved reply cap is '
                    f'{lab_env.DEFAULT_REPLY_LIMIT_HELP}.')
    parser.add_argument('--base-url',
                        help='Set up the model server at this base URL, as a container reaches it (default: unset, '
                             'reuse the saved environment)')
    parser.add_argument('--host-base-url',
                        help='Discover and check the server at this URL from the host (default: unset, --base-url with '
                             '127.0.0.1 in place of host.docker.internal)')
    parser.add_argument('--model', help='Use this model ID that the server lists (default: unset, the only model it lists)')
    parser.add_argument('--no-auth', action='store_true',
                        help='Allow a server without authentication when no key is exported or stored (default: off, '
                             'require a key)')
    parser.add_argument('--pi-version', metavar='RELEASE',
                        help='Use this reviewed Pi release and the image pi-agent-tests:core-RELEASE (default: unset, the '
                             'newest reviewed release)')
    parser.add_argument('--project', metavar='DIR', help='Run this project directory, with --plan (default: unset, the '
                                                         'bundled Python demo)')
    parser.add_argument('--plan', metavar='FILE', help='Run this plan JSON, with --project (default: unset, the plan of '
                                                       'the bundled Python demo)')
    parser.add_argument('--yes', action='store_true',
                        help='Confirm the endpoint and the model without asking a person. Only for a caller that already '
                             'knows this endpoint is the intended one (default: off, ask once on a terminal; without '
                             'one, exit 11 and print the command that confirms)')
    parser.add_argument('--format', choices=['text', 'json'], default='text',
                        help='Print the steps as text, or as one JSON document on stdout ({text,json}, default: %(default)s)')
    parser.set_defaults(handler=handler)


def _lab():
    # pi_lab runs as __main__ from the command line; never import it a second time.
    for name in ('pi_lab', '__main__'):
        module = sys.modules.get(name)
        if callable(getattr(module, 'execute', None)):
            return module
    import pi_lab
    return pi_lab


class Stop(Exception):
    """The first step that did not succeed: status, reason, message, remedy and exit code."""

    def __init__(self, failure):
        super().__init__(failure['message'])
        self.failure = failure


def stop(exit_code, error):
    """A blocker of a step: the code, message and remedy of the LabError, with the step's exit code."""
    return Stop({'status': 'BLOCKED', 'reason': error.reason, 'message': str(error),
                 'remedy': error.remedy or remedy(error.reason), 'exit_code': exit_code})


class Quickstart:
    def __init__(self, lab, args):
        self.lab, self.args = lab, args
        self.steps = [{'step': number, 'name': name, 'status': 'not-run', 'result': None}
                      for number, name in enumerate(STEPS, 1)]
        self.python = 'python3 ' + shell_quote(lab.ROOT / 'scripts' / 'pi_lab.py')
        self.current = None
        self.session = None
        self.platform = None
        self.endpoint = {}
        self.host_gateway = False
        self.release = args.pi_version or release_contracts.RELEASES[-1]
        self.image = 'pi-agent-tests:core-' + self.release
        self.extra = {}
        self.output_tail = []  # under --format json, what a command that raised had written

    # The steps ------------------------------------------------------------------------------------------

    def __call__(self):
        """Run the steps; returns the failure of the first one that did not succeed, or None."""
        try:
            if bool(self.args.project) != bool(self.args.plan):
                raise LabError('--project and --plan go together: give both, or neither for the bundled demo',
                               'invalid-arguments')
            try:
                release_contracts.contract(self.release)
            except ValueError as exc:
                raise LabError(str(exc), 'unsupported-pi-release') from exc
            self.current = 'environment'
            plan = self.environment_plan()
            if plan['person'] and not self.args.yes and not secret_store.has_terminal():
                raise self.unconfirmed(plan['saved'][0] if plan['reuse'] else None)
            for name in STEPS:
                self.current = name
                getattr(self, 'step_' + name)(plan)
            self.current = None
            self.finish()
            return None
        except Stop as stop:
            failure = stop.failure
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # noqa: BLE001 - every failure is reported as the failure of its step
            failure = self.classify(exc)
        if self.current is not None:
            built = failure['reason'] == 'image-build-failed' and self.lab.json_output()
            self.record(self.current, 'failed', f'{failure["status"]} ({failure["reason"]})',
                        reason=failure['reason'], exit_code=failure['exit_code'],
                        **({'build_output': self.output_tail} if built else {}))
        return failure

    def environment_plan(self):
        """What step 2 will do, read from files only: reuse the saved environment or set up a new one, and whether a
        person has to confirm it."""
        args = self.args
        self.session = lab_env.resolve_session(None) if os.environ.get('PI_LAB_SESSION') else lab_env.new_session_id()
        wanted = {'base_url': lab_env.normalize_base_url(args.base_url) if args.base_url else None,
                  'host_base_url': lab_env.normalize_base_url(args.host_base_url) if args.host_base_url else None,
                  'model': args.model}
        if wanted['base_url']:
            lab_env.refuse_loopback(wanted['base_url'])  # before anyone is asked to confirm it
        try:
            saved = lab_env.load_saved()
        except lab_env.EnvError:
            saved = None  # damaged: a new --base-url replaces it, and without one step 2 reports it
        reuse = confirmed = False
        if saved:
            endpoint = saved[0]
            have = {'base_url': endpoint.get('base_url'), 'model': endpoint.get('model'),
                    'host_base_url': endpoint.get('host_base_url', endpoint.get('base_url'))}
            reuse = all(value is None or value == have[field] for field, value in wanted.items())
            confirmed = reuse and (lab_env.read_session(self.session).get('confirmed_fingerprint')
                                   == lab_env.fingerprint_of(endpoint))
        return {'saved': saved, 'reuse': reuse, 'confirmed': confirmed, 'wanted': wanted,
                'person': (reuse and not confirmed) or (not reuse and wanted['base_url'] is not None)}

    def step_host(self, plan):
        host = self.lab.require_host(self.lab.command_args(self.image_tokens()))
        self.platform = host['native_platform']
        self.record('host', 'done', f'Docker {host.get("docker_version")}, native platform {self.platform}',
                    docker_version=host.get('docker_version'), native_platform=self.platform)

    def step_environment(self, plan):
        args, wanted = self.args, plan['wanted']
        if plan['reuse']:
            endpoint, meta = plan['saved']
            if not plan['confirmed']:
                if not self.ask(endpoint['base_url'], endpoint['model']):
                    raise self.unconfirmed(endpoint, declined=True)
                self.env_command(['env', 'confirm', '--session', self.session])
            self.endpoint, self.host_gateway = lab_env.summary(endpoint), lab_env.saved_host_gateway(meta)
            self.record('environment', 'already-done' if plan['confirmed'] else 'done',
                        f'reused the saved environment: {endpoint["base_url"]}, model {endpoint["model"]}'
                        f', context {endpoint["context_window"]}, reply cap {endpoint["max_tokens"]} tokens'
                        + ('' if plan['confirmed'] else ', now confirmed for this session'),
                        action='reused', base_url=endpoint['base_url'], model=endpoint['model'],
                        context_window=endpoint['context_window'], max_tokens=endpoint['max_tokens'],
                        host_gateway=self.host_gateway)
            return
        if wanted['base_url'] is None:
            if plan['saved']:
                raise stop(2, LabError('The saved environment is not the one that --model or --host-base-url asks for',
                                       'invalid-arguments',
                                       'Give --base-url as well to set up that one, or leave out --model and '
                                       '--host-base-url to reuse the saved environment.'))
            lab_env.load_saved()  # a damaged saved environment is reported as it is
            raise stop(lab_env.EXIT_NO_ENV, LabError(
                'There is no saved environment and no --base-url to set one up', 'environment-no-environment',
                'Run quickstart with --base-url: the address of the model server as a container reaches it, for a '
                'server on this host http://host.docker.internal:PORT/v1.'))
        base = wanted['base_url']
        host = wanted['host_base_url'] or container_route.host_route(base)
        code, listing = self.command(['env', 'discover', '--base-url', host])
        key, _ = secret_store.resolve_secret(KEY_NAME)
        if not key and not args.no_auth and (code == 0 or (listing or {}).get('reason') == 'endpoint-auth-failed'):
            self.record('environment', 'waiting', f'{host} answered; a key is needed first', base_url=base)
            return
        if code:
            raise self.env_failure(code, listing)
        model = self.choose(host, [item['id'] for item in listing.get('models', [])])
        if not self.ask(base, model):
            raise self.unconfirmed(None, declined=True)
        tokens = ['env', 'save', '--base-url', base, '--model=' + model, '--session', self.session]
        if wanted['host_base_url']:
            tokens += ['--host-base-url', wanted['host_base_url']]
        if sys.platform.startswith('linux') and container_route.classify(base) == 'docker-host':
            tokens.append('--host-gateway')  # Docker on Linux knows host.docker.internal only with the mapping
        if args.no_auth:
            tokens.append('--no-auth')
        saved = self.env_command(tokens)
        self.endpoint, self.host_gateway = saved['environment'], saved.get('host_gateway') is True
        context, cap = self.endpoint['context_window'], self.endpoint['max_tokens']
        self.record('environment', 'done',
                    f'saved {base}, model {model}, confirmed for this session, context {context}, reply cap {cap} tokens',
                    action='saved', base_url=base, model=model, context_window=context, max_tokens=cap,
                    defaults=saved['defaults'], host_gateway=self.host_gateway)

    def step_key(self, plan):
        name = self.endpoint.get('api_key_env') or KEY_NAME
        value, source = secret_store.resolve_secret(name)
        if value:
            self.record('key', 'done', f'{name} from the {"environment" if source == "env" else "secret store"}',
                        name=name, source=source)
            return
        command = f'{self.python} secrets set {name}'
        raise stop(EXIT_NEEDS_SECRET, LabError(
            f'{name} is neither exported nor stored', 'missing-secret',
            f'Store the key in your own terminal with `{command}` (hidden input; never paste a key into chat), then run '
            'quickstart again. For a server without authentication, run quickstart with --no-auth.'))

    def step_image(self, plan):
        code, receipt = self.command(self.image_tokens('--policy', 'auto', '--pi-version', self.release,
                                                       '--platform', self.platform))
        receipt = receipt or {}
        reused = receipt.get('action') == 'reused'
        self.image = receipt.get('alias') or receipt.get('reference') or self.image
        release = (receipt.get('release_contract') or {}).get('release')
        unqualified = receipt.get('qualification_note')  # ensure-image printed it; under --format json it is here
        moved = receipt.get('name_note')
        self.record('image', 'already-done' if reused else 'done',
                    f'{"reused" if reused else "built"} {self.image} (Pi {release}, {self.platform})',
                    action=receipt.get('action'), image=self.image, release=release,
                    **({'qualification_note': unqualified} if unqualified else {}),
                    **({'notes': [moved]} if moved else {}))

    def step_preflight(self, plan):
        code, report = self.command(['preflight', *self.runtime_tokens()])
        report = report or {}
        if code:
            reason = report.get('reason') or 'preflight-failed'
            raise Stop({'status': 'BLOCKED', 'reason': reason, 'exit_code': code,
                        'message': f'The test container could not use the model server; evidence in {report.get("run_dir")}',
                        'remedy': report.get('remedy') or remedy(reason)})
        self.record('preflight', 'done', 'the test container reached the model server', run_dir=report.get('run_dir'))

    def step_smoke(self, plan):
        self.run_step('smoke', ['smoke', *self.runtime_tokens()])

    def step_run(self, plan):
        project = self.args.project or str(DEMO_PROJECT)
        plan_file = self.args.plan or str(DEMO_PLAN)
        self.run_step('run', ['run', *self.runtime_tokens(), '--project', project, '--plan', plan_file])

    def run_step(self, name, tokens):
        code, result = self.command(tokens)
        result = result or {}
        line = outcome_line(result)
        run_dir = result.get('run_dir')
        if code:
            replies = reply_diagnostics.findings(result)
            if replies:
                self.extra['reply_diagnostics'] = replies
                line = ' '.join([line, *map(reply_diagnostics.stage_text, replies)])
            verdict = result.get('verdict') or {}
            reason = verdict.get('reason') or (result.get('infrastructure') or {}).get('reason') or 'unclassified'
            inspect = f'Inspect the run with `{self.python} status --run {shell_quote(run_dir)}`.' if run_dir else ''
            advice = failed_advice(name, result, reason)
            remedies = dict.fromkeys(row['remedy'] for row in replies)
            if any(row['kind'] == 'required_tool_missing' for row in replies) and TOOL_CALLS_GUIDE in advice:
                advice = ''
            raise Stop({'status': result.get('status') or 'FAIL', 'reason': reason, 'message': f'{name} {line}',
                        'remedy': ' '.join(text for text in (advice, *remedies, inspect) if text) or None, 'exit_code': code})
        self.extra['run_dir'] = run_dir
        self.record(name, 'done', line, run_dir=run_dir, outcome=result.get('status'))

    def finish(self):
        """Keep what worked for the next commands: the user defaults file, the session and the run directory."""
        run_dir = self.extra.get('run_dir')
        self.extra['export'] = f'export PI_LAB_SESSION={self.session}'
        try:
            path, notes, pinned = self.keep_defaults()
        except Exception:
            if not self.lab.json_output():  # the run has passed: what leads back to it is said all the same
                print(f'{self.extra["export"]}\nRun directory: {printable(str(run_dir))}')
            raise
        if notes:
            self.steps[STEPS.index('image')].setdefault('detail', {}).setdefault('notes', []).extend(notes)
        self.extra.update(defaults_file=str(path), next=[
            f'{self.python} status --run {shlex.quote(str(run_dir))}',
            f'{self.python} init-plan --project DIR --task TEXT',
            ' '.join([f'{self.python} run --project DIR --plan pi-plan.json', *([shlex.join(pinned)] if pinned else [])])])
        if not self.lab.json_output():
            print(f'Defaults written to {printable(str(path))}: image, resources and host_gateway.')
            for line in notes:
                print(printable_line(line))
            print(self.extra['export'])
            print(f'Run directory: {printable(str(run_dir))}')
            print('Next: ' + '\n      '.join(map(printable_command, self.extra['next'])))

    def keep_defaults(self):
        """Write the user defaults file: (its path, the lines to say, the options that later commands then need)."""
        saved = cli_defaults.read_file(cli_defaults.USER, lab_env.config_dir() / cli_defaults.USER_FILE)
        previous = saved.values.get('image') if saved else None
        path = merge_user_defaults({'image': self.image, 'resources': cli_defaults.BUNDLED_LOW_IMPACT,
                                    'host_gateway': self.host_gateway})
        notes, pinned = [], ['--image', self.image]
        if previous and self.lab.tagged_name(previous) != self.lab.tagged_name(self.image):
            notes.append(f'The saved default image was {printable(previous)} and is now {self.image}.')
        # What run and delegate take from here: a variable or a config file is above the file that was just written.
        try:
            outcome = cli_defaults.resolve(self.lab, ['image'], {'image': self.lab.DEFAULT_IMAGE}, {})
        except LabError as exc:  # a value that they would refuse; quickstart named its image itself and has passed
            notes.append(f'run and delegate refuse a setting as it is: {exc}. Remove it, or pass {printable_command(shlex.join(pinned))} to them.')
            return path, notes, pinned
        later = outcome.values['image']
        if self.lab.tagged_name(later) == self.lab.tagged_name(self.image):
            return path, notes, []
        source = outcome.sources['image']
        origin = outcome.origins.get(source, {}).get('image') or 'PI_LAB_NO_DEFAULTS=1'
        notes.append(f'{printable(str(origin))} makes run and delegate take {printable(later)}, not {self.image}: pass '
                     f'{printable_command(shlex.join(pinned))} to them, or remove that setting.')
        return path, notes, pinned

    # Helpers ---------------------------------------------------------------------------------------------

    def image_tokens(self, *extra):
        return ['ensure-image', '--image', self.image, '--profile', 'core', '--resources', LOW_IMPACT, *extra]

    def runtime_tokens(self):
        return ['--image', self.image, '--profile', 'core', '--platform', self.platform, '--resources', LOW_IMPACT,
                '--session', self.session]

    def command(self, tokens):
        """Run one command line of pi_lab.py in this process as main() would: (exit code, the JSON document it printed).

        Its document is captured so that stdout stays quickstart's own; in json format its stderr too, where
        quickstart prints its own failure object."""
        lab = self.lab
        args = lab.command_args(tokens)
        if args.op in ('run', 'smoke'):
            args._wrapped_run = True
        kept = lab.OUTPUT['op'], lab.OUTPUT['document']
        lab.OUTPUT.update(op=args.op, document=False)
        captured = io.StringIO()
        try:
            # stderr goes to a file, not to a buffer: the image build hands it to its child, which needs a descriptor.
            with tempfile.TemporaryFile('w+', buffering=1) as errors, contextlib.redirect_stdout(captured), \
                    (contextlib.redirect_stderr(errors) if lab.json_output() else contextlib.nullcontext()):
                try:
                    code = lab.execute(args)
                except Exception:
                    if lab.json_output():
                        self.output_tail = last_lines(lab, errors)
                    raise
        finally:
            lab.OUTPUT.update(op=kept[0], document=kept[1])
        try:
            document = json.loads(captured.getvalue())
        except ValueError:
            document = None
        return code, document if isinstance(document, dict) else None

    def env_command(self, tokens):
        code, document = self.command(tokens)
        if code:
            raise self.env_failure(code, document)
        return document or {}

    def env_failure(self, code, document):
        document = document or {}
        reason = document.get('reason') or ENVIRONMENT_STATE_CODES.get(document.get('state'), 'environment-broken')
        return Stop({'status': 'BLOCKED', 'reason': reason, 'exit_code': code,
                     'message': document.get('detail') or f'env failed with exit code {code}',
                     'remedy': document.get('next') or remedy(reason)})

    def choose(self, host, ids):
        if self.args.model:
            if self.args.model not in ids:
                raise stop(2, LabError(f'The server at {host} does not list the model {printable(self.args.model)}; it lists '
                                       f'{shown(ids)}', 'model-not-found'))
            return self.args.model
        if len(ids) == 1:
            return ids[0]
        raise stop(2, LabError(f'The server at {host} lists {len(ids)} models: {shown(ids)}', 'invalid-arguments',
                               'Run quickstart again with --model and one of the listed IDs.'))

    def ask(self, base_url, model):
        """The confirmation of a person: --yes, or one question on a terminal."""
        if self.args.yes:
            return True
        if not secret_store.has_terminal():
            return False
        print(printable(f'Use the model server {base_url} with the model {model}? [y/N] '), end='', file=sys.stderr, flush=True)
        return sys.stdin.readline().strip().lower() in ('y', 'yes')

    def unconfirmed(self, endpoint, declined=False):
        """Exit 11: the saved `endpoint` (or, when None, the one that --base-url names) waits for a person's yes."""
        why = 'the person did not confirm it' if declined else 'there is no terminal to ask a person on'
        if endpoint is not None:
            confirm = f'{self.python} env confirm --session {self.session}'
            # The endpoint is not in the message: a message hides every URL. `env status` prints it, and contacts nothing.
            message = f'The saved environment (model {printable(endpoint["model"])}) is not confirmed for this session, and {why}'
            advice = (f'Show the endpoint and the model to the person: `{self.python} env status --session {self.session} --no-check` '
                      f'prints both. On their yes run the confirm command, then `export PI_LAB_SESSION={self.session}` and run '
                      'the same quickstart command again.')
        else:
            words = ['quickstart']
            for option in ('base_url', 'host_base_url', 'model', 'pi_version', 'project', 'plan'):
                value = getattr(self.args, option)
                if value:
                    if option in ('project', 'plan'):  # the command may be pasted in another directory
                        value = os.path.abspath(os.path.expanduser(value))
                    words += ['--' + option.replace('_', '-'), value]
            words += (['--no-auth'] if self.args.no_auth else []) + (['--format', 'json'] if self.args.format == 'json' else [])
            # The session goes with it: in another shell the command would confirm a new one.
            confirm = f'PI_LAB_SESSION={shlex.quote(self.session)} {self.python} {shlex.join([*words, "--yes"])}'
            model = f', model {printable(self.args.model)}' if self.args.model else ''
            message = f'Using the model server that --base-url names{model} needs a person\'s confirmation, and {why}'
            if self.args.model:
                advice = ('Show the endpoint and the model to the person: the confirm command names both, and a message does '
                          'not print an address. On their yes run the confirm command; its --yes stands for that yes.')
            else:
                advice = ('The confirm command names the server only, not a model. List the models with '
                          f'`{self.python} env discover --base-url URL`, URL as this host reaches that server, show the person '
                          'the server and the model, and add --model ID to the command. On their yes run it; its --yes stands '
                          'for that yes.')
        self.extra['confirm_command'] = confirm
        return stop(lab_env.EXIT_NEEDS_CONFIRM, LabError(message, 'environment-needs-confirmation', advice))

    def classify(self, exc):
        if isinstance(exc, lab_env.EnvError):
            reason = exc.reason or ENVIRONMENT_STATE_CODES.get(exc.state, 'environment-broken')
            return {'status': 'BLOCKED', 'reason': reason, 'message': str(exc), 'remedy': exc.advice or remedy(reason),
                    'exit_code': lab_env.EXIT_CODES.get(exc.state, 2)}
        failure = self.lab.classify_failure(exc)
        message = failure['message'] if failure['kind'] != 'internal' else f'{failure["class"]}: {failure["message"]}'
        if self.current == 'image':  # later the notes of that step have it
            message = self.lab.with_move(message)
        return {'status': failure['status'], 'reason': failure['reason'], 'message': message,
                'remedy': failure['remedy'], 'exit_code': failure['exit_code']}

    def record(self, step_name, status, result, **detail):
        step = self.steps[STEPS.index(step_name)]
        step.update(status=status, result=result)
        if detail:
            step['detail'] = detail
        if not self.lab.json_output():
            print(printable(f'{step["step"]}/{len(STEPS)} {step_name}: {result}'), flush=True)

    def report(self, failure):
        document = {'schema': 1, 'document_type': 'quickstart_report', 'status': failure['status'] if failure else 'PASS',
                    'exit_code': failure['exit_code'] if failure else 0, 'reason': failure['reason'] if failure else None,
                    'remedy': failure['remedy'] if failure else None, 'session': self.session, 'steps': self.steps,
                    **self.extra}
        return self.redactor().value(document)

    def redactor(self):
        return self.lab.application_credentials.Redactor(secret_store.diagnostic_secrets())

    def print_failure(self, failure):
        redactor = self.redactor()

        def sanitize(text):
            return ' '.join(self.lab.failure_text(str(text), redactor).splitlines())

        confirm = redactor.value(self.extra['confirm_command']) if 'confirm_command' in self.extra else None
        if self.lab.json_output():
            record = {'status': failure['status'], 'reason': failure['reason'], 'phase': self.current,
                      'message': sanitize(failure['message']),
                      'remedy': sanitize(failure['remedy']) if failure['remedy'] else None,
                      'exit_code': failure['exit_code'], **({'confirm_command': confirm} if confirm else {})}
            print(json_text(redactor.value(record), ensure_ascii=False), file=sys.stderr)
            return
        where = f' phase={self.current}' if self.current else ''
        print(printable_line(f'{failure["status"]} [{failure["reason"]}]{where}: {sanitize(failure["message"])}'), file=sys.stderr)
        if failure['remedy']:
            print('Remedy: ' + printable_line(sanitize(failure['remedy'])), file=sys.stderr)
        if confirm:
            print('Confirm command: ' + printable_command(confirm), file=sys.stderr)


def last_lines(lab, stream, count=20):
    """The last lines that were written to this file, fit for a report: no key or address, printable, bounded."""
    stream.flush()
    size = stream.buffer.seek(0, os.SEEK_END)
    stream.buffer.seek(max(0, size - 65536))
    text = stream.buffer.read().decode('utf-8', 'replace')
    if size > 65536:  # the first line is cut and could hold part of a key
        rest = text.partition('\n')[2]
        if not rest.strip():  # one line is all there is: its end, far from the cut
            return [lab.printable(line)[-300:] for line in lab_env.redacted(text)[8192:].splitlines()[-count:]] or ['<REDACTED>']
        text = rest
    return [lab.printable(line)[:300] for line in lab_env.redacted(text).splitlines()[-count:]]


def outcome_line(result):
    """One line for a smoke or run result: its status, which stage ended it, and whether the checks passed."""
    status = result.get('status') or 'unknown'
    checks = reply_diagnostics.checks_text(result)
    if status == 'PASS':
        return f'PASS, {checks}'
    verdict = result.get('verdict') or {}
    reason = verdict.get('reason') or (result.get('infrastructure') or {}).get('reason') or 'unknown reason'
    where = f'stage {verdict["stage"]}' if verdict.get('stage') else f'the {verdict.get("phase") or "unknown"} phase'
    return f'{status}: {where} ended the run ({reason}); {checks}'


def failed_advice(step, result, reason):
    """What to do about a smoke or run that did not pass, besides looking at its status; '' when that is all."""
    verdict, run_dir = result.get('verdict') or {}, result.get('run_dir')
    outcome = verdict.get('outcome')
    # A smoke also ends as completed when every tool worked and only the last answer was cut or had no text.
    if reason == 'repeated_tool_call' or (step == 'smoke' and outcome == 'agent_incomplete' and reason == 'completed'
                                          and tool_missing(result)):
        return f'See "{TOOL_CALLS_GUIDE}" in references/TROUBLESHOOTING.md: the model needs working tool calls.'
    if reason == 'check-target-missing':
        return 'The directory that the check needs is not in the workspace any more.'
    if outcome == 'check_failed' and run_dir and verdict.get('stage'):
        return f'The check did not pass: read its logs in {os.path.join(run_dir, verdict["stage"])}{os.sep}.'
    return default_remedy(reason)


def tool_missing(result):
    """Whether the record says that an agent did not use a tool that it had to; a record of another shape says no."""
    agents = result.get('agents')
    rows = agents if isinstance(agents, list) else []
    entries = [row.get('errors') for row in rows if isinstance(row, dict)]
    return any(isinstance(text, str) and text.startswith(MISSING_TOOL)
               for errors in entries if isinstance(errors, list) for text in errors)


def shown(ids):
    listed = ', '.join(map(printable, ids[:SHOWN_MODELS]))
    return listed + (f' and {len(ids) - SHOWN_MODELS} more' if len(ids) > SHOWN_MODELS else '')


def merge_user_defaults(values):
    """Merge these keys into the user defaults file; every other key stays as it is. Returns its path.

    The file is written whole into a new file beside it and renamed over it, with its mode kept (0600 when new). A file
    that cli_defaults refuses (a link, another owner, damaged JSON, an unknown key) is refused with its path and left
    as it is."""
    path = lab_env.config_dir() / cli_defaults.USER_FILE
    existing = cli_defaults.read_file(cli_defaults.USER, path)
    document, mode = {'schema': cli_defaults.SCHEMA}, 0o600
    if existing is not None:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0))
            with os.fdopen(fd, 'rb') as source:
                mode = stat.S_IMODE(os.fstat(source.fileno()).st_mode)
                document = json.loads(source.read(cli_defaults.FILE_LIMIT + 1).decode('utf-8'))
        except (OSError, ValueError):
            document = None
        if not isinstance(document, dict):
            raise cli_defaults.refusal(f'The user file {path} changed while quickstart read it; it is left as it is',
                                       'Run quickstart again.')
    document.update(values)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0), mode)
        with os.fdopen(fd, 'w', encoding='utf-8') as target:
            os.fchmod(target.fileno(), mode)
            target.write(json.dumps(document, indent=2) + '\n')
            target.flush()
            os.fsync(target.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return path


def handler(args):
    lab = _lab()
    quickstart = Quickstart(lab, args)
    failure = quickstart()
    document = quickstart.report(failure)
    if failure is not None:
        quickstart.print_failure(failure)
    if lab.json_output():
        lab.emit_document(document)
    return failure['exit_code'] if failure is not None else 0
