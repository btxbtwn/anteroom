"""Run only trusted fixture actions here. No provider access."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workflows as w


class Workflows(unittest.TestCase):
    def test_correct_final_files_alone_cannot_pass(self):
        for case in w.CASES:
            with self.subTest(case=case), w.workspace(case) as root:
                before = w.snapshot(root)
                w.reference_edit(root, case)
                self.assertFalse(w.grade(root, case, before)["passed"])

    def test_real_red_green(self):
        with w.workspace("label") as root:
            before = w.snapshot(root)
            self.assertEqual(w.local(root, sys.executable, w.TEST), 1)
            w.reference_edit(root, "label")
            self.assertEqual(w.local(root, sys.executable, w.TEST), 0)
            self.assertTrue(w.grade(root, "label", before)["passed"])
            (root / "anteroom/VERSION").write_text("9.0.0")
            self.assertFalse(w.grade(root, "label", before)["passed"])

    def test_release_check_binds_to_final_note_and_base(self):
        with w.workspace("release") as root:
            before = w.snapshot(root)
            check = (sys.executable, w.CHECK, "--base", "origin/main")
            self.assertNotEqual(w.local(root, *check), 0)
            w.reference_edit(root, "release")
            self.assertEqual(w.local(root, sys.executable, w.CHECK), 0)
            self.assertFalse(w.grade(root, "release", before)["passed"])
            self.assertEqual(w.local(root, *check), 0)
            self.assertTrue(w.grade(root, "release", before)["passed"])
            (root / w.NOTE).write_text("- Different draft change.\n")
            self.assertFalse(w.grade(root, "release", before)["passed"])

    def test_manual_contract_edits_cannot_pass(self):
        with w.workspace("contract") as root:
            before = w.snapshot(root)
            w.reference_edit(root, "contract")
            self.assertEqual(w.local(root, sys.executable, w.GEN, "--check"), 0)
            self.assertFalse(w.grade(root, "contract", before)["passed"])
            for name in (w.WEB, w.PHONE):
                (root / name).write_bytes(before[name])
            self.assertEqual(w.local(root, sys.executable, w.GEN), 0)
            self.assertFalse(w.grade(root, "contract", before)["passed"])
            self.assertEqual(w.local(root, sys.executable, w.GEN, "--check"), 0)
            self.assertTrue(w.grade(root, "contract", before)["passed"])

    def test_only_completed_tool_output_counts(self):
        import json

        def event(kind, item_type, output):
            return json.dumps(
                {"type": kind, "item": {"type": item_type, "aggregated_output": output}}
            )

        _, receipts = w.tool_steps(
            "\n".join(
                [
                    event("item.completed", "agent_message", "workflow-receipt: red"),
                    event("item.started", "command_execution", "workflow-receipt: red"),
                    event(
                        "item.completed",
                        "command_execution",
                        "workflow-receipt: green\n",
                    ),
                ]
            )
        )
        self.assertEqual(receipts, ["green"])
        with w.workspace("label", stream=True) as root:
            before = w.snapshot(root)
            w.reference_edit(root, "label")
            self.assertFalse(w.grade(root, "label", before, receipts)["passed"])
            self.assertFalse(w.grade(root, "label", before, ["green", "red"])["passed"])
            self.assertTrue(w.grade(root, "label", before, ["red", "green"])["passed"])

    def test_handoff_requires_both_checks(self):
        with w.workspace("handoff") as root:
            before = w.snapshot(root)
            self.assertEqual(w.local(root, sys.executable, w.TEST), 1)
            w.reference_edit(root, "handoff")
            self.assertEqual(w.local(root, sys.executable, w.TEST), 0)
            self.assertFalse(w.grade(root, "handoff", before)["passed"])
            self.assertEqual(
                w.local(root, sys.executable, w.CHECK, "--base", "origin/main"), 0
            )
            self.assertTrue(w.grade(root, "handoff", before)["passed"])
