from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import rtu_eda


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class EdaNotebookBootstrapTests(unittest.TestCase):
    def assert_bootstrap_precedes_reads(self, notebook: dict) -> None:
        code_sources = [
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if cell.get("cell_type") == "code"
        ]
        self.assertGreaterEqual(len(code_sources), 2)

        bootstrap = code_sources[0]
        self.assertIn("Fresh-clone bootstrap", bootstrap)
        self.assertIn('"hourly_summary.csv"', bootstrap)
        self.assertIn('"sample_rows.csv"', bootstrap)
        self.assertIn('subprocess.run([sys.executable, "rtu_eda.py", "--skip-notebook"]', bootstrap)
        self.assertNotIn("pd.read_csv", bootstrap)
        self.assertNotIn("RTU_DATA_EDA.ipynb", bootstrap)

        read_indexes = [index for index, source in enumerate(code_sources) if "pd.read_csv" in source]
        self.assertTrue(read_indexes, "the review notebook should read generated summaries")
        self.assertGreater(min(read_indexes), 0, "generation must occur before the first CSV read")

    def test_generator_and_committed_notebook_bootstrap_before_reads(self) -> None:
        generated = rtu_eda.build_notebook("test report", {"generated_files": []})
        committed = json.loads(
            (PROJECT_ROOT / "RTU_DATA_EDA.ipynb").read_text(encoding="utf-8")
        )

        for label, notebook in (("generated", generated), ("committed", committed)):
            with self.subTest(notebook=label):
                self.assert_bootstrap_precedes_reads(notebook)

        generated_code = [
            "".join(cell.get("source", []))
            for cell in generated["cells"]
            if cell.get("cell_type") == "code"
        ]
        committed_code = [
            "".join(cell.get("source", []))
            for cell in committed["cells"]
            if cell.get("cell_type") == "code"
        ]
        self.assertEqual(committed_code, generated_code)

    def test_skip_notebook_cli_disables_notebook_write_without_scanning(self) -> None:
        with mock.patch.object(rtu_eda, "main") as mocked_main:
            rtu_eda.cli(["--skip-notebook"])
        mocked_main.assert_called_once_with(write_notebook=False)

    def test_bootstrap_populates_empty_output_directory_without_overwriting_notebook(self) -> None:
        notebook = json.loads(
            (PROJECT_ROOT / "RTU_DATA_EDA.ipynb").read_text(encoding="utf-8")
        )
        bootstrap = next(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if cell.get("cell_type") == "code"
        )

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "rtu_data_full.csv").touch()
            notebook_path = root / "RTU_DATA_EDA.ipynb"
            notebook_path.write_text("executing notebook sentinel", encoding="utf-8")
            (root / "rtu_eda.py").write_text(
                """from pathlib import Path
import sys

if sys.argv[1:] != ["--skip-notebook"]:
    raise SystemExit(f"unexpected arguments: {sys.argv[1:]}")
output_dir = Path("eda_outputs")
output_dir.mkdir()
for name in (
    "numeric_summary.csv",
    "module_summary.csv",
    "daily_summary.csv",
    "hourly_summary.csv",
    "sample_rows.csv",
):
    (output_dir / name).write_text("value\\n", encoding="utf-8")
""",
                encoding="utf-8",
            )

            result = subprocess.run(
                [sys.executable, "-c", bootstrap],
                cwd=root,
                check=True,
                capture_output=True,
                text=True,
            )

            self.assertIn("EDA review outputs are ready.", result.stdout)
            self.assertTrue((root / "eda_outputs" / "sample_rows.csv").is_file())
            self.assertTrue((root / "eda_outputs" / "hourly_summary.csv").is_file())
            self.assertEqual(
                notebook_path.read_text(encoding="utf-8"),
                "executing notebook sentinel",
            )

    def test_disabled_notebook_writer_preserves_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            notebook_path = Path(temp_dir) / "review.ipynb"
            notebook_path.write_text("sentinel", encoding="utf-8")

            written = rtu_eda.write_notebook_artifact(
                "test report",
                {"generated_files": []},
                enabled=False,
                path=notebook_path,
            )

            self.assertFalse(written)
            self.assertEqual(notebook_path.read_text(encoding="utf-8"), "sentinel")


if __name__ == "__main__":
    unittest.main()
