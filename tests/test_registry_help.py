"""Registry help and documentation limit stability to the exercised cases."""

from pathlib import Path
import subprocess
import sys
import unittest


SKILL = Path(__file__).resolve().parents[1] / 'skill'


class RegistryHelpTests(unittest.TestCase):
    def help_text(self, *args):
        result = subprocess.run(
            [sys.executable, str(SKILL / 'scripts/pi_lab.py'), *args, '--help'],
            env={'COLUMNS': '80', 'HOME': '/unused', 'PI_LAB_LOCK_FILE': '/unused/operation.lock',
                 'PYTHONDONTWRITEBYTECODE': '1'},
            capture_output=True, text=True, check=True, timeout=30,
        )
        self.assertEqual(result.stderr, '')
        return ' '.join(result.stdout.split())

    def test_top_level_help_names_the_three_limited_stable_cases(self):
        overview = self.help_text()
        for entry in (
            'registry-inspect Inspect offline (stable only for a healthy, nonempty registry on a dedicated lease)',
            'registry-recover Reconcile ownership (stable only for the tested killed-owner case on a dedicated lease)',
            'registry-compact Archive released records (stable only for the tested dry-run then manual sequence on a dedicated lease)',
        ):
            with self.subTest(entry=entry):
                self.assertIn(entry, overview)

    def test_command_help_has_both_the_exercised_case_and_its_limits(self):
        cases = {
            'registry-inspect': (
                'healthy, nonempty registry', 'no pending records', 'left the registry unchanged',
                'Inspection in other registry states is experimental.',
            ),
            'registry-recover': (
                'new receipt directory', 'killed owner left a running container',
                'removed the container, released the records, and wrote the receipt',
                'The next admission succeeded.', 'Other recovery states are experimental.',
            ),
            'registry-compact': (
                '--dry-run', 'A dry run changed nothing, then manual compaction',
                'left the unreleased one untouched', 'The next admission reconciled that record and succeeded.',
                'Automatic compaction and other registry states are experimental.',
            ),
        }
        for command, phrases in cases.items():
            with self.subTest(command=command):
                help_text = self.help_text(command)
                self.assertIn('existing dedicated lease', help_text)
                for phrase in phrases:
                    self.assertIn(phrase, help_text)

    def test_documentation_preserves_the_experimental_scope(self):
        entry = (SKILL / 'SKILL.md').read_text()
        recovery = (SKILL / 'references/REGISTRY-RECOVERY.md').read_text()
        experimental = (SKILL / 'references/EXPERIMENTAL.md').read_text()
        stability = (SKILL / 'QUALIFICATION.md').read_text().split('## Stable ', 1)[0]
        self.assertIn('references/REGISTRY-RECOVERY.md#qualification-scope', entry)
        self.assertIn('references/REGISTRY-RECOVERY.md#qualification-scope', stability)
        self.assertIn('killed owner left a running container', stability)
        self.assertIn('then manual compaction', stability)
        for page in (entry, recovery, experimental, stability):
            with self.subTest(page=page.splitlines()[0]):
                for term in ('automatic compaction', '`leftovers`', '`cleanup --run`'):
                    self.assertIn(term, page.lower())
        self.assertIn('Other registry states', recovery)
        self.assertIn('states the campaign did not produce', experimental)
        self.assertIn('states the campaign did not produce', stability)
