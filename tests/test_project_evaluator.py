from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import evaluate_project as evaluator


class ProjectEvaluatorSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = (
            evaluator.ROOT / ".github" / "workflows" / "quality.yml"
        ).read_text(encoding="utf-8")

    def check_workflow_text(self, workflow_text: str) -> str:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            workflow = root / ".github" / "workflows" / "quality.yml"
            workflow.parent.mkdir(parents=True)
            workflow.write_text(workflow_text, encoding="utf-8")
            with mock.patch.object(evaluator, "ROOT", root):
                return evaluator.check_ci_workflow()

    def test_current_workflow_passes_fail_closed_contract(self) -> None:
        result = self.check_workflow_text(self.workflow)
        self.assertIn("fails closed on PUBLIC visibility", result)

    def test_workflow_rejects_privileged_event_permission_and_secret_context(self) -> None:
        variants = {
            "privileged event": self.workflow.replace(
                "  pull_request:\n", "  pull_request_target:\n", 1
            ),
            "write permission": self.workflow.replace(
                "  contents: read\n", "  contents: write\n", 1
            ),
            "secret context": self.workflow.replace(
                'echo "Repository policy requires PRIVATE visibility;',
                'echo "${{ secrets.PRIVATE_DATA }} Repository policy requires PRIVATE visibility;',
                1,
            ),
            "mutable action": self.workflow.replace(
                "      - name: Check out repository\n",
                "      - name: Synthetic mutable action\n"
                "        uses: example/action@v1\n\n"
                "      - name: Check out repository\n",
                1,
            ),
        }
        for label, workflow in variants.items():
            with self.subTest(label=label):
                with self.assertRaises(AssertionError):
                    self.check_workflow_text(workflow)

    def test_workflow_rejects_multiline_raw_dataset_execution(self) -> None:
        workflow = self.workflow.replace(
            "          bash -n scripts/download_dataset.sh\n",
            "          bash -n scripts/download_dataset.sh\n"
            "          bash scripts/download_dataset.sh\n",
            1,
        )
        with self.assertRaisesRegex(AssertionError, "private raw telemetry"):
            self.check_workflow_text(workflow)

    def test_workflow_rejects_required_coverage_removal(self) -> None:
        variants = {
            "report syntax": self.workflow.replace("rtu_change_report.py ", "", 1),
            "TypeScript": self.workflow.replace("          npx tsc --noEmit\n", "", 1),
            "pip consistency": self.workflow.replace("          python -m pip check\n", "", 1),
            "dependency audit": self.workflow.replace(
                "        run: npm audit --audit-level=high\n", "", 1
            ),
            "ebook verify": self.workflow.replace(
                "        run: python sources/build_ebook.py --verify\n", "", 1
            ),
            "private gate": self.workflow.replace(
                "        if: ${{ github.event.repository.private != true }}\n", "", 1
            ),
        }
        for label, workflow in variants.items():
            with self.subTest(label=label):
                with self.assertRaises(AssertionError):
                    self.check_workflow_text(workflow)

    def test_secret_scan_includes_generated_html_and_common_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            html = Path(temp_dir) / "generated.html"
            html.write_text("<p>" + "AKIA" + "A" * 16 + "</p>", encoding="utf-8")
            with mock.patch.object(evaluator, "ROOT", Path(temp_dir)):
                with self.assertRaisesRegex(AssertionError, "credential-like material"):
                    evaluator.check_secret_hygiene([html])

    def test_explanation_unit_contract_rejects_si_claims_for_native_case_study(self) -> None:
        result = evaluator.check_explanation_unit_contract()
        self.assertIn("unconfirmed/native", result)
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            script = root / "RTU_Power_Efficiency_Analysis_Explanation_Script.md"
            source = (
                evaluator.ROOT / "RTU_Power_Efficiency_Analysis_Explanation_Script.md"
            ).read_text(encoding="utf-8")
            script.write_text(source.replace("native unit", "W", 1), encoding="utf-8")
            with mock.patch.object(evaluator, "ROOT", root):
                with self.assertRaisesRegex(AssertionError, "missing native-unit wording"):
                    evaluator.check_explanation_unit_contract()


if __name__ == "__main__":
    unittest.main()
