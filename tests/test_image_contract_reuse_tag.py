"""The image contract says what `ensure-image --reuse X` tags X with, and the code does exactly that."""
from pathlib import Path
import sys
import types
import unittest

REPOSITORY = Path(__file__).resolve().parents[1]
ROOT = REPOSITORY / 'skill'
sys.path.insert(0, str(ROOT / 'scripts'))

import cli_defaults  # noqa: E402

DEFAULT_IMAGE = 'pi-agent-tests:core-1.5.2'
# The image carries an older release than the built-in name: its tag must follow the release, not the name.
CONTRACT = {'release': '1.2.0'}


def squash(text):
    return ' '.join(text.replace('`', '').split())


def args_from(source, image=DEFAULT_IMAGE):
    return types.SimpleNamespace(image=image, _cli_defaults={'keys': {'image': {'source': source}}})


class ReuseTagTests(unittest.TestCase):
    lab = types.SimpleNamespace(DEFAULT_IMAGE=DEFAULT_IMAGE)

    def test_the_built_in_name_tags_the_reused_image_with_the_release_it_carries(self):
        name = cli_defaults.reused_name(self.lab, args_from(cli_defaults.BUILT_IN), CONTRACT)
        self.assertEqual(name, 'pi-agent-tests:core-1.2.0')

    def test_a_name_from_a_defaults_layer_is_the_name_the_image_is_tagged_with(self):
        for layer in (cli_defaults.USER, cli_defaults.CONFIG, cli_defaults.ENVIRONMENT):
            with self.subTest(layer=layer, name='other'):
                image = 'example.invalid/custom:9'
                args = args_from(layer, image=image)
                self.assertEqual(cli_defaults.reused_name(self.lab, args, CONTRACT), image)
            # A layer that sets the built-in name itself is still a layer: its name is kept, not the release tag.
            with self.subTest(layer=layer, name='built-in'):
                args = args_from(layer, image=DEFAULT_IMAGE)
                self.assertEqual(cli_defaults.reused_name(self.lab, args, CONTRACT), DEFAULT_IMAGE)

    def test_the_contract_page_says_the_same_as_the_code(self):
        text = squash((ROOT / 'references' / 'IMAGE-CONTRACT.md').read_text(encoding='utf-8'))
        self.assertIn('--reuse X with neither, and the image name is the built-in one: X is tagged pi-agent-tests:core-<release> '
                      'after the Pi release it carries.', text)
        self.assertIn('When the image name comes from a defaults layer (defaults.json, a --config file or PI_LAB_IMAGE), '
                      'X is tagged with that name.', text)
        self.assertNotIn('pi-lab.json', text)


if __name__ == '__main__':
    unittest.main()
