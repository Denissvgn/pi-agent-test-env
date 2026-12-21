#!/usr/bin/env python3
"""Write or check the generated reason-code table of skill/references/TROUBLESHOOTING.md.

The table is the one that skill/scripts/reasons.py renders; it sits between two marker comments of the page.
Without options the tool rewrites that part of the page; with --check it writes nothing and exits 1 when the
page is stale. Read-only apart from the page itself.
"""
import argparse
from pathlib import Path
import sys

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[1]
PAGE = REPO / 'skill/references/TROUBLESHOOTING.md'
BEGIN = '<!-- BEGIN GENERATED: reason-codes -->\n'
END = '<!-- END GENERATED: reason-codes -->'
sys.path.insert(0, str(REPO / 'skill/scripts'))
import reasons  # noqa: E402


def render(page):
    """The page with the generated table in place of whatever lies between the markers."""
    if page.count(BEGIN) != 1 or page.count(END) != 1:
        raise ValueError('the page needs exactly one pair of reason-code markers')
    start = page.index(BEGIN) + len(BEGIN)
    end = page.index(END)
    if end < start:
        raise ValueError('the reason-code end marker comes before the begin marker')
    return page[:start] + reasons.reference_table() + page[end:]


def main(argv=None):
    parser = argparse.ArgumentParser(description='Write the generated reason-code table of the troubleshooting page.')
    parser.add_argument('--check', action='store_true', help='Write nothing; exit 1 when the page is stale')
    args = parser.parse_args(argv)
    text = PAGE.read_text(encoding='utf-8')
    rendered = render(text)
    if args.check:
        if rendered != text:
            sys.stderr.write(f'{PAGE.relative_to(REPO)} is stale: run python3 tools/render_reasons.py\n')
            return 1
        return 0
    if rendered != text:
        PAGE.write_text(rendered, encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
