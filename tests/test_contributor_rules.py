"""Contributor documentation states the working rules and the numbers the tools compute.

The checks read CONTRIBUTING.md and skill/references/PULL-REQUESTS.md with
whitespace collapsed, so rewrapping a paragraph keeps them green while removing
or reversing a rule fails them.
"""
import inspect
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'tools/qualification'), str(ROOT / 'skill/scripts'), str(ROOT / 'skill/runtime')]
import indexed
import ownership_registry
import release_contracts

CAMPAIGN_PATHS = ('skill/scripts', 'skill/runtime', 'skill/assets', 'skill/docker', 'skill/examples', 'tools/qualification')


def read(relative):
    return (ROOT / relative).read_text(encoding='utf-8')


def squash(text):
    """Collapse whitespace and drop Markdown emphasis so prose patterns survive rewrapping."""
    return ' '.join(text.replace('`', '').replace('**', '').split())


def assert_found(case, pattern, text, flags=0):
    """Fail with the pattern only; the documents are too long to print."""
    case.assertIsNotNone(re.search(pattern, text, flags), 'Not found: ' + pattern)


def assert_absent(case, pattern, text, flags=0):
    case.assertIsNone(re.search(pattern, text, flags), 'Unexpected: ' + pattern)


def prose(text):
    """The text without fenced code blocks, so a command cannot stand in for a sentence."""
    return re.sub(r'```.*?```', '', text, flags=re.S)


def sentences(text):
    return [part for part in re.split(r'(?<=[.;:])\s+', squash(text)) if part]


def section(text, heading):
    """Body of the '## heading' section, up to the next level-two heading."""
    match = re.search(r'^## ' + re.escape(heading) + r'\n(.*?)(?=^## |\Z)', text, re.M | re.S)
    if match is None:
        raise AssertionError('Missing section: ' + heading)
    return match.group(1)


def units(text):
    """Blocks of a document: paragraphs, list items, and fenced code kept with the paragraph before it."""
    result = []
    in_fence = False
    for chunk in re.split(r'\n\s*\n', text):
        fences = chunk.count('```')
        if result and (in_fence or chunk.lstrip().startswith('```')):
            result[-1] += '\n\n' + chunk
        else:
            result.append(chunk)
        if fences % 2:
            in_fence = not in_fence
    expanded = []
    for block in result:
        items = re.split(r'\n(?=\d+\. )', block)
        expanded.extend(items if len(items) > 1 else [block])
    return expanded


def unit_with(text, anchor):
    found = [unit for unit in units(text) if anchor in unit or squash(anchor) in squash(unit)]
    if not found:
        raise AssertionError('Anchor not found: ' + anchor)
    return squash(found[0])


CONTRIBUTING = read('CONTRIBUTING.md')
PULL_REQUESTS = read('skill/references/PULL-REQUESTS.md')
DOCUMENTS = {'CONTRIBUTING.md': CONTRIBUTING, 'PULL-REQUESTS.md': PULL_REQUESTS}

# Each rule is a list of patterns that every document must match.
RULES = {
    'one task, one branch, one pull request': [
        r'one task[, ]+(has )?one branch(,| and) (one )?pull request[^.]*against main',
        r'changes only what its task names',
    ],
    'related tasks may share one pull request as a batch': [
        r'related tasks may share one branch and one pull request as a batch',
        r'each task keeps its own commit range and its own review of record',
        r'pull request text lists each range',
    ],
    'independent review of record': [
        r"independent reviewer(\'s acceptance of| accepts) the change against its acceptance criteria",
        r'reviewer is never the author',
        r'(that acceptance|the acceptance) is the review of record|the review of record is an independent reviewer',
    ],
    'merge on the exact head with a merge commit': [
        r'every required check is green',
        r'gh pr merge \S+ --merge --match-head-commit \S+',
        r'keep the branch',
    ],
    'changelog fragment, never the changelog': [
        r'adds one changelog fragment[^.]*never edits (skill/)?CHANGELOG\.md',
    ],
    'manifest regenerated for package changes': [
        r'pull request that changes (package )?files( under skill/)? regenerates (skill/)?MANIFEST\.sha256',
        r'other pull requests leave (skill/)?MANIFEST\.sha256 alone',
    ],
    'new commands are modules': [
        r'new commands are added as modules, not by editing the parser',
    ],
    'campaign identity freeze': [
        r'only documentation outside (those|the campaign identity) paths merges',
        r'until (its|the) campaign is finished',
    ],
    'a begun or failed campaign is not resumed': [
        r'campaign that has begun or failed is never resumed or repaired',
    ],
    'public text names no private material': [
        r'names no workstation, private project, internal identifier or personal path',
    ],
}


class WorkingRuleTests(unittest.TestCase):
    def test_each_rule_is_stated_in_both_documents(self):
        for name, patterns in RULES.items():
            for document, text in DOCUMENTS.items():
                flat = squash(text)
                for pattern in patterns:
                    with self.subTest(rule=name, document=document, pattern=pattern):
                        assert_found(self, pattern, flat, re.I)

    def test_campaign_identity_paths_are_named_together(self):
        for document, text in DOCUMENTS.items():
            with self.subTest(document=document):
                named = [s for s in sentences(text) if 'source identity' in s]
                self.assertTrue(any(all(path in s for path in CAMPAIGN_PATHS) for s in named), named)
        for path in CAMPAIGN_PATHS:
            self.assertTrue((ROOT / path).is_dir(), path)

    def test_no_sentence_requires_a_copilot_review(self):
        for document, text in DOCUMENTS.items():
            flat = squash(text)
            with self.subTest(document=document):
                mentions = [s for s in sentences(text) if 'copilot' in s.lower()]
                self.assertTrue(mentions)
                for sentence in mentions:
                    assert_found(self, r'is read when one arrives', sentence)
                    assert_absent(self, r'\b(requires?|required|must|needs?|waive[sd]?|before (a|the) merge)\b', sentence, re.I)
                assert_found(self, r'automatic Copilot review is read when one arrives.{0,200}?(absence|quota).{0,150}?does not block a merge', flat, re.I)


    def test_the_merge_rule_names_the_ci_gate_in_prose(self):
        # The command blocks also carry the option, so the sentences are checked without them.
        for document, text in DOCUMENTS.items():
            with self.subTest(document=document):
                assert_found(self, r'--require-check ci-ok', squash(prose(text)), re.I)
        rule = unit_with(CONTRIBUTING, 'the review gate passes with')
        assert_found(self, r'review gate passes with --require-check ci-ok and the review of record', rule)

    def test_the_manifest_rule_has_no_contrary_statement(self):
        for document, text in DOCUMENTS.items():
            with self.subTest(document=document):
                for sentence in sentences(prose(text)):
                    if re.match(r'other pull requests', sentence, re.I):
                        assert_found(self, r'^other pull requests leave (skill/)?MANIFEST\.sha256 alone[.;]?$', sentence, re.I)
                    assert_absent(self, r'\b(every|each|all|any) pull requests? (also )?(regenerates?|must regenerate)\b', sentence, re.I)
                    assert_absent(self, r'\bMANIFEST\.sha256\b.*\b(is|are) (regenerated|rewritten) (only )?(when|at|by) (the )?release', sentence, re.I)

    def test_adopting_a_release_takes_at_most_five_steps_and_marks_the_one_that_needs_docker(self):
        steps = [unit for unit in units(section(CONTRIBUTING, 'Adopting a new Pi release')) if re.match(r'\d+\. ', unit)]
        self.assertEqual([step.split('.')[0] for step in steps], [str(number + 1) for number in range(len(steps))])
        self.assertTrue(1 < len(steps) <= 5, len(steps))
        marked = [step for step in steps if re.search('needs docker', step, re.I)]
        self.assertEqual(len(marked), 1)
        assert_found(self, r'pi_tools_dump\.py --image', marked[0])
        self.assertEqual(sum('pi_release_adopt.py apply --intake' in step for step in steps), 1)

    def test_adopting_a_release_regenerates_the_manifest_in_the_same_pull_request(self):
        # Adoption steps 4 and 5 change files under skill/, so the strict package check needs a new manifest.
        step = unit_with(CONTRIBUTING, 'Update the documentation')
        assert_found(self, r'regenerate skill/MANIFEST\.sha256', step)
        assert_absent(self, r'when the release is prepared', step)
        steps = section(CONTRIBUTING, 'Adopting a new Pi release')
        self.assertIn('skill/runtime/release_contracts.py', steps)

    def test_the_code_freeze_is_stated_consistently_wherever_it_appears(self):
        for document, text in DOCUMENTS.items():
            blocks = [squash(unit) for unit in units(prose(text)) if re.search(r'code freeze', unit, re.I)]
            self.assertTrue(blocks, document)
            for block in blocks:
                with self.subTest(document=document, block=block[:60]):
                    assert_found(self, r'only documentation outside (those|the campaign identity) paths merges', block, re.I)
                    assert_found(self, r'until (its|the) campaign is finished', block, re.I)
                    for sentence in sentences(block):
                        if re.search(r'\bmerges?\b', sentence) and re.search(r'freeze|campaign is finished', sentence, re.I):
                            assert_found(self, r'only documentation', sentence, re.I)

    def test_the_section_opening_does_not_deny_the_batch_exception(self):
        opening = squash(section(CONTRIBUTING, 'Review and merge').strip().split('\n\n')[0])
        assert_found(self, r'^Several agents change this repository at the same time', opening)
        assert_found(self, r'batch', opening, re.I)
        assert_absent(self, r'one task, one branch, one pull request, one review of record and one merge', opening, re.I)


class ChecksBlockTests(unittest.TestCase):
    def commands(self):
        body = section(CONTRIBUTING, 'Checks')
        block = re.search(r'```bash\n(.*?)```', body, re.S)
        self.assertIsNotNone(block, 'The Checks section has no command block')
        return [line.strip() for line in block.group(1).splitlines() if line.strip()]

    def test_checks_block_lists_the_examples_check(self):
        commands = self.commands()
        self.assertTrue(any(re.search(r'python3 tools/check_examples\.py --source skill\b', line) for line in commands), commands)
        for line in commands:
            for script in re.findall(r'tools/[\w/]+\.py', line):
                self.assertTrue((ROOT / script).is_file(), script)

    def test_checks_block_matches_the_checks_ci_runs(self):
        workflow = read('.github/workflows/ci.yml')
        commands = self.commands()
        for line in re.findall(r'run: (python3 tools/check_examples\.py .*|python3 tools/validation/validate_standard\.py .*)', workflow):
            self.assertIn(line.strip(), commands)

    def test_steps_that_need_docker_or_a_person_say_so(self):
        needs_docker = re.compile(r'needs docker')
        needs_person = re.compile(r'needs a person')
        docker_steps = [
            (CONTRIBUTING, 'docker build -f tools/ci/Dockerfile'),
            (CONTRIBUTING, 'getAllTools()'),
            (CONTRIBUTING, 'campaign runs on exact native ARM64 images'),
            (CONTRIBUTING, 'A stable claim still'),
        ]
        person_steps = [
            (CONTRIBUTING, 'a person confirms the model environment'),
            (CONTRIBUTING, 'changing repository settings, such as required checks'),
            (CONTRIBUTING, 'a person publishes the release'),
            (PULL_REQUESTS, 'Changing repository settings, such as required checks'),
            (PULL_REQUESTS, 'Publishing a release, including its tag'),
        ]
        for text, anchor in docker_steps:
            with self.subTest(step=anchor):
                assert_found(self, needs_docker.pattern, unit_with(text, anchor), re.I)
        for text, anchor in person_steps:
            with self.subTest(step=anchor):
                assert_found(self, needs_person.pattern, unit_with(text, anchor), re.I)


class CampaignApprovalTests(unittest.TestCase):
    def test_a_person_confirms_the_environment_and_approves_the_frozen_manifest(self):
        step = unit_with(CONTRIBUTING, 'a person confirms the model environment')
        assert_found(self, r'needs a person', step, re.I)
        assert_found(self, r'a person confirms the model environment before a campaign', step)
        assert_found(self, r'and approves the frozen campaign manifest.{0,80}before run', step)


class CampaignArithmeticTests(unittest.TestCase):
    """The campaign numbers in CONTRIBUTING.md are what the indexed campaign tool computes."""

    @staticmethod
    def computed(count):
        # The newest releases: the default selection, and the largest plans (older Pi releases have no retry cells).
        releases = release_contracts.RELEASES[-count:]
        rows = indexed.matrix(releases)
        cells = sum(row['cells'] for row in rows)
        try:
            whole = indexed.launch_derivation(rows)['whole']
        except ValueError:
            return cells, None
        return cells, {'launches': whole['containers'], 'networks': whole['networks'], 'records': whole['containers'] + whole['networks']}

    @staticmethod
    def campaign_text():
        return re.sub(r'(?<=\d),(?=\d)', '', squash(section(CONTRIBUTING, 'Native qualification campaigns')))

    def test_there_are_four_reviewed_releases(self):
        self.assertEqual(len(release_contracts.RELEASES), 4)

    def test_one_and_two_release_numbers_match_the_tool(self):
        text = self.campaign_text()
        match = re.search(r'One release is (\d+) cells, (\d+) planned container launches and up to (\d+) registry records; '
                          r'two are (\d+) cells, (\d+) launches and up to (\d+) records', text)
        self.assertIsNotNone(match, 'one-release and two-release sentence not found')
        stated = tuple(int(value) for value in match.groups())
        one_cells, one = self.computed(1)
        two_cells, two = self.computed(2)
        self.assertIsNotNone(one)
        self.assertIsNotNone(two)
        self.assertEqual(stated, (one_cells, one['launches'], one['records'], two_cells, two['launches'], two['records']))

    def test_registry_reservations_match_the_tool_and_the_registry_limit(self):
        text = self.campaign_text()
        match = re.search(r'reserves up to (\d+) records of the (\d+) limit for one release and (\d+) for two', text)
        self.assertIsNotNone(match, 'registry reservation sentence not found')
        _, one = self.computed(1)
        _, two = self.computed(2)
        self.assertEqual(tuple(int(value) for value in match.groups()),
                         (one['records'], ownership_registry.MAX_RECORDS, two['records']))

    def test_default_is_the_newest_release_and_all_of_them_exceed_the_launch_ceiling(self):
        text = self.campaign_text()
        all_cells, everything = self.computed(len(release_contracts.RELEASES))
        self.assertIsNone(everything, 'all releases fit the ceiling, so the document must not say they exceed it')
        self.assertIsNone(self.computed(3)[1], 'three releases fit the ceiling, so the document must not advise one or two')
        match = re.search(r'--release all selects (\d+) cells and exceeds the planning hard launch ceiling '
                          r'\((\d+) container launches or (\d+) networks\)', text)
        self.assertIsNotNone(match, 'all-release sentence not found')
        ceilings = re.search(r"\['containers'\]\s*>\s*(\d+)\s+or\s+totals\['whole'\]\['networks'\]\s*>\s*(\d+)",
                             inspect.getsource(indexed.launch_derivation))
        self.assertIsNotNone(ceilings, 'launch ceilings not found in the campaign tool')
        self.assertEqual(tuple(int(value) for value in match.groups()),
                         (all_cells, int(ceilings.group(1)), int(ceilings.group(2))))
        self.assertEqual(indexed.selected_releases(), (release_contracts.RELEASES[-1],))
        self.assertEqual(indexed.selected_releases(['all']), tuple(release_contracts.RELEASES))
        self.assertEqual(indexed.launch_derivation(indexed.matrix())['whole']['containers'], self.computed(1)[1]['launches'])
        with self.assertRaises(ValueError):
            indexed.launch_derivation(indexed.matrix(['all']))
        for count in (1, 2):
            _, within = self.computed(count)
            self.assertLessEqual(within['launches'], int(ceilings.group(1)))
            self.assertLessEqual(within['networks'], int(ceilings.group(2)))


if __name__ == '__main__':
    unittest.main()
