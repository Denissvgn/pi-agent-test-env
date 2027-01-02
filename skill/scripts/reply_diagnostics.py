"""User-facing explanations from retained assistant stop and invocation evidence."""
from usage_contract import COUNT_LIMIT


def _object(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _token_count(value, *, minimum=0):
    return value if type(value) is int and minimum <= value <= COUNT_LIMIT else None


def _missing_tool(errors):
    return any(isinstance(error, str) and error.startswith(
        ('Required successful tool missing: ', 'Required successful tools missing: '))
        for error in _list(errors))


def findings(result):
    """Project typed evidence, leaving verdicts and scores to the run record."""
    rows = []
    source = result.get('reply_cap_source')
    if 'application_execution' in result:
        source = 'compiled-plan'
    for agent in map(_object, _list(result.get('agents'))):
        stage = agent.get('logs') or agent.get('name')
        process = _object(agent.get('process'))
        evidence = _object(process.get('evidence'))
        traces = [_object(segment['evidence']) for segment in map(_object, _list(process.get('segments')))
                  if isinstance(segment.get('evidence'), dict)] or [evidence]
        stage = stage if isinstance(stage, str) and stage else None
        cuts = [(trace, _list(trace.get('unsuccessful_messages')).count('length')) for trace in traces]
        cuts = [(trace, count) for trace, count in cuts if count]
        if cuts:
            cap = _token_count(_object(result.get('endpoint')).get('max_tokens'), minimum=1)
            if source in ('inference-binding', 'compiled-plan') or 'inference_binding' in agent:
                cap = None  # The run endpoint can differ from this stage's endpoint.
            limits = {_token_count(trace.get('requested_reply_cap'), minimum=1) or cap for trace, _ in cuts}
            requested = limits.pop() if len(limits) == 1 else None
            reported = sorted({value for trace, count in cuts
                               for value in map(_token_count, _list(trace.get('length_stop_output_tokens'))[:count])
                               if value is not None})
            rows.append({'stage': stage, 'kind': 'reply_truncated', 'stop_reason': 'length',
                         'count': sum(count for _, count in cuts),
                         'requested_reply_cap': requested, 'reported_output_tokens': reported,
                         'remedy': cap_remedy(source, requested, reported)})
        if agent.get('invocation_verified') is True or evidence.get('completion_verified') is True:
            continue
        if traces[-1].get('empty_final_reply') is True:
            rows.append({'stage': stage, 'kind': 'empty_final_reply',
                         'remedy': 'Ask for a nonempty final answer. If this persists, check the model’s response settings or choose another model.'})
        if any(_missing_tool(errors) for errors in (agent.get('errors'), evidence.get('errors'), traces[-1].get('errors'))):
            rows.append({'stage': stage, 'kind': 'required_tool_missing',
                         'remedy': 'Check that the model supports the required tool calls. See "The model makes no tool calls" in references/TROUBLESHOOTING.md.'})
    return rows


def cap_remedy(source, requested, reported):
    if requested is None or (reported and reported[0] < requested):
        return ('Check the provider’s output limit and the remaining context. '
                'Shorten the prompt or use a larger loaded context window if space is tight.')
    if source == 'saved-environment':
        return 'If the provider and context window allow it, raise the reply cap with env save --max-tokens, confirm the environment, and run again.'
    if source == 'endpoint-file':
        return 'If the provider and context window allow it, raise max_tokens in the endpoint file and run again.'
    if source in ('inference-binding', 'compiled-plan'):
        return 'If the provider and context window allow it, raise max_tokens in the stage’s inference configuration and revalidate it before running again.'
    return 'If the provider and context window allow it, raise the configured reply cap and run again.'


def explanation(row):
    if row['kind'] == 'empty_final_reply':
        return 'The final reply ended normally but contained no answer text.'
    if row['kind'] == 'required_tool_missing':
        return 'The agent did not complete all required tool calls.'
    count = row['count']
    reply = 'a reply' if count == 1 else f'{count} replies'
    requested = row['requested_reply_cap']
    cap = f'{requested} tokens' if requested is not None else 'unknown'
    text = f'The provider cut {reply} (stop reason length). Requested reply cap: {cap}.'
    tokens = row['reported_output_tokens']
    if tokens:
        amount = str(tokens[0]) if len(tokens) == 1 else f'{tokens[0]}–{tokens[-1]}'
        text += f' Reported output at the cut: {amount} tokens.'
    return text


def stage_text(row):
    return f'Stage {row["stage"]}: {explanation(row)}' if row['stage'] else explanation(row)


def checks_text(result):
    scoring = _object(result.get('scoring')).get('status')
    if scoring == 'completed':
        status = _object(result.get('task_result')).get('status')
        if status == 'pass':
            return 'the checks passed'
        if status in ('fail', 'partial'):
            return 'the checks failed'
    elif scoring:
        return 'the checks did not run to a result'
    return 'the check outcome was not recorded'


def text_lines(result, rows):
    if not rows:
        return []
    lines = [f'{result.get("status", "UNKNOWN")}: {checks_text(result)}.']
    for row in rows:
        lines += [stage_text(row), f'Remedy: {row["remedy"]}']
    return lines
