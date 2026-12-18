"""Evaluate a continuous healthy observation window after a cutover restore."""

import argparse
from datetime import datetime, timezone
from html import escape
import json
from pathlib import Path
import shutil
import subprocess
import sys


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("timestamps require a UTC offset")
    result = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    if result.utcoffset() is None:
        raise ValueError("timestamps require a UTC offset")
    return result.astimezone(timezone.utc)


def verified_pack(verifier, path):
    result = subprocess.run(
        [sys.executable, "-I", str(verifier.resolve()), "verify", "--pack", str(path)],
        text=True, capture_output=True, timeout=90, check=False,
    )
    if result.returncode not in (0, 1):
        raise ValueError(f"{path}: offline pack verification failed: {(result.stdout or result.stderr).strip()}")
    pack = json.loads(result.stdout)
    if pack["status"] != ("ready_to_file" if result.returncode == 0 else "keep_open"):
        raise ValueError(f"{path}: inconsistent evidence verifier verdict")
    return pack


def pack_identity(pack):
    return (pack["approval_verdict_sha256"], pack["approved_baseline_sha256"], timestamp(pack["restored_at"]))


def check_set(pack):
    checks = {row["check"]: row for row in pack["checks"]}
    if not checks or len(checks) != len(pack["checks"]):
        raise ValueError("site checks must be nonempty with unique names")
    return checks


def check_issues(checks, restored, evaluated, previous):
    blockers, reused = [], []
    for name, row in sorted(checks.items()):
        if row["status"] != "pass":
            blockers.append({"check": name, "reason": row["reason"]})
            continue
        observed = timestamp(row["observed_at"])
        if (not restored <= observed <= evaluated or type(row["observed"]) is not type(row["expected"])
                or row["observed"] != row["expected"]):
            raise ValueError(f"{name}: passing check contradicts its observation")
        if previous is not None and observed <= previous:
            reused.append(name)
    return blockers, reused


def assess(packs, minimum_count=3, minimum_span=300, maximum_gap=180):
    if not packs or minimum_count < 1 or minimum_span < 0 or maximum_gap < 1:
        raise ValueError("supply evidence packs and valid count, span, and gap limits")
    identity = pack_identity(packs[0])
    baseline_checks = check_set(packs[0])
    restored = identity[2]
    previous, start = None, None
    count, status, elapsed = 0, "observing", 0
    interruptions = []
    for pack in packs:
        if pack_identity(pack) != identity:
            raise ValueError("mixed evidence packs: restore timestamp or approval identity differs")
        evaluated = timestamp(pack["evaluated_at"])
        if evaluated < restored or (previous is not None and evaluated <= previous):
            raise ValueError("out-of-order evidence: evaluations must follow the restore and strictly increase")
        checks = check_set(pack)
        if checks.keys() != baseline_checks.keys() or any(
            type(row["expected"]) is not type(baseline_checks[name]["expected"])
            or row["expected"] != baseline_checks[name]["expected"]
            for name, row in checks.items()
        ):
            raise ValueError("site check names or expected values changed between packs")
        gap = (evaluated - previous).total_seconds() if previous is not None else 0
        blockers, reused = check_issues(checks, restored, evaluated, previous)
        drift = pack["active_baseline_sha256"] != identity[1]
        if drift:
            blockers.append({"check": "Active baseline", "reason": "Baseline differs from the approved restore"})
        if gap > maximum_gap:
            interruptions.append({"at": evaluated.isoformat(), "kind": "gap", "gap_seconds": gap})
        if blockers:
            status, start, count, elapsed = "reset", None, 0, 0
            interruptions.append({"at": evaluated.isoformat(), "kind": "unhealthy", "checks": blockers})
        elif reused:
            status, start, count, elapsed = "insufficient_evidence", None, 0, 0
            interruptions.append({"at": evaluated.isoformat(), "kind": "reused_observations", "checks": reused})
        else:
            if start is None or gap > maximum_gap:
                start, count = evaluated, 0
            count += 1
            elapsed = (evaluated - start).total_seconds()
            if gap > maximum_gap:
                status = "insufficient_evidence"
            elif count >= minimum_count and elapsed >= minimum_span:
                status = "stable"
            else:
                status = "observing"
        previous = evaluated
    return {
        "status": status,
        "approval_verdict_sha256": identity[0],
        "approved_baseline_sha256": identity[1],
        "restored_at": restored.isoformat(),
        "evaluated_at": previous.isoformat(),
        "window_start": start.isoformat() if start is not None else None,
        "healthy_seconds": elapsed,
        "passing_snapshots": count,
        "policy": {"minimum_passing_snapshots": minimum_count, "minimum_healthy_seconds": minimum_span,
                   "maximum_gap_seconds": maximum_gap},
        "interruptions": interruptions,
    }


def markdown(report):
    def safe(value):
        return "".join("\\" + char if char in "\\`*_{}[]|~" else char
                       for char in escape(" ".join(value.split()), quote=False))

    policy = report["policy"]
    lines = ["# Cutover restore stability", "", f"**{report['status'].replace('_', ' ').upper()}**", "",
             f"- Evaluated at: {report['evaluated_at']}",
             f"- Healthy window started: {report['window_start'] or 'unavailable'}",
             f"- Passing snapshots: {report['passing_snapshots']} of {policy['minimum_passing_snapshots']} required",
             f"- Healthy duration: {report['healthy_seconds']:g} of {policy['minimum_healthy_seconds']} seconds required",
             f"- Maximum gap: {policy['maximum_gap_seconds']} seconds",
             "", "## Interruptions", ""]
    if not report["interruptions"]:
        lines.append("No interruptions.")
    for event in report["interruptions"]:
        at = event["at"]
        if event["kind"] == "gap":
            lines.append(f"- {at}: Gap of {event['gap_seconds']:g} seconds exceeded the limit.")
        elif event["kind"] == "reused_observations":
            lines.append(f"- {at}: No fresh observation for {', '.join(map(safe, event['checks']))}.")
        else:
            for issue in event["checks"]:
                lines.append(f"- {at}: **{safe(issue['check'])}**. {safe(issue['reason'])}.")
    return "\n".join(lines) + "\n"


def write_reports(output, report):
    output.mkdir()
    try:
        (output / "closeout.md").write_text(markdown(report), encoding="utf-8")
        (output / "verdict.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    except OSError:
        shutil.rmtree(output)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verifier", required=True, type=Path)
    parser.add_argument("--pack", action="append", required=True, type=Path, help="repeat in evaluation order")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--minimum-passing-snapshots", type=int, default=3)
    parser.add_argument("--minimum-healthy-seconds", type=int, default=300)
    parser.add_argument("--maximum-gap-seconds", type=int, default=180)
    args = parser.parse_args(argv)
    try:
        output = args.output.resolve()
        if output.exists() or any(output.is_relative_to(path.resolve()) for path in args.pack):
            raise ValueError("output must be new and outside the evidence packs")
        packs = [verified_pack(args.verifier, path) for path in args.pack]
        report = assess(packs, args.minimum_passing_snapshots, args.minimum_healthy_seconds,
                        args.maximum_gap_seconds)
        write_reports(output, report)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"status": "invalid_evidence", "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return int(report["status"] != "stable")


if __name__ == "__main__":
    raise SystemExit(main())
