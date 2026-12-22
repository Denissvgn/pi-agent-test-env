#!/usr/bin/env python3
"""Run the containment proof of `--network endpoint-only` on this Docker engine and judge it.

The proof is `pi_lab.py doctor --egress-proof`. Doctor's own exit code also speaks about
a saved model environment, which a build machine does not have, so this program reads the
one row that the proof reports, `egress-containment`. It ends with 0 only when that row is
ok, exactly the expected checks were made, all of them passed and nothing was left behind; it prints the row either way. The image
needs only python3. No model endpoint and no key is involved.

    egress_proof.py --image pi-agent-ci
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
PI_LAB = Path(__file__).resolve().parents[2] / 'skill/scripts/pi_lab.py'
CHECK = 'egress-containment'
# Named here on their own, so that a proof that lost a check fails instead of passing with the rest.
EXPECTED = frozenset((
    'control_reaches_canary', 'inside_blocked_canary', 'inside_blocked_bridge_gateway', 'inside_blocked_internal_gateway',
    'inside_no_neighbour_canary', 'inside_no_neighbour_bridge_gateway', 'inside_no_neighbour_internal_gateway',
    'inside_public_name_unresolved', 'inside_no_ipv6_interface', 'inside_reaches_relay'))


def problems(report):
    """What is wrong with the row of the proof in a doctor report; nothing when the network is contained."""
    rows = report.get('checks') if isinstance(report, dict) else None
    rows = [row for row in rows or [] if isinstance(row, dict) and row.get('check') == CHECK]
    if len(rows) != 1:
        return [f'{len(rows)} rows named {CHECK}, expected one'], None
    row = rows[0]
    proof, cleanup = row.get('proof') or {}, row.get('cleanup') or {}
    found = []
    if row.get('status') != 'ok':
        found.append(f'status is {row.get("status")!r}, expected ok: {row.get("detail")}')
    checks = proof.get('checks') or {}
    if proof.get('passed') is not True or not checks or set(checks.values()) != {True}:
        found.append('the proof did not pass: ' + (', '.join(name for name, good in checks.items() if good is not True)
                                                   or str(proof.get('incomplete'))))
    if set(checks) != EXPECTED:
        found.append('the proof did not make the expected checks: ' + ', '.join(
            [f'{name} is missing' for name in sorted(EXPECTED - set(checks))]
            + [f'{name} is not known here' for name in sorted(set(checks) - EXPECTED)]))
    if cleanup.get('confirmed') is not True:
        found.append('the removal of its containers and its network is not confirmed')
    return found, row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--image', required=True, help='Local native image with python3')
    args = parser.parse_args(argv)
    environment = {name: value for name, value in os.environ.items() if not name.startswith(('PI_LAB_', 'PI_APP_'))}
    environment.update(PYTHONDONTWRITEBYTECODE='1', PI_LAB_NO_DEFAULTS='1')
    with tempfile.TemporaryDirectory(prefix='egress-proof-') as work:
        try:
            done = subprocess.run([sys.executable, str(PI_LAB), 'doctor', '--egress-proof', '--skip-network', '--format', 'json',
                                   '--image', args.image, '--lock-file', str(Path(work) / 'operation.lock')],
                                  capture_output=True, text=True, timeout=600, env=environment)
            report = json.loads(done.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            print(f'{CHECK}: doctor gave no report ({type(exc).__name__})')
            return 2
    found, row = problems(report)
    print(json.dumps(row, indent=1, sort_keys=True))
    for line in found:
        print(f'{CHECK}: ' + ' '.join(line.split()))
    print(f'{CHECK}: ' + ('NOT contained' if found else 'contained'))
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
