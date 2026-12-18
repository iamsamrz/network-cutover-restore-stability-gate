"""Verify the two-site restore stability scenarios with released upstream tools."""

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys

GATE = Path(__file__).resolve().parents[1] / "stability.py"


def run(script, *args, code=0):
    result = subprocess.run([sys.executable, str(script), *map(str, args)],
                            capture_output=True, text=True, check=False)
    if result.returncode != code:
        raise RuntimeError(f"{script.name}: expected {code}, got {result.returncode}\n"
                           f"{result.stdout}\n{result.stderr}")
    return result.stdout


def replay(args):
    root = args.output
    root.mkdir()
    approved_baseline = args.analyzer.parent / "examples" / "label-only" / "restore" / "restored-baseline"
    prior = args.tracker.parent / "examples" / "previous"
    recovered = args.tracker.parent / "examples" / "recovered"
    packs = {}
    for name, clock, routing in (
        ("healthy-middle", "04:07:30", "established"),
        ("healthy-end", "04:10:00", "established"),
        ("routing-failure", "04:08:30", "idle"),
        ("long-gap", "04:09:01", "established"),
    ):
        at = datetime.fromisoformat("2026-12-20T" + clock + "+00:00")
        observation = root / f"{name}-observations.json"
        observation.write_text(json.dumps({
            "site_a_bgp": {"value": routing, "observed_at": (at - timedelta(seconds=45)).isoformat()},
            "site_b_optics": {"value": "up", "observed_at": (at - timedelta(seconds=30)).isoformat()},
        }), encoding="utf-8")
        closeout = root / f"{name}-closeout"
        code = int(routing == "idle")
        run(args.reconciler, "--approval", prior / "approval.json", "--expected", approved_baseline,
            "--active", approved_baseline, "--evaluator", args.evaluator, "--observations", observation,
            "--rules", args.reconciler.parent / "examples" / "rules.json",
            "--restored-at", "2026-12-20T04:00:00Z", "--at", at.isoformat(), "--output", closeout, code=code)
        pack = root / name
        run(args.verifier, "build", "--approval", prior / "approval.json", "--reconciliation",
            closeout / "verdict.json", "--output", pack, code=code)
        packs[name] = pack

    reports = root / "reports"
    reports.mkdir()
    for case, extra, result, count, span in (
        ("observing", [], "observing", 1, 0),
        ("stable", ["healthy-middle", "healthy-end"], "stable", 3, 300),
        ("reset", ["healthy-middle", "routing-failure"], "reset", 0, 0),
        ("long-gap", ["long-gap"], "insufficient_evidence", 1, 0),
    ):
        folder = reports / case
        pack_args = [arg for path in [prior, recovered, *(packs[name] for name in extra)]
                     for arg in ("--pack", path)]
        stdout = run(GATE, "--verifier", args.verifier, *pack_args,
                     "--output", folder, code=int(result != "stable"))
        verdict = json.loads(stdout)
        assert (verdict["status"], verdict["passing_snapshots"], verdict["healthy_seconds"]) == (
            result, count, span
        ), case
        assert verdict == json.loads((folder / "verdict.json").read_bytes()), case
        brief = (folder / "closeout.md").read_text(encoding="utf-8")
        assert result.replace("_", " ").upper() in brief, case
        if case == "observing":
            assert verdict["window_start"] == "2026-12-20T04:05:00+00:00", case
            assert verdict["interruptions"][0]["checks"][0]["check"] == "Site B optics", case
        elif case == "reset":
            assert verdict["interruptions"][-1]["checks"] == [
                {"check": "Site A routing neighbor", "reason": "Differs from expectation"}
            ], case
            assert "Site A routing neighbor" in brief, case
        elif case == "long-gap":
            assert verdict["interruptions"][-1]["gap_seconds"] == 241, case
            assert "Gap of 241 seconds exceeded the limit." in brief, case
        print(f"{case}: {result} ({count} passing snapshots, {span} healthy seconds)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("verifier", "tracker", "reconciler", "analyzer", "evaluator", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    replay(parser.parse_args())
