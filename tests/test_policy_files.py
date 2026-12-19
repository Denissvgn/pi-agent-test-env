"""Repository policy and contributor templates state the decided content and no private material.

The issue forms are checked against the structure GitHub's form schema requires.
PyYAML is not a dependency, so the forms are read with a small reader that accepts
only the block mappings, sequences, quoted and plain scalars, booleans and empty
lists these files use; anything else fails the test rather than passing silently.
This does not prove that GitHub renders the forms; it proves the structure.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SEVEN_FILES = (
    'SECURITY.md',
    'CODE_OF_CONDUCT.md',
    '.github/ISSUE_TEMPLATE/bug.yml',
    '.github/ISSUE_TEMPLATE/pi-release.yml',
    '.github/ISSUE_TEMPLATE/config.yml',
    '.github/pull_request_template.md',
    '.github/CODEOWNERS',
)
REPORTING_URL = 'https://github.com/Denissvgn/pi-agent-test-env/security/advisories/new'


def read(relative):
    return (ROOT / relative).read_text(encoding='utf-8')


def parse_scalar(text):
    if text == '[]':
        return []
    if text in ('true', 'false'):
        return text == 'true'
    if len(text) >= 2 and text[0] == text[-1] and text[0] in '"\'':
        return text[1:-1]
    return text


class _Reader:
    """Indentation-based reader for the YAML subset used by the issue forms."""

    def __init__(self, text):
        self.lines = []
        for number, raw in enumerate(text.splitlines(), 1):
            if not raw.strip() or raw.lstrip().startswith('#'):
                continue
            indent = len(raw) - len(raw.lstrip(' '))
            self.lines.append([number, indent, raw.strip()])
        self.pos = 0

    def fail(self, message):
        number, _, content = self.lines[min(self.pos, len(self.lines) - 1)]
        raise ValueError('line %d: %s: %r' % (number, message, content))

    def block(self, indent):
        if self.pos >= len(self.lines):
            return None
        if self.lines[self.pos][2].startswith('-'):
            return self.sequence(indent)
        return self.mapping(indent)

    def sequence(self, indent):
        result = []
        while self.pos < len(self.lines) and self.lines[self.pos][1] == indent and self.lines[self.pos][2].startswith('-'):
            item = self.lines[self.pos][2][1:].strip()
            if item:
                # The item is a mapping whose first key sits two columns in.
                self.lines[self.pos] = [self.lines[self.pos][0], indent + 2, item]
                result.append(self.mapping(indent + 2))
            else:
                self.pos += 1
                result.append(self.block(self.lines[self.pos][1]))
        return result

    def mapping(self, indent):
        result = {}
        while self.pos < len(self.lines) and self.lines[self.pos][1] == indent:
            if self.lines[self.pos][2].startswith('-'):
                break
            match = re.match(r'^([A-Za-z0-9_-]+):(?:\s+(.*))?$', self.lines[self.pos][2])
            if match is None:
                self.fail('not a key')
            key, rest = match.group(1), match.group(2)
            if key in result:
                self.fail('duplicate key ' + key)
            self.pos += 1
            if rest is not None:
                result[key] = parse_scalar(rest)
            elif self.pos < len(self.lines) and self.lines[self.pos][1] > indent:
                result[key] = self.block(self.lines[self.pos][1])
            else:
                result[key] = None
        if self.pos < len(self.lines) and self.lines[self.pos][1] > indent:
            self.fail('unexpected indentation')
        return result


def parse_form(text):
    reader = _Reader(text)
    value = reader.block(0)
    if reader.pos != len(reader.lines):
        reader.fail('unparsed content')
    return value


ELEMENT_TYPES = {'markdown', 'textarea', 'input', 'dropdown', 'checkboxes'}
ATTRIBUTE_KEYS = {
    'markdown': {'value'},
    'input': {'label', 'description', 'placeholder', 'value'},
    'textarea': {'label', 'description', 'placeholder', 'value', 'render'},
    'dropdown': {'label', 'description', 'options', 'multiple', 'default'},
    'checkboxes': {'label', 'description', 'options'},
}


def form_problems(form):
    """Structure GitHub's issue form schema requires, as a list of messages."""
    problems = []
    for key in ('name', 'description'):
        if not isinstance(form.get(key), str) or not form.get(key).strip():
            problems.append(key + ' must be a non-empty string')
    body = form.get('body')
    if not isinstance(body, list) or not body:
        return problems + ['body must be a non-empty list']
    ids = []
    for index, element in enumerate(body):
        if not isinstance(element, dict):
            problems.append('element %d is not a mapping' % index)
            continue
        kind = element.get('type')
        if kind not in ELEMENT_TYPES:
            problems.append('element %d has unknown type %r' % (index, kind))
            continue
        attributes = element.get('attributes')
        if not isinstance(attributes, dict):
            problems.append('element %d has no attributes' % index)
            continue
        unknown = set(attributes) - ATTRIBUTE_KEYS[kind]
        if unknown:
            problems.append('element %d (%s) has unknown attributes %s' % (index, kind, sorted(unknown)))
        if kind == 'markdown':
            if 'id' in element:
                problems.append('markdown element %d must not have an id' % index)
            if not isinstance(attributes.get('value'), str) or not attributes['value'].strip():
                problems.append('markdown element %d needs attributes.value' % index)
            continue
        if not isinstance(attributes.get('label'), str) or not attributes['label'].strip():
            problems.append('element %d (%s) needs attributes.label' % (index, kind))
        element_id = element.get('id')
        if not isinstance(element_id, str) or not re.match(r'^[A-Za-z0-9_-]+$', element_id):
            problems.append('element %d (%s) needs an id of letters, digits, hyphens or underscores' % (index, kind))
        ids.append(element_id)
        validations = element.get('validations')
        if validations is not None:
            if not isinstance(validations, dict) or set(validations) - {'required'}:
                problems.append('element %d has bad validations' % index)
            elif 'required' in validations and not isinstance(validations['required'], bool):
                problems.append('element %d validations.required must be a boolean' % index)
        if kind == 'dropdown' and (not isinstance(attributes.get('options'), list) or not attributes['options']):
            problems.append('dropdown element %d needs options' % index)
    if len(ids) != len(set(ids)):
        problems.append('ids are not unique: %s' % sorted(i for i in set(ids) if ids.count(i) > 1))
    return problems


def elements_by_id(form):
    return {element['id']: element for element in form['body'] if element.get('id')}


class PolicyFileTests(unittest.TestCase):
    def test_security_policy_states_the_decided_content(self):
        text = read('SECURITY.md')
        self.assertIn('The latest release is supported with security updates.', text)
        self.assertIn(REPORTING_URL, text)
        self.assertIn('[security model](skill/references/SECURITY.md)', text)
        self.assertTrue((ROOT / 'skill/references/SECURITY.md').is_file())
        self.assertIn('Do not include credentials, keys, or other secrets in a public report.', text)
        # The policy must stay true before private reporting is enabled: the
        # reporting route is conditional, with a fallback that names no details.
        flat = ' '.join(text.split())
        self.assertRegex(flat, r'Report vulnerabilities through \[GitHub private vulnerability reporting\]\(' + re.escape(REPORTING_URL) + r'\)')
        self.assertRegex(flat, r'when (it is |private reporting is )?enabled')
        self.assertRegex(flat, r'(?i)otherwise,? open an issue without details and ask for a private channel')

    def test_bug_form_asks_for_the_decided_fields(self):
        form = parse_form(read('.github/ISSUE_TEMPLATE/bug.yml'))
        self.assertEqual(form_problems(form), [])
        fields = elements_by_id(form)
        for key in ('command', 'exit-code', 'version', 'platform', 'docker-version', 'expected'):
            self.assertIs(fields[key]['validations']['required'], True, key)
        self.assertIs(fields['reason-code']['validations']['required'], False)
        self.assertIn('--version', fields['version']['attributes']['description'])
        markdown = [e['attributes']['value'] for e in form['body'] if e['type'] == 'markdown']
        self.assertTrue(any('Do not paste keys' in value and 'addresses' in value for value in markdown))

    def test_release_form_asks_for_the_upstream_version_and_link(self):
        form = parse_form(read('.github/ISSUE_TEMPLATE/pi-release.yml'))
        self.assertEqual(form_problems(form), [])
        fields = elements_by_id(form)
        for key in ('upstream-version', 'upstream-link'):
            self.assertIs(fields[key]['validations']['required'], True, key)

    def test_config_disables_blank_issues(self):
        config = parse_form(read('.github/ISSUE_TEMPLATE/config.yml'))
        self.assertIs(config.get('blank_issues_enabled'), False)

    def test_pull_request_template_asks_the_decided_questions_in_order(self):
        text = read('.github/pull_request_template.md')
        headings = re.findall(r'^## (.+)$', text, re.M)
        self.assertEqual(headings, [
            'What changed?',
            'Acceptance evidence',
            'Did a path bound into the campaign identity change?',
            'Is a changelog fragment included?',
        ])
        self.assertIn('Answer yes or no.', text)

    def test_codeowners_names_the_owner_for_every_path(self):
        rules = [line.split() for line in read('.github/CODEOWNERS').splitlines()
                 if line.strip() and not line.lstrip().startswith('#')]
        self.assertTrue(rules)
        self.assertEqual(rules[0][0], '*')
        self.assertRegex(rules[0][1], r'^@[A-Za-z0-9-]+$')
        self.assertTrue(all(len(rule) >= 2 for rule in rules))

    def test_code_of_conduct_is_covenant_2_1_with_the_security_route(self):
        text = read('CODE_OF_CONDUCT.md')
        self.assertIn('Contributor Covenant', text)
        self.assertIn('version 2.1', text)
        self.assertIn('## Enforcement', text)
        enforcement = re.search(r'^## Enforcement\n(.*?)(?=^## )', text, re.M | re.S).group(1)
        self.assertIn(REPORTING_URL, enforcement)

    def test_each_seven_file_exists(self):
        for relative in SEVEN_FILES:
            with self.subTest(file=relative):
                self.assertTrue((ROOT / relative).is_file())

    def test_no_file_names_a_private_address_or_e_mail(self):
        patterns = {
            'e-mail address': r'[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+',
            'mailto link': r'mailto:',
            'IPv4 address': r'\b\d{1,3}(\.\d{1,3}){3}\b',
            'IPv6 loopback or address': r'(?<![\w:])::[0-9A-Fa-f]{1,4}\b|\b[0-9A-Fa-f]{1,4}(:[0-9A-Fa-f]{0,4}){3,7}\b',
            'private host name': r'\b[\w-]+\.(home|local|lan|internal|corp|localdomain|intranet)\b',
            'localhost': r'\blocalhost\b',
            'personal home path': r'/Users/|/home/|C:\\Users|~/',
        }
        for relative in SEVEN_FILES:
            text = read(relative)
            for label, pattern in patterns.items():
                with self.subTest(file=relative, pattern=label):
                    found = re.search(pattern, text)
                    self.assertIsNone(found, 'matched %r' % (found.group(0) if found else None))


class FormValidationTests(unittest.TestCase):
    """Each rule GitHub's form schema enforces is refused by the structure check."""

    VALID = '''name: Example
description: Example form
body:
  - type: markdown
    attributes:
      value: "Text"
  - type: input
    id: first
    attributes:
      label: First
    validations:
      required: true
'''

    def test_the_valid_example_passes(self):
        self.assertEqual(form_problems(parse_form(self.VALID)), [])

    def test_missing_label_is_refused(self):
        bad = self.VALID.replace('      label: First\n', '')
        self.assertTrue(form_problems(parse_form(bad)))

    def test_duplicate_id_is_refused(self):
        bad = self.VALID + '  - type: input\n    id: first\n    attributes:\n      label: Again\n'
        self.assertTrue(any('not unique' in p for p in form_problems(parse_form(bad))))

    def test_unknown_element_type_is_refused(self):
        bad = self.VALID.replace('type: input', 'type: text')
        self.assertTrue(form_problems(parse_form(bad)))

    def test_dropdown_without_options_is_refused(self):
        bad = self.VALID.replace('type: input', 'type: dropdown')
        self.assertTrue(any('options' in p for p in form_problems(parse_form(bad))))

    def test_unreadable_structure_raises(self):
        with self.assertRaises(ValueError):
            parse_form('name: x\n  stray: y\n')


if __name__ == '__main__':
    unittest.main()
