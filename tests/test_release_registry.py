"""Reviewed Pi release registry: frozen identities and complete entries.

Receipts and sealed results bind each reviewed release's contract identities,
so neither a refactor nor a later release may change them. The frozen lines are in
tests/fixtures/reviewed-identities.json, where tools/pi_release_adopt.py appends one
for each newly adopted release. Nothing is inherited from an earlier release.
"""
import copy
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'skill/scripts'), str(ROOT / 'skill/runtime'), str(ROOT / 'tools')]
import application_contracts  # noqa: E402
import application_runtime_contracts  # noqa: E402
import native_tool_contracts  # noqa: E402
import pi_contract  # noqa: E402
import pi_release_adopt  # noqa: E402
import release_contracts  # noqa: E402

# Never edit a line once its release is admitted; "entry" covers the canonical JSON of the
# complete registry entry, including fields no identity holds.
REVIEWED_IDENTITIES = json.loads((ROOT / pi_release_adopt.IDENTITIES).read_text(encoding='utf-8'))
# SHA-256 of the canonical JSON of each line that the code of release v4.10.0 computes. These
# hold the first three lines where there is no Git history to compare with.
LINES_AT_V4_10_0 = {
    '0.87.1': 'b4f4af7860a86ee5f733a75366b004c68838d7277c5cd8b7a08335d12f1f952b',
    '1.2.0': '94ccb89980c5e3ede4584e5aa9eb0171810ab9dd5e6c1e6973aaba47b7b799b5',
    '1.5.2': 'fde85727f9dcfb62535e11af79eb137ed947c840b4f5f89400f3a6c76ab31ad3',
}


def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def identities(release):
    return {'release': release_contracts.identity(release)['sha256'],
            'native_tools': native_tool_contracts.identity(release)['sha256'],
            'application_runtime': application_runtime_contracts.identity(release)['sha256'],
            'entry': canonical(release_contracts.entry(release)),
            'tool_schemas': {name: hashlib.sha256(native_tool_contracts.canonical(tool['parameters'])).hexdigest()
                             for name, tool in native_tool_contracts.contract(release)['tools'].items()}}


def branch_point():
    """The commit where this checkout left main, or None without Git, the ref or their common history."""
    if not (ROOT / '.git').exists():
        return None
    for ref in ('origin/main', 'main'):
        try:
            found = subprocess.run(['git', '-C', str(ROOT), 'merge-base', 'HEAD', ref], capture_output=True, text=True)
        except OSError:
            return None
        if found.returncode == 0:
            return found.stdout.strip()
    return None


class FrozenIdentityTests(unittest.TestCase):
    def test_every_reviewed_release_has_frozen_identities_in_order(self):
        self.assertEqual(tuple(REVIEWED_IDENTITIES), release_contracts.RELEASES,
                         'Adopt a release with tools/pi_release_adopt.py, which freezes its line')

    def test_reviewed_identities_are_frozen(self):
        for release, expected in REVIEWED_IDENTITIES.items():
            with self.subTest(release=release):
                self.assertEqual(identities(release), expected)

    def test_the_first_three_lines_are_those_of_release_4_10_0(self):
        self.assertEqual({release: canonical(line) for release, line in REVIEWED_IDENTITIES.items()
                          if release in LINES_AT_V4_10_0}, LINES_AT_V4_10_0)
        self.assertEqual({release: canonical(identities(release)) for release in LINES_AT_V4_10_0}, LINES_AT_V4_10_0)

    def test_no_line_that_exists_on_main_was_changed_or_removed(self):
        base = branch_point()
        if base is None:
            self.skipTest('no Git history of main here; LINES_AT_V4_10_0 holds the first three lines, and later '
                          'lines are only compared with the contracts of this tree')
        before = pi_release_adopt.lines_at(ROOT, base)
        if not before:
            self.skipTest('main has no frozen lines in this file yet; LINES_AT_V4_10_0 holds them')
        self.assertEqual(pi_release_adopt.append_only_problems(before, REVIEWED_IDENTITIES), [])


class RegistryTests(unittest.TestCase):
    def table(self):
        return {release: release_contracts.entry(release) for release in release_contracts.RELEASES}

    def test_every_entry_states_every_field(self):
        self.assertEqual(release_contracts.check_registry(self.table()), release_contracts.RELEASES)
        for release in release_contracts.RELEASES:
            with self.subTest(release=release):
                value = release_contracts.entry(release)
                self.assertEqual(set(value), set(release_contracts.ENTRY_FIELDS))
                self.assertTrue(all(type(value[field]) in (kind if type(kind) is tuple else (kind,))
                                    for field, kind in release_contracts.ENTRY_FIELDS.items()))

    def test_incomplete_malformed_or_unordered_tables_are_refused(self):
        newest = release_contracts.RELEASES[-1]
        cases = {
            'missing field': lambda table: table[newest].pop('early_session_file'),
            'extra field': lambda table: table[newest].update(inherits='0.87.1'),
            'wrong type': lambda table: table[newest].update(transient_retries=1),
            'short commit': lambda table: table[newest].update(upstream_commit='abc123'),
            'unknown settlement': lambda table: table[newest].update(settlement_aborted='optional'),
            'common flag': lambda table: table[newest].update(extra_cli_flags=('--offline',)),
            'bad digest': lambda table: table[newest]['native_tool_sources'].update({'packages/x.ts': 'f' * 63}),
            'escaping path': lambda table: table[newest]['application_runtime_sources'].update({'../x.ts': '0' * 64}),
            'bad profile': lambda table: table[newest].update(fixture_profile='../profile.json'),
            'partial validator pin': lambda table: table[newest].update(pi_schema={'version': '1.5.2'}),
            'validator pin type': lambda table: table[newest].update(pi_schema=['1.5.2']),
            'missing constructor pin': lambda table: table[newest].update(typebox=None),
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                table = self.table()
                change(table)
                with self.assertRaisesRegex(ValueError, f'Reviewed Pi {re.escape(newest)} entry'):
                    release_contracts.check_registry(table)
        for name, table in {'unordered': dict(reversed(list(self.table().items()))),
                            'inexact version': {'1.2': release_contracts.entry(newest)}, 'empty': {}}.items():
            with self.subTest(case=name), self.assertRaises(ValueError):
                release_contracts.check_registry(table)

    def test_entries_are_copies(self):
        release = release_contracts.RELEASES[-1]
        value = release_contracts.entry(release)
        before = copy.deepcopy(value)
        value['native_tool_sources'].clear()
        value['typebox']['version'] = 'changed'
        self.assertEqual(release_contracts.entry(release), before)
        with self.assertRaisesRegex(ValueError, re.escape(f'({release_contracts.describe()})')):
            release_contracts.entry('0.0.1')

    def test_contracts_are_built_only_from_entries(self):
        for release in release_contracts.RELEASES:
            with self.subTest(release=release):
                value, selected = release_contracts.contract(release), release_contracts.entry(release)
                for field in ('upstream_commit', 'revision', 'session_version', 'settlement_aborted',
                              'numeric_reasoning_budgets', 'sampling'):
                    self.assertEqual(value[field], selected[field])
                self.assertEqual(value['extra_cli_flags'], list(selected['extra_cli_flags']))
                self.assertEqual(value['required_flags'],
                                 list(release_contracts.COMMON_FLAGS) + list(selected['extra_cli_flags']))
                self.assertEqual(value['reasoning_levels'], list(selected['reasoning_levels']))
                native = native_tool_contracts.contract(release)
                self.assertEqual((native['upstream_commit'], native['source_pins'], native['typebox']),
                                 (selected['upstream_commit'], selected['native_tool_sources'], selected['typebox']))
                # Only a release that validates with pi-schema states it, so earlier identities stay fixed.
                if selected['pi_schema'] is None:
                    self.assertNotIn('pi_schema', native)
                else:
                    self.assertEqual(native['pi_schema'], selected['pi_schema'])
                self.assertEqual(application_runtime_contracts.contract(release)['source_pins'],
                                 selected['application_runtime_sources'])

    def test_release_lists_follow_the_registry(self):
        self.assertIs(application_contracts.RELEASES, release_contracts.RELEASES)
        self.assertEqual(pi_contract.TRANSIENT_RETRY_RELEASES,
                         tuple(release for release in release_contracts.RELEASES
                               if release_contracts.entry(release)['transient_retries']))
        self.assertEqual(set(application_runtime_contracts.SOURCE_PINS), set(release_contracts.RELEASES))

    def test_fixture_profile_declarations_match_their_release(self):
        profiles = ROOT / 'skill/assets/profiles/fixture-lookup'
        for release in release_contracts.RELEASES:
            with self.subTest(release=release):
                declared = json.loads((profiles / release_contracts.entry(release)['fixture_profile']).read_text())
                self.assertEqual(declared['components'], [release_contracts.contract(release)['fixture_component']])

    def test_tool_budget_extension_admits_exactly_the_reviewed_releases(self):
        source = (ROOT / pi_release_adopt.BUDGET).read_text(encoding='utf-8')
        listed = re.findall(r'^const PI_RELEASES = \[([^\]]*)\];$', source, re.M)
        self.assertEqual(len(listed), 1)
        self.assertEqual(re.findall(r"'([^']+)'", listed[0]), list(release_contracts.RELEASES),
                         'Run python3 tools/pi_release_adopt.py apply')
        self.assertEqual(re.findall(r'\bPI_RELEASES\b.*', source)[1:], ['PI_RELEASES.includes(value.pi_release)'])

    def test_describe_lists_releases_for_messages(self):
        self.assertEqual(release_contracts.describe(['1.0.0']), '1.0.0')
        self.assertEqual(release_contracts.describe(['1.0.0', '1.1.0']), '1.0.0 or 1.1.0')
        self.assertEqual(release_contracts.describe(['1.0.0', '1.1.0', '1.2.0']), '1.0.0, 1.1.0 or 1.2.0')
        self.assertEqual(release_contracts.describe(), release_contracts.describe(release_contracts.RELEASES))


if __name__ == '__main__':
    unittest.main()
