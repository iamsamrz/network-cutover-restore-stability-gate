import contextlib
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import stability


def pack(at_minute, at_second=0, *, status="pass", check="Site A routing neighbor"):
    at = datetime.fromisoformat("2026-12-20T04:00:00+00:00") + timedelta(minutes=at_minute, seconds=at_second)
    observed = (at - timedelta(seconds=10)).isoformat()
    return {
        "approval_verdict_sha256": "a" * 64,
        "approved_baseline_sha256": "b" * 64,
        "active_baseline_sha256": "b" * 64,
        "restored_at": "2026-12-20T04:00:00Z",
        "evaluated_at": at.isoformat(),
        "status": "ready_to_file" if status == "pass" else "keep_open",
        "checks": [{"check": check, "status": status, "expected": "up",
                    "observed": "up" if status == "pass" else "down", "observed_at": observed,
                    "reason": "Matches expectation" if status == "pass" else "Differs from expectation"}],
    }


class StabilityTests(unittest.TestCase):
    def test_requires_count_and_elapsed_time(self):
        short = stability.assess([pack(5), pack(6), pack(7)])
        sparse = stability.assess([pack(5), pack(8)], minimum_span=180)
        stable = stability.assess([pack(5), pack(7, 30), pack(10)])
        self.assertEqual(short["status"], "observing")
        self.assertEqual(sparse["status"], "observing")
        self.assertEqual((stable["status"], stable["passing_snapshots"], stable["healthy_seconds"]),
                         ("stable", 3, 300))

    def test_failure_resets_window_and_next_pass_starts_new_one(self):
        history = [pack(5), pack(7), pack(8, status="fail")]
        reset = stability.assess(history)
        self.assertEqual((reset["status"], reset["window_start"], reset["passing_snapshots"]), ("reset", None, 0))
        self.assertIn("Site A routing neighbor", stability.markdown(reset))
        restarted = stability.assess([*history, pack(9)])
        self.assertEqual((restarted["status"], restarted["passing_snapshots"]), ("observing", 1))

    def test_long_gap_blocks_and_drops_prior_window(self):
        result = stability.assess([pack(5), pack(8, 1)])
        self.assertEqual((result["status"], result["passing_snapshots"], result["healthy_seconds"]),
                         ("insufficient_evidence", 1, 0))
        self.assertEqual(result["interruptions"][-1]["gap_seconds"], 181)
        self.assertIn("Gap of 181 seconds", stability.markdown(result))
        self.assertEqual(stability.assess([pack(5), pack(8)])["status"], "observing")

    def test_reused_observation_and_baseline_drift_block(self):
        latest = pack(6)
        latest["checks"][0]["observed_at"] = pack(5)["checks"][0]["observed_at"]
        verdict = stability.assess([pack(5), latest])
        self.assertEqual(verdict["status"], "insufficient_evidence")
        self.assertIn("No fresh observation", stability.markdown(verdict))
        latest = pack(6)
        latest["active_baseline_sha256"] = "c" * 64
        verdict = stability.assess([pack(5), latest])
        self.assertEqual(verdict["status"], "reset")
        self.assertEqual(verdict["interruptions"][-1]["checks"][0]["check"], "Active baseline")

    def test_rejects_mixed_out_of_order_or_changed_check_inputs(self):
        initial = pack(5)
        variations = [
            ([initial, {**pack(6), "approval_verdict_sha256": "c" * 64}], "mixed evidence"),
            ([initial, pack(5)], "out-of-order"),
            ([initial, pack(4)], "out-of-order"),
            ([initial, pack(6, check="Different check")], "check names or expected values"),
        ]
        for packs, expected in variations:
            with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
                stability.assess(packs)

    def test_verifier_error_cannot_produce_handoff(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "out"
            with patch.object(stability.subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 2, '{"error":"checksum mismatch"}', "")):
                with contextlib.redirect_stdout(io.StringIO()) as stdout:
                    code = stability.main(["--verifier", "verifier.py", "--pack", "pack", "--output", str(output)])
            self.assertEqual(code, 2)
            self.assertIn("checksum mismatch", json.loads(stdout.getvalue())["error"])
            self.assertFalse(output.exists())

    def test_cli_writes_both_exports_for_observing(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "out"
            with patch.object(stability, "verified_pack", return_value=pack(5)):
                with contextlib.redirect_stdout(io.StringIO()) as stdout:
                    code = stability.main(["--verifier", "verifier.py", "--pack", "pack", "--output", str(output)])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(stdout.getvalue()), json.loads((output / "verdict.json").read_bytes()))
            self.assertIn("**OBSERVING**", (output / "closeout.md").read_text())

    def test_verifier_accepts_both_valid_statuses_and_rejects_inconsistency(self):
        for code, status, valid in ((0, "ready_to_file", True), (1, "keep_open", True),
                                    (0, "keep_open", False)):
            with self.subTest(code=code, status=status):
                response = subprocess.CompletedProcess([], code, json.dumps({"status": status}), "")
                with patch.object(stability.subprocess, "run", return_value=response):
                    if valid:
                        self.assertEqual(stability.verified_pack(Path("verifier.py"), Path("pack"))["status"], status)
                    else:
                        with self.assertRaisesRegex(ValueError, "inconsistent evidence verifier verdict"):
                            stability.verified_pack(Path("verifier.py"), Path("pack"))

    def test_rejects_ambiguous_timestamps_invalid_policy_and_duplicate_checks(self):
        for value in (None, "2026-12-20T04:05:00"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "UTC offset"):
                stability.timestamp(value)
        for options in ({"minimum_count": 0}, {"minimum_span": -1}, {"maximum_gap": 0}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, "valid count, span, and gap"):
                stability.assess([pack(5)], **options)
        with self.assertRaisesRegex(ValueError, "supply evidence packs"):
            stability.assess([])
        report = pack(5)
        report["checks"] *= 2
        with self.assertRaisesRegex(ValueError, "unique names"):
            stability.assess([report])

    def test_rejects_passing_check_that_contradicts_its_evidence(self):
        for fields in ({"observed_at": "2026-12-20T04:06:00Z"}, {"observed": "down"}):
            report = pack(5)
            report["checks"][0].update(fields)
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, "passing check contradicts"):
                stability.assess([report])

    def test_failed_export_removes_partial_brief(self):
        report = stability.assess([pack(5)])
        self.assertIn("No interruptions", stability.markdown(report))
        write_text = Path.write_text

        def fail_json(path, data, **kwargs):
            if path.name == "verdict.json":
                raise OSError("simulated write failure")
            return write_text(path, data, **kwargs)

        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "out"
            with patch.object(Path, "write_text", fail_json):
                with self.assertRaisesRegex(OSError, "simulated write failure"):
                    stability.write_reports(output, report)
            self.assertFalse(output.exists())

    def test_rejects_output_inside_a_pack(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "out"
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                code = stability.main(["--verifier", "verifier.py", "--pack", temp, "--output", str(output)])
            self.assertEqual(code, 2)
            self.assertIn("outside the evidence packs", json.loads(stdout.getvalue())["error"])
            self.assertFalse(output.exists())
