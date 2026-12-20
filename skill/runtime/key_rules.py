"""Which secret values are removed from output: the one rule, for the host and for the containers.

Redaction replaces a value wherever it occurs. A very short inference key, such as the dummy key of a local
server, occurs inside ordinary words: with the key `test` the model id `test-model` is damaged and a correct
trace fails its checks. Such a key is left alone and the record says so; every other secret is still removed.
"""
MINIMUM_KEY_LENGTH = 8
SKIPPED = 'skipped_short_key'


def redactable(value):
    """Whether a secret value is long enough to be replaced wherever it occurs."""
    return bool(value) and len(value) >= MINIMUM_KEY_LENGTH


def authorization(key):
    """The header that carries a key. A key with a line break is refused here: the standard library would refuse
    it too, with a message that quotes the whole header."""
    if '\n' in key or '\r' in key:
        raise ValueError('The key contains a line break; no request was sent')
    return 'Bearer ' + key


def skips_redaction(values):
    """Whether one of these secret values stays readable in output because it is too short."""
    return any(value and not redactable(value) for value in values)
