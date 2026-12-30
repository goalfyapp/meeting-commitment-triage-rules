"""Unit tests for deterministic meeting commitment triage validation."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "validator"))

import check_triage  # noqa: E402


class TestSyntheticFixtures(unittest.TestCase):
    def _load_fixture(self, transcript_name: str, json_name: str):
        transcript = (REPO_ROOT / "examples" / transcript_name).read_text(
            encoding="utf-8"
        )
        extracted = json.loads(
            (REPO_ROOT / "examples" / json_name).read_text(encoding="utf-8")
        )
        return transcript, extracted

    def test_01_sprint_sync_fixture(self) -> None:
        transcript, extracted = self._load_fixture(
            "01_sprint_sync_synthetic.txt",
            "01_sprint_sync_extracted.json",
        )
        report = check_triage.validate_triage(transcript, extracted)

        self.assertEqual(report["summary"]["total"], 3)
        self.assertEqual(report["summary"]["confirmed"], 1)
        self.assertEqual(report["summary"]["to_confirm"], 1)
        self.assertEqual(report["summary"]["blocked"], 1)
        self.assertEqual(report["summary"]["downgraded"], 1)
        self.assertTrue(report["summary"]["requires_human_approval"])

        by_id = {item["id"]: item for item in report["items"]}

        # Alex: valid confirmed item, requires_human_approval forced to True
        self.assertEqual(by_id["sprint-01"]["state"], "confirmed")
        self.assertEqual(by_id["sprint-01"]["downgrade_reasons"], [])
        self.assertTrue(by_id["sprint-01"]["requires_human_approval"])

        # Sam: "look into" hedging + missing deadline -> downgraded to to_confirm
        self.assertEqual(by_id["sprint-02"]["state"], "to_confirm")
        self.assertIn("hedging_language", by_id["sprint-02"]["downgrade_reasons"])
        self.assertIn("missing_deadline", by_id["sprint-02"]["downgrade_reasons"])
        self.assertIn("look into", by_id["sprint-02"]["matched_hedging_phrases"])
        self.assertTrue(by_id["sprint-02"]["requires_human_approval"])

        # Jordan: valid blocked item with non-empty blocker
        self.assertEqual(by_id["sprint-03"]["state"], "blocked")
        self.assertEqual(by_id["sprint-03"]["downgrade_reasons"], [])
        self.assertTrue(by_id["sprint-03"]["requires_human_approval"])

    def test_02_client_call_hedging_fixture(self) -> None:
        transcript, extracted = self._load_fixture(
            "02_client_call_hedging.txt",
            "02_client_call_hedging_extracted.json",
        )
        report = check_triage.validate_triage(transcript, extracted)

        self.assertEqual(report["summary"]["total"], 3)
        self.assertEqual(report["summary"]["confirmed"], 0)
        self.assertEqual(report["summary"]["to_confirm"], 3)
        self.assertEqual(report["summary"]["downgraded"], 3)

        by_id = {item["id"]: item for item in report["items"]}

        # Maya volunteering Sam
        self.assertEqual(by_id["client-01"]["state"], "to_confirm")
        self.assertIn("speaker_owner_mismatch", by_id["client-01"]["downgrade_reasons"])
        self.assertIn(
            "third_party_volunteering", by_id["client-01"]["downgrade_reasons"]
        )
        self.assertIn("speaker_not_accepted", by_id["client-01"]["downgrade_reasons"])

        # Fabricated quote
        self.assertEqual(by_id["client-02"]["state"], "to_confirm")
        self.assertIn("unverified_quote", by_id["client-02"]["downgrade_reasons"])

        # Hedging phrases
        self.assertEqual(by_id["client-03"]["state"], "to_confirm")
        self.assertIn("hedging_language", by_id["client-03"]["downgrade_reasons"])
        self.assertIn("take a look", by_id["client-03"]["matched_hedging_phrases"])
        self.assertIn("maybe", by_id["client-03"]["matched_hedging_phrases"])
        self.assertIn("circle back", by_id["client-03"]["matched_hedging_phrases"])

        for item in report["items"]:
            self.assertTrue(item["requires_human_approval"])

    def test_03_blocked_by_legal_fixture(self) -> None:
        transcript, extracted = self._load_fixture(
            "03_blocked_by_legal.txt",
            "03_blocked_by_legal_extracted.json",
        )
        report = check_triage.validate_triage(transcript, extracted)

        self.assertEqual(report["summary"]["total"], 3)
        self.assertEqual(report["summary"]["blocked"], 1)
        self.assertEqual(report["summary"]["to_confirm"], 2)
        self.assertEqual(report["summary"]["downgraded"], 2)

        by_id = {item["id"]: item for item in report["items"]}

        # Valid blocked item
        self.assertEqual(by_id["legal-01"]["state"], "blocked")
        self.assertEqual(by_id["legal-01"]["downgrade_reasons"], [])
        self.assertTrue(by_id["legal-01"]["requires_human_approval"])

        # Blocked with empty blocker -> downgraded to to_confirm
        self.assertEqual(by_id["legal-02"]["state"], "to_confirm")
        self.assertIn("missing_blocker", by_id["legal-02"]["downgrade_reasons"])

        # Confirmed with blocking condition and no blocker -> downgraded to to_confirm
        self.assertEqual(by_id["legal-03"]["state"], "to_confirm")
        self.assertIn(
            "blocking_condition_detected", by_id["legal-03"]["downgrade_reasons"]
        )
        self.assertIn("missing_blocker", by_id["legal-03"]["downgrade_reasons"])


class TestDeterministicEdgeRules(unittest.TestCase):
    def test_quote_normalization_handles_curly_quotes_and_whitespace(self) -> None:
        transcript = (
            'Alex (01:00): "I\u2019ll   deliver   the QA checklist by Friday 3 PM."\n'
        )
        payload = [
            {
                "id": "norm-01",
                "state": "confirmed",
                "owner": "Alex",
                "action": "Deliver the QA checklist",
                "deadline": "Friday 3 PM",
                "quote": "\u201cI'll deliver the QA checklist by Friday 3 PM.\u201d",
                "speaker": "Alex",
                "speaker_accepted": True,
                "blocker": None,
                "requires_human_approval": False,
            }
        ]
        report = check_triage.validate_triage(transcript, payload)
        item = report["items"][0]
        self.assertEqual(item["state"], "confirmed")
        self.assertEqual(item["downgrade_reasons"], [])
        self.assertTrue(item["requires_human_approval"])

    def test_speaker_quote_mismatch_is_caught(self) -> None:
        transcript = 'Alex (01:10): "I will publish the changelog by Tuesday."\n'
        payload = [
            {
                "id": "misattr-01",
                "state": "confirmed",
                "owner": "Sam",
                "action": "Publish the changelog",
                "deadline": "Tuesday",
                "quote": "I will publish the changelog by Tuesday.",
                "speaker": "Sam",
                "speaker_accepted": True,
                "blocker": None,
                "requires_human_approval": True,
            }
        ]
        report = check_triage.validate_triage(transcript, payload)
        item = report["items"][0]
        self.assertEqual(item["state"], "to_confirm")
        self.assertIn("speaker_quote_mismatch", item["downgrade_reasons"])
        self.assertIn("speaker_owner_mismatch", item["downgrade_reasons"])

    def test_all_required_hedging_phrases_trigger_downgrade(self) -> None:
        phrases = [
            "take a look",
            "look into",
            "maybe",
            "circle back",
            "probably",
            "try to",
            "think about",
            "check with",
        ]
        for idx, phrase in enumerate(phrases):
            quote = f"I will {phrase} the billing migration by Monday."
            transcript = f'Dana (02:0{idx}): "{quote}"\n'
            payload = [
                {
                    "id": f"hedge-{idx}",
                    "state": "confirmed",
                    "owner": "Dana",
                    "action": "Handle billing migration",
                    "deadline": "Monday",
                    "quote": quote,
                    "speaker": "Dana",
                    "speaker_accepted": True,
                    "blocker": None,
                    "requires_human_approval": False,
                }
            ]
            report = check_triage.validate_triage(transcript, payload)
            item = report["items"][0]
            self.assertEqual(
                item["state"], "to_confirm", f"Failed to downgrade phrase: {phrase}"
            )
            self.assertIn("hedging_language", item["downgrade_reasons"])

    def test_missing_owner_action_and_deadline_downgrades(self) -> None:
        transcript = 'Casey (03:00): "We will ship the patch soon."\n'
        payload = [
            {
                "id": "missing-01",
                "state": "confirmed",
                "owner": "TBD",
                "action": "",
                "deadline": "soon",
                "quote": "We will ship the patch soon.",
                "speaker": "Casey",
                "speaker_accepted": True,
                "blocker": None,
                "requires_human_approval": False,
            }
        ]
        report = check_triage.validate_triage(transcript, payload)
        item = report["items"][0]
        self.assertEqual(item["state"], "to_confirm")
        self.assertIn("missing_owner", item["downgrade_reasons"])
        self.assertIn("missing_action", item["downgrade_reasons"])
        self.assertIn("missing_deadline", item["downgrade_reasons"])

    def test_confirmed_with_blocking_quote_and_explicit_blocker_reclassifies_to_blocked(
        self,
    ) -> None:
        transcript = (
            'Jordan (04:00): "I will launch the webhook once Legal signs off by Friday."\n'
        )
        payload = [
            {
                "id": "reclass-01",
                "state": "confirmed",
                "owner": "Jordan",
                "action": "Launch the webhook",
                "deadline": "Friday",
                "quote": "I will launch the webhook once Legal signs off by Friday.",
                "speaker": "Jordan",
                "speaker_accepted": True,
                "blocker": "Legal sign-off",
                "requires_human_approval": False,
            }
        ]
        report = check_triage.validate_triage(transcript, payload)
        item = report["items"][0]
        self.assertEqual(item["state"], "blocked")
        self.assertIn("blocking_condition_detected", item["downgrade_reasons"])
        self.assertTrue(item["requires_human_approval"])

    def test_schema_file_is_valid_json_draft_2020_12(self) -> None:
        schema_path = REPO_ROOT / "schema" / "commitment_item.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        self.assertEqual(
            schema["$schema"], "https://json-schema.org/draft/2020-12/schema"
        )
        self.assertEqual(
            schema["properties"]["state"]["enum"],
            ["confirmed", "to_confirm", "blocked"],
        )
        self.assertIs(schema["properties"]["requires_human_approval"]["const"], True)


class TestCLIContract(unittest.TestCase):
    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "validator" / "check_triage.py"), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_cli_non_strict_exits_zero_on_fixture_01(self) -> None:
        proc = self._run_cli(
            "--transcript",
            str(REPO_ROOT / "examples" / "01_sprint_sync_synthetic.txt"),
            "--input",
            str(REPO_ROOT / "examples" / "01_sprint_sync_extracted.json"),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("confirmed: 1", proc.stdout)
        self.assertIn("to_confirm: 1", proc.stdout)
        self.assertIn("blocked: 1", proc.stdout)

    def test_cli_strict_exits_two_on_fixture_02(self) -> None:
        proc = self._run_cli(
            "--transcript",
            str(REPO_ROOT / "examples" / "02_client_call_hedging.txt"),
            "--input",
            str(REPO_ROOT / "examples" / "02_client_call_hedging_extracted.json"),
            "--strict",
        )
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("third_party_volunteering", proc.stdout)
        self.assertIn("unverified_quote", proc.stdout)
        self.assertIn("hedging_language", proc.stdout)

    def test_cli_json_flag_emits_valid_json(self) -> None:
        proc = self._run_cli(
            "--transcript",
            str(REPO_ROOT / "examples" / "03_blocked_by_legal.txt"),
            "--input",
            str(REPO_ROOT / "examples" / "03_blocked_by_legal_extracted.json"),
            "--json",
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        parsed = json.loads(proc.stdout)
        self.assertEqual(parsed["summary"]["total"], 3)
        self.assertTrue(
            all(item["requires_human_approval"] is True for item in parsed["items"])
        )

    def test_cli_strict_exits_zero_when_all_items_clean(self) -> None:
        clean_input = REPO_ROOT / "examples" / "01_sprint_sync_extracted.json"
        items = json.loads(clean_input.read_text(encoding="utf-8"))
        clean_only = [items[0], items[2]]
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_json = Path(tmp_dir) / "clean.json"
            tmp_json.write_text(json.dumps(clean_only), encoding="utf-8")
            proc = self._run_cli(
                "--transcript",
                str(REPO_ROOT / "examples" / "01_sprint_sync_synthetic.txt"),
                "--input",
                str(tmp_json),
                "--strict",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
