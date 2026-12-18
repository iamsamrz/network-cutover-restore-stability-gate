# Network Cutover Restore Stability Gate

[![Tests](https://github.com/iamsamrz/network-cutover-restore-stability-gate/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/iamsamrz/network-cutover-restore-stability-gate/actions/workflows/tests.yml)
[![Latest release](https://img.shields.io/github/v/release/iamsamrz/network-cutover-restore-stability-gate)](https://github.com/iamsamrz/network-cutover-restore-stability-gate/releases/latest)
[![MIT license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue)](#quick-start)

Check whether a restored network baseline has stayed healthy long enough for closeout review. The [Restore Follow-up Tracker](https://github.com/iamsamrz/network-cutover-restore-follow-up-tracker) compares two snapshots to identify recovery or regression. This gate verifies a sequence of [Restore Evidence Packs](https://github.com/iamsamrz/network-cutover-restore-evidence-pack) and measures its most recent uninterrupted healthy window.

## Quick start

From this checkout with Python 3.9 or later, fetch the released verifier and the tracker’s fictional stale and recovered packs:

```bash
tools=$(mktemp -d)
git clone --depth 1 --branch v1.0.0 https://github.com/iamsamrz/network-cutover-restore-evidence-pack.git "$tools/evidence"
git clone --depth 1 --branch v1.0.0 https://github.com/iamsamrz/network-cutover-restore-follow-up-tracker.git "$tools/tracker"
python3 stability.py --verifier "$tools/evidence/evidence_pack.py" \
  --pack "$tools/tracker/examples/previous" --pack "$tools/tracker/examples/recovered" \
  --output observing
cat observing/closeout.md
```

The sample exits 1 and reports **OBSERVING** because it has one passing snapshot. Repeat `--pack` for subsequent snapshots in evaluation order.

| Two-site scenario | Verdict | Exit |
| --- | --- | --- |
| Site B optics recovers | OBSERVING. The healthy window starts at the recovery snapshot. | 1 |
| Both sites pass across three snapshots spanning five minutes | STABLE. Ready for closeout review. | 0 |
| Site A’s routing neighbor fails | RESET. The window returns to zero and identifies the failing check. | 1 |
| A gap exceeds three minutes | INSUFFICIENT EVIDENCE. A fresh passing snapshot can seed a new window. | 1 |

Defaults are three passing snapshots, 300 healthy seconds, and at most 180 seconds between evaluations. Override them with `--minimum-passing-snapshots`, `--minimum-healthy-seconds`, and `--maximum-gap-seconds`. Each later counted snapshot needs a passing observation for each site check recorded after the previous evaluation. Baseline drift resets the window.

Use packs for the same approval, baseline fingerprint, and restore time, with matching checks and expected values. The CLI verifies each pack with the supplied trusted verifier. Use trusted packs or verify their manifests against independently recorded digests before handing them to the gate.

All valid outcomes write `closeout.md` and `verdict.json` to a new output directory. Invalid or unordered evidence exits 2 with a JSON diagnostic. The tool operates offline once the verifier and packs are available.

Run unit tests with `python3 -m unittest discover -s tests -v`. GitHub Actions regenerates and verifies all four two-site cases with pinned releases.

CI requires at least 95% combined line and branch coverage for the stability gate. To check it locally with Python 3.14:

```bash
python -m pip install coverage==7.15.4
python -m coverage run --branch --source=stability -m unittest discover -s tests -v
python -m coverage json -o coverage.json
python -c 'import json; raise SystemExit(json.load(open("coverage.json"))["totals"]["percent_covered"] < 95)'
```

[Changelog](CHANGELOG.md)
