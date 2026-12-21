"""Offline admission of a `run` command line.

`check` refuses, before a lease is taken, a directory is made, Docker is asked or a model is
contacted, every command line that no run could carry out: missing options, a plan that does not
validate, a missing project, an endpoint file that does not parse, options that contradict each
other. It runs the validators of the run itself, never a second copy of them, so a command line that
a run accepts today is accepted here. What only the host can tell stays with the run: the Docker
daemon and its resources, the image and its Pi release, the saved environment, the key and the
endpoint, and the copy of the project.

It reads files (the plan, the endpoint, the profile, the project) and writes nothing.
"""
import copy
from dataclasses import dataclass
from pathlib import Path

from diagnostics import LabError
import input_rules
import release_contracts
import scoring


@dataclass
class Admitted:
    """What `check` established, for the dry run to show."""
    project: Path
    plan_path: Path | None = None
    plan: dict | None = None          # the plan a run would use: overrides and profile tools applied
    profile: dict | None = None
    endpoint: dict | None = None      # only when --endpoint names a file
    endpoint_document: dict | None = None  # the same file as written, before templates are expanded
    policy: dict | None = None        # the requested resource policy, before the Docker allocation clamps it
    overrides: dict | None = None
    compiled: dict | None = None
    environment: dict | None = None   # the project environment of the image probe


def missing_options(args) -> list[str]:
    """The options a run needs and the command line leaves out."""
    missing = []
    if not getattr(args, 'project', None):
        missing.append('--project')
    if not getattr(args, 'plan', None) and not getattr(args, 'compiled_plan', None):
        missing.append('one of --plan or --compiled-plan')
    return missing


def check(lab, args) -> Admitted:
    """Refuse a `run` that cannot start. Raises LabError (or the error of the validator that refused)."""
    missing = missing_options(args)
    if missing:
        raise LabError('run needs ' + ' and '.join(missing), 'invalid-arguments')
    project = lab.checked_path(Path(args.project))
    if args.compiled_plan:
        return _compiled(lab, args, project)
    return _plan(lab, args, project)


def _compiled(lab, args, project) -> Admitted:
    import application_dispatch
    import application_preparation
    application_dispatch.check_options(args, lab)
    overrides = lab.budget_overrides(args)
    selected = application_preparation.load_compiled(args.compiled_plan, verify_runner=True)
    args._checked_compiled = selected
    if not project.is_dir():
        raise LabError('Choose a project directory', 'invalid-project')
    policy = lab.requested_policy(args)
    lab.require_lease_outside_project(args)
    return Admitted(project=project, policy=policy, overrides=overrides, compiled=selected)


def _plan(lab, args, project) -> Admitted:
    import agent_profiles
    import application_credentials
    import browser_security
    import egress
    import indexed_execution
    import outcomes
    overrides = lab.budget_overrides(args)
    policy = lab.requested_policy(args)
    lab.require_lease_outside_project(args)
    profile = lab.profile_for_run(args)
    args._checked_profile = copy.deepcopy(profile)
    args._loaded_plan = getattr(args, '_loaded_plan', None) or lab.read_input(lab.load_plan, 'invalid-plan', args.plan)
    path, raw = args._loaded_plan
    if raw.get('schema') == 2:
        args._indexed_plan_selection = not bool(getattr(args, 'inference_env', None))
    plan = lab.validate_plan(raw, path.parent, profile)
    args._checked_plan = copy.deepcopy(plan)
    if getattr(args, 'inference_env', None) or getattr(args, '_indexed_plan_selection', False):
        indexed_execution.check_selection(args)
        indexed_execution.check_plan_selection(args, plan, None)
    overrides = lab.budget_overrides(args, plan) or overrides
    plan = agent_profiles.apply(plan, profile)
    lab.require_run_user(args)
    if args.platform is not None:
        lab.require_supported_platform(args.platform)
    browser_security.requested(args)
    endpoint = document = None
    if args.endpoint:
        document = lab.read_input(lab.load_endpoint_document, 'invalid-endpoint', lab.input_path(Path(args.endpoint)))
        endpoint = lab.read_input(lab.normalize_endpoint, 'invalid-endpoint', document)
        args._checked_endpoint = copy.deepcopy(endpoint)
        args._endpoint_templates = input_rules.templates(document)
        if args.network == egress.MODE:
            egress.admit(lab, args, endpoint, plan)
    _some_release(lab, args, profile, endpoint)
    if getattr(args, 'environment', None):
        args._checked_environment = lab.read_input(lab.load_environment, 'invalid-environment-file', Path(args.environment))
    environment = lab.environment_for_run(args)
    if not project.is_dir():
        raise LabError(f'The project is not a directory: {project}', 'invalid-project')
    lab.require_project_directory(project)
    if args.in_place:
        lab.check_in_place_tree(project)
    lab.secret_store_outside(project, args)
    if not (getattr(args, 'inference_env', None) or getattr(args, '_indexed_plan_selection', False)):
        application_credentials.check_declarations(plan, (endpoint or {}).get('api_key_env'), args.in_place)
    try:
        outcomes.evidence_destination(args)
    except ValueError:
        raise LabError('The results directory is the project or lies inside it: pass --results-dir outside the project',
                       'evidence_destination_unavailable') from None
    lab.check_project_contract(project, plan)
    lab.require_stage_networking(plan, args)
    # Scorer files are read once, here, and handed to the run's freeze; one that cannot be read refuses the plan,
    # and so does one outside the directory of the plan and the project.
    for check in plan['checks']:
        if check.get('scorer'):
            input_rules.confine_assets(check['scorer'], check['name'], path.parent, project)
    args._checked_scorers = {index: (copy.deepcopy(check['scorer']), scoring.read_assets(check['scorer']))
                             for index, check in enumerate(plan['checks']) if check.get('scorer')}
    args._resource_request = copy.deepcopy(policy)  # the run takes the limits it was checked with
    return Admitted(project=project, plan_path=path, plan=plan, profile=profile, endpoint=endpoint,
                    endpoint_document=document, policy=policy, overrides=overrides, environment=environment)


def _some_release(lab, args, profile, endpoint) -> None:
    """Refuse the event contract, endpoint settings or agent profile that no reviewed Pi release accepts.

    A run learns the release from the image and applies the same three checks to it. The image is not read
    here, so only a refusal that every reviewed release shares can be decided; the newest release speaks."""
    refusal = None
    for release in release_contracts.RELEASES:
        try:
            lab.require_event_contract(args.event_contract, release)
            if endpoint is not None:
                lab.model_receipt(endpoint, release)
            lab.require_profile_admitted(profile, release)
            return
        except LabError as exc:
            refusal = exc
    raise refusal
